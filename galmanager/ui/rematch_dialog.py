"""Re-match an existing game against VNDB."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from .. import scanner
from ..models import Game
from ..service import preferred_title
from .match_picker import MatchPicker
from .widgets import label, run_async


class RematchDialog(Adw.Dialog):
    def __init__(self, app, game: Game) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self._closed = False
        self._generation = 0

        self.set_title("匹配 VNDB 资料")
        self.set_content_width(660)
        self.set_content_height(720)
        self.connect("closed", self._on_closed)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="匹配 VNDB 资料", subtitle=game.display_title))
        toolbar.add_top_bar(header)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_bar.set_margin_top(10)
        action_bar.set_margin_bottom(10)
        action_bar.set_margin_start(16)
        action_bar.set_margin_end(16)
        if game.vndb_id:
            clear = Gtk.Button(label="清除匹配")
            clear.add_css_class("flat")
            clear.add_css_class("error")
            clear.connect("clicked", self._on_clear)
            action_bar.append(clear)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        action_bar.append(spacer)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self.close())
        action_bar.append(cancel)
        self._confirm = Gtk.Button(label="使用所选结果")
        self._confirm.add_css_class("suggested-action")
        self._confirm.set_sensitive(False)
        self._confirm.connect("clicked", self._on_confirm)
        action_bar.append(self._confirm)
        toolbar.add_bottom_bar(action_bar)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(18)
        body.set_margin_bottom(18)
        body.set_margin_start(20)
        body.set_margin_end(20)

        self._status = label("正在分析…", "small", "dim", wrap=True)
        self._spinner = Adw.Spinner()
        self._spinner.set_size_request(18, 18)
        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_row.append(self._spinner)
        status_row.append(self._status)
        self._status.set_hexpand(True)
        body.append(status_row)

        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("输入游戏名（中文 / 日文 / 英文均可）搜索 VNDB…")
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("activate", self._on_search)
        search_row.append(self._search_entry)
        search_button = Gtk.Button(label="搜索")
        search_button.connect("clicked", self._on_search)
        search_row.append(search_button)
        body.append(search_row)

        self._picker = MatchPicker(self.app, self._on_selected)
        body.append(self._picker)

        self._clue_label = label("", "tiny", "faint", wrap=True)
        body.append(self._clue_label)

        toolbar.set_content(body)
        self.set_child(toolbar)

        self._start()

    # ------------------------------------------------------------------
    def _set_status(self, text: str, busy: bool = False) -> None:
        self._status.set_text(text)
        self._spinner.set_visible(busy)

    def _start(self) -> None:
        self._set_status("正在分析文件名线索…", busy=True)

        def work():
            return scanner.scan(self.game.exe_path)

        def done(scan: scanner.ScanResult) -> None:
            if self._closed:
                return
            clues = " ・ ".join(f"{source}：{query}" for query, source in scan.candidates[:4])
            engine = f" ・ 引擎：{scan.engine}" if scan.engine else ""
            self._clue_label.set_text(f"线索：{clues}{engine}" if clues else "")
            query = ""
            if self.game.title_source == "manual" and self.game.title.strip():
                query = self.game.title.strip()
            else:
                query = scan.best_title or self.game.title.strip()
            self._search_entry.set_text(query)
            self._run_search(query)

        run_async(work, done)

    def _on_search(self, _widget) -> None:
        query = self._search_entry.get_text().strip()
        if query:
            self._run_search(query)

    def _run_search(self, query: str) -> None:
        self._generation += 1
        generation = self._generation
        self._confirm.set_sensitive(False)
        self._set_status(f"正在搜索「{query}」…", busy=True)

        def done(candidates) -> None:
            if self._closed or generation != self._generation:
                return
            self._picker.set_candidates(candidates)
            if not candidates:
                self._set_status("VNDB 中没有找到结果，换个关键词试试。")
                return
            preselect = 0
            if self.game.vndb_id:
                for index, candidate in enumerate(candidates):
                    if candidate.vn.get("id") == self.game.vndb_id:
                        preselect = index
                        break
            self._picker.select_index(preselect)
            top = candidates[preselect]
            self._set_status(
                f"找到 {len(candidates)} 个结果，已选中「{preferred_title(top.vn) or top.title}」"
            )

        run_async(
            lambda: self.app.service.search(query, limit=12),
            done,
            lambda exc: self._set_status(f"搜索失败：{exc}"),
        )

    def _on_selected(self, candidate) -> None:
        if self._closed:
            return
        self._confirm.set_sensitive(candidate is not None)

    def _on_confirm(self, _button) -> None:
        candidate = self._picker.selected()
        if candidate is None:
            return
        self.close()
        self.app.window.apply_match(self.game.id, candidate.vn)

    def _on_clear(self, _button) -> None:
        self.close()
        self.app.window.apply_match(self.game.id, None)

    def _on_closed(self, *_args) -> None:
        self._closed = True
