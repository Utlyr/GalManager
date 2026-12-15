"""Application object: owns the database, VNDB client, launcher and window."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID
from .config import Settings, db_path, screenshots_dir
from .db import Library
from .launcher import Launcher
from .service import MatchService
from .ui.widgets import file_texture, run_async, setup_css
from .vndb import VNDBClient, download_image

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
        self.launcher = Launcher(self.library, self.settings)
        self.window = None
        self.texture_cache: dict[str, tuple[int, Gdk.Texture]] = {}
        self._cover_inflight: set[str] = set()
        self._cover_waiters: dict[str, list] = {}
        self._image_inflight: set[str] = set()
        self._image_waiters: dict[str, list] = {}

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.apply_theme()
        self._ensure_icon_theme()
        setup_css()
        Gtk.Window.set_default_icon_name(APP_ID)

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
