"""Motion / animation helpers and the animated pastel backdrop.

The user can choose one of three motion levels in Settings → 界面:

* ``off``    – no CSS transitions, page transitions or animated timers.
* ``subtle`` – short, gentle hover lift, fade-in and slow background drift.
* ``rich``   – livelier spring-like hover lift, staggered card entrance and
               more visible backdrop / hero drift.

When the desktop reports reduced motion (``gtk-enable-animations`` is false),
all widget-level motion is forced off even if the saved preference is on.
"""

from __future__ import annotations

import math
import time

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Graphene, Gtk  # noqa: E402

#: (preference value, display name) for the appearance setting.
MOTION_MODES: tuple[tuple[str, str], ...] = (
    ("off", "关闭"),
    ("subtle", "柔和"),
    ("rich", "丰富"),
)
MOTION_KEYS: tuple[str, ...] = tuple(key for key, _name in MOTION_MODES)
MOTION_DEFAULT = "rich"


def normalize_motion(value: object) -> str:
    key = str(value or "").strip().lower()
    if key in MOTION_KEYS:
        return key
    return MOTION_DEFAULT


def system_animations_enabled() -> bool:
    """Return whether the desktop environment allows animations."""
    try:
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is None:
            return True
        return bool(gtk_settings.get_property("gtk-enable-animations"))
    except Exception:
        return True


def resolve_motion_level(value: object, system_enabled: bool = True) -> str:
    """Resolve a saved preference into the effective level."""
    key = normalize_motion(value)
    if not system_enabled or key == "off":
        return "off"
    return key


def app_motion_level(app) -> str:
    return resolve_motion_level(
        app.settings.get("animations"), system_animations_enabled()
    )


def stagger_fade_in(widgets, level: str) -> None:
    """Fade a list of widgets in with a small stagger (single timeline)."""
    items = [widget for widget in widgets if widget is not None]
    if not items:
        return
    if level == "off":
        for widget in items:
            try:
                widget.set_opacity(1.0)
            except Exception:
                pass
        return

    if level == "rich":
        step_ms, max_delay_ms, duration_ms = 30.0, 480.0, 270.0
    else:
        step_ms, max_delay_ms, duration_ms = 18.0, 260.0, 200.0

    for widget in items:
        try:
            widget.set_opacity(0.0)
        except Exception:
            pass

    start = time.monotonic()

    def tick() -> bool:
        now_ms = (time.monotonic() - start) * 1000.0
        finished = True
        for index, widget in enumerate(items):
            delay = min(index * step_ms, max_delay_ms)
            progress = (now_ms - delay) / duration_ms
            if progress <= 0.0:
                finished = False
                continue
            if progress >= 1.0:
                opacity = 1.0
            else:
                # easeOutCubic
                opacity = 1.0 - (1.0 - progress) ** 3
                finished = False
            try:
                widget.set_opacity(opacity)
            except Exception:
                pass
        return not finished

    if items:
        GLib.timeout_add(16, tick)


def animate_page_enter(widget: Gtk.Widget | None, level: str) -> None:
    """Slide + fade a page's content in when it is shown."""
    if widget is None or level == "off":
        return
    token = int(getattr(widget, "_gm_motion_token", 0) or 0) + 1
    widget._gm_motion_token = token  # type: ignore[attr-defined]
    widget.remove_css_class("gm-page-enter-active")
    widget.remove_css_class("gm-page-enter")
    widget.add_css_class("gm-page-enter")
    duration_ms = 460 if level == "rich" else 320
    handler_id = [0]

    def activate() -> bool:
        if int(getattr(widget, "_gm_motion_token", 0) or 0) != token:
            return False
        widget.add_css_class("gm-page-enter-active")

        def cleanup() -> bool:
            if int(getattr(widget, "_gm_motion_token", 0) or 0) != token:
                return False
            widget.remove_css_class("gm-page-enter")
            widget.remove_css_class("gm-page-enter-active")
            return False

        GLib.timeout_add(duration_ms, cleanup)
        return False

    def on_map(*_args) -> None:
        if handler_id[0]:
            try:
                widget.disconnect(handler_id[0])
            except Exception:
                pass
            handler_id[0] = 0
        GLib.idle_add(activate)

    if widget.get_mapped():
        GLib.idle_add(activate)
    else:
        handler_id[0] = widget.connect("map", on_map)


def _make_backdrop_texture(width: int = 320, height: int = 200) -> Gdk.Texture | None:
    """Paint a few soft pastel blobs once; the widget pans it slowly."""
    try:
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        context = cairo.Context(surface)
        context.set_operator(cairo.OPERATOR_SOURCE)
        context.set_source_rgba(0, 0, 0, 0)
        context.paint()
        context.set_operator(cairo.OPERATOR_OVER)

        blobs = (
            (0.20, 0.24, 0.62, (1.00, 0.56, 0.69, 0.34)),
            (0.80, 0.28, 0.58, (0.74, 0.64, 1.00, 0.28)),
            (0.56, 0.84, 0.60, (0.48, 0.86, 0.76, 0.22)),
            (0.10, 0.88, 0.48, (1.00, 0.74, 0.56, 0.18)),
        )
        radius = max(width, height)
        for cx, cy, spread, (red, green, blue, alpha) in blobs:
            gradient = cairo.RadialGradient(
                cx * width, cy * height, 0, cx * width, cy * height, spread * radius
            )
            gradient.add_color_stop_rgba(0.0, red, green, blue, alpha)
            gradient.add_color_stop_rgba(0.55, red, green, blue, alpha * 0.55)
            gradient.add_color_stop_rgba(1.0, red, green, blue, 0.0)
            context.set_source(gradient)
            context.arc(cx * width, cy * height, spread * radius, 0, math.tau)
            context.fill()
        surface.flush()
        data = bytes(surface.get_data())
        return Gdk.MemoryTexture.new(
            width,
            height,
            Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
            GLib.Bytes.new(data),
            surface.get_stride(),
        )
    except Exception:
        return None


class AnimatedBackdrop(Gtk.Widget):
    """Slow-drifting pastel gradient layer behind the window content."""

    def __init__(self) -> None:
        super().__init__()
        self._level = "off"
        self._texture = _make_backdrop_texture()
        self._tick_id = 0
        self._last_draw = 0.0
        self.set_can_target(False)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.connect("map", self._on_map)
        self.connect("unmap", self._on_unmap)

    def set_level(self, level: str) -> None:
        self._level = level if level in ("subtle", "rich") else "off"
        self._sync_tick()
        self.queue_draw()

    def _on_map(self, *_args) -> None:
        self._sync_tick()

    def _on_unmap(self, *_args) -> None:
        self._stop_tick()

    def _sync_tick(self) -> None:
        if self._level != "off" and self.get_mapped():
            if not self._tick_id:
                self._tick_id = self.add_tick_callback(self._on_tick)
        else:
            self._stop_tick()

    def _stop_tick(self) -> None:
        if self._tick_id:
            try:
                self.remove_tick_callback(self._tick_id)
            except Exception:
                pass
            self._tick_id = 0

    def _on_tick(self, _widget, _clock) -> bool:
        if self._level == "off" or not self.get_mapped():
            self._tick_id = 0
            return False
        now = time.monotonic()
        interval = 0.045 if self._level == "rich" else 0.075
        if now - self._last_draw >= interval:
            self._last_draw = now
            self.queue_draw()
        return True

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:  # noqa: N802
        width = self.get_width()
        height = self.get_height()
        if width <= 0 or height <= 0 or self._texture is None:
            return
        if self._level == "off":
            overscan = 1.0
            shift_x = shift_y = 0.0
        else:
            rich = self._level == "rich"
            overscan = 1.16 if rich else 1.10
            speed = 1.0 if rich else 0.6
            now = time.monotonic()
            shift_x = math.sin(now * 0.17 * speed) * 0.42 * (overscan - 1.0)
            shift_y = math.cos(now * 0.12 * speed) * 0.42 * (overscan - 1.0)

        draw_w = width * overscan
        draw_h = height * overscan
        target_x = (width - draw_w) / 2.0 + shift_x * width
        target_y = (height - draw_h) / 2.0 + shift_y * height
        target = Graphene.Rect()
        target.init(target_x, target_y, draw_w, draw_h)
        snapshot.append_texture(self._texture, target)
