"""Cover card used in the library grid."""

from __future__ import annotations

import os

from gi.repository import Gdk, Gtk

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
    HEIGHT = 210

    def __init__(self, app, game: Game, on_activate=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.app = app
        self.game = game
        self._texture = None
        self._alive = True
        self._on_activate = on_activate
        self.connect("destroy", self._on_destroy)
        self.set_focusable(True)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.START)
        self.add_css_class("game-card")
        self.set_size_request(self.WIDTH + 14, -1)
        self._root = self

        # --- cover with overlays --------------------------------------
        overlay = Gtk.Overlay()
        seed = game.vndb_id or game.exe_path
        self._cover = CoverImage(self.WIDTH, self.HEIGHT, 13, None, seed=seed)
        overlay.set_child(self._cover)

        first_char = (game.display_title or "?").strip()[:1] or "?"
        self._glyph = Gtk.Label(label=first_char)
        self._glyph.add_css_class("title-xl")
        self._glyph.set_opacity(0.5)
        self._glyph.set_halign(Gtk.Align.CENTER)
        self._glyph.set_valign(Gtk.Align.CENTER)
        overlay.add_overlay(self._glyph)

        self._fav_badge = Gtk.Label(label="♥")
        self._fav_badge.add_css_class("badge")
        self._fav_badge.add_css_class("badge-fav")
        self._fav_badge.set_halign(Gtk.Align.END)
        self._fav_badge.set_valign(Gtk.Align.START)
        self._fav_badge.set_margin_top(7)
        self._fav_badge.set_margin_end(7)
        self._fav_badge.set_visible(bool(game.favorite))
        overlay.add_overlay(self._fav_badge)

        self._done_badge = Gtk.Label(label="✓ 已通关")
        self._done_badge.add_css_class("badge")
        self._done_badge.add_css_class("badge-done")
        self._done_badge.set_halign(Gtk.Align.START)
        self._done_badge.set_valign(Gtk.Align.START)
        self._done_badge.set_margin_top(7)
        self._done_badge.set_margin_start(7)
        self._done_badge.set_visible(bool(game.completed))
        overlay.add_overlay(self._done_badge)

        self._time_badge = Gtk.Label(label=short_playtime(game.played_seconds))
        self._time_badge.add_css_class("badge")
        self._time_badge.set_halign(Gtk.Align.START)
        self._time_badge.set_valign(Gtk.Align.END)
        self._time_badge.set_margin_bottom(7)
        self._time_badge.set_margin_start(7)
        overlay.add_overlay(self._time_badge)

        self._running_badge = Gtk.Label(label="▶ 游玩中")
        self._running_badge.add_css_class("badge")
        self._running_badge.add_css_class("badge-running")
        self._running_badge.set_halign(Gtk.Align.CENTER)
        self._running_badge.set_valign(Gtk.Align.CENTER)
        self._running_badge.set_visible(False)
        overlay.add_overlay(self._running_badge)

        self._root.append(overlay)

        # --- texts ------------------------------------------------------
        title = label(game.display_title, "card-title", wrap=True, lines=2, max_chars=15)
        title.set_max_width_chars(12)
        title.set_size_request(-1, 42)
        title.set_valign(Gtk.Align.START)
        self._root.append(title)

        meta = self._meta_text()
        meta_label = label(meta, "small", "dim", lines=1, max_chars=20)
        self._root.append(meta_label)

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

    def _on_destroy(self, *_args) -> None:
        self._alive = False

    # ------------------------------------------------------------------
    def update_running(self) -> None:
        elapsed = self.app.launcher.elapsed(self.game.id) if self.app.launcher.is_running(self.game.id) else -1
        if elapsed >= 0:
            self._running_badge.set_label(f"▶ 游玩中 {format_clock(elapsed)}")
            self._running_badge.set_visible(True)
            self._time_badge.set_visible(False)
        else:
            self._running_badge.set_visible(False)
            self._time_badge.set_visible(True)

    def refresh(self, game: Game) -> None:
        """Update badges after the game record changed."""
        self.game = game
        self._fav_badge.set_visible(bool(game.favorite))
        self._done_badge.set_visible(bool(game.completed))
        self._time_badge.set_label(short_playtime(game.played_seconds))
        self.update_running()

    # ------------------------------------------------------------------
    def _on_left_click(self, _gesture, _n_press, _x, _y) -> None:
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
            ("编辑信息", "document-edit-symbolic", lambda: self.app.window.show_edit_dialog(self.game)),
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
