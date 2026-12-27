"""Detail page for a single game."""

from __future__ import annotations

import json
import os
import re
import time

from gi.repository import Adw, GLib, Gtk, Pango

from ..models import Game, Session, format_clock, format_duration, format_timestamp
from ..service import secondary_title
from ..ymgal import (
    block_needs_fetch,
    fetch_ymgal_for_game,
    fetch_ymgal_for_gid,
)
from .collections import GameCollectionsDialog
from .edit_dialog import NoteEditorDialog, SessionEditDialog
from .markdown_view import MarkdownView
from .save_panel import SavePanel
from .widgets import (
    AdaptiveImage,
    CoverImage,
    ImageViewer,
    chip,
    file_texture,
    label,
    make_clickable,
    menu_button,
    open_folder,
    open_uri,
    run_async,
)

_BBCODE = re.compile(r"\[/?(?:b|i|u|s|spoiler|quote|code|center|raw)\]", re.IGNORECASE)
_URL_TAG = re.compile(r"\[url=(?:[^\]]*)\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_URL_BARE = re.compile(r"\[url\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_BRACKET_TAGS = re.compile(r"\[/[^\]]+\]")

_LENGTH_LABELS = {1: "短篇", 2: "短篇", 3: "中等", 4: "长篇", 5: "超长篇"}


def clean_description(text: str) -> str:
    if not text:
        return ""
    text = _URL_TAG.sub(r"\1", text)
    text = _URL_BARE.sub(r"\1", text)
    text = _BBCODE.sub("", text)
    text = _BRACKET_TAGS.sub("", text)
    text = text.replace("\r\n", "\n").strip()
    return text


class GameDetailPage(Adw.NavigationPage):
    def __init__(self, app, game_id: int) -> None:
        super().__init__(title="游戏详情", tag=f"game-{game_id}")
        self.app = app
        self.game_id = game_id
        self._game: Game | None = None
        self._stats: dict = {}
        self._sessions: list[Session] = []
        self._description_expanded = False
        self._sessions_expanded = False
        self._timer_label: Gtk.Label | None = None
        self._play_button: Gtk.Button | None = None
        self._stop_button: Gtk.Button | None = None
        self._fav_button: Gtk.ToggleButton | None = None
        self._done_button: Gtk.ToggleButton | None = None
        self._ymgal_loading = False
        self._motion_level = app.motion_level()
        self._hero_bg: CoverImage | None = None
        self._wide_layout = self._compute_wide_layout()
        self._resize_source: int | None = None
        self._save_panel = SavePanel(
            app,
            game_id,
            panel_factory=self._panel,
            header_factory=self._panel_header,
            on_changed=self._on_saves_changed,
            is_alive=self._saves_alive,
        )
        self.connect("map", self._on_page_map)

        # ---- header -------------------------------------------------------
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self._fav_button = Gtk.ToggleButton()
        self._fav_button.set_icon_name("starred-symbolic")
        self._fav_button.set_tooltip_text("收藏 / 取消收藏")
        self._fav_button.add_css_class("flat")
        self._fav_button.connect("toggled", self._on_favorite_toggled)
        header.pack_end(self._fav_button)

        self._done_button = Gtk.ToggleButton()
        self._done_button.set_icon_name("object-select-symbolic")
        self._done_button.set_tooltip_text("标记为已通关")
        self._done_button.add_css_class("flat")
        self._done_button.connect("toggled", self._on_completed_toggled)
        header.pack_end(self._done_button)

        header.pack_end(
            menu_button(
                "open-menu-symbolic",
                "更多操作",
                [
                    ("重新定位可执行文件", "document-open-symbolic", lambda: self.app.window.relocate_game(self._game)),
                    ("编辑信息", "document-edit-symbolic", lambda: self.app.window.show_edit_dialog(self._game)),
                    ("编辑备注", "accessories-text-editor-symbolic", lambda: self._open_note_dialog()),
                    ("管理合集", "folder-symbolic", lambda: self._open_collections_dialog()),
                    ("编辑游玩时长", "document-edit-symbolic", lambda: self.app.window.show_playtime_dialog(self._game)),
                    ("切换通关状态", "object-select-symbolic", lambda: self.app.window.toggle_completed(self._game)),
                    ("搜索月幕角色", "edit-find-symbolic", lambda: self._open_ymgal_dialog()),
                    ("刷新月幕角色", "view-refresh-symbolic", lambda: self._start_ymgal_fetch(force=True, announce="正在刷新月幕角色…")),
                    ("重新匹配 VNDB", "edit-find-symbolic", lambda: self.app.window.show_rematch_dialog(self._game)),
                    ("打开游戏文件夹", "folder-open-symbolic", lambda: self.app.window.open_game_folder(self._game)),
                    ("移除游戏", "user-trash-symbolic", lambda: self.app.window.confirm_remove(self._game), "destructive"),
                ],
                css_classes=(),
            )
        )
        toolbar.add_top_bar(header)

        # ---- scrolling body ----------------------------------------------
        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._body.set_margin_top(22)
        self._body.set_margin_bottom(36)
        self._body.set_margin_start(28)
        self._body.set_margin_end(28)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1460)
        clamp.set_tightening_threshold(1120)
        clamp.set_child(self._body)

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_vexpand(True)
        self._scroller.set_child(clamp)

        toolbar.set_content(self._scroller)
        self.set_child(toolbar)

        self.refresh()

    # ------------------------------------------------------------------
    # responsive layout helpers
    # ------------------------------------------------------------------
    def _compute_wide_layout(self) -> bool:
        width = 0
        window = getattr(self.app, "window", None)
        if window is not None:
            try:
                width = int(window.get_width() or 0)
            except Exception:
                width = 0
        if width <= 0:
            try:
                width = int(self.app.settings.get("window_width") or 1180)
            except Exception:
                width = 1180
        return width >= 1080

    def _on_page_map(self, *_args) -> None:
        if self._resize_source is None:
            self._resize_source = GLib.timeout_add(320, self._poll_layout_width)

    def _poll_layout_width(self) -> bool:
        if not self.get_mapped():
            self._resize_source = None
            return False
        wide = self._compute_wide_layout()
        if wide != self._wide_layout:
            self._wide_layout = wide
            self._rebuild_preserving_scroll()
        return True

    def _rebuild_preserving_scroll(self) -> None:
        adjustment = self._scroller.get_vadjustment()
        offset = adjustment.get_value() if adjustment is not None else 0.0
        self._rebuild()
        if offset > 0 and adjustment is not None:
            def restore() -> bool:
                if adjustment is not None:
                    adjustment.set_value(offset)
                return False

            GLib.timeout_add(60, restore)

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        game = self.app.library.get_game(self.game_id)
        if game is None:
            return
        self._game = game
        self._stats = self.app.library.game_stats(self.game_id)
        self._sessions = self.app.library.sessions_for(
            self.game_id, limit=1000 if self._sessions_expanded else 12
        )
        self.set_title(game.display_title)
        self._fav_button.handler_block_by_func(self._on_favorite_toggled)
        self._fav_button.set_active(bool(game.favorite))
        self._fav_button.handler_unblock_by_func(self._on_favorite_toggled)
        if self._done_button is not None:
            self._done_button.handler_block_by_func(self._on_completed_toggled)
            self._done_button.set_active(bool(game.completed))
            self._done_button.set_tooltip_text(
                "取消已通关标记" if game.completed else "标记为已通关"
            )
            self._done_button.handler_unblock_by_func(self._on_completed_toggled)
        self._rebuild()

    def refresh_soft(self) -> None:
        """Reload data and rebuild without jumping the scroll position."""
        game = self.app.library.get_game(self.game_id)
        if game is None:
            return
        self._game = game
        self._stats = self.app.library.game_stats(self.game_id)
        self._sessions = self.app.library.sessions_for(
            self.game_id,
            limit=1000 if self._sessions_expanded else 12,
        )
        self.set_title(game.display_title)
        self._rebuild_preserving_scroll()

    def _saves_alive(self) -> bool:
        return self.get_root() is not None

    def _on_saves_changed(self, message: str | None = None) -> None:
        if not self._saves_alive():
            return
        window = getattr(self.app, "window", None)
        if window is not None and hasattr(window, "on_save_panel_changed"):
            window.on_save_panel_changed(self.game_id, message=message)
            return
        if message and window is not None:
            window.toast(message)
        self.refresh_soft()

    def set_motion_level(self, level: str) -> None:
        self._motion_level = level if level in ("off", "subtle", "rich") else "off"
        if self._hero_bg is not None:
            self._hero_bg.set_drift_level(self._motion_level)

    def _clear(self) -> None:
        child = self._body.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self._body.remove(child)
            child = following
        self._timer_label = None
        self._play_button = None
        self._stop_button = None
        self._hero_bg = None

    def _rebuild(self) -> None:
        game = self._game
        if game is None:
            return
        self._clear()
        self._body.append(self._build_hero(game))

        main_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        main_col.set_hexpand(True)
        main_col.set_valign(Gtk.Align.START)
        side_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        side_col.set_valign(Gtk.Align.START)

        if self.app.settings.get("show_screenshots"):
            shots = self._build_screenshots(game)
            if shots is not None:
                main_col.append(shots)

        description = clean_description(game.meta.get("description") or "")
        if description:
            main_col.append(self._build_description(description))

        main_col.append(self._build_notes(game))
        main_col.append(self._build_saves(game))
        main_col.append(self._build_characters(game))

        brand = self._build_brand(game)
        if brand is not None:
            side_col.append(brand)
        tags = self._build_tags(game)
        if tags is not None:
            side_col.append(tags)
        side_col.append(self._build_collections(game))
        side_col.append(self._build_sessions())
        side_col.append(self._build_runtime_info(game))

        if self._wide_layout:
            grid = Gtk.Grid()
            grid.set_column_spacing(20)
            grid.set_column_homogeneous(False)
            grid.set_hexpand(True)
            side_col.set_size_request(356, -1)
            grid.attach(main_col, 0, 0, 1, 1)
            grid.attach(side_col, 1, 0, 1, 1)
            self._body.append(grid)
        else:
            self._body.append(main_col)
            self._body.append(side_col)

        self._maybe_fetch_ymgal()
        self.tick()

    # ------------------------------------------------------------------
    # shared panel builders
    # ------------------------------------------------------------------
    @staticmethod
    def _panel(tone: str = "pink") -> Gtk.Box:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        panel.add_css_class("detail-panel")
        panel.add_css_class(f"tone-{tone}")
        panel.set_hexpand(True)
        return panel

    @staticmethod
    def _panel_header(
        title: str,
        subtitle: str = "",
        actions: list[Gtk.Widget] | None = None,
        *,
        icon: str = "",
        tone: str = "pink",
    ) -> Gtk.Box:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        if icon:
            icon_box = Gtk.Box()
            icon_box.add_css_class("panel-icon")
            icon_box.add_css_class(f"panel-icon-{tone}")
            icon_box.set_valign(Gtk.Align.CENTER)
            icon_box.set_size_request(28, 28)
            icon_widget = Gtk.Image.new_from_icon_name(icon)
            icon_widget.set_pixel_size(15)
            icon_box.append(icon_widget)
            header.append(icon_box)
        else:
            accent = Gtk.Box()
            accent.add_css_class("panel-accent")
            accent.set_valign(Gtk.Align.CENTER)
            accent.set_size_request(4, 18)
            header.append(accent)
        header.append(label(title, "panel-title"))
        if subtitle:
            subtitle_label = label(subtitle, "small", "faint")
            subtitle_label.set_valign(Gtk.Align.CENTER)
            header.append(subtitle_label)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        for action in actions or []:
            header.append(action)
        return header

    # ------------------------------------------------------------------
    def _load_hero_background(self, game: Game, bg: CoverImage) -> None:
        path = game.cover_path or ""
        if not path and game.vndb_id:
            candidate = str(self.app.service.cover_path(game.vndb_id))
            if os.path.isfile(candidate):
                path = candidate
        if path:
            self._request_hero_blur(path, bg)
            return

        def deliver(tex) -> None:
            if tex is not None:
                self._request_hero_blur(
                    str(self.app.service.cover_path(game.vndb_id)), bg
                )

        self.app.ensure_cover(game.meta, deliver)

    def _request_hero_blur(self, path: str, bg: CoverImage) -> None:
        def deliver(tex) -> None:
            if tex is not None:
                bg.set_texture(tex)

        texture = self.app.cover_blur_texture(path, deliver)
        if texture is not None:
            bg.set_texture(texture)

    def _build_hero(self, game: Game) -> Gtk.Widget:
        # Gtk.Grid lets several children share one cell: the backdrop and
        # scrim fill the cell while the content drives its size, so the hero
        # always fits its content without manual height measuring.
        hero = Gtk.Grid()
        hero.add_css_class("hero")
        hero.set_hexpand(True)

        # Blurred cover bleed backdrop (Steam-style), with a readability scrim.
        bg = CoverImage(
            0,
            0,
            24,
            seed=game.vndb_id or game.exe_path,
            css_class="hero-bg",
        )
        bg.set_hexpand(True)
        bg.set_vexpand(True)
        bg.set_halign(Gtk.Align.FILL)
        bg.set_valign(Gtk.Align.FILL)
        bg.set_drift_level(self._motion_level)
        self._hero_bg = bg
        hero.attach(bg, 0, 0, 1, 1)
        if game.cover_path or game.vndb_id:
            self._load_hero_background(game, bg)
        else:
            hero.add_css_class("hero-plain")

        scrim = Gtk.Box()
        scrim.add_css_class("hero-scrim")
        scrim.set_hexpand(True)
        scrim.set_vexpand(True)
        scrim.set_halign(Gtk.Align.FILL)
        scrim.set_valign(Gtk.Align.FILL)
        hero.attach(scrim, 0, 0, 1, 1)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        content.add_css_class("hero-content")
        content.set_margin_top(22)
        content.set_margin_bottom(22)
        content.set_margin_start(24)
        content.set_margin_end(24)
        hero.attach(content, 0, 0, 1, 1)

        cover_width, cover_height = (210, 294) if self._wide_layout else (184, 258)
        cover = CoverImage(
            cover_width,
            cover_height,
            18,
            seed=game.vndb_id or game.exe_path,
            css_class="hero-cover",
        )
        cover.set_valign(Gtk.Align.START)
        texture = self.app.cover_texture(game.cover_path) if game.cover_path else None
        if texture is not None:
            cover.set_texture(texture)
        elif game.vndb_id:
            def deliver(tex) -> None:
                if tex is not None:
                    cover.set_texture(tex)

            self.app.ensure_cover(game.meta, deliver)

        glyph = Gtk.Label(label=(game.display_title or "?")[:1])
        glyph.add_css_class("title-xl")
        glyph.set_opacity(0.5)
        overlay = Gtk.Overlay()
        overlay.set_child(cover)
        if texture is None:
            glyph.set_halign(Gtk.Align.CENTER)
            glyph.set_valign(Gtk.Align.CENTER)
            overlay.add_overlay(glyph)
        make_clickable(
            overlay,
            lambda c=cover: self._show_image(c.get_texture(), game.display_title, "封面"),
            tooltip="点击查看大图",
        )
        content.append(overlay)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.START)

        title_label = label(game.display_title, "hero-title", wrap=True)
        title_label.set_max_width_chars(30 if self._wide_layout else 22)
        info.append(title_label)

        # secondary titles
        sub_parts: list[str] = []
        secondary = secondary_title(game.meta) if game.vndb_id else ""
        if secondary and secondary != game.display_title:
            sub_parts.append(secondary)
        if game.vndb_id:
            sub_parts.append(f"VNDB {game.vndb_id}")
        if sub_parts:
            sub_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            sub_label = label(" · ".join(sub_parts), "dim", wrap=True)
            sub_label.set_hexpand(True)
            sub_row.append(sub_label)
            info.append(sub_row)

        # chips
        chips_box = Adw.WrapBox()
        chips_box.set_child_spacing(6)
        chips_box.set_line_spacing(6)
        meta = game.meta
        has_chip = False
        if game.vndb_id:
            rating = meta.get("rating")
            if isinstance(rating, (int, float)):
                chips_box.append(chip(f"★ {rating:.1f}", "chip-rating", tooltip="VNDB 用户评分（满分 10）"))
                has_chip = True
            released = meta.get("released") or ""
            if released and released[0].isdigit():
                chips_box.append(chip(f"发售 {released}"))
                has_chip = True
            minutes = meta.get("length_minutes")
            if isinstance(minutes, int) and minutes > 0:
                hours = minutes / 60
                text = f"平均时长 {hours:.1f} 小时" if hours < 100 else f"平均时长 {hours:.0f} 小时"
                chips_box.append(chip(text))
                has_chip = True
        brand_primary, brand_original = self._brand_display(game)
        if brand_primary or brand_original:
            chips_box.append(chip(f"品牌 {brand_primary or brand_original}"))
            has_chip = True
        if game.completed:
            done_text = "✓ 已通关"
            if game.completed_at:
                done_text += f" {format_timestamp(game.completed_at, '%Y-%m-%d')}"
            chips_box.append(chip(done_text, "chip-ok", tooltip="已标记为通关的作品"))
            has_chip = True
        collections = self.app.library.collections_for_game(game.id)
        for collection in collections[:3]:
            chips_box.append(chip(f"合集 · {collection.name}", "chip-collection"))
            has_chip = True
        if len(collections) > 3:
            chips_box.append(chip(f"+{len(collections) - 3} 个合集", "chip-ghost"))
            has_chip = True
        if game.engine:
            chips_box.append(chip(f"引擎 {game.engine}"))
            has_chip = True
        if game.is_missing:
            chips_box.append(chip("⚠ 路径失效", "chip-warn"))
            has_chip = True
        if not game.vndb_id:
            chips_box.append(chip("未匹配 VNDB", "chip-warn"))
            has_chip = True
        if has_chip:
            info.append(chips_box)

        # actions
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_margin_top(4)
        play = Gtk.Button()
        play.add_css_class("suggested-action")
        play.add_css_class("play-button")
        play_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        play_content.append(Gtk.Image.new_from_icon_name("media-playback-start-symbolic"))
        play_content.append(Gtk.Label(label="开始游戏"))
        play.set_child(play_content)
        play.connect("clicked", lambda _b: self.app.window.play_game(self._game))
        actions.append(play)
        self._play_button = play

        stop = Gtk.Button()
        stop.add_css_class("destructive-action")
        stop.add_css_class("pill")
        stop.add_css_class("stop-button")
        stop.set_tooltip_text("结束游戏进程并记录本次时长")
        stop_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        stop_content.append(Gtk.Image.new_from_icon_name("media-playback-stop-symbolic"))
        stop_content.append(Gtk.Label(label="停止"))
        stop.set_child(stop_content)
        stop.connect("clicked", lambda _b: self.app.window.stop_game(self._game))
        actions.append(stop)
        self._stop_button = stop

        timer = label("", "timer")
        timer.set_valign(Gtk.Align.CENTER)
        timer.set_margin_start(4)
        actions.append(timer)
        self._timer_label = timer
        info.append(actions)

        stats = self._stats
        if not self._wide_layout:
            info.append(self._build_compact_stats(stats))

        if game.is_missing:
            info.append(self._build_missing_warning(game))

        # preflight warnings
        warnings = self.app.launcher.preflight(game)
        if game.is_missing:
            warnings = [w for w in warnings if "可执行文件" not in w]
        if warnings:
            warn = label("⚠ " + "；".join(warnings), "warning-label", "small", wrap=True)
            info.append(warn)

        if not game.vndb_id:
            match_button = Gtk.Button(label="匹配 VNDB 资料")
            match_button.add_css_class("flat")
            match_button.set_halign(Gtk.Align.START)
            match_button.connect("clicked", lambda _b: self.app.window.show_rematch_dialog(self._game))
            info.append(match_button)

        content.append(info)
        if self._wide_layout:
            content.append(self._build_hero_stats(stats))
        return hero

    def _build_missing_warning(self, game: Game) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.add_css_class("missing-warning")
        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_valign(Gtk.Align.CENTER)
        box.append(icon)
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_hexpand(True)
        text_box.append(label("可执行文件不存在", "warning-label", wrap=True))
        text_box.append(
            label(
                game.exe_path or "（未配置路径）",
                "tiny",
                "dim",
                wrap=True,
                selectable=True,
            )
        )
        box.append(text_box)
        relocate = Gtk.Button(label="重新定位")
        relocate.add_css_class("pill")
        relocate.set_valign(Gtk.Align.CENTER)
        relocate.connect(
            "clicked", lambda _b: self.app.window.relocate_game(self._game)
        )
        box.append(relocate)
        return box

    def _build_compact_stats(self, stats: dict) -> Gtk.Widget:
        if stats["sessions"] or stats["seconds"] > 0:
            stat_bits = [f"累计 {format_duration(stats['seconds'])}"]
            if stats["sessions"]:
                stat_bits.append(f"{stats['sessions']} 次游玩")
            if stats["last"]:
                stat_bits.append(f"上次 {format_timestamp(stats['last'], '%Y-%m-%d %H:%M')}")
        else:
            stat_bits = ["尚未游玩"]
        stats_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        stats_label = label(" · ".join(stat_bits), "small", "dim")
        stats_label.set_valign(Gtk.Align.CENTER)
        stats_row.append(stats_label)
        edit_time = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        edit_time.set_tooltip_text("编辑累计游玩时长")
        edit_time.add_css_class("flat")
        edit_time.set_valign(Gtk.Align.CENTER)
        edit_time.connect("clicked", lambda _b: self.app.window.show_playtime_dialog(self._game))
        stats_row.append(edit_time)
        return stats_row

    def _build_hero_stats(self, stats: dict) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.add_css_class("hero-stats")
        panel.set_size_request(258, -1)
        panel.set_valign(Gtk.Align.FILL)

        panel.append(label("游玩概览", "hero-eyebrow"))

        primary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        primary.add_css_class("hero-stat-tile")
        primary.add_css_class("hero-stat-primary")
        primary.append(label("累计时长", "hero-stat-label"))
        seconds = stats["seconds"]
        primary.append(
            label(
                format_duration(seconds) if seconds > 0 else "尚未游玩",
                "hero-stat-value",
                wrap=True,
            )
        )
        panel.append(primary)

        grid = Gtk.Grid()
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        grid.set_column_homogeneous(True)
        grid.set_hexpand(True)

        count_tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        count_tile.add_css_class("hero-stat-tile")
        count_tile.set_hexpand(True)
        count_tile.append(label("游玩次数", "hero-stat-label"))
        count_tile.append(
            label(
                f"{stats['sessions']} 次" if stats["sessions"] else "—",
                "hero-stat-value",
            )
        )
        grid.attach(count_tile, 0, 0, 1, 1)

        last_tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        last_tile.add_css_class("hero-stat-tile")
        last_tile.set_hexpand(True)
        last_tile.append(label("最近游玩", "hero-stat-label"))
        last_value = label(
            format_timestamp(stats["last"], "%Y-%m-%d") if stats["last"] else "—",
            "hero-stat-value",
        )
        if stats["last"]:
            last_value.set_tooltip_text(
                format_timestamp(stats["last"], "%Y-%m-%d %H:%M")
            )
        last_tile.append(last_value)
        grid.attach(last_tile, 1, 0, 1, 1)

        first_tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        first_tile.add_css_class("hero-stat-tile")
        first_tile.set_hexpand(True)
        first_tile.append(label("首次游玩", "hero-stat-label"))
        first_value = label(
            format_timestamp(stats["first"], "%Y-%m-%d") if stats["first"] else "—",
            "hero-stat-value",
        )
        if stats["first"]:
            first_value.set_tooltip_text(
                format_timestamp(stats["first"], "%Y-%m-%d %H:%M")
            )
        first_tile.append(first_value)
        grid.attach(first_tile, 0, 1, 1, 1)

        avg_tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        avg_tile.add_css_class("hero-stat-tile")
        avg_tile.set_hexpand(True)
        avg_tile.append(label("平均每次", "hero-stat-label"))
        if stats["sessions"] and seconds > 0:
            per_session = seconds / stats["sessions"]
            if per_session >= 3600:
                avg_text = f"{per_session / 3600:.1f} 小时"
            else:
                avg_text = f"{max(1, round(per_session / 60))} 分钟"
        else:
            avg_text = "—"
        avg_tile.append(label(avg_text, "hero-stat-value"))
        grid.attach(avg_tile, 1, 1, 1, 1)
        panel.append(grid)

        edit_button = Gtk.Button(label="编辑游玩时长")
        edit_button.add_css_class("flat")
        edit_button.set_halign(Gtk.Align.START)
        edit_button.connect(
            "clicked", lambda _b: self.app.window.show_playtime_dialog(self._game)
        )
        panel.append(edit_button)
        return panel

    # ------------------------------------------------------------------
    def _build_screenshots(self, game: Game) -> Gtk.Widget | None:
        shots = [s for s in (game.meta.get("screenshots") or []) if isinstance(s, dict) and s.get("url")]
        if not shots:
            return None
        allow_suggestive = bool(self.app.settings.get("allow_suggestive"))
        if not allow_suggestive:
            shots = [s for s in shots if (s.get("sexual") or 0) <= 0.8]
        if not shots:
            return None
        # spread the selection: take up to 8 evenly spaced screenshots
        if len(shots) > 8:
            step = len(shots) / 8.0
            shots = [shots[int(i * step)] for i in range(8)]

        panel = self._panel("pink")
        panel.append(
            self._panel_header(
                "画面预览",
                f"{len(shots)} 张截图",
                icon="image-x-generic-symbolic",
                tone="pink",
            )
        )

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_min_content_height(162)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_margin_bottom(8)
        for shot in shots:
            view = CoverImage(276, 155, 12, seed=None, css_class="screenshot")
            holder = Gtk.Box()
            holder.set_valign(Gtk.Align.CENTER)
            holder.append(view)
            make_clickable(
                holder,
                lambda v=view: self._show_image(v.get_texture(), game.display_title, "画面预览"),
                tooltip="点击放大",
            )
            row.append(holder)

            def make_deliver(target: CoverImage):
                def deliver(tex) -> None:
                    if tex is not None:
                        target.set_texture(tex)

                return deliver

            self.app.ensure_image(shot.get("url") or "", make_deliver(view))
        scroller.set_child(row)
        panel.append(scroller)
        return panel

    def _build_description(self, description: str) -> Gtk.Widget:
        panel = self._panel("peach")
        panel.append(
            self._panel_header(
                "简介",
                icon="text-x-generic-symbolic",
                tone="peach",
            )
        )
        desc = label(description, "detail-description", wrap=True, selectable=True)
        desc.set_lines(7)
        desc.set_ellipsize(Pango.EllipsizeMode.END)
        if self._description_expanded:
            desc.set_lines(-1)
            desc.set_ellipsize(Pango.EllipsizeMode.NONE)
        panel.append(desc)

        long_enough = len(description) > 380 or description.count("\n") > 5
        if long_enough:
            toggle = Gtk.Button(label="收起" if self._description_expanded else "展开全部")
            toggle.add_css_class("flat")
            toggle.set_halign(Gtk.Align.START)
            toggle.connect("clicked", self._on_toggle_description)
            panel.append(toggle)
        return panel

    def _on_toggle_description(self, _button) -> None:
        self._description_expanded = not self._description_expanded
        self._rebuild_preserving_scroll()

    def _build_saves(self, game: Game) -> Gtk.Widget:
        return self._save_panel.build(game)

    def _build_notes(self, game: Game) -> Gtk.Widget:
        panel = self._panel("peach")
        edit = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        edit.set_tooltip_text("编辑备注")
        edit.add_css_class("flat")
        edit.set_valign(Gtk.Align.CENTER)
        edit.connect("clicked", lambda _b: self._open_note_dialog())
        panel.append(
            self._panel_header(
                "备注",
                "Markdown",
                [edit],
                icon="accessories-text-editor-symbolic",
                tone="peach",
            )
        )
        notes = (game.notes or "").strip()
        if notes:
            panel.append(MarkdownView(notes))
        else:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            empty = label(
                "还没有备注。可以记录感想、避雷点、补丁版本等，支持 Markdown。",
                "small",
                "faint",
                wrap=True,
            )
            empty.set_hexpand(True)
            row.append(empty)
            add = Gtk.Button(label="写备注")
            add.set_valign(Gtk.Align.CENTER)
            add.connect("clicked", lambda _b: self._open_note_dialog())
            row.append(add)
            panel.append(row)
        return panel

    def _open_note_dialog(self) -> None:
        if self._game is None:
            return
        fresh = self.app.library.get_game(self.game_id)
        if fresh is None:
            return
        NoteEditorDialog(self.app, fresh).present(self.app.window)

    def _open_collections_dialog(self) -> None:
        if self._game is None:
            return
        fresh = self.app.library.get_game(self.game_id)
        if fresh is None:
            return
        GameCollectionsDialog(self.app, fresh).present(self.app.window)

    def _show_image(self, texture, title: str = "", subtitle: str = "") -> None:
        if texture is None:
            return
        ImageViewer(texture, title=title or "图片预览", subtitle=subtitle).present(self.app.window)

    def _build_tags(self, game: Game) -> Gtk.Widget | None:
        raw_tags = [t for t in (game.meta.get("tags") or []) if isinstance(t, dict) and t.get("name")]
        if not raw_tags:
            return None
        raw_tags.sort(key=lambda t: (t.get("rating") or 0), reverse=True)
        chosen = raw_tags[:16]
        panel = self._panel("mint")
        panel.append(
            self._panel_header(
                "标签",
                f"{len(chosen)} 个",
                icon="tag-symbolic",
                tone="mint",
            )
        )
        wrap = Adw.WrapBox()
        wrap.set_child_spacing(6)
        wrap.set_line_spacing(6)
        for index, tag in enumerate(chosen):
            wrap.append(chip(tag["name"], f"tag-chip tag-chip-{index % 4}"))
        panel.append(wrap)
        return panel

    # ------------------------------------------------------------------
    # YMGalgame characters
    # ------------------------------------------------------------------
    @staticmethod
    def _ymgal_block(game: Game | None) -> dict | None:
        if game is None:
            return None
        block = game.meta.get("ymgal")
        return block if isinstance(block, dict) else None

    @staticmethod
    def _ymgal_organization(game: Game | None) -> dict:
        block = GameDetailPage._ymgal_block(game)
        if not isinstance(block, dict):
            return {}
        organization = block.get("organization")
        return organization if isinstance(organization, dict) else {}

    def _brand_display(self, game: Game) -> tuple[str, str]:
        """Return (display name, original name) for the brand/developer."""
        organization = self._ymgal_organization(game)
        primary = str(organization.get("chineseName") or "").strip()
        original = str(organization.get("name") or "").strip()
        if primary or original:
            return primary or original, original
        devs = [d for d in (game.meta.get("developers") or []) if isinstance(d, dict)]
        if devs:
            name = str(devs[0].get("name") or "").strip()
            orig = str(devs[0].get("original") or "").strip()
            return orig or name, orig or name
        return "", ""

    def _build_brand(self, game: Game) -> Gtk.Widget | None:
        organization = self._ymgal_organization(game)
        primary = str(organization.get("chineseName") or "").strip()
        original = str(organization.get("name") or "").strip()
        display_name = primary or original
        image_url = str(organization.get("image") or "").strip()
        url = str(organization.get("url") or "").strip()
        if not (display_name or original or image_url):
            return None

        panel = self._panel("pink")
        actions: list[Gtk.Widget] = []
        if url:
            link_btn = Gtk.Button.new_from_icon_name("go-next-symbolic")
            link_btn.set_tooltip_text("在月幕 Galgame 查看品牌")
            link_btn.add_css_class("flat")
            link_btn.set_valign(Gtk.Align.CENTER)
            link_btn.connect("clicked", lambda _b, target=url: open_uri(target))
            actions.append(link_btn)
        panel.append(
            self._panel_header(
                "品牌",
                "月幕 Galgame" if image_url else "",
                actions,
                icon="starred-symbolic",
                tone="pink",
            )
        )

        if image_url:
            logo = AdaptiveImage(
                max_width=300,
                max_height=180,
                radius=14,
                seed=original or display_name,
                placeholder_width=240,
                placeholder_height=120,
                css_class="brand-image",
            )
            frame = Gtk.Box()
            frame.add_css_class("brand-logo-frame")
            frame.set_halign(Gtk.Align.CENTER)
            frame.set_valign(Gtk.Align.CENTER)
            overlay = Gtk.Overlay()
            overlay.set_child(logo)
            glyph = Gtk.Label(label=(original or display_name)[:1])
            glyph.add_css_class("title-xl")
            glyph.set_opacity(0.45)
            glyph.set_halign(Gtk.Align.CENTER)
            glyph.set_valign(Gtk.Align.CENTER)
            overlay.add_overlay(glyph)

            def deliver(texture, target=logo, placeholder=glyph) -> None:
                if texture is not None:
                    target.set_texture(texture)
                    placeholder.set_visible(False)
                else:
                    target.set_texture(None)

            self.app.ensure_image(image_url, deliver)
            make_clickable(
                overlay,
                lambda t=logo, n=original or display_name: self._show_image(
                    t.get_texture(), n, "月幕 Galgame 品牌"
                ),
                tooltip="点击查看品牌大图",
            )
            frame.append(overlay)
            panel.append(frame)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_halign(Gtk.Align.CENTER)
        if display_name:
            name_label = label(display_name, "brand-name", wrap=True, selectable=True)
            name_label.set_halign(Gtk.Align.CENTER)
            text_box.append(name_label)
        if original and original != display_name:
            original_label = label(original, "small", "dim", wrap=True, selectable=True)
            original_label.set_halign(Gtk.Align.CENTER)
            text_box.append(original_label)
        panel.append(text_box)
        return panel

    def _maybe_fetch_ymgal(self) -> None:
        if self._game is None or self._ymgal_loading:
            return
        if block_needs_fetch(self._ymgal_block(self._game)):
            self._start_ymgal_fetch(force=False, rebuild=False)

    def _start_ymgal_fetch(
        self,
        force: bool = False,
        gid: str | None = None,
        announce: str = "",
        rebuild: bool = True,
    ) -> None:
        if self._game is None or self._ymgal_loading:
            return
        game_snapshot = self._game
        game_id = self.game_id
        self._ymgal_loading = True
        if announce and self.app.window is not None:
            self.app.window.toast(announce)
        if rebuild:
            self._rebuild()

        def work():
            if gid:
                return fetch_ymgal_for_gid(
                    self.app.ymgal,
                    gid,
                    title_hint=game_snapshot.display_title,
                    force=force,
                )
            return fetch_ymgal_for_game(self.app.ymgal, game_snapshot, force=force)

        def save_block(result: dict) -> Game | None:
            fresh = self.app.library.get_game(game_id)
            if fresh is None:
                return None
            meta = dict(fresh.meta)
            meta["ymgal"] = result
            self.app.library.update_game(
                game_id, meta_json=json.dumps(meta, ensure_ascii=False)
            )
            return self.app.library.get_game(game_id)

        def done(result: dict) -> None:
            self._ymgal_loading = False
            fresh = save_block(result)
            if fresh is not None:
                self._game = fresh
            if self.app.window is not None and isinstance(result, dict):
                error = result.get("error") or ""
                if error:
                    self.app.window.toast(f"月幕角色资料：{error}", 5)
                elif announce:
                    count = len(result.get("characters") or [])
                    self.app.window.toast(f"月幕角色资料已更新（{count} 位角色）")
            if self.get_root() is not None:
                self.refresh()

        def failed(exc: BaseException) -> None:
            self._ymgal_loading = False
            existing = self._ymgal_block(self.app.library.get_game(game_id))
            if not (isinstance(existing, dict) and existing.get("status") == "ok"):
                save_block(
                    {
                        "status": "error",
                        "gid": "",
                        "url": "",
                        "fetched_at": int(time.time()),
                        "error": str(exc),
                        "characters": [],
                    }
                )
            if self.app.window is not None:
                self.app.window.toast(f"月幕角色资料：{exc}", 5)
            if self.get_root() is not None:
                self.refresh()

        run_async(work, done, failed)

    def _open_ymgal_dialog(self) -> None:
        if self._game is None:
            return
        from .ymgal_dialog import YmgalMatchDialog

        YmgalMatchDialog(
            self.app,
            self._game,
            lambda gid: self._start_ymgal_fetch(
                force=True, gid=gid, announce="正在加载月幕角色资料…"
            ),
        ).present(self.app.window)

    def _build_characters(self, game: Game) -> Gtk.Widget:
        block = self._ymgal_block(game)
        characters = []
        if block and isinstance(block.get("characters"), list):
            characters = [c for c in block["characters"] if isinstance(c, dict)]

        panel = self._panel("lilac")
        if block and block.get("gid") and characters:
            source_text = f"月幕 Galgame · {len(characters)} 位角色"
        else:
            source_text = "月幕 Galgame"

        actions: list[Gtk.Widget] = []
        search_btn = Gtk.Button.new_from_icon_name("edit-find-symbolic")
        search_btn.set_tooltip_text("搜索 / 更换月幕匹配")
        search_btn.add_css_class("flat")
        search_btn.set_valign(Gtk.Align.CENTER)
        search_btn.connect("clicked", lambda _b: self._open_ymgal_dialog())
        actions.append(search_btn)

        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.set_tooltip_text("刷新月幕角色资料")
        refresh_btn.add_css_class("flat")
        refresh_btn.set_valign(Gtk.Align.CENTER)
        refresh_btn.set_sensitive(not self._ymgal_loading)
        refresh_btn.connect(
            "clicked",
            lambda _b: self._start_ymgal_fetch(
                force=True, announce="正在刷新月幕角色…"
            ),
        )
        actions.append(refresh_btn)

        if block and block.get("gid") and block.get("status") == "ok":
            link_btn = Gtk.Button.new_from_icon_name("go-next-symbolic")
            link_btn.set_tooltip_text("在月幕 Galgame 查看该游戏")
            link_btn.add_css_class("flat")
            link_btn.set_valign(Gtk.Align.CENTER)
            link_url = block.get("url") or f"https://www.ymgal.games/GA{block['gid']}"
            link_btn.connect("clicked", lambda _b, url=link_url: open_uri(url))
            actions.append(link_btn)

        panel.append(
            self._panel_header(
                "角色",
                source_text,
                actions,
                icon="system-users-symbolic",
                tone="lilac",
            )
        )

        if self._ymgal_loading and characters:
            busy_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            spinner = Adw.Spinner()
            spinner.set_size_request(14, 14)
            busy_row.append(spinner)
            busy_row.append(label("正在更新月幕角色资料…", "tiny", "faint"))
            panel.append(busy_row)
        elif isinstance(block, dict) and block.get("refresh_error"):
            warning = label(
                f"⚠ 刷新失败，当前显示的是缓存资料：{block.get('error') or ''}",
                "warning-label",
                "small",
                wrap=True,
            )
            panel.append(warning)

        if characters:
            columns = 3 if self._wide_layout else 2
            grid = Gtk.Grid()
            grid.set_column_spacing(12)
            grid.set_row_spacing(12)
            grid.set_column_homogeneous(True)
            for index, character in enumerate(characters):
                card = self._build_character_card(character)
                grid.attach(card, index % columns, index // columns, 1, 1)
            panel.append(grid)
            return panel

        if self._ymgal_loading or block_needs_fetch(block):
            loading_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            spinner = Adw.Spinner()
            spinner.set_size_request(16, 16)
            loading_row.append(spinner)
            loading_row.append(
                label("正在从月幕 Galgame 加载角色资料…", "small", "dim")
            )
            panel.append(loading_row)
            return panel

        if isinstance(block, dict) and block.get("status") == "not_found":
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.append(
                label(
                    "月幕 Galgame 暂未收录或未匹配到这款游戏，可以手动搜索对应条目。",
                    "small",
                    "dim",
                    wrap=True,
                )
            )
            row.get_first_child().set_hexpand(True)
            search = Gtk.Button(label="搜索月幕")
            search.set_valign(Gtk.Align.CENTER)
            search.connect("clicked", lambda _b: self._open_ymgal_dialog())
            row.append(search)
            panel.append(row)
            return panel

        if isinstance(block, dict) and block.get("status") == "error":
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            error_label = label(
                f"月幕资料加载失败：{block.get('error') or '未知错误'}",
                "warning-label",
                "small",
                wrap=True,
            )
            error_label.set_hexpand(True)
            row.append(error_label)
            retry = Gtk.Button(label="重试")
            retry.set_valign(Gtk.Align.CENTER)
            retry.connect(
                "clicked",
                lambda _b: self._start_ymgal_fetch(
                    force=True, announce="正在重试月幕角色…"
                ),
            )
            row.append(retry)
            panel.append(row)
            return panel

        panel.append(label("月幕条目暂无角色资料。", "small", "faint"))
        return panel

    def _build_character_card(self, character: dict) -> Gtk.Widget:
        name = str(character.get("chineseName") or character.get("name") or "未知角色")
        original = str(character.get("name") or "")
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("character-card")
        card.set_hexpand(True)

        portrait = AdaptiveImage(
            max_width=220,
            max_height=280,
            radius=14,
            seed=str(character.get("cid") or name),
            css_class="character-image",
        )
        overlay = Gtk.Overlay()
        overlay.set_child(portrait)
        overlay.set_halign(Gtk.Align.START)
        overlay.set_valign(Gtk.Align.START)
        glyph = Gtk.Label(label=name[:1])
        glyph.add_css_class("title-xl")
        glyph.set_opacity(0.45)
        glyph.set_halign(Gtk.Align.CENTER)
        glyph.set_valign(Gtk.Align.CENTER)
        overlay.add_overlay(glyph)
        image_url = str(character.get("image") or "")
        if image_url:
            def deliver(texture, target=portrait, placeholder=glyph) -> None:
                if texture is not None:
                    target.set_texture(texture)
                    placeholder.set_visible(False)
                else:
                    target.set_texture(None)

            self.app.ensure_image(image_url, deliver)
        make_clickable(
            overlay,
            lambda p=portrait, n=name: self._show_image(
                p.get_texture(), n, "月幕 Galgame 角色"
            ),
            tooltip="点击查看角色大图",
        )
        card.append(overlay)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_box.set_hexpand(True)
        text_box.append(
            label(name, "character-name", wrap=True, selectable=True)
        )
        if original and original != name:
            text_box.append(label(original, "small", "dim", wrap=True, selectable=True))
        aliases = [
            str(alias)
            for alias in (character.get("aliases") or [])
            if isinstance(alias, str) and alias.strip() and alias not in (name, original)
        ]
        if aliases:
            alias_text = "别名：" + " / ".join(aliases[:4])
            alias_label = label(alias_text, "tiny", "faint", wrap=True, lines=1)
            alias_label.set_tooltip_text(alias_text)
            text_box.append(alias_label)

        chips = Adw.WrapBox()
        chips.set_child_spacing(6)
        chips.set_line_spacing(6)
        has_chip = False
        position = character.get("position") or 0
        if position == 1:
            chips.append(chip("主角", "chip-accent"))
            has_chip = True
        elif position == 2:
            chips.append(chip("配角", "chip-ghost"))
            has_chip = True
        cv_name = str(character.get("cvName") or "")
        if cv_name:
            chips.append(chip(f"CV {cv_name}"))
            has_chip = True
        gender = str(character.get("gender") or "")
        if gender in ("男", "女"):
            chips.append(chip(gender))
            has_chip = True
        birthday = str(character.get("birthday") or "")
        if birthday:
            chips.append(chip(f"生日 {birthday}"))
            has_chip = True
        if has_chip:
            text_box.append(chips)

        introduction = str(character.get("introduction") or "")
        if introduction:
            intro_label = label(
                introduction, "small", "character-intro", wrap=True
            )
            long_enough = len(introduction) > 180 or introduction.count("\n") >= 4
            if long_enough:
                intro_label.add_css_class("character-intro-toggle")
                intro_label.set_lines(5)
                intro_label.set_ellipsize(Pango.EllipsizeMode.END)
                state = {"expanded": False}

                def toggle_intro(lbl=intro_label, st=state) -> None:
                    st["expanded"] = not st["expanded"]
                    if st["expanded"]:
                        lbl.set_lines(-1)
                        lbl.set_ellipsize(Pango.EllipsizeMode.NONE)
                        lbl.set_tooltip_text("点击收起介绍")
                    else:
                        lbl.set_lines(5)
                        lbl.set_ellipsize(Pango.EllipsizeMode.END)
                        lbl.set_tooltip_text("点击展开介绍")

                make_clickable(intro_label, toggle_intro, tooltip="点击展开介绍")
            text_box.append(intro_label)
        else:
            text_box.append(label("暂无角色介绍", "small", "faint"))

        card.append(text_box)
        return card

    # ------------------------------------------------------------------
    def _build_collections(self, game: Game) -> Gtk.Widget:
        panel = self._panel("pink")
        manage = Gtk.Button(label="管理")
        manage.add_css_class("flat")
        manage.set_valign(Gtk.Align.CENTER)
        manage.connect("clicked", lambda _b: self._open_collections_dialog())
        panel.append(
            self._panel_header(
                "合集",
                icon="folder-symbolic",
                tone="pink",
                actions=[manage],
            )
        )
        collections = self.app.library.collections_for_game(game.id)
        if not collections:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hint = label(
                "还没有加入任何合集。创建一个合集来整理游戏，例如「2026 通关」「剧情神作」「待补 CG」。",
                "small",
                "faint",
                wrap=True,
            )
            hint.set_hexpand(True)
            row.append(hint)
            add = Gtk.Button(label="加入合集")
            add.set_valign(Gtk.Align.CENTER)
            add.connect("clicked", lambda _b: self._open_collections_dialog())
            row.append(add)
            panel.append(row)
            return panel
        wrap = Adw.WrapBox()
        wrap.set_child_spacing(6)
        wrap.set_line_spacing(6)
        for index, collection in enumerate(collections):
            wrap.append(
                chip(collection.name, f"tag-chip tag-chip-{index % 4}", "chip-collection")
            )
        panel.append(wrap)
        return panel

    # ------------------------------------------------------------------
    def _build_sessions(self) -> Gtk.Widget:
        panel = self._panel("peach")
        total_sessions = int(self._stats.get("sessions") or len(self._sessions))
        subtitle = f"{total_sessions} 条" if self._sessions else ""
        add_button = Gtk.Button.new_from_icon_name("list-add-symbolic")
        add_button.set_tooltip_text("添加游玩记录")
        add_button.add_css_class("flat")
        add_button.set_valign(Gtk.Align.CENTER)
        add_button.connect("clicked", lambda _b: self._open_session_add_dialog())
        panel.append(
            self._panel_header(
                "游玩记录",
                subtitle,
                [add_button],
                icon="document-open-recent-symbolic",
                tone="peach",
            )
        )
        if not self._sessions:
            panel.append(
                label(
                    "还没有游玩记录。点击「开始游戏」后会自动记录在这里，"
                    "也可以点击右上角 + 手动添加。",
                    "small",
                    "faint",
                    wrap=True,
                )
            )
            return panel

        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for session in self._sessions:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("detail-session-row")
            dot = Gtk.Box()
            dot.add_css_class("session-dot")
            if session.source == "potatovn":
                dot.add_css_class("session-dot-imported")
            elif session.source == "manual":
                dot.add_css_class("session-dot-manual")
            dot.set_valign(Gtk.Align.CENTER)
            dot.set_size_request(9, 9)
            row.append(dot)

            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            if session.source == "potatovn":
                title_text = (
                    f"{format_timestamp(session.started_at, '%Y-%m-%d')} · PotatoVN 日汇总"
                )
                sub_text = "导入的每日游玩时长"
            else:
                title_text = format_timestamp(session.started_at, "%Y-%m-%d %H:%M")
                start = format_timestamp(session.started_at, "%H:%M")
                end = format_timestamp(session.ended_at, "%H:%M") if session.ended_at else "—"
                sub_text = f"{start} → {end}"
                if session.source == "manual":
                    sub_text += " · 手动添加"
            text.append(label(title_text, "session-title", wrap=True))
            text.append(label(sub_text, "tiny", "faint"))
            if session.note:
                note_label = label(
                    f"备注：{session.note}", "session-note", wrap=True, selectable=True
                )
                text.append(note_label)
            row.append(text)

            duration = label(format_duration(session.duration), "session-duration")
            duration.set_valign(Gtk.Align.CENTER)
            row.append(duration)
            edit_button = Gtk.Button.new_from_icon_name("document-edit-symbolic")
            edit_button.set_tooltip_text("编辑游玩时间、时长与备注")
            edit_button.add_css_class("flat")
            edit_button.set_valign(Gtk.Align.CENTER)
            edit_button.connect(
                "clicked",
                lambda _b, item=session: self._open_session_edit_dialog(item),
            )
            row.append(edit_button)
            delete_button = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            delete_button.set_tooltip_text("删除这条游玩记录")
            delete_button.add_css_class("flat")
            delete_button.add_css_class("session-delete")
            delete_button.set_valign(Gtk.Align.CENTER)
            delete_button.connect(
                "clicked",
                lambda _b, item=session: self._confirm_delete_session(item),
            )
            row.append(delete_button)
            list_box.append(row)
        panel.append(list_box)
        total = int(self._stats.get("sessions") or len(self._sessions))
        if total > 12:
            toggle = Gtk.Button(
                label="收起记录" if self._sessions_expanded else f"显示全部 {total} 条记录"
            )
            toggle.add_css_class("flat")
            toggle.set_halign(Gtk.Align.START)
            toggle.connect("clicked", self._on_toggle_sessions)
            panel.append(toggle)
        return panel

    def _open_session_add_dialog(self) -> None:
        if self._game is None:
            return
        fresh = self.app.library.get_game(self.game_id)
        if fresh is None:
            return
        SessionEditDialog(self.app, fresh).present(self.app.window)

    def _open_session_edit_dialog(self, session: Session) -> None:
        if self._game is None:
            return
        fresh_game = self.app.library.get_game(self.game_id)
        fresh_session = self.app.library.get_session(session.id)
        if fresh_game is None or fresh_session is None:
            return
        SessionEditDialog(self.app, fresh_game, fresh_session).present(self.app.window)

    def _confirm_delete_session(self, session: Session) -> None:
        dialog = Adw.AlertDialog()
        dialog.set_heading("删除这条游玩记录？")
        if session.source == "potatovn":
            when = format_timestamp(session.started_at, "%Y-%m-%d") + "（PotatoVN 日汇总）"
        else:
            when = format_timestamp(session.started_at, "%Y-%m-%d %H:%M")
        dialog.set_body(
            f"{when} · {format_duration(session.duration)}\n"
            "删除后该游戏的累计游玩时长会相应减少，且无法恢复。"
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("delete", "删除")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(dlg, response) -> None:
            if response != "delete":
                return
            if self.app.library.delete_session(session.id):
                self.app.window.on_game_changed(
                    self.game_id, message="已删除游玩记录"
                )

        dialog.connect("response", on_response)
        dialog.present(self.app.window)

    def _on_toggle_sessions(self, _button) -> None:
        self._sessions_expanded = not self._sessions_expanded
        self._rebuild_preserving_scroll()

    def _detail_info_row(
        self,
        name: str,
        value: str,
        *,
        mono: bool = False,
        suffix: Gtk.Widget | None = None,
    ) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("detail-info-row")
        key = label(name, "detail-info-key")
        key.set_size_request(92, -1)
        key.set_valign(Gtk.Align.START)
        row.append(key)
        classes = ["detail-info-value", "mono"] if mono else ["detail-info-value"]
        val = label(value, *classes, wrap=True, selectable=True)
        val.set_hexpand(True)
        val.set_max_width_chars(34)
        row.append(val)
        if suffix is not None:
            suffix.set_valign(Gtk.Align.CENTER)
            row.append(suffix)
        return row

    def _build_runtime_info(self, game: Game) -> Gtk.Widget:
        panel = self._panel("mint")
        edit = Gtk.Button(label="编辑")
        edit.add_css_class("flat")
        edit.set_valign(Gtk.Align.CENTER)
        edit.connect("clicked", lambda _b: self.app.window.show_edit_dialog(self._game))
        panel.append(
            self._panel_header(
                "文件与启动设置",
                actions=[edit],
                icon="applications-system-symbolic",
                tone="mint",
            )
        )

        folder_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        folder_button.set_tooltip_text("打开所在文件夹")
        folder_button.add_css_class("flat")
        folder_button.set_valign(Gtk.Align.CENTER)
        folder_button.connect(
            "clicked",
            lambda _b: open_folder(game.work_dir or str(game.exe_path.rsplit("/", 1)[0])),
        )
        exe_suffix = folder_button
        if game.is_missing:
            relocate_button = Gtk.Button.new_from_icon_name("document-open-symbolic")
            relocate_button.set_tooltip_text("重新定位可执行文件")
            relocate_button.add_css_class("flat")
            relocate_button.set_valign(Gtk.Align.CENTER)
            relocate_button.connect(
                "clicked", lambda _b: self.app.window.relocate_game(self._game)
            )
            exe_suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            exe_suffix.append(relocate_button)
            exe_suffix.append(folder_button)
        panel.append(
            self._detail_info_row(
                "可执行文件", game.exe_path, mono=True, suffix=exe_suffix
            )
        )

        mode_text = "wine start /unix game.exe" if game.launch_mode == "start" else "wine game.exe"
        rows: list[tuple[str, str]] = [("启动方式", mode_text)]
        if game.args:
            rows.append(("启动参数", game.args))
        wine = self.app.launcher.wine_binary(game)
        rows.append(("Wine 可执行文件", game.wine_binary.strip() or f"{wine}（默认）"))
        prefix = self.app.launcher.wine_prefix(game)
        rows.append(("Wine 前缀", prefix or "使用 Wine 默认前缀"))
        rows.append(("语言环境", game.locale or "继承系统设置"))
        if game.engine:
            rows.append(("引擎", game.engine))
        rows.append(("添加时间", format_timestamp(game.added_at, "%Y-%m-%d %H:%M")))
        for name, value in rows:
            panel.append(self._detail_info_row(name, value))

        if game.vndb_id:
            open_button = Gtk.Button.new_from_icon_name("go-next-symbolic")
            open_button.set_tooltip_text("在浏览器中打开")
            open_button.add_css_class("flat")
            open_button.set_valign(Gtk.Align.CENTER)
            open_button.connect("clicked", lambda _b, url=game.vndb_url: open_uri(url))
            panel.append(
                self._detail_info_row(
                    "VNDB 页面", game.vndb_url, suffix=open_button
                )
            )

        ymgal_block = self._ymgal_block(game)
        if (
            isinstance(ymgal_block, dict)
            and ymgal_block.get("gid")
            and ymgal_block.get("status") == "ok"
        ):
            ymgal_url = ymgal_block.get("url") or (
                f"https://www.ymgal.games/GA{ymgal_block['gid']}"
            )
            open_button = Gtk.Button.new_from_icon_name("go-next-symbolic")
            open_button.set_tooltip_text("在浏览器中打开")
            open_button.add_css_class("flat")
            open_button.set_valign(Gtk.Align.CENTER)
            open_button.connect("clicked", lambda _b, url=ymgal_url: open_uri(url))
            panel.append(
                self._detail_info_row(
                    "月幕 Galgame 页面", ymgal_url, suffix=open_button
                )
            )

        return panel

    # ------------------------------------------------------------------
    def _on_favorite_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._game is None:
            return
        self.app.library.update_game(self.game_id, favorite=1 if button.get_active() else 0)
        self.app.window.on_game_changed(self.game_id)

    def _on_completed_toggled(self, button: Gtk.ToggleButton) -> None:
        if self._game is None:
            return
        self.app.window.set_completed(self.game_id, button.get_active())

    def tick(self) -> None:
        if self._game is None or self._timer_label is None:
            return
        running = self.app.launcher.is_running(self.game_id)
        if self._timer_label is not None:
            self._timer_label.set_visible(running)
            if running:
                state = self.app.launcher.focus_state(self.game_id)
                if state == "unfocused":
                    self._timer_label.set_label("○ 窗口未聚焦 · 暂停计时")
                    self._timer_label.set_tooltip_text(
                        "当前计时方式为「仅游戏窗口获得焦点时计时」，切回游戏窗口后继续累计"
                    )
                else:
                    self._timer_label.set_label(
                        f"● 游玩中 {format_clock(self.app.launcher.elapsed(self.game_id))}"
                    )
                    if state == "fallback":
                        self._timer_label.set_tooltip_text(
                            "当前桌面环境无法检测窗口焦点，已回退为原始进程计时"
                        )
                    else:
                        self._timer_label.set_tooltip_text("")
        if self._stop_button is not None:
            self._stop_button.set_visible(running)
        if self._play_button is not None:
            self._play_button.set_sensitive(not running)
