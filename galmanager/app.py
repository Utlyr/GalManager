"""Application object: owns the database, VNDB client, launcher and window."""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from . import APP_ID
from .config import Settings, db_path, screenshots_dir
from .db import Library
from .launcher import Launcher
from .service import MatchService
from .ui.motion import resolve_motion_level, system_animations_enabled
from .ui.widgets import (
    CARD_THUMB_HEIGHT,
    CARD_THUMB_WIDTH,
    accent_color_from_pixbuf,
    blur_pixbuf,
    file_texture,
    hash_rgb,
    pixbuf_to_texture,
    run_async,
    scaled_pixbuf,
    setup_css,
)
from .vndb import VNDBClient, download_image
from .ymgal import YmgalClient

_REQUIRED_ICONS = (
    "starred-symbolic",
    "folder-open-symbolic",
    "applications-games-symbolic",
    "document-edit-symbolic",
    "edit-find-symbolic",
)


class GalApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.settings = Settings()
        self.library = Library(db_path())
        self.client = VNDBClient(token=str(self.settings.get("vndb_token") or ""))
        self.service = MatchService(self.client)
        self.ymgal = YmgalClient()
        self.launcher = Launcher(self.library, self.settings)
        self.window = None
        self.texture_cache: dict[str, tuple[int, Gdk.Texture]] = {}
        self.thumb_cache: dict[str, tuple[int, Gdk.Texture]] = {}
        self.thumb_colors: dict[str, tuple[int, tuple[int, int, int]]] = {}
        self._thumb_inflight: set[str] = set()
        self._thumb_waiters: dict[str, list] = {}
        self._thumb_bad: dict[str, int] = {}
        self._thumb_pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="cover-thumb"
        )
        self._cover_inflight: set[str] = set()
        self._cover_waiters: dict[str, list] = {}
        self._image_inflight: set[str] = set()
        self._image_waiters: dict[str, list] = {}
        self.blur_cache: dict[str, tuple[int, Gdk.Texture]] = {}
        self._blur_inflight: set[str] = set()
        self._blur_waiters: dict[str, list] = {}
        self._blur_bad: dict[str, int] = {}

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.apply_theme()
        self._ensure_icon_theme()
        setup_css()
        Gtk.Window.set_default_icon_name(APP_ID)

        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.connect(
                "notify::gtk-enable-animations",
                lambda *_args: self.apply_motion(),
            )

        self.library.close_stale_sessions()

        self.set_accels_for_action("win.preferences", ["<primary>comma"])
        self.set_accels_for_action("win.refresh-covers", ["<primary>r"])
        self.set_accels_for_action("win.about", ["F1"])
        self.set_accels_for_action("win.back", ["Escape"])
        self.set_accels_for_action("app.add-game", ["<primary>n"])

        add_action = Gio.SimpleAction.new("add-game", None)
        add_action.connect("activate", lambda *_: self.window.choose_and_add() if self.window else None)
        self.add_action(add_action)

    def do_activate(self) -> None:
        if self.window is None:
            from .ui.window import MainWindow

            self.window = MainWindow(self)
            self.window.connect("close-request", self._on_window_closed)
        self.window.present()

    def do_open(self, files, n_files, hint) -> None:  # noqa: N802 - Gio.Application vfunc
        self.do_activate()
        paths = []
        for gfile in files:
            try:
                path = gfile.get_path()
            except Exception:
                path = None
            if path:
                paths.append(path)
        if paths and self.window is not None:
            GLib.idle_add(lambda: (self.window.add_from_paths(paths), False)[1])

    def _on_window_closed(self, *_args) -> bool:
        self.launcher.shutdown()
        return False

    # ------------------------------------------------------------------
    # theme
    # ------------------------------------------------------------------
    def apply_theme(self, mode: str | None = None) -> None:
        """Apply the saved (or given) colour scheme preference."""
        mode = str(mode if mode is not None else (self.settings.get("theme") or "system"))
        schemes = {
            "system": Adw.ColorScheme.DEFAULT,
            "light": Adw.ColorScheme.FORCE_LIGHT,
            "dark": Adw.ColorScheme.FORCE_DARK,
        }
        style_manager = Adw.StyleManager.get_default()
        style_manager.set_color_scheme(schemes.get(mode, Adw.ColorScheme.DEFAULT))

    # ------------------------------------------------------------------
    # motion / animations
    # ------------------------------------------------------------------
    def motion_level(self) -> str:
        """Return the effective motion level (respecting reduced motion)."""
        return resolve_motion_level(
            self.settings.get("animations"), system_animations_enabled()
        )

    def apply_motion(self, mode: str | None = None) -> None:
        """Apply the saved (or previewed) motion preference to the window."""
        value = self.settings.get("animations") if mode is None else mode
        level = resolve_motion_level(value, system_animations_enabled())
        window = self.window
        if window is not None:
            window.apply_motion(level)

    # ------------------------------------------------------------------
    # theme / icons
    # ------------------------------------------------------------------
    def _ensure_icon_theme(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        theme = Gtk.IconTheme.get_for_display(display)
        # Bundle our own app icon (installed under ~/.local/share/icons, or the
        # repo's data/ directory when running from a checkout).
        local_icons = Path(__file__).parent.parent / "data" / "icons"
        if local_icons.is_dir():
            theme.add_search_path(str(local_icons))
        if not all(theme.has_icon(name) for name in _REQUIRED_ICONS):
            # Some minimal themes (e.g. AdwaitaLegacy) lack the symbolic set.
            settings = Gtk.Settings.get_default()
            if settings is not None:
                settings.set_property("gtk-icon-theme-name", "Adwaita")

    # ------------------------------------------------------------------
    # image caching helpers
    # ------------------------------------------------------------------
    def cover_texture(self, path: str) -> Gdk.Texture | None:
        if not path:
            return None
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            return None
        cached = self.texture_cache.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        texture = file_texture(path)
        if texture is not None:
            self.texture_cache[path] = (stamp, texture)
        return texture

    def cover_thumbnail(self, path: str, callback=None) -> Gdk.Texture | None:
        """Return a small preloaded cover texture without blocking the UI.

        If the thumbnail is not ready yet, schedule decoding on the image
        worker pool and invoke `callback(texture)` on the GTK main thread once
        it is available.
        """
        if not path:
            return None
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            return None
        cached = self.thumb_cache.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        if self._thumb_bad.get(path) == stamp:
            return None

        if path in self._thumb_inflight:
            if callback is not None:
                self._thumb_waiters.setdefault(path, []).append(callback)
            return None

        self._thumb_inflight.add(path)
        if callback is not None:
            self._thumb_waiters.setdefault(path, []).append(callback)

        def work():
            pixbuf = scaled_pixbuf(path, CARD_THUMB_WIDTH, CARD_THUMB_HEIGHT)
            color = accent_color_from_pixbuf(pixbuf) if pixbuf is not None else None
            return pixbuf, color

        def done(result) -> None:
            pixbuf, color = result
            self._thumb_inflight.discard(path)
            texture = pixbuf_to_texture(pixbuf) if pixbuf is not None else None
            if texture is not None:
                try:
                    current = os.stat(path).st_mtime_ns
                except OSError:
                    current = stamp
                # Only cache when the file did not change while decoding.
                if current == stamp:
                    self.thumb_cache[path] = (stamp, texture)
                    if color is not None:
                        self.thumb_colors[path] = (stamp, color)
            else:
                self._thumb_bad[path] = stamp
            self._dispatch_thumb_waiters(path, texture)

        def failed(_exc) -> None:
            self._thumb_inflight.discard(path)
            self._thumb_bad[path] = stamp
            self._dispatch_thumb_waiters(path, None)

        future = self._thumb_pool.submit(work)

        def on_done(fut) -> None:
            try:
                result = fut.result()
            except BaseException as exc:  # noqa: BLE001 - forwarded to the UI
                GLib.idle_add(lambda: (failed(exc), False)[1])
            else:
                GLib.idle_add(lambda: (done(result), False)[1])

        future.add_done_callback(on_done)
        return None

    def _dispatch_thumb_waiters(self, path: str, texture) -> None:
        waiters = self._thumb_waiters.pop(path, [])
        for cb in waiters:
            try:
                cb(texture)
            except Exception:
                pass

    def preload_covers(self, paths) -> None:
        """Queue cover thumbnails for background decoding, in display order."""
        seen: set[str] = set()
        for path in paths:
            if not path or path in seen:
                continue
            seen.add(path)
            self.cover_thumbnail(path)

    # Hero backdrop blur: keep a high enough resolution for the cover shapes to
    # stay recognisable, then apply a small real blur so the result is smooth
    # instead of the old pixelated downscale/upscale.
    HERO_BLUR_SIZE = 640
    HERO_BLUR_RADIUS = 2
    HERO_BLUR_PASSES = 2

    def cover_blur_texture(self, path: str, callback=None) -> Gdk.Texture | None:
        """Return a softly blurred, higher-resolution cover for hero backdrops.

        The cover is scaled to a useful backdrop resolution and blurred with a
        separable box blur in a background thread, then cached per file.
        """
        if not path:
            return None
        try:
            stamp = os.stat(path).st_mtime_ns
        except OSError:
            return None
        cached = self.blur_cache.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        if self._blur_bad.get(path) == stamp:
            return None

        if path in self._blur_inflight:
            if callback is not None:
                self._blur_waiters.setdefault(path, []).append(callback)
            return None

        self._blur_inflight.add(path)
        if callback is not None:
            self._blur_waiters.setdefault(path, []).append(callback)

        def work():
            pixbuf = scaled_pixbuf(path, self.HERO_BLUR_SIZE, self.HERO_BLUR_SIZE)
            if pixbuf is None:
                return None
            return blur_pixbuf(
                pixbuf,
                radius=self.HERO_BLUR_RADIUS,
                passes=self.HERO_BLUR_PASSES,
            )

        def done(result) -> None:
            self._blur_inflight.discard(path)
            texture = pixbuf_to_texture(result) if result is not None else None
            if texture is not None:
                try:
                    current = os.stat(path).st_mtime_ns
                except OSError:
                    current = stamp
                if current == stamp:
                    self.blur_cache[path] = (stamp, texture)
            else:
                self._blur_bad[path] = stamp
            self._dispatch_blur_waiters(path, texture)

        def failed(_exc) -> None:
            self._blur_inflight.discard(path)
            self._blur_bad[path] = stamp
            self._dispatch_blur_waiters(path, None)

        future = self._thumb_pool.submit(work)

        def on_done(fut) -> None:
            try:
                result = fut.result()
            except BaseException as exc:  # noqa: BLE001 - forwarded to the UI
                GLib.idle_add(lambda: (failed(exc), False)[1])
            else:
                GLib.idle_add(lambda: (done(result), False)[1])

        future.add_done_callback(on_done)
        return None

    def _dispatch_blur_waiters(self, path: str, texture) -> None:
        waiters = self._blur_waiters.pop(path, [])
        for cb in waiters:
            try:
                cb(texture)
            except Exception:
                pass

    def cover_color(self, path: str, seed: str = "") -> tuple[int, int, int]:
        """Accent colour extracted from a cover, or a stable pastel fallback."""
        if path:
            try:
                stamp = os.stat(path).st_mtime_ns
            except OSError:
                stamp = 0
            cached = self.thumb_colors.get(path)
            if cached is not None and cached[0] == stamp:
                return cached[1]
        return hash_rgb(seed or path)

    def clear_image_caches(self) -> None:
        self.texture_cache.clear()
        self.thumb_cache.clear()
        self.thumb_colors.clear()
        self._thumb_bad.clear()
        self.blur_cache.clear()
        self._blur_bad.clear()

    def ensure_cover(self, meta: dict, callback) -> None:
        """Load the cached cover for a VNDB record, downloading it if needed."""
        vn_id = (meta.get("id") or "").strip()
        image = meta.get("image") or {}
        url = (image.get("url") or "").strip() if isinstance(image, dict) else ""
        if not vn_id or not url:
            callback(None)
            return
        dest = self.service.cover_path(vn_id)
        if dest.exists():
            texture = self.cover_texture(str(dest))
            if texture is not None:
                callback(texture)
                return
        if vn_id in self._cover_inflight:
            self._cover_waiters.setdefault(vn_id, []).append(callback)
            return
        self._cover_inflight.add(vn_id)

        def work():
            ok = download_image(url, dest)
            return str(dest) if ok else ""

        def done(path: str) -> None:
            self._cover_inflight.discard(vn_id)
            texture = self.cover_texture(path) if path else None
            waiters = self._cover_waiters.pop(vn_id, [])
            for cb in [callback, *waiters]:
                try:
                    cb(texture)
                except Exception:
                    pass

        def failed(_exc) -> None:
            self._cover_inflight.discard(vn_id)
            waiters = self._cover_waiters.pop(vn_id, [])
            for cb in [callback, *waiters]:
                try:
                    cb(None)
                except Exception:
                    pass

        run_async(work, done, failed)

    def ensure_image(self, url: str, callback) -> None:
        """Load any remote image (screenshots) with an on-disk cache."""
        url = (url or "").strip()
        if not url:
            callback(None)
            return
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:24]
        dest = screenshots_dir() / f"{digest}.img"
        if dest.exists():
            texture = self.cover_texture(str(dest))
            if texture is not None:
                callback(texture)
                return
        if url in self._image_inflight:
            self._image_waiters.setdefault(url, []).append(callback)
            return
        self._image_inflight.add(url)

        def work():
            ok = download_image(url, dest)
            return str(dest) if ok else ""

        def done(path: str) -> None:
            self._image_inflight.discard(url)
            texture = self.cover_texture(path) if path else None
            waiters = self._image_waiters.pop(url, [])
            for cb in [callback, *waiters]:
                try:
                    cb(texture)
                except Exception:
                    pass

        def failed(_exc) -> None:
            self._image_inflight.discard(url)
            waiters = self._image_waiters.pop(url, [])
            for cb in [callback, *waiters]:
                try:
                    cb(None)
                except Exception:
                    pass

        run_async(work, done, failed)
