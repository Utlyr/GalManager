"""Tests for the pixbuf blur used by the detail hero backdrop."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

from galmanager.ui.widgets import blur_pixbuf  # noqa: E402


def make_pixbuf(width: int, height: int, channels: int = 3) -> GdkPixbuf.Pixbuf:
    data = bytearray()
    for y in range(height):
        for x in range(width):
            if channels == 4:
                data.extend([x * 20, y * 20, 128, 255])
            else:
                data.extend([x * 20, y * 20, 128])
    rowstride = width * channels
    return GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(bytes(data)),
        GdkPixbuf.Colorspace.RGB,
        channels == 4,
        8,
        width,
        height,
        rowstride,
    )


class BlurPixbufTests(unittest.TestCase):
    def test_blur_rgb_keeps_size_and_smooths_values(self):
        source = make_pixbuf(9, 7, 3)
        result = blur_pixbuf(source, radius=2, passes=2)
        self.assertIsNotNone(result)
        self.assertEqual((result.get_width(), result.get_height()), (9, 7))
        self.assertEqual(result.get_n_channels(), 3)
        self.assertFalse(result.get_has_alpha())
        # A sharp ramp becomes smoother: the centre's horizontal delta is lower.
        pixels = result.get_pixels()
        stride = result.get_rowstride()
        row = 3 * stride
        left = pixels[row + 2 * 3]
        right = pixels[row + 6 * 3]
        self.assertLess(right - left, 80)
        self.assertGreater(right, left)

    def test_blur_handles_rgba_and_tiny_images(self):
        rgba = make_pixbuf(5, 5, 4)
        result = blur_pixbuf(rgba, radius=1, passes=1)
        self.assertIsNotNone(result)
        self.assertEqual(result.get_n_channels(), 3)
        tiny = make_pixbuf(1, 1, 3)
        self.assertIs(blur_pixbuf(tiny), tiny)


if __name__ == "__main__":
    unittest.main()
