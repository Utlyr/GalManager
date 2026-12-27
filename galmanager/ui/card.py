"""Cover card used in the library grid."""

from __future__ import annotations

import os

from gi.repository import GLib, Gdk, Gtk

from ..models import Game, format_clock
from .widgets import CoverImage, ImageViewer, label


def short_playtime(seconds: int) -> str:
    if seconds <= 0:
        return "未游玩"
    if seconds < 60:
        return "刚刚"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = seconds / 3600.0
    if hours >= 100:
        return f"{int(hours)} 小时"
    if hours >= 10:
        return f"{hours:.0f} 小时"
    return f"{hours:.1f} 小时"


class GameCard(Gtk.Box):
    WIDTH = 150
    HEIGHT = 220
    PADDING = 5
    FRAME_WIDTH = WIDTH + PADDING * 2
    FRAME_HEIGHT = HEIGHT + PADDING * 2

    def __init__(self, app, game: Game, on_activate=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.app = app
        self.game = game
        self._texture = None
        self._alive = True
        self._on_activate = on_activate
        self.connect("destroy", self._on_destroy)

        self.set_focusable(True)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.START)
        self.set_cursor_from_name("pointer")
        self.add_css_class("game-card")
        self.set_size_request(self.FRAME_WIDTH, self.FRAME_HEIGHT)
        self._root = self

        seed = game.vndb_id or game.exe_path
        self._seed = seed
        self._tint_class = f"gm-tint-{game.id}"
        self._setup_tint()

        # --- cover with scrim + overlays --------------------------------
        overlay = Gtk.Overlay()
        overlay.add_css_class("card-surface")
        self._cover = CoverImage(self.WIDTH, self.HEIGHT, 18, None, seed=seed)
        overlay.set_child(self._cover)

        first_char = (game.display_title or "?").strip()[:1] or "?"
        self._glyph = Gtk.Label(label=first_char)
        self._glyph.add_css_class("title-xl")
        self._glyph.set_opacity(0.5)
        self._glyph.set_halign(Gtk.Align.CENTER)
        self._glyph.set_valign(Gtk.Align.CENTER)
        overlay.add_overlay(self._glyph)

        # Hover layer: title + meta revealed on hover so the cover art stays clean.
        self._hover_layer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self._hover_layer.add_css_class("card-hover")
        self._hover_layer.set_halign(Gtk.Align.FILL)
        self._hover_layer.set_valign(Gtk.Align.END)
        self._hover_layer.set_hexpand(True)

        self._title_label = label(
            game.display_title,
            "card-title-overlay",
            wrap=True,
            lines=2,
            max_chars=14,
        )
        self._title_label.set_max_width_chars(14)
        self._hover_layer.append(self._title_label)

        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self._meta_label = label(self._meta_text(), "card-meta-overlay", lines=1)
        self._meta_label.set_hexpand(True)
        meta_row.append(self._meta_label)

        self._time_badge = Gtk.Label(label=short_playtime(game.played_seconds))
        self._time_badge.add_css_class("card-time-overlay")
        self._time_badge.set_valign(Gtk.Align.CENTER)
        meta_row.append(self._time_badge)
        self._hover_layer.append(meta_row)
        overlay.add_overlay(self._hover_layer)

        # Circular play / stop button, revealed on hover.
        self._play_overlay = Gtk.Button()
        self._play_overlay.add_css_class("card-play")
        self._play_overlay.set_halign(Gtk.Align.CENTER)
        self._play_overlay.set_valign(Gtk.Align.CENTER)
        self._play_overlay.connect("clicked", self._on_play_overlay_clicked)
        overlay.add_overlay(self._play_overlay)

        self._fav_badge = Gtk.Label(label="♥")
        self._fav_badge.add_css_class("badge")
        self._fav_badge.add_css_class("badge-fav")
        self._fav_badge.set_halign(Gtk.Align.END)
        self._fav_badge.set_valign(Gtk.Align.START)
        self._fav_badge.set_margin_top(8)
        self._fav_badge.set_margin_end(8)
        self._fav_badge.set_visible(bool(game.favorite))
        overlay.add_overlay(self._fav_badge)

        status_badges = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        status_badges.set_halign(Gtk.Align.START)
        status_badges.set_valign(Gtk.Align.START)
        status_badges.set_margin_top(8)
        status_badges.set_margin_start(8)
        self._done_badge = Gtk.Label(label="✓ 已通关")
        self._done_badge.add_css_class("badge")
        self._done_badge.add_css_class("badge-done")
        self._done_badge.set_halign(Gtk.Align.START)
        self._done_badge.set_visible(bool(game.completed))
        status_badges.append(self._done_badge)

        self._missing_badge = Gtk.Label(label="⚠ 路径失效")
        self._missing_badge.add_css_class("badge")
        self._missing_badge.add_css_class("badge-missing")
        self._missing_badge.set_halign(Gtk.Align.START)
        self._missing_badge.set_visible(bool(game.is_missing))
        if game.is_missing:
            self._missing_badge.set_tooltip_text(
                f"可执行文件不存在：{game.exe_path or '（未配置路径）'}"
            )
        status_badges.append(self._missing_badge)
        overlay.add_overlay(status_badges)

        self._running_badge = Gtk.Label(label="▶ 游玩中")
        self._running_badge.add_css_class("badge")
        self._running_badge.add_css_class("badge-running")
        self._running_badge.set_halign(Gtk.Align.CENTER)
        self._running_badge.set_valign(Gtk.Align.CENTER)
        self._running_badge.set_visible(False)
        overlay.add_overlay(self._running_badge)

        self._root.append(overlay)

        self._hovered = False
        self._hover_timer = 0
        self._hover_enter_timer = 0
        self._hover_layer.set_visible(False)
        self._play_overlay.set_visible(False)
        motion = Gtk.EventControllerMotion.new()
        motion.connect("enter", lambda *_args: self._set_hover(True))
        motion.connect("leave", lambda *_args: self._set_hover(False))
        self.add_controller(motion)

        self._apply_tint(self.app.cover_color(game.cover_path, seed))
        self._update_missing_state()
        self._load_cover()

        # left click → open detail page
        primary = Gtk.GestureClick()
        primary.set_button(Gdk.BUTTON_PRIMARY)
        primary.connect("released", self._on_left_click)
        self.add_controller(primary)

        # keyboard activation
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)

        # right click menu
        click = Gtk.GestureClick()
        click.set_button(Gdk.BUTTON_SECONDARY)
        click.connect("pressed", self._on_right_click)
        self._root.add_controller(click)

        self.update_running()

    # ------------------------------------------------------------------
    # cover tint
    # ------------------------------------------------------------------
    def _setup_tint(self) -> None:
        self._tint_provider = Gtk.CssProvider()
        try:
            self.get_style_context().add_provider(
                self._tint_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
            )
        except Exception:
            pass
        self.add_css_class(self._tint_class)

    def _apply_tint(self, rgb: tuple[int, int, int]) -> None:
        red, green, blue = rgb
        css = (
            f".{self._tint_class} {{ background-color: rgba({red},{green},{blue},0.0); }}\n"
            f".{self._tint_class}:hover {{ background-color: rgba({red},{green},{blue},0.16); "
            f"box-shadow: 0 10px 26px rgba({red},{green},{blue},0.26); }}\n"
        )
        try:
            self._tint_provider.load_from_data(css.encode("utf-8"))
        except Exception:
            pass

    # ------------------------------------------------------------------
    def _meta_text(self) -> str:
        game = self.game
        meta = game.meta
        parts: list[str] = []
        rating = meta.get("rating")
        if isinstance(rating, (int, float)) and game.vndb_id:
            parts.append(f"★ {rating:.1f}")
        released = (meta.get("released") or "")[:4]
        if released.isdigit() and game.vndb_id:
            parts.append(released)
        if not parts:
            if game.vndb_id:
                parts.append("VNDB")
            else:
                parts.append("未匹配")
        return " · ".join(parts)

    def _load_cover(self) -> None:
        path = self.game.cover_path
        if path:
            def deliver_thumb(texture) -> None:
                if texture is not None:
                    self._apply_texture(texture)

            texture = self.app.cover_thumbnail(path, deliver_thumb)
            if texture is not None:
                self._apply_texture(texture)
                return
            # The thumbnail is being decoded in the background; do not fall
            # back to a synchronous full-size decode on the UI thread.
            if os.path.isfile(path):
                return
            if not self.game.vndb_id:
                return
        if self.game.vndb_id:
            # Cover not cached yet: fetch once in the background.
            def deliver(texture) -> None:
                if texture is not None:
                    self._apply_texture(texture)

            self.app.ensure_cover(self.game.meta, deliver)

    def _apply_texture(self, texture: Gdk.Texture) -> None:
        if not self._alive:
            return
        self._texture = texture
        self._cover.set_texture(texture)
        self._glyph.set_visible(False)
        self._apply_tint(self.app.cover_color(self.game.cover_path, self._seed))

    def _on_destroy(self, *_args) -> None:
        self._alive = False

    # ------------------------------------------------------------------
    def update_running(self) -> None:
        running = self.app.launcher.is_running(self.game.id)
        elapsed = self.app.launcher.elapsed(self.game.id) if running else -1
        if running:
            state = self.app.launcher.focus_state(self.game.id)
            if state == "unfocused":
                self._running_badge.set_label("⏸ 未聚焦")
            else:
                self._running_badge.set_label(f"▶ 游玩中 {format_clock(elapsed)}")
            self._running_badge.set_visible(True)
            self._time_badge.set_visible(False)
            self._play_overlay.set_icon_name("media-playback-stop-symbolic")
            self._play_overlay.set_tooltip_text("停止游戏并记录本次时长")
        else:
            self._running_badge.set_visible(False)
            self._time_badge.set_visible(True)
            self._play_overlay.set_icon_name("media-playback-start-symbolic")
            self._play_overlay.set_tooltip_text("开始游戏")

    # ------------------------------------------------------------------
    # hover reveal
    # ------------------------------------------------------------------
    def _set_hover(self, hovered: bool) -> None:
        if hovered == self._hovered:
            return
        self._hovered = hovered
        if self._hover_timer:
            GLib.source_remove(self._hover_timer)
            self._hover_timer = 0
        if self._hover_enter_timer:
            GLib.source_remove(self._hover_enter_timer)
            self._hover_enter_timer = 0
        if hovered:
            self._hover_layer.set_visible(True)
            self._play_overlay.set_visible(True)
            # Add the class one frame later so the CSS transition has an
            # initial state to animate from when the layers appear.
            self._hover_enter_timer = GLib.timeout_add(16, self._apply_hovered_class)
        else:
            self.remove_css_class("hovered")
            self._hover_timer = GLib.timeout_add(220, self._hide_hover_widgets)

    def _apply_hovered_class(self) -> bool:
        self._hover_enter_timer = 0
        if self._hovered:
            self.add_css_class("hovered")
        return False

    def _hide_hover_widgets(self) -> bool:
        self._hover_timer = 0
        if not self._hovered:
            self._hover_layer.set_visible(False)
            self._play_overlay.set_visible(False)
        return False

    def _on_play_overlay_clicked(self, _button) -> None:
        window = self.app.window
        if window is None:
            return
        if self.app.launcher.is_running(self.game.id):
            window.stop_game(self.game)
        else:
            window.play_game(self.game)

    def _over_play_overlay(self, x: float, y: float) -> bool:
        ok, rect = self._play_overlay.compute_bounds(self)
        if not ok or rect is None:
            return False
        width = rect.get_width()
        height = rect.get_height()
        if width <= 0 or height <= 0:
            return False
        left = rect.get_x()
        top = rect.get_y()
        return left <= x <= left + width and top <= y <= top + height

    def _update_missing_state(self) -> None:
        missing = bool(self.game.is_missing)
        self._missing_badge.set_visible(missing)
        if missing:
            self._missing_badge.set_tooltip_text(
                f"可执行文件不存在：{self.game.exe_path or '（未配置路径）'}"
            )
            self.add_css_class("missing-path")
        else:
            self._missing_badge.set_tooltip_text("")
            self.remove_css_class("missing-path")

    def refresh(self, game: Game) -> None:
        """Update badges after the game record changed."""
        self.game = game
        self._title_label.set_label(game.display_title)
        self._meta_label.set_label(self._meta_text())
        self._fav_badge.set_visible(bool(game.favorite))
        self._done_badge.set_visible(bool(game.completed))
        self._time_badge.set_label(short_playtime(game.played_seconds))
        self._update_missing_state()
        self.update_running()

    # ------------------------------------------------------------------
    def _on_left_click(self, _gesture, _n_press, x, y) -> None:
        # The circular button handles its own clicks; ignore those presses here.
        if self._play_overlay.get_visible() and self._over_play_overlay(x, y):
            return
        self._activate()

    def _on_key_pressed(self, _controller, keyval, _keycode, _state) -> bool:
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self._activate()
            return True
        return False

    def _activate(self) -> None:
        if self._on_activate is not None:
            self._on_activate()
        elif self.app.window is not None:
            self.app.window.show_detail(self.game.id)

    def _show_cover(self) -> None:
        if self._texture is None:
            return
        ImageViewer(self._texture, title=self.game.display_title, subtitle="封面").present(self.app.window)

    def _open_collections(self) -> None:
        from .collections import GameCollectionsDialog

        fresh = self.app.library.get_game(self.game.id)
        if fresh is not None:
            GameCollectionsDialog(self.app, fresh).present(self.app.window)

    # ------------------------------------------------------------------
    def _on_right_click(self, gesture, _n_press, x, y) -> None:
        popover = Gtk.Popover()
        popover.set_parent(self._root)
        popover.set_has_arrow(False)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        running = self.app.launcher.is_running(self.game.id)
        entries = [
            ("停止游戏" if running else "开始游戏", "media-playback-stop-symbolic" if running else "media-playback-start-symbolic",
             lambda: self.app.window.stop_game(self.game) if running else self.app.window.play_game(self.game)),
            ("重新定位可执行文件", "document-open-symbolic", lambda: self.app.window.relocate_game(self.game)),
            ("编辑信息", "document-edit-symbolic", lambda: self.app.window.show_edit_dialog(self.game)),
            ("编辑备注", "accessories-text-editor-symbolic", lambda: self.app.window.show_note_dialog(self.game)),
            ("管理合集", "folder-symbolic", lambda: self._open_collections()),
            ("编辑游玩时长", "document-edit-symbolic", lambda: self.app.window.show_playtime_dialog(self.game)),
            ("取消已通关" if self.game.completed else "标记为已通关", "object-select-symbolic",
             lambda: self.app.window.toggle_completed(self.game)),
            ("重新匹配 VNDB", "edit-find-symbolic", lambda: self.app.window.show_rematch_dialog(self.game)),
            ("打开游戏文件夹", "folder-open-symbolic", lambda: self.app.window.open_game_folder(self.game)),
            ("查看封面大图", "zoom-fit-best-symbolic", self._show_cover),
            ("移除游戏", "user-trash-symbolic", lambda: self.app.window.confirm_remove(self.game)),
        ]
        for text, icon, callback in entries:
            button = Gtk.Button()
            button.add_css_class("flat")
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            content.append(Gtk.Image.new_from_icon_name(icon))
            content.append(Gtk.Label(label=text, xalign=0.0, hexpand=True))
            button.set_child(content)
            if text == "移除游戏":
                button.add_css_class("destructive-action")
            button.connect("clicked", lambda _b, cb=callback, p=popover: (p.popdown(), cb()))
            box.append(button)

        popover.set_child(box)
        popover.popup()
