"""Manually search and pick a YMGalgame archive entry for a local game."""

from __future__ import annotations

from gi.repository import Adw, Gtk

from ..models import Game
from ..ymgal import usable_image
from .widgets import CoverImage, clear_container, label, run_async


class YmgalMatchDialog(Adw.Dialog):
    def __init__(self, app, game: Game, on_selected) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self._on_selected = on_selected
        self._closed = False
        self._generation = 0
        self._results: list[dict] = []
        self._rows: list[Gtk.ListBoxRow] = []

        self.set_title("搜索月幕角色资料")
        self.set_content_width(640)
        self.set_content_height(680)
        self.connect("closed", self._on_closed)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="搜索月幕 Galgame", subtitle=game.display_title)
        )
        toolbar.add_top_bar(header)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_bar.set_margin_top(10)
        action_bar.set_margin_bottom(10)
        action_bar.set_margin_start(16)
        action_bar.set_margin_end(16)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        action_bar.append(spacer)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self.close())
        action_bar.append(cancel)
        self._confirm = Gtk.Button(label="使用所选条目")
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

        self._status = label("输入游戏名搜索月幕 Galgame…", "small", "dim", wrap=True)
        self._spinner = Adw.Spinner()
        self._spinner.set_size_request(18, 18)
        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_row.append(self._spinner)
        status_row.append(self._status)
        self._status.set_hexpand(True)
        body.append(status_row)

        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("输入游戏名（中文 / 日文 / 英文均可）搜索月幕…")
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("activate", self._on_search)
        search_row.append(self._search_entry)
        search_button = Gtk.Button(label="搜索")
        search_button.add_css_class("suggested-action")
        search_button.connect("clicked", self._on_search)
        search_row.append(search_button)
        body.append(search_row)

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.set_activate_on_single_click(False)
        self._listbox.add_css_class("boxed-list")
        self._listbox.add_css_class("results")
        self._listbox.set_valign(Gtk.Align.START)
        self._listbox.connect("row-selected", self._on_row_selected)
        self._listbox.connect("row-activated", self._on_row_activated)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(180)
        scroller.set_max_content_height(430)
        scroller.set_propagate_natural_height(True)
        scroller.set_child(self._listbox)
        scroller.add_css_class("results-frame")
        scroller.set_vexpand(True)
        body.append(scroller)

        toolbar.set_content(body)
        self.set_child(toolbar)

        initial = (game.title or game.display_title or "").strip()
        self._search_entry.set_text(initial)
        if initial:
            self._run_search(initial)

    # ------------------------------------------------------------------
    def _set_status(self, text: str, busy: bool = False) -> None:
        self._status.set_text(text)
        self._spinner.set_visible(busy)

    def _on_search(self, _widget) -> None:
        query = self._search_entry.get_text().strip()
        if query:
            self._run_search(query)

    def _run_search(self, query: str) -> None:
        self._generation += 1
        generation = self._generation
        self._confirm.set_sensitive(False)
        clear_container(self._listbox)
        self._results = []
        self._rows = []
        self._set_status(f"正在搜索「{query}」…", busy=True)

        def done(results) -> None:
            if self._closed or generation != self._generation:
                return
            self._results = list(results or [])
            for result in self._results:
                row = self._build_row(result)
                self._rows.append(row)
                self._listbox.append(row)
            if not self._results:
                self._set_status("月幕 Galgame 中没有找到结果，换个关键词试试。")
            else:
                self._set_status(f"找到 {len(self._results)} 个结果，选择对应的游戏条目。")

        def failed(exc) -> None:
            if self._closed or generation != self._generation:
                return
            self._set_status(f"搜索失败：{exc}")

        run_async(lambda: self.app.ymgal.search(query, limit=15), done, failed)

    def _build_row(self, result: dict) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.add_css_class("result-row")
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(2)
        box.set_margin_bottom(2)

        cover = CoverImage(44, 62, 8, seed=str(result.get("id") or "ymgal"))
        cover.set_valign(Gtk.Align.CENTER)
        box.append(cover)
        image_url = usable_image(result.get("mainImg"))
        if image_url:
            def deliver(texture, target=cover) -> None:
                if texture is not None:
                    target.set_texture(texture)

            self.app.ensure_image(image_url, deliver)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_valign(Gtk.Align.CENTER)
        text_box.set_hexpand(True)
        name = str(result.get("chineseName") or result.get("name") or "未命名")
        title = label(name, "result-row-title", lines=1, max_chars=38)
        text_box.append(title)
        parts: list[str] = []
        original = str(result.get("name") or "")
        if original and original != name:
            parts.append(original)
        release = str(result.get("releaseDate") or "")
        if release:
            parts.append(release)
        gid = str(result.get("id") or "")
        if gid:
            parts.append(f"GA{gid}")
        sub = label(" · ".join(parts), "small", "dim", lines=1, max_chars=52)
        text_box.append(sub)
        box.append(text_box)
        row.set_child(box)
        return row

    def _selected(self) -> dict | None:
        row = self._listbox.get_selected_row()
        if row is None:
            return None
        index = row.get_index()
        if 0 <= index < len(self._results):
            return self._results[index]
        return None

    def _on_row_selected(self, _listbox, row) -> None:
        if self._closed:
            return
        self._confirm.set_sensitive(row is not None)

    def _on_row_activated(self, _listbox, _row) -> None:
        self._on_confirm(None)

    def _on_confirm(self, _button) -> None:
        result = self._selected()
        if result is None:
            return
        gid = str(result.get("id") or "")
        if not gid:
            return
        self.close()
        self._on_selected(gid)

    def _on_closed(self, *_args) -> None:
        self._closed = True
