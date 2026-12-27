"""Reusable widgets and small UI helpers."""

from __future__ import annotations

import hashlib
import math
import threading
import time
from pathlib import Path
from typing import Callable

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Graphene, Gsk, Gtk, Pango

from . import UI_DIR

_SENTINEL = object()

# Thumbnail size used by library cards (2x the on-screen 150x210 cover).
CARD_THUMB_WIDTH = 300
CARD_THUMB_HEIGHT = 420


# ---------------------------------------------------------------------------
# threading
# ---------------------------------------------------------------------------

def run_async(
    func: Callable[[], object],
    on_done: Callable[[object], None] | None = None,
    on_error: Callable[[BaseException], None] | None = None,
) -> threading.Thread:
    """Run `func` off the GTK main thread, deliver the result back on it."""

    def worker() -> None:
        try:
            result = func()
        except BaseException as exc:  # noqa: BLE001 - forwarded to the UI
            # Bind the exception as a default argument: ``exc`` is cleared when
            # the except block exits, before the idle callback runs.
            error = exc
            if on_error is not None:
                GLib.idle_add(lambda err=error: (on_error(err), False)[1])
            return
        if on_done is not None:
            done_result = result
            GLib.idle_add(lambda value=done_result: (on_done(value), False)[1])

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------------------
# loading images
# ---------------------------------------------------------------------------

def file_texture(path: str | Path) -> Gdk.Texture | None:
    try:
        return Gdk.Texture.new_from_filename(str(path))
    except (GLib.Error, TypeError, ValueError):
        return None


def scaled_pixbuf(
    path: str | Path, max_width: int, max_height: int
) -> GdkPixbuf.Pixbuf | None:
    """Decode and downscale an image off the GTK main thread."""
    try:
        return GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(path), max_width, max_height, True
        )
    except (GLib.Error, TypeError, ValueError):
        return None


def accent_color_from_pixbuf(
    pixbuf: GdkPixbuf.Pixbuf | None,
) -> tuple[int, int, int] | None:
    """Extract a soft pastel accent colour from a cover image."""
    if pixbuf is None:
        return None
    try:
        import colorsys

        width = pixbuf.get_width()
        height = pixbuf.get_height()
        channels = pixbuf.get_n_channels()
        stride = pixbuf.get_rowstride()
        pixels = pixbuf.get_pixels()
        if width <= 0 or height <= 0:
            return None
        step_x = max(1, width // 20)
        step_y = max(1, height // 28)
        total_r = total_g = total_b = total_weight = 0.0
        for y in range(step_y // 2, height, step_y):
            row = y * stride
            for x in range(step_x // 2, width, step_x):
                index = row + x * channels
                red = pixels[index] / 255.0
                green = pixels[index + 1] / 255.0
                blue = pixels[index + 2] / 255.0
                high = max(red, green, blue)
                low = min(red, green, blue)
                saturation = (high - low) / high if high > 0 else 0.0
                weight = 0.15 + saturation
                if high < 0.18 or low > 0.94:
                    weight *= 0.25
                total_r += red * weight
                total_g += green * weight
                total_b += blue * weight
                total_weight += weight
        if total_weight <= 0:
            return None
        red = total_r / total_weight
        green = total_g / total_weight
        blue = total_b / total_weight
        hue, lightness, saturation = colorsys.rgb_to_hls(red, green, blue)
        saturation = max(0.34, min(0.82, saturation * 1.25))
        lightness = max(0.58, min(0.72, lightness * 0.55 + 0.28))
        red, green, blue = colorsys.hls_to_rgb(hue, lightness, saturation)
        return (int(red * 255), int(green * 255), int(blue * 255))
    except Exception:
        return None


def hash_rgb(seed: str) -> tuple[int, int, int]:
    """A stable pastel colour derived from a string (placeholder accent)."""
    import colorsys

    digest = hashlib.md5((seed or "galgame").encode("utf-8")).digest()
    hue = digest[0] / 255.0
    red, green, blue = colorsys.hls_to_rgb(hue, 0.63, 0.55)
    return (int(red * 255), int(green * 255), int(blue * 255))


def blur_pixbuf(
    pixbuf: GdkPixbuf.Pixbuf | None,
    radius: int = 2,
    passes: int = 2,
) -> GdkPixbuf.Pixbuf | None:
    """Apply a separable box blur (repeated for a smooth Gaussian-like look).

    Works on a contiguous 8-bit RGB copy so alpha channels and row padding do
    not complicate the sliding-window loops. Runs off the GTK main thread.
    """
    if pixbuf is None:
        return None
    width = pixbuf.get_width()
    height = pixbuf.get_height()
    if width <= 1 or height <= 1:
        return pixbuf
    channels = pixbuf.get_n_channels()
    stride = pixbuf.get_rowstride()
    pixels = pixbuf.get_pixels()
    if not pixels:
        return pixbuf

    src = bytearray(width * height * 3)
    if channels == 3:
        row_bytes = width * 3
        for y in range(height):
            source = y * stride
            target = y * row_bytes
            src[target : target + row_bytes] = pixels[source : source + row_bytes]
    elif channels >= 4:
        for y in range(height):
            source = y * stride
            target = y * width * 3
            for x in range(width):
                i = source + x * channels
                j = target + x * 3
                src[j] = pixels[i]
                src[j + 1] = pixels[i + 1]
                src[j + 2] = pixels[i + 2]
    else:
        for y in range(height):
            source = y * stride
            target = y * width * 3
            for x in range(width):
                value = pixels[source + x * channels]
                j = target + x * 3
                src[j] = value
                src[j + 1] = value
                src[j + 2] = value

    radius = max(1, min(int(radius), min(width, height) // 2))
    passes = max(1, int(passes))
    window = radius * 2 + 1
    tmp = bytearray(len(src))
    row_bytes = width * 3

    for _ in range(passes):
        # Horizontal pass.
        for y in range(height):
            row = y * row_bytes
            for c in range(3):
                total = 0
                for k in range(-radius, radius + 1):
                    idx = 0 if k < 0 else (width - 1 if k >= width else k)
                    total += src[row + idx * 3 + c]
                for x in range(width):
                    tmp[row + x * 3 + c] = total // window
                    remove = x - radius
                    if remove < 0:
                        remove = 0
                    add = x + radius + 1
                    if add >= width:
                        add = width - 1
                    total += src[row + add * 3 + c] - src[row + remove * 3 + c]

        # Vertical pass.
        for x in range(width):
            base = x * 3
            for c in range(3):
                total = 0
                for k in range(-radius, radius + 1):
                    idx = 0 if k < 0 else (height - 1 if k >= height else k)
                    total += tmp[idx * row_bytes + base + c]
                for y in range(height):
                    src[y * row_bytes + base + c] = total // window
                    remove = y - radius
                    if remove < 0:
                        remove = 0
                    add = y + radius + 1
                    if add >= height:
                        add = height - 1
                    total += tmp[add * row_bytes + base + c] - tmp[
                        remove * row_bytes + base + c
                    ]

    data = GLib.Bytes.new(bytes(src))
    return GdkPixbuf.Pixbuf.new_from_bytes(
        data,
        GdkPixbuf.Colorspace.RGB,
        False,
        8,
        width,
        height,
        row_bytes,
    )


def pixbuf_to_texture(pixbuf: GdkPixbuf.Pixbuf | None) -> Gdk.Texture | None:
    """Turn an already-decoded pixbuf into a GDK texture without re-decoding."""
    if pixbuf is None:
        return None
    try:
        width = pixbuf.get_width()
        height = pixbuf.get_height()
        pixels = pixbuf.get_pixels()
        if pixbuf.get_n_channels() == 3:
            fmt = Gdk.MemoryFormat.R8G8B8
        elif pixbuf.get_has_alpha():
            fmt = Gdk.MemoryFormat.R8G8B8A8
        else:
            fmt = Gdk.MemoryFormat.R8G8B8X8
        return Gdk.MemoryTexture.new(
            width,
            height,
            fmt,
            GLib.Bytes.new(pixels),
            pixbuf.get_rowstride(),
        )
    except Exception:
        try:
            return Gdk.Texture.new_for_pixbuf(pixbuf)
        except Exception:
            return None


def hash_color(seed: str) -> Gdk.RGBA:
    digest = hashlib.md5((seed or "galgame").encode("utf-8")).digest()
    hue = digest[0] / 255.0
    import colorsys

    red, green, blue = colorsys.hls_to_rgb(hue, 0.36, 0.42)
    color = Gdk.RGBA()
    color.red, color.green, color.blue, color.alpha = red, green, blue, 1.0
    return color


class CoverImage(Gtk.Widget):
    """A texture drawn with rounded corners and CSS box shadow.

    `fit` controls scaling: "cover" crops to fill, "contain" letterboxes.
    Without a texture a stable colour block is painted (used as placeholder).
    """

    def __init__(
        self,
        width: int,
        height: int,
        radius: int = 13,
        texture: Gdk.Texture | None = None,
        seed: str | None = "",
        fit: str = "cover",
        css_class: str = "cover",
    ) -> None:
        super().__init__()
        self._texture = texture
        self._radius = float(radius)
        self._fit = fit
        self._drift_level = "off"
        self._drift_tick_id = 0
        self._drift_last_draw = 0.0
        self.connect("map", self._on_drift_map)
        self.connect("unmap", self._stop_drift_tick)
        if seed is None:
            self._color = Gdk.RGBA()
            self._color.red, self._color.green, self._color.blue, self._color.alpha = 0.5, 0.5, 0.56, 0.18
        else:
            self._color = hash_color(seed)
        self.set_size_request(width, height)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        if css_class:
            self.add_css_class(css_class)

    def set_texture(self, texture: Gdk.Texture | None) -> None:
        self._texture = texture
        self._sync_drift_tick()
        self.queue_draw()

    def get_texture(self) -> Gdk.Texture | None:
        return self._texture

    def set_seed(self, seed: str) -> None:
        self._color = hash_color(seed)
        self.queue_draw()

    # -- slow Ken Burns drift (used by the detail hero backdrop) ---------
    def set_drift_level(self, level: str) -> None:
        self._drift_level = level if level in ("subtle", "rich") else "off"
        self._sync_drift_tick()
        self.queue_draw()

    def _on_drift_map(self, *_args) -> None:
        self._sync_drift_tick()

    def _sync_drift_tick(self) -> None:
        active = (
            self._drift_level != "off"
            and self._texture is not None
            and self.get_mapped()
        )
        if active:
            if not self._drift_tick_id:
                self._drift_tick_id = self.add_tick_callback(self._on_drift_tick)
        else:
            self._stop_drift_tick()

    def _stop_drift_tick(self, *_args) -> None:
        if self._drift_tick_id:
            try:
                self.remove_tick_callback(self._drift_tick_id)
            except Exception:
                pass
            self._drift_tick_id = 0

    def _on_drift_tick(self, _widget, _clock) -> bool:
        if (
            self._drift_level == "off"
            or self._texture is None
            or not self.get_mapped()
        ):
            self._drift_tick_id = 0
            return False
        now = time.monotonic()
        if now - self._drift_last_draw >= 0.033:
            self._drift_last_draw = now
            self.queue_draw()
        return True

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:  # noqa: N802
        width = self.get_width()
        height = self.get_height()
        if width <= 0 or height <= 0:
            return
        bounds = Graphene.Rect()
        bounds.init(0, 0, width, height)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(bounds, self._radius)
        snapshot.push_rounded_clip(rounded)

        texture = self._texture
        if texture is not None:
            try:
                tex_w, tex_h = texture.get_width(), texture.get_height()
            except Exception:  # pragma: no cover - broken texture
                tex_w = tex_h = 0
            if tex_w > 0 and tex_h > 0:
                if self._fit == "cover":
                    scale = max(width / tex_w, height / tex_h)
                else:
                    scale = min(width / tex_w, height / tex_h)
                drift = self._drift_level != "off" and self._fit == "cover"
                pan_x = pan_y = 0.0
                if drift:
                    rich = self._drift_level == "rich"
                    zoom = 1.14 if rich else 1.08
                    sway = 1.0 if rich else 0.6
                    scale *= zoom
                    now = time.monotonic()
                    pan_x = math.sin(now * 0.10 * sway) * (0.45 if rich else 0.28)
                    pan_y = math.cos(now * 0.075 * sway) * (0.45 if rich else 0.28)
                draw_w, draw_h = tex_w * scale, tex_h * scale
                offset_x = (width - draw_w) / 2.0
                offset_y = (height - draw_h) / 2.0
                if drift:
                    offset_x += pan_x * max(0.0, (draw_w - width) / 2.0)
                    offset_y += pan_y * max(0.0, (draw_h - height) / 2.0)
                target = Graphene.Rect()
                target.init(offset_x, offset_y, draw_w, draw_h)
                snapshot.append_texture(texture, target)
            else:
                snapshot.append_color(self._color, bounds)
        else:
            snapshot.append_color(self._color, bounds)

        snapshot.pop()


class AdaptiveImage(Gtk.Widget):
    """An image widget whose frame follows the image's aspect ratio.

    Unlike :class:`CoverImage`, which has a fixed frame and crops images with
    "cover", this widget calculates its frame from the texture's actual aspect
    ratio (bounded by ``max_width`` / ``max_height``) so the whole image stays
    visible without letterboxing or cropping.
    """

    def __init__(
        self,
        max_width: int = 420,
        max_height: int = 270,
        radius: int = 14,
        texture: Gdk.Texture | None = None,
        seed: str | None = "",
        placeholder_width: int = 128,
        placeholder_height: int = 176,
        css_class: str = "character-image",
    ) -> None:
        super().__init__()
        self._texture = texture
        self._radius = float(radius)
        self._max_width = max(1, int(max_width))
        self._max_height = max(1, int(max_height))
        self._placeholder_width = max(1, int(placeholder_width))
        self._placeholder_height = max(1, int(placeholder_height))
        if seed is None:
            self._color = Gdk.RGBA()
            self._color.red = 0.5
            self._color.green = 0.5
            self._color.blue = 0.56
            self._color.alpha = 0.18
        else:
            self._color = hash_color(seed)
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.START)
        if css_class:
            self.add_css_class(css_class)
        self._sync_size_request()

    def _sync_size_request(self) -> None:
        width, height = self._natural_size()
        self.set_size_request(width, height)

    def set_texture(self, texture: Gdk.Texture | None) -> None:
        self._texture = texture
        self._sync_size_request()
        self.queue_draw()

    def get_texture(self) -> Gdk.Texture | None:
        return self._texture

    def set_seed(self, seed: str) -> None:
        self._color = hash_color(seed)
        self.queue_draw()

    def _source_dims(self) -> tuple[int, int]:
        texture = self._texture
        if texture is not None:
            try:
                width, height = texture.get_width(), texture.get_height()
                if width > 0 and height > 0:
                    return int(width), int(height)
            except Exception:  # pragma: no cover - broken texture
                pass
        return self._placeholder_width, self._placeholder_height

    def _natural_size(self) -> tuple[int, int]:
        if self._texture is None:
            return self._placeholder_width, self._placeholder_height
        width, height = self._source_dims()
        scale = min(self._max_width / width, self._max_height / height)
        return (
            max(1, int(round(width * scale))),
            max(1, int(round(height * scale))),
        )

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:  # noqa: N802
        width = self.get_width()
        height = self.get_height()
        if width <= 0 or height <= 0:
            return
        bounds = Graphene.Rect()
        bounds.init(0, 0, width, height)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(bounds, self._radius)
        snapshot.push_rounded_clip(rounded)

        texture = self._texture
        drawn = False
        if texture is not None:
            try:
                tex_w, tex_h = texture.get_width(), texture.get_height()
            except Exception:  # pragma: no cover - broken texture
                tex_w = tex_h = 0
            if tex_w > 0 and tex_h > 0:
                scale = min(width / tex_w, height / tex_h)
                draw_w, draw_h = tex_w * scale, tex_h * scale
                target = Graphene.Rect()
                target.init(
                    (width - draw_w) / 2.0,
                    (height - draw_h) / 2.0,
                    draw_w,
                    draw_h,
                )
                snapshot.append_texture(texture, target)
                drawn = True
        if not drawn:
            snapshot.append_color(self._color, bounds)
        snapshot.pop()


def make_clickable(widget: Gtk.Widget, callback: Callable[[], None], tooltip: str | None = None) -> None:
    """Turn any widget into a clickable target (left click calls `callback`)."""
    widget.set_cursor_from_name("pointer")
    if tooltip:
        widget.set_tooltip_text(tooltip)
    click = Gtk.GestureClick()
    click.set_button(Gdk.BUTTON_PRIMARY)
    click.connect("released", lambda *_args: callback())
    widget.add_controller(click)


class ImageViewer(Adw.Dialog):
    """Lightbox dialog that shows an image scaled to fit a large preview area."""

    def __init__(
        self,
        texture: Gdk.Texture,
        title: str = "图片预览",
        subtitle: str = "",
    ) -> None:
        super().__init__()
        self.set_title(title or "图片预览")

        # Pick a content size that keeps the image's aspect ratio.
        try:
            tex_w = max(1, texture.get_width())
            tex_h = max(1, texture.get_height())
        except Exception:  # pragma: no cover - broken texture
            tex_w, tex_h = 16, 9
        scale = min(1040.0 / tex_w, 620.0 / tex_h)
        width = int(min(1040, max(420, tex_w * scale)))
        height = int(min(620, max(280, tex_h * scale)))
        self.set_content_width(width)
        self.set_content_height(height)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=title or "图片预览", subtitle=subtitle))
        toolbar.add_top_bar(header)

        area = Gtk.Box()
        area.add_css_class("viewer-area")
        area.set_hexpand(True)
        area.set_vexpand(True)
        image = CoverImage(0, 0, 0, texture=texture, seed=None, fit="contain", css_class="viewer-image")
        image.set_hexpand(True)
        image.set_vexpand(True)
        image.set_halign(Gtk.Align.FILL)
        image.set_valign(Gtk.Align.FILL)
        area.append(image)
        toolbar.set_content(area)
        self.set_child(toolbar)


# ---------------------------------------------------------------------------
# tiny widget factories
# ---------------------------------------------------------------------------

def chip(text: str, *css_classes: str, tooltip: str | None = None) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("chip")
    for name in css_classes:
        label.add_css_class(name)
    label.set_valign(Gtk.Align.CENTER)
    if tooltip:
        label.set_tooltip_text(tooltip)
    return label


def label(
    text: str,
    *css_classes: str,
    wrap: bool = False,
    selectable: bool = False,
    max_chars: int | None = None,
    xalign: float = 0.0,
    lines: int | None = None,
) -> Gtk.Label:
    widget = Gtk.Label(label=text)
    widget.set_xalign(xalign)
    if wrap:
        widget.set_wrap(True)
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if lines is not None:
        widget.set_lines(lines)
        widget.set_ellipsize(Pango.EllipsizeMode.END)
        if not wrap:
            widget.set_max_width_chars(max_chars or 10)
    widget.set_selectable(selectable)
    for name in css_classes:
        widget.add_css_class(name)
    return widget


def icon_button(icon_name: str, tooltip: str, css_classes: tuple[str, ...] = ()) -> Gtk.Button:
    button = Gtk.Button.new_from_icon_name(icon_name)
    button.set_tooltip_text(tooltip)
    button.add_css_class("flat")
    for name in css_classes:
        button.add_css_class(name)
    return button


def clear_container(container: Gtk.Widget) -> None:
    child = container.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        container.remove(child)
        child = following


def open_folder(path: str) -> None:
    """Open a folder with the desktop's default file manager."""
    import subprocess

    try:
        subprocess.Popen(
            ["xdg-open", path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def open_uri(uri: str) -> None:
    import subprocess

    try:
        subprocess.Popen(
            ["xdg-open", uri],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def setup_css() -> None:
    provider = Gtk.CssProvider()
    css_path = UI_DIR / "style.css"
    try:
        provider.load_from_path(str(css_path))
    except GLib.Error as exc:  # pragma: no cover
        print(f"GalManager: failed to load stylesheet: {exc}")
        return
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )


def menu_button(icon_name: str, tooltip: str, entries, css_classes: tuple[str, ...] = ("flat",)) -> Gtk.MenuButton:
    """A MenuButton with a popover of flat action buttons.

    `entries` items are (text, icon_name, callback) or (..., "destructive").
    """
    button = Gtk.MenuButton()
    button.set_icon_name(icon_name)
    button.set_tooltip_text(tooltip)
    for name in css_classes:
        button.add_css_class(name)

    popover = Gtk.Popover()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.set_margin_top(6)
    box.set_margin_bottom(6)
    box.set_margin_start(6)
    box.set_margin_end(6)
    for entry in entries:
        text, icon, callback = entry[0], entry[1], entry[2]
        destructive = "destructive" in entry[3:]
        item = Gtk.Button()
        item.add_css_class("flat")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.append(Gtk.Image.new_from_icon_name(icon))
        content.append(Gtk.Label(label=text, xalign=0.0, hexpand=True))
        item.set_child(content)
        if destructive:
            item.add_css_class("destructive-action")
        item.connect("clicked", lambda _b, cb=callback, p=popover: (p.popdown(), cb()))
        box.append(item)
    popover.set_child(box)
    button.set_popover(popover)
    return button


def toast(overlay: Adw.ToastOverlay, text: str, timeout: int = 3) -> None:
    item = Adw.Toast.new(text)
    item.set_timeout(timeout)
    overlay.add_toast(item)
