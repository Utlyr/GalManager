"""Main application window: navigation, game actions, launcher glue."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from .. import __version__
from ..brands import Brand
from ..errors import GalManagerError
from ..exe_relocate import (
    is_executable_missing,
    missing_games,
    relocate_executable,
)
from ..launcher import LaunchError
from ..models import Game, format_duration
from ..save_auto import PHASE_AFTER, PHASE_BEFORE, AutoBackupManager
from ..service import preferred_title
from ..ymgal import merge_ymgal_into_meta
from .add_dialog import AddGameDialog
from .annual_report import AnnualReportPage
from .brands import BrandGamesPage, BrandsPage
from .detail import GameDetailPage
from .edit_dialog import EditGameDialog, NoteEditorDialog, PlaytimeDialog
from .library import LibraryPage
from .motion import AnimatedBackdrop, animate_page_enter
from .prefs import PreferencesDialog
from .rematch_dialog import RematchDialog
from .stats import StatsPage
from .widgets import open_folder, run_async


def format_relocation_error(exc: BaseException) -> str:
    """Readable Chinese error text for relocation failures."""
    if isinstance(exc, GalManagerError):
        return f"{exc.message}（{exc.error_code}）"
    text = str(exc).strip()
    return f"重新定位失败：{text}" if text else "重新定位失败"


def relocation_initial_folder(game: Game | None, settings=None) -> str:
    """Pick a sensible starting directory for the executable picker."""
    candidates: list[str] = []
    if game is not None:
        raw_exe = str(game.exe_path or "").strip()
        if raw_exe:
            candidates.append(os.path.dirname(os.path.expanduser(raw_exe)))
        raw_work = str(game.work_dir or "").strip()
        if raw_work:
            candidates.append(os.path.expanduser(raw_work))
    if settings is not None:
        last_dir = str(settings.get("last_add_dir") or "").strip()
        if last_dir:
            candidates.append(last_dir)
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            return candidate
    home = os.path.expanduser("~")
    return home if home and os.path.isdir(home) else ""


def missing_games_summary(games: list[Game]) -> str:
    """Short summary shown when one or more game executables are missing."""
    games = list(games or [])
    if not games:
        return ""
    titles = [game.display_title for game in games[:3]]
    more = " 等" if len(games) > 3 else ""
    return (
        f"发现 {len(games)} 个游戏的可执行文件路径失效："
        f"{'、'.join(titles)}{more}。"
        "请右键游戏卡片或到详情页重新定位可执行文件。"
    )


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app) -> None:
        super().__init__(application=app)
        self.app = app
        self.add_css_class("gm-window")
        self.set_title("GalManager")
        self.set_default_size(int(app.settings.get("window_width") or 1180), int(app.settings.get("window_height") or 800))
        self.set_size_request(720, 520)

        self._detail_page: GameDetailPage | None = None
        self._stats_page: StatsPage | None = None
        self._brands_page: BrandsPage | None = None
        self._annual_page: AnnualReportPage | None = None
        self._detail_page_id: int | None = None
        self._known_missing_ids: set[int] = set()
        self._suppress_missing_check = False

        self._nav = Adw.NavigationView()
        self._library = LibraryPage(app)
        self._nav.add(self._library)
        self._nav.connect("popped", self._on_nav_popped)

        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(self._nav)
        self._toast_overlay.set_hexpand(True)
        self._toast_overlay.set_vexpand(True)

        # Animated pastel gradient behind the whole window. It is a main child
        # of the overlay so the navigation and toasts stay fully interactive.
        self._backdrop = AnimatedBackdrop()
        root_overlay = Gtk.Overlay()
        root_overlay.set_child(self._backdrop)
        root_overlay.add_overlay(self._toast_overlay)
        self.set_content(root_overlay)
        self._motion_level = "off"

        self._install_actions()
        self._install_drop_target()

        self.connect("close-request", self._on_close_request)

        # launcher callbacks arrive from background threads
        app.launcher.on_started.append(lambda game, run: GLib.idle_add(self._on_game_started, game.id))
        app.launcher.on_finished.append(
            lambda game_id, duration, code: GLib.idle_add(self._on_game_finished, game_id, duration, code)
        )

        self._auto_backup = AutoBackupManager(
            app.library,
            app.settings,
            on_result=lambda game_id, phase, result: GLib.idle_add(
                self._on_auto_backup_result, game_id, phase, result
            ),
            on_error=lambda game_id, phase, exc: GLib.idle_add(
                self._on_auto_backup_error, game_id, phase, exc
            ),
        )

        self.apply_motion(app.motion_level())
        GLib.timeout_add(1000, self._tick)
        GLib.idle_add(self._initial_missing_check)

    # ------------------------------------------------------------------
    # setup helpers
    # ------------------------------------------------------------------
    def apply_motion(self, level: str) -> None:
        """Apply the effective motion level (off / subtle / rich)."""
        level = level if level in ("off", "subtle", "rich") else "off"
        self._motion_level = level
        for name in ("motion-off", "motion-subtle", "motion-rich"):
            self.remove_css_class(name)
        self.add_css_class(f"motion-{level}")
        try:
            self._nav.set_animate_transitions(level != "off")
        except Exception:
            pass
        self._backdrop.set_level(level)
        self._library.set_motion_level(level)
        if self._brands_page is not None:
            self._brands_page.set_motion_level(level)
        if self._detail_page is not None:
            self._detail_page.set_motion_level(level)
    def _install_actions(self) -> None:
        actions = {
            "preferences": lambda *_: self.show_preferences(),
            "about": lambda *_: self.show_about(),
            "refresh-covers": lambda *_: self.refresh_covers(),
            "check-missing-paths": lambda *_: self.check_missing_paths(manual=True),
            "back": lambda *_: self._nav.pop() if self._nav.get_navigation_stack().get_n_items() > 1 else None,
        }
        for name, callback in actions.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

    def _install_drop_target(self) -> None:
        try:
            file_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
            file_target.connect("drop", self._on_files_drop)
            self.add_controller(file_target)
        except Exception:  # pragma: no cover - older GTK
            pass
        try:
            target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
            target.connect("drop", self._on_drop)
            self.add_controller(target)
        except Exception:  # pragma: no cover
            pass

    def _on_files_drop(self, _target, value, _x, _y) -> bool:
        paths: list[str] = []
        try:
            for gfile in value.get_files():
                path = gfile.get_path()
                if path:
                    paths.append(path)
        except (AttributeError, TypeError):
            return False
        if paths:
            self.add_from_paths(paths)
            return True
        return False

    def _on_drop(self, _target, value, _x, _y) -> bool:
        paths: list[str] = []
        for line in str(value or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("file://"):
                try:
                    paths.append(Gio.File.new_for_uri(line).get_path() or "")
                except GLib.Error:
                    continue
            elif os.path.isabs(line):
                paths.append(line)
        paths = [p for p in paths if p]
        if paths:
            self.add_from_paths(paths)
            return True
        return False

    # ------------------------------------------------------------------
    # navigation
    # ------------------------------------------------------------------
    def show_detail(self, game_id: int) -> None:
        game = self.app.library.get_game(game_id)
        if game is None:
            self.toast("这个游戏已不在库中")
            return
        page = GameDetailPage(self.app, game_id)
        self._nav.push(page)
        self._detail_page = page
        self._detail_page_id = game_id
        animate_page_enter(page.get_child(), self._motion_level)

    def show_stats(self) -> None:
        if self._stats_page is None:
            self._stats_page = StatsPage(self.app)
            self._nav.add(self._stats_page)
        self._stats_page.refresh()
        self._nav.push_by_tag("stats")
        animate_page_enter(self._stats_page.get_child(), self._motion_level)

    def show_brands(self) -> None:
        if self._brands_page is None:
            self._brands_page = BrandsPage(self.app)
            self._nav.add(self._brands_page)
        self._brands_page.set_motion_level(self._motion_level)
        self._brands_page.refresh()
        self._nav.push_by_tag("brands")
        animate_page_enter(self._brands_page.get_child(), self._motion_level)

    def show_brand_games(self, brand: Brand) -> None:
        page = BrandGamesPage(self.app, brand)
        self._nav.push(page)
        animate_page_enter(page.get_child(), self._motion_level)

    def show_annual_report(self) -> None:
        if self._annual_page is None:
            self._annual_page = AnnualReportPage(self.app)
            self._nav.add(self._annual_page)
        self._annual_page.refresh()
        self._nav.push_by_tag("annual")
        animate_page_enter(self._annual_page.get_child(), self._motion_level)

    def _on_nav_popped(self, _nav, page) -> None:
        if page is self._stats_page:
            self._stats_page = None
        elif page is self._brands_page:
            self._brands_page = None
        elif page is self._annual_page:
            # Adw.NavigationView keeps tagged pages after pop; removing the
            # popped instance avoids duplicate-tag conflicts when re-entering.
            if _nav is not None:
                try:
                    _nav.remove(page)
                except Exception:
                    pass
            self._annual_page = None
        elif page is self._detail_page:
            self._detail_page = None
            self._detail_page_id = None

    def _refresh_brands_if_visible(self) -> None:
        if self._brands_page is not None and self._nav.get_visible_page() is self._brands_page:
            self._brands_page.refresh()

    def _refresh_annual_if_visible(self) -> None:
        annual_page = getattr(self, "_annual_page", None)
        nav = getattr(self, "_nav", None)
        if (
            annual_page is not None
            and nav is not None
            and nav.get_visible_page() is annual_page
        ):
            annual_page.refresh()

    def _visible_detail(self) -> GameDetailPage | None:
        page = self._nav.get_visible_page()
        if isinstance(page, GameDetailPage):
            return page
        return None

    # ------------------------------------------------------------------
    # toasts / dialogs
    # ------------------------------------------------------------------
    def toast(self, text: str, timeout: int = 4) -> None:
        item = Adw.Toast.new(text)
        item.set_timeout(timeout)
        self._toast_overlay.add_toast(item)

    def show_preferences(self) -> None:
        PreferencesDialog(self.app).present(self)

    def show_about(self) -> None:
        dialog = Adw.AboutDialog(
            application_name="GalManager",
            application_icon="io.github.galmanager.GalManager",
            developer_name="GalManager 项目组",
            version=__version__,
            comments="Linux 下的本地 galgame 管理器：Wine 启动、时长记录、VNDB 资料匹配、月幕 Galgame 角色资料。",
            website="https://www.ymgal.games",
            license_type=Gtk.License.MIT_X11,
        )
        dialog.present(self)

    def show_edit_dialog(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        EditGameDialog(self.app, fresh).present(self)

    def show_playtime_dialog(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        PlaytimeDialog(self.app, fresh).present(self)

    def show_note_dialog(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        NoteEditorDialog(self.app, fresh).present(self)

    def set_playtime(self, game_id: int, total_seconds: int) -> None:
        fresh = self.app.library.get_game(game_id)
        if fresh is None:
            return
        total = max(0, int(total_seconds))
        self.app.library.set_playtime(game_id, total)
        text = format_duration(total) if total > 0 else "未游玩"
        self.on_game_changed(game_id, message=f"已更新累计游玩时长：{text}")

    def show_rematch_dialog(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        RematchDialog(self.app, fresh).present(self)

    def open_game_folder(self, game: Game | None) -> None:
        if game is None:
            return
        folder = game.work_dir or str(Path(game.exe_path).parent)
        if os.path.isdir(folder):
            open_folder(folder)
        else:
            self.toast("找不到游戏文件夹")

    # ------------------------------------------------------------------
    # missing executable detection / relocation
    # ------------------------------------------------------------------
    def _initial_missing_check(self) -> bool:
        self.check_missing_paths(manual=False)
        return False

    def on_library_refreshed(self) -> None:
        if getattr(self, "_suppress_missing_check", False):
            return
        self.check_missing_paths(manual=False)

    def check_missing_paths(self, manual: bool = False) -> list[Game]:
        if manual:
            library_page = getattr(self, "_library", None)
            if library_page is not None and not getattr(self, "_suppress_missing_check", False):
                self._suppress_missing_check = True
                try:
                    library_page.refresh()
                finally:
                    self._suppress_missing_check = False
        missing = list(missing_games(self.app.library))
        ids = {game.id for game in missing}
        known = getattr(self, "_known_missing_ids", None)
        newly = ids - (known or set())
        self._known_missing_ids = ids
        if not missing:
            if manual:
                self.toast("所有游戏的可执行文件路径均有效")
            return []
        if manual:
            self._show_missing_games_dialog(missing)
        elif newly or known is None:
            self.toast(missing_games_summary(missing), 6)
        return missing

    def _show_missing_games_dialog(self, missing: list[Game]) -> None:
        dialog = Adw.AlertDialog()
        dialog.set_heading(f"发现 {len(missing)} 个失效路径")
        lines = [f"· {game.display_title}：{game.exe_path or '（未配置路径）'}" for game in missing[:8]]
        if len(missing) > 8:
            lines.append(f"…以及其它 {len(missing) - 8} 个游戏")
        dialog.set_body(
            "\n".join(lines)
            + "\n\n请在游戏卡片右键菜单或游戏详情页中点击「重新定位可执行文件」修复。"
        )
        dialog.add_response("close", "知道了")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.present(self)

    def _show_error_dialog(self, heading: str, body: str) -> None:
        dialog = Adw.AlertDialog()
        dialog.set_heading(heading)
        dialog.set_body(body)
        dialog.add_response("close", "知道了")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.present(self)

    def _prompt_missing_executable(self, game: Game) -> None:
        dialog = Adw.AlertDialog()
        dialog.set_heading("游戏可执行文件不存在")
        dialog.set_body(
            f"「{game.display_title}」的可执行文件不存在：\n"
            f"{game.exe_path or '（未配置路径）'}\n\n"
            "请重新定位可执行文件后再启动。"
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("relocate", "重新定位…")
        dialog.set_response_appearance("relocate", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("relocate")
        dialog.set_close_response("cancel")

        def on_response(dlg, response) -> None:
            if response == "relocate":
                self.relocate_game(game)

        dialog.connect("response", on_response)
        dialog.present(self)

    def relocate_game(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            self.toast("这个游戏已不在库中")
            return
        dialog = Gtk.FileDialog()
        dialog.set_title("重新定位可执行文件")
        dialog.set_modal(True)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        exe_filter = Gtk.FileFilter()
        exe_filter.set_name("Windows 可执行文件 (*.exe, *.bat, *.lnk)")
        for pattern in ("*.exe", "*.EXE", "*.bat", "*.BAT", "*.lnk", "*.LNK"):
            exe_filter.add_pattern(pattern)
        filters.append(exe_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("所有文件")
        all_filter.add_pattern("*")
        filters.append(all_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(exe_filter)
        initial = relocation_initial_folder(fresh, self.app.settings)
        if initial:
            dialog.set_initial_folder(Gio.File.new_for_path(initial))

        def done(dlg, result) -> None:
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error:
                return
            if gfile is None:
                return
            path = gfile.get_path()
            if path:
                self.apply_relocation(fresh.id, path)

        dialog.open(self, None, done)

    def apply_relocation(self, game_id: int, new_path: str) -> Game | None:
        try:
            updated = relocate_executable(self.app.library, game_id, new_path)
        except Exception as exc:  # noqa: BLE001 - surfaced to the user
            message = format_relocation_error(exc)
            self._show_error_dialog("重新定位失败", message)
            return None
        self.on_game_changed(
            game_id,
            message=f"已重新定位「{updated.display_title}」的可执行文件",
        )
        return updated

    # ------------------------------------------------------------------
    # adding games
    # ------------------------------------------------------------------
    def choose_and_add(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("选择游戏可执行文件")
        dialog.set_modal(True)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        exe_filter = Gtk.FileFilter()
        exe_filter.set_name("Windows 可执行文件 (*.exe, *.bat, *.lnk)")
        for pattern in ("*.exe", "*.EXE", "*.bat", "*.BAT", "*.lnk"):
            exe_filter.add_pattern(pattern)
        filters.append(exe_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("所有文件")
        all_filter.add_pattern("*")
        filters.append(all_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(exe_filter)
        last_dir = str(self.app.settings.get("last_add_dir") or "")
        if last_dir and os.path.isdir(last_dir):
            dialog.set_initial_folder(Gio.File.new_for_path(last_dir))

        def done(dlg, result) -> None:
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error:
                return
            if gfile is not None and gfile.get_path():
                self.add_from_paths([gfile.get_path()])

        dialog.open(self, None, done)

    def add_from_paths(self, paths: list[str]) -> None:
        if not paths:
            return
        exe_path = paths[0]
        if not exe_path.lower().endswith((".exe", ".bat", ".lnk")):
            self.toast("请选择 galgame 的 .exe 可执行文件")
            return
        if self.app.library.find_by_exe(str(Path(exe_path).resolve())):
            self.toast("这个 .exe 已经在库中了")
            return
        AddGameDialog(self.app, exe_path).present(self)

    def on_game_added(self, game_id: int, search_meta: dict | None) -> None:
        self._library.refresh()
        game = self.app.library.get_game(game_id)
        if game is None:
            return
        self.show_detail(game_id)
        self.toast(f"已添加「{game.display_title}」")
        if search_meta and search_meta.get("id"):
            self._enrich(game_id, search_meta)

    # ------------------------------------------------------------------
    # metadata enrichment
    # ------------------------------------------------------------------
    def _enrich(self, game_id: int, search_meta: dict, announce: str | None = None) -> None:
        vn_id = search_meta.get("id") or ""
        if not vn_id:
            return

        def work():
            detail = None
            try:
                detail = self.app.service.detail(vn_id)
            except Exception:
                detail = None
            meta = detail or search_meta
            cover_path = ""
            try:
                cover_path = self.app.service.ensure_cover(meta)
            except Exception:
                cover_path = ""
            return meta, cover_path

        def done(result) -> None:
            meta, cover_path = result
            game = self.app.library.get_game(game_id)
            if game is None:
                return
            meta = merge_ymgal_into_meta(game.meta, meta)
            changes: dict = {"meta_json": json.dumps(meta, ensure_ascii=False)}
            if cover_path:
                changes["cover_path"] = cover_path
            self.app.library.update_game(game_id, **changes)
            self._library.refresh()
            self._refresh_brands_if_visible()
            if self._detail_page is not None and self._detail_page_id == game_id:
                self._detail_page.refresh()
            if announce:
                self.toast(announce)

        def failed(exc) -> None:
            if announce:
                self.toast(f"获取 VNDB 资料失败：{exc}")

        run_async(work, done, failed)

    def apply_match(self, game_id: int, meta: dict | None) -> None:
        game = self.app.library.get_game(game_id)
        if game is None:
            return
        if meta is None:
            preserved = merge_ymgal_into_meta(game.meta, {})
            self.app.library.update_game(
                game_id,
                vndb_id="",
                meta_json=json.dumps(preserved, ensure_ascii=False) if preserved else "{}",
                cover_path="",
                title_source="manual",
            )
            self._library.refresh()
            if self._detail_page is not None and self._detail_page_id == game_id:
                self._detail_page.refresh()
            self.toast("已清除 VNDB 匹配信息")
            return

        merged_meta = merge_ymgal_into_meta(game.meta, meta)
        changes: dict = {
            "vndb_id": meta.get("id") or "",
            "meta_json": json.dumps(merged_meta, ensure_ascii=False),
            "title_source": "vndb",
        }
        new_title = preferred_title(meta)
        if new_title and game.title_source != "manual":
            changes["title"] = new_title
        self.app.library.update_game(game_id, **changes)
        self._library.refresh()
        if self._detail_page is not None and self._detail_page_id == game_id:
            self._detail_page.refresh()
        self._enrich(game_id, meta, announce=f"已匹配：{new_title or meta.get('title', '')}")

    def refresh_covers(self) -> None:
        games = [g for g in self.app.library.list_games() if g.vndb_id]
        if not games:
            self.toast("没有可刷新的封面")
            return

        def work():
            updated = 0
            for game in games:
                vn_id = game.vndb_id
                try:
                    meta = self.app.service.detail(vn_id, force=True) or game.meta
                    dest = self.app.service.cover_path(vn_id)
                    try:
                        dest.unlink()
                    except OSError:
                        pass
                    path = self.app.service.ensure_cover(meta)
                    if path:
                        updated += 1
                        merged_meta = merge_ymgal_into_meta(game.meta, meta)
                        self.app.library.update_game(
                            game.id,
                            cover_path=path,
                            meta_json=json.dumps(merged_meta, ensure_ascii=False),
                        )
                except Exception:
                    continue
            return updated

        def done(updated: int) -> None:
            self.app.clear_image_caches()
            self._library.refresh()
            self._refresh_brands_if_visible()
            if self._detail_page is not None:
                self._detail_page.refresh()
            self.toast(f"封面已刷新（{updated} 个）")

        run_async(work, done)

    # ------------------------------------------------------------------
    # launching
    # ------------------------------------------------------------------
    def play_game(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        launcher = self.app.launcher
        if launcher.is_running(fresh.id):
            self.toast("游戏已经在运行了")
            return
        if is_executable_missing(fresh):
            self._prompt_missing_executable(fresh)
            return
        warnings = launcher.preflight(fresh)
        if launcher.resolved_wine(fresh) is None:
            self.toast(f"找不到 Wine（{launcher.wine_binary(fresh)}）。请安装 wine 或在设置中修改路径。", 6)
            return
        # Start the pre-launch snapshot off the GTK thread; failure or skip
        # never blocks launching or affects playtime accounting.
        self._auto_backup.trigger(fresh.id, PHASE_BEFORE)
        try:
            launcher.launch(fresh)
        except LaunchError as exc:
            self.toast(str(exc), 6)
            return
        self.toast(f"正在启动「{fresh.display_title}」")
        if launcher.focus_state(fresh.id) == "fallback":
            self.toast(
                "当前桌面环境无法检测窗口焦点，本次已回退为原始进程计时",
                6,
            )
        not_locale = [w for w in warnings if "语言环境" in w]
        if not_locale:
            self.toast(
                "提示：系统未生成 "
                + self._locale_hint(fresh)
                + " 语言环境，已改用系统默认语言环境；文本可能显示异常",
                5,
            )

    @staticmethod
    def _locale_hint(game: Game) -> str:
        return game.locale.strip() or "ja_JP.UTF-8"

    def stop_game(self, game: Game | None) -> None:
        if game is None:
            return
        if not self.app.launcher.is_running(game.id):
            return
        self.app.launcher.stop(game.id)
        self.toast("正在停止游戏…")

    def _on_game_started(self, game_id: int) -> bool:
        game = self.app.library.get_game(game_id)
        if game is not None:
            self._library.update_card(game)
        if self._detail_page is not None and self._detail_page_id == game_id:
            self._detail_page.tick()
        return False

    def _on_game_finished(self, game_id: int, duration: int, exit_code) -> bool:
        game = self.app.library.get_game(game_id)
        self._library.refresh()
        if self._detail_page is not None and self._detail_page_id == game_id:
            self._detail_page.refresh()
        if self._stats_page is not None and self._nav.get_visible_page() is self._stats_page:
            self._stats_page.refresh()
        self._refresh_annual_if_visible()
        self._refresh_brands_if_visible()
        if game is not None:
            if exit_code not in (0, None):
                self.toast(f"「{game.display_title}」已结束（退出码 {exit_code}）· 本次 {format_duration(duration)}", 5)
            else:
                self.toast(f"「{game.display_title}」已结束 · 本次游玩 {format_duration(duration)}")
        # Watcher calls on_finished for normal exit, stop() and abnormal exit.
        self._auto_backup.trigger(game_id, PHASE_AFTER)
        return False

    def _on_auto_backup_result(self, game_id: int, phase: str, result) -> bool:
        if result is None:
            return False
        if not getattr(result, "created", False):
            return False
        prefix = "启动前" if phase == PHASE_BEFORE else "游戏结束后"
        skipped = len(getattr(result, "skipped_paths", []) or [])
        extra = f"，跳过 {skipped} 个不可用路径" if skipped else ""
        self.toast(
            f"{prefix}已自动备份存档（{result.file_count} 个文件{extra}）"
        )
        if self._detail_page is not None and self._detail_page_id == game_id:
            self._detail_page.refresh_soft()
        return False

    def _on_auto_backup_error(
        self, game_id: int, phase: str, exc: BaseException
    ) -> bool:
        prefix = "启动前" if phase == PHASE_BEFORE else "游戏结束后"
        self.toast(f"{prefix}自动备份失败：{exc}", 5)
        return False

    def on_save_panel_changed(
        self, game_id: int, message: str | None = None
    ) -> None:
        self._library.refresh()
        self._refresh_brands_if_visible()
        if self._detail_page is not None and self._detail_page_id == game_id:
            self._detail_page.refresh_soft()
        if self._stats_page is not None and self._nav.get_visible_page() is self._stats_page:
            self._stats_page.refresh()
        self._refresh_annual_if_visible()
        if message:
            self.toast(message)

    # ------------------------------------------------------------------
    # edits / removal
    # ------------------------------------------------------------------
    def toggle_completed(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        self.set_completed(fresh.id, not bool(fresh.completed))

    def set_completed(self, game_id: int, completed: bool) -> None:
        fresh = self.app.library.get_game(game_id)
        if fresh is None:
            return
        completed = bool(completed)
        self.app.library.update_game(
            game_id,
            completed=1 if completed else 0,
            completed_at=int(time.time()) if completed else 0,
        )
        self.on_game_changed(
            game_id, message="已标记为已通关" if completed else "已取消通关标记"
        )

    def on_game_changed(self, game_id: int, message: str | None = None) -> None:
        self._library.refresh()
        self._refresh_brands_if_visible()
        if self._detail_page is not None and self._detail_page_id == game_id:
            self._detail_page.refresh()
        game = self.app.library.get_game(game_id)
        if message and game is not None:
            self.toast(message)

    def on_collections_changed(
        self, game_id: int | None = None, message: str | None = None
    ) -> None:
        self._library.refresh()
        self._refresh_brands_if_visible()
        if self._detail_page is not None and (
            game_id is None or self._detail_page_id == game_id
        ):
            self._detail_page.refresh()
        if message:
            self.toast(message)

    def on_settings_changed(self) -> None:
        self.apply_motion(self.app.motion_level())
        self._library.refresh()
        self._refresh_brands_if_visible()
        if self._detail_page is not None:
            self._detail_page.refresh()
        if self._stats_page is not None and self._nav.get_visible_page() is self._stats_page:
            self._stats_page.refresh()
        self._refresh_annual_if_visible()

    def on_library_reloaded(self) -> None:
        """Refresh all runtime state and views after an import restored the DB."""
        app = self.app
        library = app.library
        # The service reopens the same Library instance in place; keep other
        # references in sync defensively if a caller replaced the instance.
        launcher = getattr(app, "launcher", None)
        if launcher is not None and getattr(launcher, "library", None) is not library:
            launcher.library = library
        auto_backup = getattr(self, "_auto_backup", None)
        if auto_backup is not None and getattr(auto_backup, "library", None) is not library:
            auto_backup.library = library

        app.clear_image_caches()
        app.apply_theme()
        app.apply_motion()
        client = getattr(app, "client", None)
        if client is not None:
            token = str(app.settings.get("vndb_token") or "")
            if getattr(client, "token", None) != token:
                client.token = token

        if self._detail_page is not None:
            game_id = self._detail_page_id
            exists = game_id is not None and library.get_game(game_id) is not None
            if exists:
                self._detail_page.refresh()
            else:
                if self._nav.get_visible_page() is self._detail_page:
                    self._nav.pop()
                else:
                    try:
                        self._nav.remove(self._detail_page)
                    except Exception:
                        pass
                self._detail_page = None
                self._detail_page_id = None

        self._library.refresh()
        if self._brands_page is not None:
            self._brands_page.refresh()
        if self._stats_page is not None:
            self._stats_page.refresh()
        annual_page = getattr(self, "_annual_page", None)
        if annual_page is not None:
            annual_page.refresh()

    def confirm_remove(self, game: Game | None) -> None:
        if game is None:
            return
        fresh = self.app.library.get_game(game.id)
        if fresh is None:
            return
        dialog = Adw.AlertDialog()
        dialog.set_heading(f"移除「{fresh.display_title}」？")
        dialog.set_body("只会从 GalManager 的库中移除记录，不会删除游戏文件。\n该游戏的游玩记录也会一并删除。")
        dialog.add_response("cancel", "取消")
        dialog.add_response("remove", "移除")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(dlg, response) -> None:
            if response != "remove":
                return
            if self.app.launcher.is_running(fresh.id):
                self.app.launcher.stop(fresh.id)
            self.app.library.delete_game(fresh.id)
            self._library.refresh()
            if self._detail_page is not None and self._detail_page_id == fresh.id:
                if self._nav.get_visible_page() is self._detail_page:
                    self._nav.pop()
                self._detail_page = None
                self._detail_page_id = None
            self.toast(f"已移除「{fresh.display_title}」")

        dialog.connect("response", on_response)
        dialog.present(self)

    # ------------------------------------------------------------------
    # periodic tick + shutdown
    # ------------------------------------------------------------------
    def _tick(self) -> bool:
        self._library.tick()
        detail = self._visible_detail()
        if detail is not None:
            detail.tick()
        return True

    def _on_close_request(self, *_args) -> bool:
        self._library.flush_prefs()
        self.app.settings.update(
            {"window_width": self.get_width(), "window_height": self.get_height()}
        )
        self.app.launcher.shutdown()
        return False
