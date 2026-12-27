"""Detail-page save panel, dialogs and snapshot timeline."""

from __future__ import annotations

import os

from gi.repository import Adw, GLib, Gtk

from .. import save_backups, save_paths
from ..config import SAVE_BACKUP_KEEP
from ..errors import GalManagerError
from ..models import Game, SaveSnapshot, format_timestamp
from .widgets import chip, label, run_async

PATH_TYPE_OPTIONS: tuple[tuple[str, str], ...] = (
    (save_paths.PATH_TYPE_LINUX, "Linux 绝对路径"),
    (save_paths.PATH_TYPE_WINE, "Wine 路径（C:\\...）"),
    (save_paths.PATH_TYPE_RELATIVE, "相对游戏目录"),
)
_PATH_TYPE_INDEX = {
    path_type: index for index, (path_type, _text) in enumerate(PATH_TYPE_OPTIONS)
}
_PATH_TYPE_LABELS = {
    path_type: text for path_type, text in PATH_TYPE_OPTIONS
}
_PATH_TYPE_HINTS = {
    save_paths.PATH_TYPE_LINUX: (
        "填写 Linux 绝对路径（支持 ~），目录或单个存档文件均可。"
    ),
    save_paths.PATH_TYPE_WINE: (
        "填写 Wine 路径，例如 C:\\Users\\user\\Saved Games\\Game；"
        "会按游戏或默认 Wine 前缀解析到 drive_c。"
    ),
    save_paths.PATH_TYPE_RELATIVE: (
        "填写相对游戏目录的路径，例如 savedata 或 saves；"
        "优先基于工作目录解析，没有工作目录时基于 exe 所在目录。"
    ),
}
_TRIGGER_LABELS = {
    save_backups.TRIGGER_MANUAL: "手动",
    save_backups.TRIGGER_AUTO: "自动",
    save_backups.TRIGGER_PRE_RESTORE: "恢复前",
}
_TRIGGER_CLASSES = {
    save_backups.TRIGGER_MANUAL: "chip-accent",
    save_backups.TRIGGER_AUTO: "chip-ok",
    save_backups.TRIGGER_PRE_RESTORE: "chip-warn",
}


def format_size(size_bytes: int | None) -> str:
    """Human readable byte size for snapshot rows."""
    value = float(max(0, int(size_bytes or 0)))
    if value < 1024:
        return f"{int(value)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} TB"


def snapshot_trigger_label(trigger_type: str) -> str:
    return _TRIGGER_LABELS.get(str(trigger_type or ""), str(trigger_type or "未知"))


def snapshot_trigger_class(trigger_type: str) -> str:
    return _TRIGGER_CLASSES.get(str(trigger_type or ""), "chip-ghost")


def path_type_label(path_type: str) -> str:
    return _PATH_TYPE_LABELS.get(str(path_type or ""), str(path_type or "未知"))


def format_operation_error(exc: BaseException) -> str:
    if isinstance(exc, GalManagerError):
        return f"{exc.message}（{exc.error_code}）"
    text = str(exc).strip()
    return text or exc.__class__.__name__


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


class SavePathDialog(Adw.Dialog):
    """Add/edit one configured save path (manual input or file chooser)."""

    def __init__(self, app, game: Game, existing: save_paths.SavePathInfo | None, on_saved) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self._existing = existing.save_path if existing is not None else None
        self._on_saved = on_saved
        self.set_title("编辑存档路径" if self._existing else "添加存档路径")
        self.set_content_width(540)
        self.set_content_height(450)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(
                title="编辑存档路径" if self._existing else "添加存档路径",
                subtitle=game.display_title,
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

        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title="存档路径")
        group.set_description(
            "支持 Linux 绝对路径、Wine 路径（C:\\...）与相对游戏目录的路径。"
            "路径不存在也可以保存，状态会标记异常，备份时跳过并记录原因。"
        )

        self._label_row = Adw.EntryRow()
        self._label_row.set_title("标签（可选，如 主存档）")
        if self._existing is not None:
            self._label_row.set_text(self._existing.label)
        group.add(self._label_row)

        self._type_row = Adw.ComboRow()
        self._type_row.set_title("路径类型")
        self._type_row.set_model(
            Gtk.StringList.new([text for _ptype, text in PATH_TYPE_OPTIONS])
        )
        initial_type = (
            self._existing.path_type if self._existing is not None else save_paths.PATH_TYPE_LINUX
        )
        self._type_row.set_selected(_PATH_TYPE_INDEX.get(initial_type, 0))
        self._type_row.connect("notify::selected", self._on_type_changed)
        group.add(self._type_row)

        self._path_row = Adw.EntryRow()
        self._path_row.set_title("路径（绝对路径 / Wine C:\\... / 相对路径）")
        if self._existing is not None:
            self._path_row.set_text(self._existing.raw_path)
        browse_folder = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_folder.set_tooltip_text("选择文件夹（会设为 Linux 绝对路径）")
        browse_folder.add_css_class("flat")
        browse_folder.set_valign(Gtk.Align.CENTER)
        browse_folder.connect("clicked", self._on_browse_folder)
        self._path_row.add_suffix(browse_folder)
        browse_file = Gtk.Button.new_from_icon_name("text-x-generic-symbolic")
        browse_file.set_tooltip_text("选择文件（会设为 Linux 绝对路径）")
        browse_file.add_css_class("flat")
        browse_file.set_valign(Gtk.Align.CENTER)
        browse_file.connect("clicked", self._on_browse_file)
        self._path_row.add_suffix(browse_file)
        group.add(self._path_row)

        self._hint = label("", "small", "faint", wrap=True)
        self._hint.set_margin_start(12)
        self._hint.set_margin_end(12)
        self._hint.set_margin_top(4)
        group.add(self._hint)
        self._update_hint()

        self._status = label("", "small", "error", wrap=True, selectable=True)
        self._status.set_margin_start(12)
        self._status.set_margin_end(12)
        self._status.set_margin_top(4)
        self._status.set_visible(False)
        group.add(self._status)

        page.add(group)
        toolbar.set_content(page)
        self.set_child(toolbar)

    def _selected_path_type(self) -> str:
        index = int(self._type_row.get_selected())
        if 0 <= index < len(PATH_TYPE_OPTIONS):
            return PATH_TYPE_OPTIONS[index][0]
        return save_paths.PATH_TYPE_LINUX

    def _on_type_changed(self, *_args) -> None:
        self._update_hint()

    def _update_hint(self) -> None:
        self._hint.set_label(
            _PATH_TYPE_HINTS.get(self._selected_path_type(), "")
        )

    def _apply_browsed_path(self, path: str) -> None:
        self._type_row.set_selected(_PATH_TYPE_INDEX[save_paths.PATH_TYPE_LINUX])
        self._path_row.set_text(path)
        self._status.set_visible(False)

    def _on_browse_folder(self, _button) -> None:
        _browse_folder(self.app, "选择存档文件夹", self._apply_browsed_path)

    def _on_browse_file(self, _button) -> None:
        _browse_file(self.app, "选择存档文件", self._apply_browsed_path)

    def _set_error(self, text: str) -> None:
        self._status.set_label(text)
        self._status.set_visible(bool(text))

    def _on_save(self, _button) -> None:
        label_text = self._label_row.get_text().strip()
        raw_path = self._path_row.get_text().strip()
        path_type = self._selected_path_type()
        try:
            if self._existing is not None:
                record = save_paths.update_path(
                    self.app.library,
                    self.game,
                    self._existing.id,
                    label=label_text,
                    path_type=path_type,
                    raw_path=raw_path,
                    settings=self.app.settings,
                )
                created = False
            else:
                record = save_paths.add_path(
                    self.app.library,
                    self.game,
                    label=label_text,
                    path_type=path_type,
                    raw_path=raw_path,
                    settings=self.app.settings,
                )
                created = True
        except Exception as exc:  # noqa: BLE001 - surfaced in dialog
            self._set_error(format_operation_error(exc))
            return
        self.close()
        self._on_saved(record.label, created)


class SaveCandidateDialog(Adw.Dialog):
    """Checkbox list of detected candidate save directories; never auto-adds."""

    def __init__(
        self,
        app,
        game: Game,
        candidates: list[save_paths.SaveCandidate],
        existing_resolved: set[str],
        on_added,
    ) -> None:
        super().__init__()
        self.app = app
        self.game = game
        self._candidates = list(candidates)
        self._on_added = on_added
        self._rows: list[dict] = []
        self.set_title("自动检测存档目录")
        self.set_content_width(640)
        self.set_content_height(540)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.WindowTitle(title="自动检测存档目录", subtitle=game.display_title)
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
        self._add_button = Gtk.Button(label="添加所选")
        self._add_button.add_css_class("suggested-action")
        self._add_button.set_sensitive(False)
        self._add_button.connect("clicked", self._on_add_selected)
        action_bar.append(self._add_button)
        toolbar.add_bottom_bar(action_bar)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_margin_top(14)
        body.set_margin_bottom(14)
        body.set_margin_start(16)
        body.set_margin_end(16)

        intro = label(
            "以下为扫描到的候选存档位置。请勾选需要添加的目录，"
            "只有点击「添加所选」后才会写入配置（不会读取或修改存档内容）。",
            "small",
            "dim",
            wrap=True,
        )
        body.append(intro)

        group = Adw.PreferencesGroup(title="候选目录")
        if not self._candidates:
            group.add(
                label(
                    "未发现候选存档目录，可关闭后手动添加路径。",
                    "small",
                    "faint",
                    wrap=True,
                )
            )
        for candidate in self._candidates:
            resolved_norm = (
                os.path.normpath(candidate.resolved_path)
                if candidate.resolved_path
                else ""
            )
            already = bool(resolved_norm) and resolved_norm in existing_resolved
            row = Adw.ActionRow()
            row.set_title(candidate.label or "候选存档目录")
            lines = [
                f"类型：{path_type_label(candidate.path_type)}",
                f"配置值：{candidate.raw_path}",
                f"解析路径：{candidate.resolved_path or '—'}",
            ]
            if already:
                lines.append("该路径已配置，无需重复添加。")
            base_subtitle = "\n".join(lines)
            row.set_subtitle(base_subtitle)
            row.set_subtitle_selectable(True)
            if hasattr(row, "set_subtitle_lines"):
                row.set_subtitle_lines(len(lines))
            check = Gtk.CheckButton()
            check.set_valign(Gtk.Align.CENTER)
            check.set_active(False)
            check.set_sensitive(not already)
            check.connect("toggled", self._on_check_toggled)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            group.add(row)
            self._rows.append(
                {
                    "check": check,
                    "row": row,
                    "candidate": candidate,
                    "base_subtitle": base_subtitle,
                    "already": already,
                }
            )
        body.append(group)
        scroller.set_child(body)
        content.append(scroller)

        self._status = label("", "small", "error", wrap=True, selectable=True)
        self._status.set_margin_top(6)
        self._status.set_margin_bottom(10)
        self._status.set_margin_start(16)
        self._status.set_margin_end(16)
        self._status.set_visible(False)
        content.append(self._status)

        toolbar.set_content(content)
        self.set_child(toolbar)

    def _on_check_toggled(self, _button) -> None:
        count = sum(
            1
            for item in self._rows
            if item["check"].get_sensitive() and item["check"].get_active()
        )
        self._add_button.set_label(
            f"添加所选（{count}）" if count else "添加所选"
        )
        self._add_button.set_sensitive(count > 0)

    def _on_add_selected(self, _button) -> None:
        selected = [
            item
            for item in self._rows
            if item["check"].get_sensitive() and item["check"].get_active()
        ]
        if not selected:
            self._status.set_label("请先勾选至少一个候选目录。")
            self._status.set_visible(True)
            return
        added = 0
        errors: list[str] = []
        for item in selected:
            candidate = item["candidate"]
            try:
                save_paths.add_path(
                    self.app.library,
                    self.game,
                    label=candidate.label,
                    path_type=candidate.path_type,
                    raw_path=candidate.raw_path,
                    enabled=True,
                    settings=self.app.settings,
                )
            except Exception as exc:  # noqa: BLE001 - shown to user
                errors.append(
                    f"{candidate.label or candidate.raw_path}（{candidate.raw_path}）："
                    f"{format_operation_error(exc)}"
                )
                continue
            added += 1
            item["already"] = True
            item["check"].set_sensitive(False)
            item["check"].set_active(False)
            item["row"].set_subtitle(
                item["base_subtitle"] + "\n已添加。"
            )
        if added:
            self._on_added(added)
        if errors:
            self._status.set_label("以下候选未能添加：\n" + "\n".join(errors))
            self._status.set_visible(True)
            return
        self.close()


class SavePanel:
    """Builds the detail-page save panel and owns its async operations."""

    def __init__(
        self,
        app,
        game_id: int,
        *,
        panel_factory,
        header_factory,
        on_changed,
        is_alive,
    ) -> None:
        self.app = app
        self.game_id = int(game_id)
        self._panel_factory = panel_factory
        self._header_factory = header_factory
        self._on_changed = on_changed
        self._is_alive = is_alive
        self._busy: str | None = None
        self._error = ""

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _format_error(exc: BaseException) -> str:
        return format_operation_error(exc)

    def _notify(self, message: str | None = None) -> None:
        if not self._is_alive():
            return
        self._on_changed(message)

    def _set_error(self, message: str, toast: bool = False) -> None:
        self._error = message
        self._notify(message if toast else None)

    def _fresh_game(self) -> Game | None:
        try:
            return self.app.library.get_game(self.game_id)
        except Exception:  # pragma: no cover - defensive
            return None

    # ------------------------------------------------------------------
    # build
    # ------------------------------------------------------------------
    def build(self, game: Game) -> Gtk.Widget:
        panel = self._panel_factory("mint")
        panel_error = ""

        auto_enabled = True
        try:
            auto_enabled = save_paths.auto_backup_enabled(
                self.app.library, game.id
            )
        except Exception as exc:  # noqa: BLE001 - keep panel usable
            panel_error = f"读取自动备份设置失败：{self._format_error(exc)}"

        paths: list[save_paths.SavePathInfo] = []
        try:
            paths = save_paths.list_paths(
                self.app.library, game, self.app.settings
            )
        except Exception as exc:  # noqa: BLE001
            panel_error = f"读取存档路径失败：{self._format_error(exc)}"

        snapshots: list[SaveSnapshot] = []
        try:
            snapshots = save_backups.list_snapshots(self.app.library, game.id)
        except Exception as exc:  # noqa: BLE001
            panel_error = f"读取快照列表失败：{self._format_error(exc)}"

        subtitle = (
            f"{len(paths)} 条路径 · {len(snapshots)} 份快照"
            if (paths or snapshots)
            else "尚未配置"
        )
        panel.append(
            self._header_factory(
                "存档",
                subtitle,
                icon="document-save-symbolic",
                tone="mint",
            )
        )

        busy = self._busy
        panel.append(self._build_auto_row(auto_enabled, busy))

        if busy:
            busy_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            spinner = Adw.Spinner()
            spinner.set_size_request(14, 14)
            busy_row.append(spinner)
            busy_row.append(label(busy, "small", "dim", wrap=True))
            panel.append(busy_row)

        error_text = self._error or panel_error
        if error_text:
            panel.append(
                label(
                    f"⚠ {error_text}",
                    "warning-label",
                    "small",
                    wrap=True,
                    selectable=True,
                )
            )

        actions = Adw.WrapBox()
        actions.set_child_spacing(8)
        actions.set_line_spacing(8)
        add_button = Gtk.Button(label="添加路径")
        add_button.set_tooltip_text("手动填写 Linux、Wine 或相对路径")
        add_button.set_sensitive(not busy)
        add_button.connect("clicked", self._on_add_path)
        actions.append(add_button)

        detect_button = Gtk.Button(label="自动检测")
        detect_button.set_tooltip_text("扫描常见存档目录并勾选添加")
        detect_button.set_sensitive(not busy)
        detect_button.connect("clicked", self._on_detect_candidates)
        actions.append(detect_button)

        backup_button = Gtk.Button(label="立即备份")
        backup_button.add_css_class("suggested-action")
        backup_button.set_tooltip_text("立即创建当前所有启用路径的存档快照")
        backup_button.set_sensitive(not busy)
        backup_button.connect("clicked", self._on_backup_now)
        actions.append(backup_button)
        panel.append(actions)

        panel.append(label("已配置路径", "section-title"))
        if not paths:
            panel.append(
                label(
                    "还没有配置存档路径。可以点击「添加路径」手动填写，"
                    "或点击「自动检测」扫描常见存档位置。",
                    "small",
                    "faint",
                    wrap=True,
                )
            )
        else:
            for info in paths:
                panel.append(self._build_path_row(info, busy))

        timeline_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        timeline_header.append(label("快照时间线", "section-title"))
        timeline_header.get_first_child().set_valign(Gtk.Align.CENTER)
        timeline_spacer = Gtk.Box()
        timeline_spacer.set_hexpand(True)
        timeline_header.append(timeline_spacer)
        timeline_header.append(
            label(f"保留最近 {SAVE_BACKUP_KEEP} 份", "tiny", "faint")
        )
        panel.append(timeline_header)

        if not snapshots:
            panel.append(
                label(
                    "还没有快照。点击「立即备份」创建第一份存档快照；"
                    "开启自动备份后，启动前与游戏结束后也会自动创建。",
                    "small",
                    "faint",
                    wrap=True,
                )
            )
        else:
            for snapshot in snapshots:
                panel.append(self._build_snapshot_row(snapshot, busy))
            panel.append(
                label(
                    f"每个游戏最多保留最近 {SAVE_BACKUP_KEEP} 份快照，"
                    "超出后自动清理最旧快照与文件。",
                    "tiny",
                    "faint",
                    wrap=True,
                )
            )
        return panel

    def _build_auto_row(self, enabled: bool, busy: str | None) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        info.set_hexpand(True)
        info.append(label("自动备份", "session-title"))
        info.append(
            label(
                "启动前与游戏结束后自动备份；内容未变化时跳过重复快照。",
                "tiny",
                "faint",
                wrap=True,
            )
        )
        row.append(info)
        switch = Gtk.Switch()
        switch.set_active(bool(enabled))
        switch.set_valign(Gtk.Align.CENTER)
        switch.set_tooltip_text("开启 / 关闭该游戏的自动存档备份")
        switch.set_sensitive(not busy)
        switch.connect("notify::active", self._on_auto_backup_toggled)
        row.append(switch)
        return row

    def _build_path_row(
        self, info: save_paths.SavePathInfo, busy: str | None
    ) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("detail-session-row")
        row.add_css_class("save-path-row")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        content.set_hexpand(True)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title_row.append(label(info.label or "存档", "session-title", wrap=True))
        title_row.append(chip(path_type_label(info.path_type), "chip-ghost"))
        content.append(title_row)

        resolved_text = info.resolved_path or info.raw_path or "（空）"
        content.append(
            label(
                resolved_text,
                "mono",
                "small",
                wrap=True,
                selectable=True,
            )
        )
        if info.resolved_path and info.raw_path and info.raw_path != info.resolved_path:
            content.append(
                label(
                    f"配置：{info.raw_path}",
                    "tiny",
                    "faint",
                    wrap=True,
                    selectable=True,
                )
            )
        status_text = info.status.message or ""
        if status_text:
            status_label = label(
                status_text,
                "tiny",
                "dim" if info.status.ok else "warning-label",
                wrap=True,
            )
            content.append(status_label)
        row.append(content)

        switch = Gtk.Switch()
        switch.set_active(bool(info.enabled))
        switch.set_valign(Gtk.Align.CENTER)
        switch.set_tooltip_text("启用 / 停用此存档路径")
        switch.set_sensitive(not busy)
        switch.connect(
            "notify::active",
            lambda sw, _pspec, path_id=info.id: self._on_path_enabled_toggled(
                sw, path_id
            ),
        )
        row.append(switch)

        edit = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        edit.set_tooltip_text("编辑路径")
        edit.add_css_class("flat")
        edit.set_valign(Gtk.Align.CENTER)
        edit.set_sensitive(not busy)
        edit.connect(
            "clicked",
            lambda _b, item=info: self._on_edit_path(item),
        )
        row.append(edit)

        delete = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        delete.set_tooltip_text("删除路径配置")
        delete.add_css_class("flat")
        delete.add_css_class("session-delete")
        delete.set_valign(Gtk.Align.CENTER)
        delete.set_sensitive(not busy)
        delete.connect(
            "clicked",
            lambda _b, item=info: self._confirm_delete_path(item),
        )
        row.append(delete)
        return row

    def _build_snapshot_row(
        self, snapshot: SaveSnapshot, busy: str | None
    ) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("detail-session-row")
        row.add_css_class("save-snapshot-row")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        content.set_hexpand(True)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        top.append(
            label(
                format_timestamp(snapshot.created_at, "%Y-%m-%d %H:%M:%S"),
                "session-title",
            )
        )
        trigger_chip = Gtk.Label(label=snapshot_trigger_label(snapshot.trigger_type))
        trigger_chip.add_css_class("chip")
        trigger_chip.add_css_class(snapshot_trigger_class(snapshot.trigger_type))
        trigger_chip.set_valign(Gtk.Align.CENTER)
        top.append(trigger_chip)
        if not save_backups.snapshot_file_available(snapshot):
            missing_chip = Gtk.Label(label="文件缺失")
            missing_chip.add_css_class("chip")
            missing_chip.add_css_class("chip-warn")
            missing_chip.set_valign(Gtk.Align.CENTER)
            missing_chip.set_tooltip_text(
                f"快照 zip 文件不存在：{snapshot.file_path or '(空路径)'}"
            )
            top.append(missing_chip)
        content.append(top)
        meta = f"{format_size(snapshot.size_bytes)} · {snapshot.file_count} 个文件"
        if snapshot.id:
            meta = f"#{snapshot.id} · {meta}"
        content.append(label(meta, "small", "dim", wrap=True))
        if snapshot.note:
            content.append(label(snapshot.note, "tiny", "faint", wrap=True))
        row.append(content)

        restore = Gtk.Button(label="恢复")
        restore.set_tooltip_text("恢复此快照到对应的存档路径")
        restore.add_css_class("flat")
        restore.set_valign(Gtk.Align.CENTER)
        restore.set_sensitive(not busy)
        restore.connect(
            "clicked",
            lambda _b, item=snapshot: self._confirm_restore(item),
        )
        row.append(restore)

        delete = Gtk.Button(label="删除")
        delete.set_tooltip_text("删除此快照及其 zip 文件")
        delete.add_css_class("flat")
        delete.add_css_class("session-delete")
        delete.set_valign(Gtk.Align.CENTER)
        delete.set_sensitive(not busy)
        delete.connect(
            "clicked",
            lambda _b, item=snapshot: self._confirm_delete_snapshot(item),
        )
        row.append(delete)
        return row

    # ------------------------------------------------------------------
    # path configuration handlers
    # ------------------------------------------------------------------
    def _on_auto_backup_toggled(self, switch: Gtk.Switch, _pspec) -> None:
        if self._busy:
            return
        enabled = bool(switch.get_active())
        try:
            save_paths.set_auto_backup_enabled(
                self.app.library, self.game_id, enabled
            )
        except Exception as exc:  # noqa: BLE001
            self._error = f"设置自动备份失败：{self._format_error(exc)}"
            self._notify(None)
            return
        self._error = ""
        self._notify("已开启自动备份" if enabled else "已关闭自动备份")

    def _on_path_enabled_toggled(self, switch: Gtk.Switch, path_id: int) -> None:
        if self._busy:
            return
        try:
            save_paths.set_path_enabled(
                self.app.library,
                self.game_id,
                path_id,
                bool(switch.get_active()),
                settings=self.app.settings,
            )
        except Exception as exc:  # noqa: BLE001
            self._error = f"更新路径启用状态失败：{self._format_error(exc)}"
            self._notify(None)
            return
        self._error = ""
        self._notify(None)

    def _on_add_path(self, _button) -> None:
        if self._busy:
            return
        game = self._fresh_game()
        if game is None:
            self._set_error("游戏不存在，无法添加存档路径", toast=True)
            return
        SavePathDialog(self.app, game, None, self._on_path_saved).present(
            self.app.window
        )

    def _on_edit_path(self, info: save_paths.SavePathInfo) -> None:
        if self._busy:
            return
        game = self._fresh_game()
        if game is None:
            self._set_error("游戏不存在，无法编辑存档路径", toast=True)
            return
        SavePathDialog(self.app, game, info, self._on_path_saved).present(
            self.app.window
        )

    def _on_path_saved(self, label_text: str, created: bool) -> None:
        self._error = ""
        verb = "添加" if created else "更新"
        self._notify(f"已{verb}存档路径「{label_text}」")

    def _confirm_delete_path(self, info: save_paths.SavePathInfo) -> None:
        if self._busy:
            return
        dialog = Adw.AlertDialog()
        dialog.set_heading("删除存档路径配置？")
        dialog.set_body(
            f"「{info.label}」\n{info.raw_path}\n"
            "只会删除 GalManager 中的路径配置，不会删除实际存档文件或已有快照。"
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("delete", "删除")
        dialog.set_response_appearance(
            "delete", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dlg, response) -> None:
            if response != "delete":
                return
            try:
                save_paths.delete_path(
                    self.app.library, self.game_id, info.id
                )
            except Exception as exc:  # noqa: BLE001
                self._set_error(
                    f"删除存档路径失败：{self._format_error(exc)}",
                    toast=True,
                )
                return
            self._error = ""
            self._notify(f"已删除存档路径「{info.label}」")

        dialog.connect("response", on_response)
        dialog.present(self.app.window)

    # ------------------------------------------------------------------
    # candidate detection
    # ------------------------------------------------------------------
    def _on_detect_candidates(self, _button) -> None:
        if self._busy:
            return
        game = self._fresh_game()
        if game is None:
            self._set_error("游戏不存在，无法检测存档路径", toast=True)
            return
        self._busy = "正在检测候选存档目录…"
        self._error = ""
        self._notify(None)
        settings = self.app.settings
        library = self.app.library

        def work():
            candidates = save_paths.discover_candidates(game, settings)
            existing: set[str] = set()
            try:
                for info in save_paths.list_paths(library, game, settings):
                    if info.resolved_path:
                        existing.add(os.path.normpath(info.resolved_path))
            except Exception:  # noqa: BLE001 - duplicates still rejected on add
                pass
            return candidates, existing

        def done(result) -> None:
            self._busy = None
            candidates, existing = result
            if not self._is_alive():
                return
            if not candidates:
                self._error = ""
                self._notify("未发现候选存档目录，可点击「添加路径」手动填写。")
                return
            self._error = ""
            self._notify(None)
            fresh = self._fresh_game()
            if fresh is None:
                return
            SaveCandidateDialog(
                self.app, fresh, candidates, existing, self._on_candidates_added
            ).present(self.app.window)

        def failed(exc: BaseException) -> None:
            self._busy = None
            self._set_error(
                f"自动检测失败：{self._format_error(exc)}", toast=True
            )

        run_async(work, done, failed)

    def _on_candidates_added(self, count: int) -> None:
        self._error = ""
        self._notify(f"已添加 {count} 个存档路径")

    # ------------------------------------------------------------------
    # manual snapshot
    # ------------------------------------------------------------------
    def _on_backup_now(self, _button) -> None:
        if self._busy:
            return
        self._busy = "正在创建存档快照…"
        self._error = ""
        self._notify(None)
        library = self.app.library
        settings = self.app.settings
        game_id = self.game_id

        def work():
            return save_backups.create_snapshot(
                library,
                game_id,
                save_backups.TRIGGER_MANUAL,
                settings=settings,
            )

        def done(result) -> None:
            self._busy = None
            if not self._is_alive():
                return
            if getattr(result, "created", False):
                text = f"已创建快照 #{result.id}（{result.file_count} 个文件"
                skipped = len(getattr(result, "skipped_paths", []) or [])
                if skipped:
                    text += f"，跳过 {skipped} 个不可用路径"
                text += "）"
            else:
                text = "存档内容与上一个快照相同，已跳过重复备份"
            self._error = ""
            self._notify(text)

        def failed(exc: BaseException) -> None:
            self._busy = None
            self._set_error(
                f"创建快照失败：{self._format_error(exc)}", toast=True
            )

        run_async(work, done, failed)

    # ------------------------------------------------------------------
    # restore / delete snapshot
    # ------------------------------------------------------------------
    def _confirm_restore(self, snapshot: SaveSnapshot) -> None:
        if self._busy:
            return
        dialog = Adw.AlertDialog()
        dialog.set_heading("恢复这个快照？")
        when = format_timestamp(snapshot.created_at, "%Y-%m-%d %H:%M:%S")
        dialog.set_body(
            f"快照 #{snapshot.id} · {when}\n"
            f"类型：{snapshot_trigger_label(snapshot.trigger_type)} · "
            f"{format_size(snapshot.size_bytes)} · {snapshot.file_count} 个文件\n\n"
            "恢复前会自动生成当前存档的「恢复前」快照；"
            "恢复会用快照内文件覆盖对应存档文件（目录中快照之外的文件会保留）。"
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("restore", "恢复")
        dialog.set_response_appearance(
            "restore", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dlg, response) -> None:
            if response == "restore":
                self._run_restore(snapshot.id)

        dialog.connect("response", on_response)
        dialog.present(self.app.window)

    def _run_restore(self, snapshot_id: int) -> None:
        self._busy = "正在恢复存档快照…"
        self._error = ""
        self._notify(None)
        library = self.app.library
        settings = self.app.settings

        def work():
            return save_backups.restore_snapshot(
                library, snapshot_id, settings=settings
            )

        def done(result) -> None:
            self._busy = None
            if not self._is_alive():
                return
            text = f"已恢复快照（{len(result.restored_files)} 个文件）"
            pre = result.pre_restore_snapshot
            if pre is not None:
                text += f"，恢复前快照 #{pre.id} 已保存"
            self._error = ""
            self._notify(text)

        def failed(exc: BaseException) -> None:
            self._busy = None
            self._set_error(
                f"恢复快照失败：{self._format_error(exc)}", toast=True
            )

        run_async(work, done, failed)

    def _confirm_delete_snapshot(self, snapshot: SaveSnapshot) -> None:
        if self._busy:
            return
        dialog = Adw.AlertDialog()
        dialog.set_heading("删除这个快照？")
        when = format_timestamp(snapshot.created_at, "%Y-%m-%d %H:%M:%S")
        dialog.set_body(
            f"快照 #{snapshot.id} · {when}\n"
            f"类型：{snapshot_trigger_label(snapshot.trigger_type)} · "
            f"{format_size(snapshot.size_bytes)} · {snapshot.file_count} 个文件\n\n"
            "删除后会同时移除快照 zip 文件与数据库记录，无法恢复。"
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("delete", "删除")
        dialog.set_response_appearance(
            "delete", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dlg, response) -> None:
            if response == "delete":
                self._run_delete(snapshot.id)

        dialog.connect("response", on_response)
        dialog.present(self.app.window)

    def _run_delete(self, snapshot_id: int) -> None:
        self._busy = "正在删除存档快照…"
        self._error = ""
        self._notify(None)
        library = self.app.library

        def work():
            return save_backups.delete_snapshot(library, snapshot_id)

        def done(_deleted) -> None:
            self._busy = None
            if not self._is_alive():
                return
            self._error = ""
            self._notify("已删除存档快照")

        def failed(exc: BaseException) -> None:
            self._busy = None
            self._set_error(
                f"删除快照失败：{self._format_error(exc)}", toast=True
            )

        run_async(work, done, failed)
