"""Add-game dialog: pick an .exe, auto-detect the title, match VNDB."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from gi.repository import Adw, GLib, Gtk, Pango

from .. import scanner
from ..models import Game
from ..service import preferred_title
from .match_picker import MatchPicker
from .widgets import label, run_async


class AddGameDialog(Adw.Dialog):
    def __init__(self, app, exe_path: str) -> None:
        super().__init__()
        self.app = app
        self.exe_path = str(Path(exe_path).expanduser().resolve())
        self.scan: scanner.ScanResult | None = None
        self._closed = False
        self._generation = 0
        self._setting_title = False
        self._user_edited_title = False
        self._auto_selecting = False

        self.set_title("添加游戏")
        self.set_content_width(660)
        self.set_content_height(760)
        self.connect("closed", self._on_closed)

        # ---- header -----------------------------------------------------
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        title_widget = Adw.WindowTitle(title="添加游戏", subtitle="先确认信息，再入库")
        header.set_title_widget(title_widget)
        toolbar.add_top_bar(header)

        # ---- action bar -------------------------------------------------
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
        self._confirm = Gtk.Button(label="添加游戏")
        self._confirm.add_css_class("suggested-action")
        self._confirm.connect("clicked", self._on_confirm)
        action_bar.append(self._confirm)
        toolbar.add_bottom_bar(action_bar)

        # ---- body -------------------------------------------------------
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        body.set_margin_top(18)
        body.set_margin_bottom(18)
        body.set_margin_start(20)
        body.set_margin_end(20)

        body.append(self._build_file_card())
        self._warning = label("", "warning-label", "small", wrap=True)
        self._warning.set_visible(False)
        body.append(self._warning)
        body.append(self._build_name_group())
        body.append(self._build_match_section())
        body.append(self._build_advanced_group())

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(body)
        toolbar.set_content(scroller)

        self.set_child(toolbar)

        self._prefill()
        self._start_scan()
        GLib.idle_add(self._focus_title)

    def _focus_title(self) -> bool:
        if self._closed:
            return False
        if self.get_mapped():
            self._title_row.grab_focus()
            return False
        return True

    # ------------------------------------------------------------------
    # building blocks
    # ------------------------------------------------------------------
    def _build_file_card(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.add_css_class("file-card")
        box.set_margin_top(2)

        icon = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        icon.set_pixel_size(34)
        icon.set_valign(Gtk.Align.CENTER)
        box.append(icon)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        text.set_valign(Gtk.Align.CENTER)
        self._file_name = label(Path(self.exe_path).name, "card-title", lines=1, max_chars=48)
        self._file_path = label(str(Path(self.exe_path).parent), "small", "dim", lines=1, max_chars=60)
        self._file_path.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        text.append(self._file_name)
        text.append(self._file_path)
        box.append(text)
        return box

    def _build_name_group(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(title="游戏名称")
        group.set_description("会保存为此名称，可以随时修改。")
        self._title_row = Adw.EntryRow()
        self._title_row.set_title("名称")
        self._title_row.connect("notify::text", self._on_title_changed)
        group.add(self._title_row)

        self._status_row = Adw.ActionRow()
        self._status_row.set_title("匹配状态")
        self._spinner = Adw.Spinner()
        self._spinner.set_size_request(18, 18)
        self._status_row.add_prefix(self._spinner)
        self._status_label = label("准备中…", "small", "dim")
        self._status_row.add_suffix(self._status_label)
        group.add(self._status_row)
        return group

    def _build_match_section(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        self._picker = MatchPicker(self.app, self._on_candidate_selected)
        box.append(self._picker)

        self._manual_button = Gtk.Button(label="都不是？直接使用上面填写的名称")
        self._manual_button.add_css_class("flat")
        self._manual_button.set_halign(Gtk.Align.START)
        self._manual_button.connect("clicked", self._use_manual_title)
        box.append(self._manual_button)

        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("没有找到？输入关键词手动搜索 VNDB…")
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("activate", self._on_manual_search)
        search_row.append(self._search_entry)
        search_button = Gtk.Button(label="搜索")
        search_button.connect("clicked", self._on_manual_search)
        search_row.append(search_button)
        box.append(search_row)

        self._clue_label = label("", "tiny", "faint", wrap=True)
        box.append(self._clue_label)
        return box

    def _build_advanced_group(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup()

        self._expander = Adw.ExpanderRow()
        self._expander.set_title("高级启动选项")
        self._expander.set_subtitle("一般保持默认即可")

        self._launch_row = Adw.ComboRow()
        self._launch_row.set_title("启动方式")
        self._launch_row.set_model(Gtk.StringList.new(["wine game.exe", "wine start /unix"]))
        self._launch_row.set_selected(0)
        self._expander.add_row(self._launch_row)

        self._args_row = Adw.EntryRow()
        self._args_row.set_title("启动参数")
        self._expander.add_row(self._args_row)

        self._prefix_row = Adw.EntryRow()
        self._prefix_row.set_title("Wine 前缀（留空使用默认）")
        default_prefix = (self.app.settings.get("default_prefix") or "").strip()
        if default_prefix:
            self._prefix_row.set_text(default_prefix)
        self._expander.add_row(self._prefix_row)

        self._locale_row = Adw.EntryRow()
        self._locale_row.set_title("语言环境（如 ja_JP.UTF-8）")
        self._expander.add_row(self._locale_row)

        self._wine_row = Adw.EntryRow()
        self._wine_row.set_title("Wine 可执行文件（留空使用默认）")
        self._expander.add_row(self._wine_row)

        group.add(self._expander)
        return group

    # ------------------------------------------------------------------
    def _prefill_title(self) -> str:
        path = Path(self.exe_path)
        stem = path.stem
        if stem and not scanner._is_generic_exe(stem):
            return stem
        return path.parent.name

    def _prefill(self) -> None:
        path = Path(self.exe_path)
        if scanner.SUSPICIOUS_EXE.search(path.name):
            self._warning.set_label(
                "提示：这个文件名看起来像安装/卸载/设置程序，请确认选择的是游戏本体。"
            )
            self._warning.set_visible(True)
        elif not path.is_file():
            self._warning.set_label("找不到这个文件，它可能已被移动或删除。")
            self._warning.set_visible(True)

        self._set_title(self._prefill_title())

    def _set_title(self, text: str) -> None:
        self._setting_title = True
        self._title_row.set_text(text or "")
        self._setting_title = False
        self._confirm.set_sensitive(bool((text or "").strip()))

    def _on_title_changed(self, *_args) -> None:
        if not self._setting_title:
            self._user_edited_title = True
        text = self._title_row.get_text().strip()
        self._confirm.set_sensitive(bool(text))

    def _set_status(self, text: str, busy: bool = False) -> None:
        self._status_label.set_text(text)
        self._status_label.remove_css_class("warning-label")
        self._spinner.set_visible(busy)

    def _set_error_status(self, text: str) -> None:
        self._status_label.set_text(text)
        self._status_label.add_css_class("warning-label")
        self._spinner.set_visible(False)

    # ------------------------------------------------------------------
    # async pipeline
    # ------------------------------------------------------------------
    def _start_scan(self) -> None:
        self._set_status("正在分析文件与文件夹线索…", busy=True)
        run_async(
            lambda: scanner.scan(self.exe_path),
            self._on_scanned,
            lambda exc: self._set_error_status(f"分析失败：{exc}"),
        )

    def _on_scanned(self, result: scanner.ScanResult) -> None:
        if self._closed:
            return
        self.scan = result
        clues = " ・ ".join(f"{source}：{query}" for query, source in result.candidates[:3])
        engine = f" ・ 引擎：{result.engine}" if result.engine else ""
        self._clue_label.set_text(f"识别线索：{clues}{engine}" if clues else (f"引擎：{result.engine}" if engine else ""))
        if result.candidates and not self._title_row.get_text().strip():
            self._set_title(result.candidates[0][0])
        if not self._locale_row.get_text().strip():
            self._locale_row.set_text(self._suggest_locale(result))

        self._set_status("正在 VNDB 数据库中查找…", busy=True)
        generation = self._generation
        run_async(
            lambda: self.app.service.auto_match(result),
            lambda outcome: self._on_matched(outcome, generation),
            lambda exc: self._set_error_status(f"VNDB 查询失败：{exc}"),
        )

    def _suggest_locale(self, result: scanner.ScanResult) -> str:
        if result.japanese:
            return "ja_JP.UTF-8"
        probe = " ".join(query for query, _ in result.candidates)
        if any("\u4e00" <= ch <= "\u9fff" for ch in probe):
            return "zh_CN.UTF-8"
        return (self.app.settings.get("default_locale") or "").strip()

    def _on_matched(self, outcome, generation: int) -> None:
        if self._closed or generation != self._generation:
            return
        if outcome.error:
            self._set_error_status(outcome.error)
        self._picker.set_candidates(outcome.candidates)
        if not outcome.candidates:
            self._set_status("VNDB 中没有找到匹配，可以直接使用填写的名称。")
            return
        if outcome.from_weak_query:
            self._picker.clear_selection()
            self._set_status(
                f"按上级文件夹名找到 {len(outcome.candidates)} 个候选，请点选正确的游戏；不选则只保存当前名称。"
            )
            return
        self._auto_selecting = True
        self._picker.select_index(0)
        self._auto_selecting = False
        confidence = "已自动选择最匹配的结果" if outcome.confident else "已自动选择最可能的结果，请确认"
        self._set_status(f"找到 {len(outcome.candidates)} 个候选 · {confidence}")

    def _on_manual_search(self, _widget) -> None:
        query = self._search_entry.get_text().strip()
        if not query:
            return
        self._generation += 1
        generation = self._generation
        self._set_status("正在搜索…", busy=True)

        def work():
            return self.app.service.search(query, limit=12)

        def done(candidates):
            if self._closed or generation != self._generation:
                return
            self._picker.set_candidates(candidates)
            if candidates:
                self._auto_selecting = True
                self._picker.select_index(0)
                self._auto_selecting = False
                self._set_status(f"手动搜索：{len(candidates)} 个结果")
            else:
                self._set_status("没有找到结果，换个关键词试试。")

        run_async(work, done, lambda exc: self._set_error_status(f"搜索失败：{exc}"))

    def _on_candidate_selected(self, candidate) -> None:
        if self._closed or candidate is None:
            return
        if self._auto_selecting and self._user_edited_title:
            return
        title = preferred_title(candidate.vn)
        if title:
            self._set_title(title)

    def _use_manual_title(self, _button=None) -> None:
        self._picker.clear_selection()
        self._set_status("已忽略匹配结果，将使用填写的名称保存。")
        self._title_row.grab_focus()

    # ------------------------------------------------------------------
    def _on_confirm(self, _button) -> None:
        title = self._title_row.get_text().strip()
        candidate = self._picker.selected()
        if not title and candidate is not None:
            title = preferred_title(candidate.vn)
        if not title:
            self._set_error_status("请填写游戏名称。")
            return

        existing = self.app.library.find_by_exe(self.exe_path)
        if existing is not None:
            self._set_error_status("这个 .exe 已经在库中了。")
            return

        # Keep the user's own wording in "manual", so a later re-match does not
        # overwrite a hand-picked title.
        title_source = "manual"
        if candidate is not None and title == preferred_title(candidate.vn):
            title_source = "vndb"

        game = Game(
            title=title,
            title_source=title_source,
            exe_path=self.exe_path,
            work_dir=str(Path(self.exe_path).parent),
            args=self._args_row.get_text().strip(),
            launch_mode="start" if self._launch_row.get_selected() == 1 else "exec",
            wine_binary=self._wine_row.get_text().strip(),
            wine_prefix=self._prefix_row.get_text().strip(),
            locale=self._locale_row.get_text().strip(),
            engine=self.scan.engine if self.scan else "",
            added_at=int(time.time()),
        )
        if candidate is not None:
            game.vndb_id = candidate.vn.get("id") or ""
            game.meta_json = json.dumps(candidate.vn, ensure_ascii=False)
        else:
            game.meta_json = "{}"

        game_id = self.app.library.add_game(game)
        meta = candidate.vn if candidate is not None else None
        self.app.settings.set("last_add_dir", str(Path(self.exe_path).parent))
        self.close()
        self.app.window.on_game_added(game_id, meta)

    def _on_closed(self, *_args) -> None:
        self._closed = True
