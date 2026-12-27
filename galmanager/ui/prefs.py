"""Preferences dialog."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .. import __version__
from ..ai import DEFAULT_BASE_URL, DEFAULT_MODEL
from ..config import THEMES, available_locales, data_dir
from ..errors import ERR_BACKUP_GAME_RUNNING, GalManagerError, make_error
from ..library_backup import (
    BACKUP_SUFFIX,
    default_export_filename,
    export_backup,
    import_backup,
)
from ..models import format_duration
from ..potatovn import PotatoVNError, import_from_potatovn
from .edit_dialog import _browse_file, _browse_folder
from .motion import MOTION_KEYS, MOTION_MODES, normalize_motion
from .widgets import label, open_folder, open_uri, run_async


def ensure_backup_path(path: str) -> str:
    """Ensure a chosen export path ends with a zip suffix."""
    cleaned = str(path).strip()
    if not cleaned:
        return cleaned
    if cleaned.lower().endswith(".zip"):
        return cleaned
    return cleaned + BACKUP_SUFFIX


def _readable_error(exc: BaseException, fallback: str) -> str:
    if isinstance(exc, GalManagerError):
        return str(exc)
    return f"{fallback}：{exc}"


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, app) -> None:
        super().__init__()
        self.app = app
        self._closed = False
        self._backup_busy = False
        self.set_title("设置")
        self.set_content_width(620)
        self.set_content_height(700)
        self.connect("closed", self._on_closed)

        page = Adw.PreferencesPage()

        # ---- Interface ---------------------------------------------------
        ui_group = Adw.PreferencesGroup(title="界面")
        try:
            columns = int(app.settings.get("grid_columns") or 5)
        except (TypeError, ValueError):
            columns = 5
        columns = max(2, min(10, columns))
        adjustment = Gtk.Adjustment(
            value=columns,
            lower=2,
            upper=10,
            step_increment=1,
            page_increment=1,
        )
        self._columns_row = Adw.SpinRow.new(adjustment, 1, 0)
        self._columns_row.set_title("每行游戏列数")
        self._columns_row.set_subtitle("游戏库网格固定显示的列数（2–10），不再随游戏数量变化")
        ui_group.add(self._columns_row)

        self._theme_keys = [key for key, _name in THEMES]
        current_theme = str(app.settings.get("theme") or "system")
        try:
            theme_index = self._theme_keys.index(current_theme)
        except ValueError:
            theme_index = 0
        self._theme_row = Adw.ComboRow()
        self._theme_row.set_title("外观主题")
        self._theme_row.set_subtitle("选择亮色或暗色界面；「跟随系统」随桌面设置切换")
        self._theme_row.set_model(Gtk.StringList.new([name for _key, name in THEMES]))
        self._theme_row.set_selected(theme_index)
        self._theme_row.connect("notify::selected", self._on_theme_selected)
        ui_group.add(self._theme_row)

        self._motion_keys = list(MOTION_KEYS)
        current_motion = normalize_motion(app.settings.get("animations"))
        try:
            motion_index = self._motion_keys.index(current_motion)
        except ValueError:
            motion_index = len(self._motion_keys) - 1
        self._motion_row = Adw.ComboRow()
        self._motion_row.set_title("动态效果")
        self._motion_row.set_subtitle(
            "卡片浮起、页面过渡、错峰淡入、背景流动与详情漂移；"
            "关闭后全部停用，系统开启减少动态效果时自动暂停"
        )
        self._motion_row.set_model(
            Gtk.StringList.new([name for _key, name in MOTION_MODES])
        )
        self._motion_row.set_selected(motion_index)
        self._motion_row.connect("notify::selected", self._on_motion_selected)
        ui_group.add(self._motion_row)
        page.add(ui_group)

        # ---- Wine --------------------------------------------------------
        wine_group = Adw.PreferencesGroup(title="Wine")
        wine_group.set_description("启动游戏时使用的默认 Wine 配置")

        self._wine_row = Adw.EntryRow()
        self._wine_row.set_title("Wine 可执行文件")
        self._wine_row.set_text(str(app.settings.get("wine_binary") or "wine"))
        browse = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse.set_tooltip_text("选择可执行文件")
        browse.add_css_class("flat")
        browse.set_valign(Gtk.Align.CENTER)
        browse.connect("clicked", lambda _b: _browse_file(app, "选择 Wine 可执行文件", self._wine_row.set_text))
        self._wine_row.add_suffix(browse)
        wine_group.add(self._wine_row)

        self._prefix_row = Adw.EntryRow()
        self._prefix_row.set_title("默认 WINEPREFIX")
        self._prefix_row.set_text(str(app.settings.get("default_prefix") or ""))
        browse_prefix = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_prefix.set_tooltip_text("选择文件夹")
        browse_prefix.add_css_class("flat")
        browse_prefix.set_valign(Gtk.Align.CENTER)
        browse_prefix.connect(
            "clicked", lambda _b: _browse_folder(app, "选择默认 Wine 前缀", self._prefix_row.set_text)
        )
        self._prefix_row.add_suffix(browse_prefix)
        wine_group.add(self._prefix_row)

        self._debug_row = Adw.EntryRow()
        self._debug_row.set_title("WINEDEBUG")
        self._debug_row.set_text(str(app.settings.get("wine_debug") or ""))
        self._debug_row.set_tooltip_text("留空则不设置，-all 可关闭 Wine 调试输出")
        wine_group.add(self._debug_row)

        self._locale_row = Adw.EntryRow()
        self._locale_row.set_title("默认语言环境")
        self._locale_row.set_text(str(app.settings.get("default_locale") or ""))
        wine_group.add(self._locale_row)

        locales = [loc for loc in available_locales() if loc.startswith(("ja", "zh", "en"))]
        hint = "系统已安装的语言环境：" + ("、".join(locales) if locales else "无")
        if not any(loc.lower().startswith("ja") for loc in available_locales()):
            hint += "。建议执行 sudo locale-gen ja_JP.UTF-8 后重启，日文游戏显示更稳定。"
        loc_hint = label(hint, "tiny", "faint", wrap=True)
        loc_hint.set_margin_start(12)
        loc_hint.set_margin_top(4)
        wine_group.add(loc_hint)
        page.add(wine_group)

        # ---- Playtime tracking -------------------------------------------
        track_group = Adw.PreferencesGroup(title="游玩计时")
        self._tracking_keys = ["process", "focus"]
        current_tracking = str(app.settings.get("tracking_mode") or "process")
        tracking_index = 1 if current_tracking == "focus" else 0
        self._tracking_row = Adw.ComboRow()
        self._tracking_row.set_title("计时方式")
        self._tracking_row.set_model(
            Gtk.StringList.new(
                ["原始进程计时（默认）", "仅游戏窗口获得焦点时计时"]
            )
        )
        self._tracking_row.set_selected(tracking_index)
        monitor = getattr(app.launcher, "focus_monitor", None)
        if monitor is not None and monitor.available():
            focus_hint = f"当前检测到桌面环境：{monitor.label()}"
        else:
            focus_hint = "当前桌面环境无法检测窗口焦点；选择焦点计时时会自动回退为原始进程计时"
        self._tracking_row.set_subtitle(
            "原始进程计时：游戏进程存在就计入。焦点计时：只有游戏窗口在 "
            "X11/Wayland 获得焦点时才计入，适合后台挂机、弹窗或切窗口时暂停计时。"
            + focus_hint
        )
        track_group.add(self._tracking_row)
        page.add(track_group)

        # ---- Metadata ----------------------------------------------------
        meta_group = Adw.PreferencesGroup(title="VNDB 资料")
        self._shots_row = Adw.SwitchRow()
        self._shots_row.set_title("显示游戏截图")
        self._shots_row.set_subtitle("在游戏详情页展示 VNDB 上的画面预览")
        self._shots_row.set_active(bool(app.settings.get("show_screenshots")))
        meta_group.add(self._shots_row)

        self._suggestive_row = Adw.SwitchRow()
        self._suggestive_row.set_title("允许可能含敏感内容的截图")
        self._suggestive_row.set_subtitle("关闭时会过滤掉 VNDB 标记为较露骨的截图")
        self._suggestive_row.set_active(bool(app.settings.get("allow_suggestive")))
        meta_group.add(self._suggestive_row)

        self._token_row = Adw.PasswordEntryRow()
        self._token_row.set_title("VNDB API Token（可选）")
        self._token_row.set_text(str(app.settings.get("vndb_token") or ""))
        meta_group.add(self._token_row)
        page.add(meta_group)

        # ---- PotatoVN import ---------------------------------------------
        pvn_group = Adw.PreferencesGroup(title="PotatoVN 导入")
        pvn_group.set_description(
            "自行填写或选择 PotatoVN 的 pvn_data.db 路径，导入已有游戏的游玩时长与历史游玩记录（按天汇总）。"
            "只会更新 GalManager 中已有的游戏，不会导入新游戏；重复导入会替换旧的 "
            "PotatoVN 记录，不会重复累加。"
        )
        pvn_path = str(app.settings.get("potatovn_db_path") or "").strip()
        self._pvn_path_row = Adw.EntryRow()
        self._pvn_path_row.set_title("PotatoVN 数据库（pvn_data.db）")
        self._pvn_path_row.set_text(pvn_path)
        self._pvn_path_row.set_tooltip_text(
            "选择 PotatoVN 的 pvn_data.db，通常位于 "
            "AppData/Local/Packages/*PotatoVN*/LocalState/pvn_data.db"
        )
        pvn_browse = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        pvn_browse.set_tooltip_text("选择 pvn_data.db")
        pvn_browse.add_css_class("flat")
        pvn_browse.set_valign(Gtk.Align.CENTER)
        pvn_browse.connect("clicked", lambda _b: self._choose_pvn_db())
        self._pvn_path_row.add_suffix(pvn_browse)
        pvn_group.add(self._pvn_path_row)

        self._pvn_import_row = Adw.ActionRow()
        self._pvn_import_row.set_title("导入游戏时间与游玩记录")
        self._pvn_import_row.set_subtitle(
            "更新已存在游戏的游玩时长、按天游玩记录与最后游玩时间"
        )
        self._pvn_button = Gtk.Button(label="开始导入")
        self._pvn_button.add_css_class("suggested-action")
        self._pvn_button.set_valign(Gtk.Align.CENTER)
        self._pvn_button.connect("clicked", self._on_pvn_import)
        self._pvn_import_row.add_suffix(self._pvn_button)
        self._pvn_import_row.set_activatable_widget(self._pvn_button)
        pvn_group.add(self._pvn_import_row)

        self._pvn_status = label("", "tiny", "faint", wrap=True, selectable=True)
        self._pvn_status.set_margin_start(12)
        self._pvn_status.set_margin_top(4)
        pvn_group.add(self._pvn_status)
        page.add(pvn_group)

        # ---- AI roast ----------------------------------------------------
        ai_group = Adw.PreferencesGroup(title="AI 锐评")
        ai_group.set_description(
            "在游玩统计页使用。支持 OpenAI 协议接口，配置只保存在本机。"
        )
        self._ai_base_row = Adw.EntryRow()
        self._ai_base_row.set_title("接口地址（Base URL）")
        self._ai_base_row.set_text(
            str(app.settings.get("ai_base_url") or DEFAULT_BASE_URL)
        )
        self._ai_base_row.set_tooltip_text(
            "例如 https://api.openai.com/v1 或 https://api.deepseek.com/v1；"
            "也可填写完整的 /chat/completions 地址"
        )
        ai_group.add(self._ai_base_row)

        self._ai_model_row = Adw.EntryRow()
        self._ai_model_row.set_title("模型")
        self._ai_model_row.set_text(str(app.settings.get("ai_model") or DEFAULT_MODEL))
        self._ai_model_row.set_tooltip_text("例如 gpt-4o-mini、deepseek-chat 等")
        ai_group.add(self._ai_model_row)

        self._ai_key_row = Adw.PasswordEntryRow()
        self._ai_key_row.set_title("API Key")
        self._ai_key_row.set_text(str(app.settings.get("ai_api_key") or ""))
        ai_group.add(self._ai_key_row)

        ai_hint = label(
            "生成锐评时仅上传游戏名称、游玩时长、通关/收藏状态、评分与标签，不含路径和备注。",
            "tiny",
            "faint",
            wrap=True,
        )
        ai_hint.set_margin_start(12)
        ai_hint.set_margin_top(4)
        ai_group.add(ai_hint)
        page.add(ai_group)

        # ---- Data --------------------------------------------------------
        data_group = Adw.PreferencesGroup(title="数据")
        data_row = Adw.ActionRow()
        data_row.set_title("数据目录")
        data_row.set_subtitle(str(data_dir()))
        data_row.set_subtitle_selectable(True)
        open_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        open_button.set_tooltip_text("打开数据目录")
        open_button.add_css_class("flat")
        open_button.set_valign(Gtk.Align.CENTER)
        open_button.connect("clicked", lambda _b: open_folder(str(data_dir())))
        data_row.add_suffix(open_button)
        data_row.set_activatable_widget(open_button)
        data_group.add(data_row)

        self._export_row = Adw.ActionRow()
        self._export_row.set_title("导出完整备份")
        self._export_row.set_subtitle(
            "导出数据库、封面与脱敏设置（不含 API Key / Token），保存为 .gmbackup.zip"
        )
        self._export_button = Gtk.Button(label="导出")
        self._export_button.add_css_class("suggested-action")
        self._export_button.set_valign(Gtk.Align.CENTER)
        self._export_button.connect("clicked", self._on_export_clicked)
        self._export_row.add_suffix(self._export_button)
        self._export_row.set_activatable_widget(self._export_button)
        data_group.add(self._export_row)

        self._import_row = Adw.ActionRow()
        self._import_row.set_title("导入备份")
        self._import_row.set_subtitle(
            "从 .gmbackup.zip / .zip 覆盖恢复当前游戏库；导入前会自动备份当前库，并替换现有全部数据"
        )
        self._import_button = Gtk.Button(label="导入")
        self._import_button.add_css_class("destructive-action")
        self._import_button.set_valign(Gtk.Align.CENTER)
        self._import_button.connect("clicked", self._on_import_clicked)
        self._import_row.add_suffix(self._import_button)
        self._import_row.set_activatable_widget(self._import_button)
        data_group.add(self._import_row)

        self._backup_status = label(
            "导出/导入均在后台执行；备份包内不会包含 API Key 与 VNDB Token。",
            "tiny",
            "faint",
            wrap=True,
            selectable=True,
        )
        self._backup_status.set_margin_start(12)
        self._backup_status.set_margin_top(4)
        data_group.add(self._backup_status)
        page.add(data_group)

        # ---- About -------------------------------------------------------
        about_group = Adw.PreferencesGroup(title="关于")
        about_row = Adw.ActionRow()
        about_row.set_title("GalManager")
        about_row.set_subtitle(f"版本 {__version__} · 本地 galgame 管理器（Wine）")
        about_group.add(about_row)
        vndb_row = Adw.ActionRow()
        vndb_row.set_title("游戏资料来自 VNDB")
        vndb_row.set_subtitle("https://vndb.org · 数据遵循 VNDB 使用条款")
        open_vndb = Gtk.Button.new_from_icon_name("go-next-symbolic")
        open_vndb.set_tooltip_text("打开 VNDB")
        open_vndb.add_css_class("flat")
        open_vndb.set_valign(Gtk.Align.CENTER)
        open_vndb.connect("clicked", lambda _b: open_uri("https://vndb.org"))
        vndb_row.add_suffix(open_vndb)
        vndb_row.set_activatable_widget(open_vndb)
        about_group.add(vndb_row)
        ymgal_row = Adw.ActionRow()
        ymgal_row.set_title("角色资料来自 月幕 Galgame")
        ymgal_row.set_subtitle("https://www.ymgal.games · 开放 API 数据仅作非商业用途")
        open_ymgal = Gtk.Button.new_from_icon_name("go-next-symbolic")
        open_ymgal.set_tooltip_text("打开 月幕 Galgame")
        open_ymgal.add_css_class("flat")
        open_ymgal.set_valign(Gtk.Align.CENTER)
        open_ymgal.connect(
            "clicked", lambda _b: open_uri("https://www.ymgal.games")
        )
        ymgal_row.add_suffix(open_ymgal)
        ymgal_row.set_activatable_widget(open_ymgal)
        about_group.add(ymgal_row)
        page.add(about_group)

        self.add(page)

    # ------------------------------------------------------------------
    # PotatoVN import
    # ------------------------------------------------------------------
    def _choose_pvn_db(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("选择 PotatoVN 数据库")
        dialog.set_modal(True)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        db_filter = Gtk.FileFilter()
        db_filter.set_name("PotatoVN 数据库 (*.db)")
        db_filter.add_pattern("*.db")
        filters.append(db_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("所有文件")
        all_filter.add_pattern("*")
        filters.append(all_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(db_filter)
        current = self._pvn_path_row.get_text().strip()
        if current:
            folder = Path(current).expanduser().parent
            if folder.is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(str(folder)))

        def done(dlg, result) -> None:
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error:
                return
            if gfile is not None and gfile.get_path():
                self._pvn_path_row.set_text(gfile.get_path())

        dialog.open(self.app.window, None, done)

    def _set_pvn_status(self, text: str, error: bool = False) -> None:
        self._pvn_status.set_label(text)
        self._pvn_status.remove_css_class("error")
        self._pvn_status.remove_css_class("faint")
        if error:
            self._pvn_status.add_css_class("error")
        else:
            self._pvn_status.add_css_class("faint")

    def _on_pvn_import(self, _button) -> None:
        path = self._pvn_path_row.get_text().strip()
        if not path:
            self._set_pvn_status("请先选择 PotatoVN 的 pvn_data.db 文件。", error=True)
            return
        self._pvn_button.set_sensitive(False)
        self._set_pvn_status("正在读取 PotatoVN 数据库并导入…")
        try:
            summary = import_from_potatovn(self.app.library, path)
        except PotatoVNError as exc:
            self._set_pvn_status(str(exc), error=True)
            self._pvn_button.set_sensitive(True)
            return
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._set_pvn_status(f"导入失败：{exc}", error=True)
            self._pvn_button.set_sensitive(True)
            return
        self._pvn_button.set_sensitive(True)
        self.app.settings.set("potatovn_db_path", path)
        updated = int(summary.get("updated_games") or 0)
        if updated == 0:
            message = "没有找到可导入的现有游戏记录。"
            skipped = summary.get("skipped") or []
            if skipped:
                names = "、".join(
                    f"「{item['name']}」" for item in skipped[:5]
                )
                if len(skipped) > 5:
                    names += " 等"
                message += f"（不在库中的游戏：{names}）"
            self._set_pvn_status(message, error=True)
            return

        lines = [
            f"已更新 {updated} 个游戏，导入 {summary.get('imported_sessions', 0)} 条每日游玩记录"
            f"（{format_duration(summary.get('imported_seconds', 0))}）。"
        ]
        delta = int(summary.get("delta_seconds") or 0)
        if delta > 0:
            lines.append(f"总游玩时长增加 {format_duration(delta)}。")
        elif delta < 0:
            lines.append(f"总游玩时长减少 {format_duration(-delta)}。")
        else:
            lines.append("游玩时长与此前导入的 PotatoVN 数据一致。")
        skipped = summary.get("skipped") or []
        if skipped:
            names = "、".join(
                f"「{item['name']}」({item['minutes']} 分钟)" for item in skipped[:4]
            )
            if len(skipped) > 4:
                names += " 等"
            lines.append(
                f"跳过 {len(skipped)} 个不在库中的游戏（不会自动添加）：{names}"
            )
        if summary.get("backup"):
            lines.append(f"导入前备份：{summary['backup']}")
        self._set_pvn_status("\n".join(lines))
        self.app.window.on_settings_changed()
        self.app.window.toast(
            f"PotatoVN 导入完成：更新 {updated} 个游戏，"
            f"{summary.get('imported_sessions', 0)} 条记录"
        )

    # ------------------------------------------------------------------
    # Full library backup export / import
    # ------------------------------------------------------------------
    def _set_backup_status(self, text: str, error: bool = False) -> None:
        if self._closed:
            return
        self._backup_status.set_label(text)
        self._backup_status.remove_css_class("error")
        self._backup_status.remove_css_class("faint")
        if error:
            self._backup_status.add_css_class("error")
        else:
            self._backup_status.add_css_class("faint")

    def _set_backup_busy(self, busy: bool) -> None:
        self._backup_busy = bool(busy)
        if self._closed:
            return
        sensitive = not busy
        self._export_button.set_sensitive(sensitive)
        self._import_button.set_sensitive(sensitive)

    def _check_no_running_games(self) -> bool:
        running = sorted(int(item) for item in self.app.launcher.running_ids())
        if not running:
            return True
        error = make_error(
            ERR_BACKUP_GAME_RUNNING,
            "存在正在运行的游戏，无法导入备份，请先停止游戏后再试",
            stage="prefs.import_backup",
            details={"running_ids": running},
        )
        text = str(error)
        self._set_backup_status(text, error=True)
        self.app.window.toast(text, 6)
        return False

    def _reload_settings_fields(self) -> None:
        """Sync dialog widgets after an import applied settings in the background."""
        settings = self.app.settings
        try:
            columns = int(settings.get("grid_columns") or 5)
        except (TypeError, ValueError):
            columns = 5
        self._columns_row.set_value(max(2, min(10, columns)))
        theme = str(settings.get("theme") or "system")
        try:
            theme_index = self._theme_keys.index(theme)
        except ValueError:
            theme_index = 0
        self._theme_row.set_selected(theme_index)
        motion = normalize_motion(settings.get("animations"))
        try:
            motion_index = self._motion_keys.index(motion)
        except ValueError:
            motion_index = len(self._motion_keys) - 1
        self._motion_row.set_selected(motion_index)
        self._wine_row.set_text(str(settings.get("wine_binary") or "wine"))
        self._prefix_row.set_text(str(settings.get("default_prefix") or ""))
        self._debug_row.set_text(str(settings.get("wine_debug") or ""))
        self._locale_row.set_text(str(settings.get("default_locale") or ""))
        tracking = str(settings.get("tracking_mode") or "process")
        self._tracking_row.set_selected(1 if tracking == "focus" else 0)
        self._shots_row.set_active(bool(settings.get("show_screenshots")))
        self._suggestive_row.set_active(bool(settings.get("allow_suggestive")))
        self._token_row.set_text(str(settings.get("vndb_token") or ""))
        self._pvn_path_row.set_text(
            str(settings.get("potatovn_db_path") or "").strip()
        )
        self._ai_base_row.set_text(
            str(settings.get("ai_base_url") or DEFAULT_BASE_URL)
        )
        self._ai_model_row.set_text(str(settings.get("ai_model") or DEFAULT_MODEL))
        self._ai_key_row.set_text(str(settings.get("ai_api_key") or ""))

    def _on_export_clicked(self, _button=None) -> None:
        if self._backup_busy:
            return
        dialog = Gtk.FileDialog()
        dialog.set_title("导出完整备份")
        dialog.set_modal(True)
        dialog.set_initial_name(default_export_filename())
        filters = Gio.ListStore.new(Gtk.FileFilter)
        backup_filter = Gtk.FileFilter()
        backup_filter.set_name("GalManager 完整备份 (*.gmbackup.zip)")
        backup_filter.add_pattern("*.gmbackup.zip")
        backup_filter.add_pattern("*.GMBACKUP.ZIP")
        zip_filter = Gtk.FileFilter()
        zip_filter.set_name("ZIP 压缩包 (*.zip)")
        zip_filter.add_pattern("*.zip")
        zip_filter.add_pattern("*.ZIP")
        filters.append(backup_filter)
        filters.append(zip_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(backup_filter)
        home = Path.home()
        if home.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(home)))

        def done(dlg, result) -> None:
            try:
                gfile = dlg.save_finish(result)
            except (GLib.Error, TypeError, ValueError):
                return
            if gfile is None:
                return
            path = gfile.get_path()
            if path:
                self._start_export(ensure_backup_path(path))

        dialog.save(self.app.window, None, done)

    def _start_export(self, path: str) -> None:
        if self._backup_busy or not path:
            return
        self._set_backup_busy(True)
        self._set_backup_status(f"正在导出完整备份到 {path} …")
        app = self.app

        def work():
            return export_backup(app.library, app.settings, path)

        def done(result) -> None:
            self._set_backup_busy(False)
            summary = (
                f"已导出完整备份：{result.game_count} 个游戏、"
                f"{result.session_count} 条游玩记录、{result.cover_count} 个封面。\n"
                f"文件：{result.archive_path}"
            )
            self._set_backup_status(summary)
            app.window.toast(f"已导出完整备份：{result.archive_path}", 8)

        def failed(exc: BaseException) -> None:
            self._set_backup_busy(False)
            text = _readable_error(exc, "导出完整备份失败")
            self._set_backup_status(text, error=True)
            app.window.toast(text, 8)

        run_async(work, done, failed)

    def _on_import_clicked(self, _button=None) -> None:
        if self._backup_busy:
            return
        if not self._check_no_running_games():
            return
        dialog = Gtk.FileDialog()
        dialog.set_title("导入备份")
        dialog.set_modal(True)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        backup_filter = Gtk.FileFilter()
        backup_filter.set_name("GalManager 备份 (*.gmbackup.zip, *.zip)")
        for pattern in ("*.gmbackup.zip", "*.GMBACKUP.ZIP", "*.zip", "*.ZIP"):
            backup_filter.add_pattern(pattern)
        filters.append(backup_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(backup_filter)

        def done(dlg, result) -> None:
            try:
                gfile = dlg.open_finish(result)
            except (GLib.Error, TypeError, ValueError):
                return
            if gfile is not None and gfile.get_path():
                self._confirm_import(gfile.get_path())

        dialog.open(self.app.window, None, done)

    def _confirm_import(self, path: str) -> None:
        if not self._check_no_running_games():
            return
        dialog = Adw.AlertDialog()
        dialog.set_heading("导入备份并覆盖当前游戏库？")
        dialog.set_body(
            f"将使用所选备份替换当前游戏库（覆盖恢复）：\n{path}\n\n"
            "当前全部游戏、游玩记录、合集、备注与封面都会被备份内容替换。"
            "导入前会自动备份当前数据库到数据目录的 backups/ 文件夹。"
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("import", "覆盖导入")
        dialog.set_response_appearance("import", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(dlg, response) -> None:
            if response != "import":
                return
            if self._backup_busy:
                return
            if not self._check_no_running_games():
                return
            self._start_import(path)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _start_import(self, path: str) -> None:
        if self._backup_busy or not path:
            return
        self._set_backup_busy(True)
        self._set_backup_status(f"正在校验并导入备份：{path} …")
        app = self.app

        def work():
            return import_backup(
                app.library,
                app.settings,
                path,
                running_ids=app.launcher.running_ids(),
            )

        def done(result) -> None:
            self._set_backup_busy(False)
            if result.library is not app.library:
                app.library = result.library
                app.launcher.library = result.library
            if not self._closed:
                self._reload_settings_fields()
            app.window.on_library_reloaded()
            lines = [
                f"导入完成：{result.game_count} 个游戏、"
                f"{result.session_count} 条游玩记录、{result.cover_count} 个封面。"
            ]
            if result.settings_applied:
                lines.append(
                    f"已恢复 {result.settings_applied} 项非敏感设置"
                    "（本机 API Key / VNDB Token 保持不变）。"
                )
            if result.backup_path:
                lines.append(f"导入前自动备份：{result.backup_path}")
            self._set_backup_status("\n".join(lines))
            toast = (
                f"备份导入完成：{result.game_count} 个游戏、"
                f"{result.session_count} 条游玩记录"
            )
            if result.backup_path:
                toast += f"；导入前备份：{result.backup_path}"
            app.window.toast(toast, 8)

        def failed(exc: BaseException) -> None:
            self._set_backup_busy(False)
            text = _readable_error(exc, "导入备份失败")
            self._set_backup_status(text, error=True)
            app.window.toast(text, 8)

        run_async(work, done, failed)

    def _on_theme_selected(self, row: Adw.ComboRow, _param) -> None:
        index = row.get_selected()
        if 0 <= index < len(self._theme_keys):
            # Preview immediately while the dialog is open.
            self.app.apply_theme(self._theme_keys[index])

    def _on_motion_selected(self, row: Adw.ComboRow, _param) -> None:
        index = row.get_selected()
        if 0 <= index < len(self._motion_keys):
            self.app.apply_motion(self._motion_keys[index])

    def _on_closed(self, *_args) -> None:
        self._closed = True
        if self._backup_busy:
            # A background export/import is still running; do not write stale
            # dialog values over settings that an import may be applying.
            return
        settings = self.app.settings
        before = settings.as_dict()
        theme_index = self._theme_row.get_selected()
        theme = self._theme_keys[theme_index] if 0 <= theme_index < len(self._theme_keys) else "system"
        motion_index = self._motion_row.get_selected()
        animations = (
            self._motion_keys[motion_index]
            if 0 <= motion_index < len(self._motion_keys)
            else "rich"
        )
        settings.update(
            {
                "theme": theme,
                "animations": animations,
                "grid_columns": int(round(self._columns_row.get_value())),
                "wine_binary": self._wine_row.get_text().strip() or "wine",
                "default_prefix": self._prefix_row.get_text().strip(),
                "wine_debug": self._debug_row.get_text().strip(),
                "default_locale": self._locale_row.get_text().strip(),
                "tracking_mode": self._tracking_keys[
                    self._tracking_row.get_selected()
                ]
                if 0 <= self._tracking_row.get_selected() < len(self._tracking_keys)
                else "process",
                "show_screenshots": bool(self._shots_row.get_active()),
                "allow_suggestive": bool(self._suggestive_row.get_active()),
                "vndb_token": self._token_row.get_text().strip(),
                "ai_base_url": self._ai_base_row.get_text().strip() or DEFAULT_BASE_URL,
                "ai_model": self._ai_model_row.get_text().strip() or DEFAULT_MODEL,
                "ai_api_key": self._ai_key_row.get_text().strip(),
                "potatovn_db_path": self._pvn_path_row.get_text().strip(),
            }
        )
        if before.get("vndb_token") != settings.get("vndb_token"):
            self.app.client.token = str(settings.get("vndb_token") or "")
        self.app.apply_theme(theme)
        self.app.apply_motion()
        self.app.window.on_settings_changed()
