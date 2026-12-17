"""Tests for the motion / animation preference resolution."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.config import DEFAULTS  # noqa: E402
from galmanager.ui.motion import (  # noqa: E402
    MOTION_DEFAULT,
    MOTION_KEYS,
    normalize_motion,
    resolve_motion_level,
)


class MotionLevelTests(unittest.TestCase):
    def test_default_preference_is_rich(self):
        self.assertEqual(MOTION_DEFAULT, "rich")
        self.assertEqual(DEFAULTS["animations"], "rich")
        self.assertEqual(MOTION_KEYS, ("off", "subtle", "rich"))

    def test_normalize_unknown_values_fall_back_to_default(self):
        self.assertEqual(normalize_motion("subtle"), "subtle")
        self.assertEqual(normalize_motion(" RICH "), "rich")
        self.assertEqual(normalize_motion("nonsense"), "rich")
        self.assertEqual(normalize_motion(None), "rich")

    def test_resolve_respects_off_and_system_reduced_motion(self):
        self.assertEqual(resolve_motion_level("rich", True), "rich")
        self.assertEqual(resolve_motion_level("subtle", True), "subtle")
        self.assertEqual(resolve_motion_level("off", True), "off")
        # System reduced motion overrides any saved preference.
        self.assertEqual(resolve_motion_level("rich", False), "off")
        self.assertEqual(resolve_motion_level("subtle", False), "off")


if __name__ == "__main__":
    unittest.main()
