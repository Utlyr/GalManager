"""Edit dialog for a game's title and launch settings."""

from __future__ import annotations

import json
import time

from gi.repository import Adw, GLib, Gtk

from ..models import (
    Game,
    format_duration,
    format_local_datetime,
    parse_local_datetime,
    split_playtime,
)
from .widgets import label


def _playtime_spin(title: str, value: int, upper: int) -> Adw.SpinRow:
    adjustment = Gtk.Adjustment(
        value=value,
        lower=0,
        upper=upper,
        step_increment=1,
        page_increment=10 if upper > 59 else 5,
    )
    row = Adw.SpinRow.new(adjustment, 1, 0)
    row.set_title(title)
    return row


class PlaytimeSpins:
    """Three SpinRows (hours / minutes / seconds) for editing a duration."""

    def __init__(self, total_seconds: int) -> None:
        hours, minutes, seconds = split_playtime(total_seconds)
        self.hours = _playtime_spin("小时", hours, 9999)
        self.minutes = _playtime_spin("分钟", minutes, 59)
        self.seconds = _playtime_spin("秒", seconds, 59)

    def add_to(self, group: Adw.PreferencesGroup) -> None:
        group.add(self.hours)
        group.add(self.minutes)
        group.add(self.seconds)

    def total_seconds(self) -> int:
        return (
            int(round(self.hours.get_value())) * 3600
            + int(round(self.minutes.get_value())) * 60
            + int(round(self.seconds.get_value()))
        )


class PlaytimeDialog(Adw.Dialog):
    """Small dialog dedicated to editing a game's total playtime."""

    def __init__(self, app, game: Game) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self.set_title("编辑游玩时长")
        self.set_content_width(440)
        self.set_content_height(470)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="编辑游玩时长", subtitle=game.display_title)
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
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        action_bar.append(save)
        toolbar.add_bottom_bar(action_bar)

        page = Adw.PreferencesPage()
        stats = app.library.game_stats(game.id)
        group = Adw.PreferencesGroup(title="累计游玩时长")
        group.set_description(
            f"当前累计 {format_duration(stats['seconds'])}。"
            "可以补录以前玩过的时长，之后启动游戏仍会继续累加。"
        )
        self._spins = PlaytimeSpins(int(stats["seconds"]))
        self._spins.add_to(group)
        page.add(group)
        toolbar.set_content(page)
        self.set_child(toolbar)

    def _on_save(self, _button) -> None:
        total = self._spins.total_seconds()
        self.close()
        self.app.window.set_playtime(self.game.id, total)


def make_note_editor(initial: str, height: int = 180) -> tuple[Gtk.ScrolledWindow, Gtk.TextView]:
    view = Gtk.TextView()
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.set_left_margin(10)
    view.set_right_margin(10)
    view.set_top_margin(8)
    view.set_bottom_margin(8)
    view.set_accepts_tab(False)
    view.get_buffer().set_text(initial or "")
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scroller.set_min_content_height(height)
    scroller.set_size_request(-1, height)
    scroller.add_css_class("note-editor")
    scroller.set_child(view)
    return scroller, view


def note_editor_text(view: Gtk.TextView) -> str:
    buffer = view.get_buffer()
    return buffer.get_text(
        buffer.get_start_iter(), buffer.get_end_iter(), False
    ).strip()


class NoteEditorDialog(Adw.Dialog):
    """Dedicated multi-line Markdown note editor."""

    def __init__(self, app, game: Game) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self.set_title("编辑备注")
        self.set_content_width(660)
        self.set_content_height(560)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="编辑备注", subtitle=game.display_title)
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
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        action_bar.append(save)
        toolbar.add_bottom_bar(action_bar)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.append(
            label(
                "支持 Markdown：标题（#）、加粗（**文本**）、斜体（*文本*）、列表（- 项）、"
                "引用（>）、代码块（```）、链接（[文本](https://…)）与任务清单（- [ ]）。",
                "small",
                "dim",
                wrap=True,
            )
        )
        scroller, self._view = make_note_editor(game.notes, height=400)
        scroller.set_vexpand(True)
        box.append(scroller)
        toolbar.set_content(box)
        self.set_child(toolbar)

    def _on_save(self, _button) -> None:
        notes = note_editor_text(self._view)
        self.app.library.update_game(self.game.id, notes=notes)
        self.close()
        self.app.window.on_game_changed(self.game.id, message="已保存备注")


class SessionNoteDialog(Adw.Dialog):
    """Add or edit a note attached to one play session."""

    def __init__(self, app, game: Game, session) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self.session = session
        self.set_title("游玩记录备注")
        self.set_content_width(500)
        self.set_content_height(360)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(session.started_at))
        header.set_title_widget(
            Adw.WindowTitle(
                title="游玩记录备注",
                subtitle=f"{game.display_title} · {started}",
            )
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
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        action_bar.append(save)
        toolbar.add_bottom_bar(action_bar)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.append(
            label(
                "记录这一次游玩的内容，例如：打到共通线、走完了某条支线、卡在某个谜题。",
                "small",
                "dim",
                wrap=True,
            )
        )
        scroller, self._view = make_note_editor(getattr(session, "note", ""), height=150)
        scroller.set_vexpand(True)
        box.append(scroller)
        toolbar.set_content(box)
        self.set_child(toolbar)

    def _on_save(self, _button) -> None:
        note = note_editor_text(self._view)
        self.app.library.update_session_note(self.session.id, note)
        self.close()
        self.app.window.on_game_changed(self.game.id, message="已保存本次游玩备注")


class SessionEditDialog(Adw.Dialog):
    """Add a manual play session or edit an existing one."""

    def __init__(self, app, game: Game, session=None) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self.session = session
        editing = session is not None
        title = "编辑游玩记录" if editing else "添加游玩记录"
        self.set_title(title)
        self.set_content_width(520)
        self.set_content_height(700)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title=title, subtitle=game.display_title)
        )
        toolbar.add_top_bar(header)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        action_bar.set_margin_top(10)
        action_bar.set_margin_bottom(10)
        action_bar.set_margin_start(16)
        action_bar.set_margin_end(16)
        self._error_label = label("", "small", "error", wrap=True)
        self._error_label.set_hexpand(True)
        self._error_label.set_halign(Gtk.Align.START)
        self._error_label.set_visible(False)
        action_bar.append(self._error_label)
        cancel = Gtk.Button(label="取消")
        cancel.set_valign(Gtk.Align.CENTER)
        cancel.connect("clicked", lambda _b: self.close())
        action_bar.append(cancel)
        save = Gtk.Button(label="保存")
        save.set_valign(Gtk.Align.CENTER)
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        action_bar.append(save)
        toolbar.add_bottom_bar(action_bar)

        page = Adw.PreferencesPage()

        time_group = Adw.PreferencesGroup(title="开始时间")
        description = "本地时间，格式：YYYY-MM-DD HH:MM"
        if editing and getattr(session, "source", "local") == "potatovn":
            description += "。这是 PotatoVN 导入的日汇总记录，重新导入时会被覆盖。"
        time_group.set_description(description)
        initial_start = int(session.started_at) if editing else int(time.time())
        self._start_row = Adw.EntryRow()
        self._start_row.set_title("日期与时间")
        self._start_row.set_text(format_local_datetime(initial_start))
        now_button = Gtk.Button(label="现在")
        now_button.set_tooltip_text("设为当前时间")
        now_button.add_css_class("flat")
        now_button.set_valign(Gtk.Align.CENTER)
        now_button.connect(
            "clicked",
            lambda _b: self._start_row.set_text(format_local_datetime(int(time.time()))),
        )
        self._start_row.add_suffix(now_button)
        time_group.add(self._start_row)
        page.add(time_group)

        duration_group = Adw.PreferencesGroup(title="游玩时长")
        duration_group.set_description("这一次游玩持续了多久（小时 / 分钟 / 秒）")
        initial_duration = int(session.duration) if editing else 0
        self._spins = PlaytimeSpins(initial_duration)
        self._spins.add_to(duration_group)
        page.add(duration_group)

        note_group = Adw.PreferencesGroup(title="备注")
        note_group.set_description("可选，例如：打到共通线、走完了某条支线")
        note_scroller, self._note_view = make_note_editor(
            getattr(session, "note", "") if editing else "", height=80
        )
        note_scroller.set_margin_top(4)
        note_scroller.set_margin_start(12)
        note_scroller.set_margin_end(12)
        note_scroller.set_margin_bottom(8)
        note_group.add(note_scroller)
        page.add(note_group)

        toolbar.set_content(page)
        self.set_child(toolbar)

    def _set_error(self, text: str) -> None:
        self._error_label.set_label(text)
        self._error_label.set_visible(bool(text))

    def _on_save(self, _button=None) -> None:
        started_at = parse_local_datetime(self._start_row.get_text())
        if started_at is None or started_at <= 0:
            self._set_error("开始时间格式无效，请填写如 2026-12-23 20:30 的时间。")
            return
        duration = self._spins.total_seconds()
        if duration <= 0:
            self._set_error("游玩时长必须大于 0 秒。")
            return
        note = note_editor_text(self._note_view)
        if self.session is None:
            self.app.library.add_session(self.game.id, started_at, duration, note)
            message = "已添加游玩记录"
        else:
            updated = self.app.library.update_session(
                self.session.id, started_at, duration, note
            )
            if not updated:
                self._set_error("这条游玩记录已不存在，可能已被删除。")
                return
            message = "已更新游玩记录"
        self.close()
        self.app.window.on_game_changed(self.game.id, message=message)


def parse_env_text(text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for chunk in text.replace("\n", ",").replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        key = key.strip()
        if key and all(ch.isalnum() or ch == "_" for ch in key):
            env[key] = value.strip()
    return env


def format_env_text(env: dict) -> str:
    return ", ".join(f"{key}={value}" for key, value in env.items())


def _browse_file(app, title: str, callback) -> None:
    dialog = Gtk.FileDialog()
    dialog.set_title(title)
    dialog.set_modal(True)

    def done(dlg, result) -> None:
        try:
            gfile = dlg.open_finish(result)
        except GLib.Error:
            return
        if gfile is not None and gfile.get_path():
            callback(gfile.get_path())

    dialog.open(app.window, None, done)


def _browse_folder(app, title: str, callback) -> None:
    dialog = Gtk.FileDialog()
    dialog.set_title(title)
    dialog.set_modal(True)

    def done(dlg, result) -> None:
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if gfile is not None and gfile.get_path():
            callback(gfile.get_path())

    dialog.select_folder(app.window, None, done)


class EditGameDialog(Adw.Dialog):
    def __init__(self, app, game: Game) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self.set_title("编辑游戏")
        self.set_content_width(620)
        self.set_content_height(720)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="编辑游戏", subtitle=game.display_title))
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
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", self._on_save)
        action_bar.append(save)
        toolbar.add_bottom_bar(action_bar)

        # ---- page --------------------------------------------------------
        page = Adw.PreferencesPage()

        basic = Adw.PreferencesGroup(title="基本信息")
        self._title_row = Adw.EntryRow()
        self._title_row.set_title("游戏名称")
        self._title_row.set_text(game.title)
        basic.add(self._title_row)

        self._completed_row = Adw.SwitchRow()
        self._completed_row.set_title("已通关")
        self._completed_row.set_subtitle("标记为已玩完的作品，可在游戏库中筛选查看")
        self._completed_row.set_active(bool(game.completed))
        basic.add(self._completed_row)
        page.add(basic)

        notes_group = Adw.PreferencesGroup(title="备注（支持 Markdown）")
        notes_group.set_description(
            "可以写长文本感想、避雷点、补丁版本等；支持标题、列表、加粗、斜体、引用、代码块、链接与任务清单。"
        )
        notes_scroller, self._notes_view = make_note_editor(game.notes, height=190)
        notes_scroller.set_margin_start(12)
        notes_scroller.set_margin_end(12)
        notes_scroller.set_margin_top(6)
        notes_scroller.set_margin_bottom(6)
        notes_group.add(notes_scroller)
        page.add(notes_group)

        original_stats = app.library.game_stats(game.id)
        self._original_playtime = int(original_stats["seconds"])
        playtime = Adw.PreferencesGroup(title="累计游玩时长")
        playtime.set_description(
            "可以补录以前玩过的时长，之后启动游戏仍会继续累加。"
        )
        self._playtime_spins = PlaytimeSpins(self._original_playtime)
        self._playtime_spins.add_to(playtime)
        page.add(playtime)

        launch = Adw.PreferencesGroup(title="启动设置")
        launch.set_description("留空表示使用全局默认设置")

        self._mode_row = Adw.ComboRow()
        self._mode_row.set_title("启动方式")
        self._mode_row.set_model(Gtk.StringList.new(["wine game.exe", "wine start /unix"]))
        self._mode_row.set_selected(1 if game.launch_mode == "start" else 0)
        launch.add(self._mode_row)

        self._args_row = Adw.EntryRow()
        self._args_row.set_title("启动参数")
        self._args_row.set_text(game.args)
        launch.add(self._args_row)

        self._workdir_row = Adw.EntryRow()
        self._workdir_row.set_title("工作目录")
        self._workdir_row.set_text(game.work_dir)
        browse_dir = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_dir.set_tooltip_text("选择文件夹")
        browse_dir.add_css_class("flat")
        browse_dir.set_valign(Gtk.Align.CENTER)
        browse_dir.connect(
            "clicked",
            lambda _b: _browse_folder(self.app, "选择工作目录", self._workdir_row.set_text),
        )
        self._workdir_row.add_suffix(browse_dir)
        launch.add(self._workdir_row)

        self._wine_row = Adw.EntryRow()
        self._wine_row.set_title("Wine 可执行文件")
        self._wine_row.set_text(game.wine_binary)
        browse_wine = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_wine.set_tooltip_text("选择可执行文件")
        browse_wine.add_css_class("flat")
        browse_wine.set_valign(Gtk.Align.CENTER)
        browse_wine.connect(
            "clicked",
            lambda _b: _browse_file(self.app, "选择 Wine 可执行文件", self._wine_row.set_text),
        )
        self._wine_row.add_suffix(browse_wine)
        launch.add(self._wine_row)

        self._prefix_row = Adw.EntryRow()
        self._prefix_row.set_title("Wine 前缀 (WINEPREFIX)")
        self._prefix_row.set_text(game.wine_prefix)
        browse_prefix = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_prefix.set_tooltip_text("选择文件夹")
        browse_prefix.add_css_class("flat")
        browse_prefix.set_valign(Gtk.Align.CENTER)
        browse_prefix.connect(
            "clicked",
            lambda _b: _browse_folder(self.app, "选择 Wine 前缀文件夹", self._prefix_row.set_text),
        )
        self._prefix_row.add_suffix(browse_prefix)
        launch.add(self._prefix_row)

        self._locale_row = Adw.EntryRow()
        self._locale_row.set_title("语言环境 (LANG / LC_ALL)")
        self._locale_row.set_text(game.locale)
        launch.add(self._locale_row)

        self._env_row = Adw.EntryRow()
        self._env_row.set_title("额外环境变量")
        self._env_row.set_text(format_env_text(game.env))
        launch.add(self._env_row)

        env_help = label(
            "格式：KEY=VALUE，多项用逗号分隔。例如 WINEDLLOVERRIDES=d3d9=n,b, WINEDEBUG=-all",
            "tiny",
            "faint",
            wrap=True,
        )
        env_help.set_margin_start(12)
        env_help.set_margin_top(4)
        launch.add(env_help)
        page.add(launch)

        toolbar.set_content(page)
        self.set_child(toolbar)

    def _on_save(self, _button) -> None:
        completed = bool(self._completed_row.get_active())
        changes: dict = {
            "title": self._title_row.get_text().strip() or self.game.display_title,
            "completed": 1 if completed else 0,
            "notes": note_editor_text(self._notes_view),
            "args": self._args_row.get_text().strip(),
            "launch_mode": "start" if self._mode_row.get_selected() == 1 else "exec",
            "work_dir": self._workdir_row.get_text().strip(),
            "wine_binary": self._wine_row.get_text().strip(),
            "wine_prefix": self._prefix_row.get_text().strip(),
            "locale": self._locale_row.get_text().strip(),
            "env_json": json.dumps(parse_env_text(self._env_row.get_text()), ensure_ascii=False),
        }
        if completed and not self.game.completed:
            changes["completed_at"] = int(time.time())
        elif not completed:
            changes["completed_at"] = 0
        title = changes["title"]
        if title != self.game.title:
            changes["title_source"] = "manual"
        self.app.library.update_game(self.game.id, **changes)
        new_total = self._playtime_spins.total_seconds()
        if new_total != self._original_playtime:
            self.app.library.set_playtime(self.game.id, new_total)
        self.close()
        self.app.window.on_game_changed(self.game.id, message="已保存修改")
