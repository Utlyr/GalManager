"""Tests for manually adding, editing and deleting play sessions."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.db import Library  # noqa: E402
from galmanager.models import (  # noqa: E402
    Game,
    format_local_datetime,
    parse_local_datetime,
)


class SessionEditingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.tmp.name) / "test.db")
        self.gid = self.lib.add_game(Game(title="Session Game", exe_path="/tmp/session.exe"))

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def test_add_edit_delete_session_updates_totals_and_last_played(self):
        first = self.lib.add_session(
            self.gid, 1_700_000_000, 3600, "first session"
        )
        session = self.lib.get_session(first)
        self.assertIsNotNone(session)
        self.assertEqual(session.source, "manual")
        self.assertEqual(session.duration, 3600)
        self.assertEqual(session.ended_at, 1_700_003_600)
        self.assertEqual(session.note, "first session")
        self.assertEqual(self.lib.game_stats(self.gid)["seconds"], 3600)
        self.assertEqual(self.lib.get_game(self.gid).last_played, 1_700_000_000)

        second = self.lib.add_session(self.gid, 1_700_100_000, 1800)
        self.assertEqual(self.lib.game_stats(self.gid)["seconds"], 5400)
        self.assertEqual(self.lib.get_game(self.gid).last_played, 1_700_100_000)
        listed = self.lib.list_games()[0]
        self.assertEqual(listed.session_count, 2)
        self.assertEqual(listed.played_seconds, 5400)
        self.assertEqual(listed.first_played, 1_700_000_000)

        # Edit the later session: duration shrinks, latest timestamp moves back.
        self.assertTrue(
            self.lib.update_session(second, 1_699_900_000, 900, "edited")
        )
        edited = self.lib.get_session(second)
        self.assertEqual(edited.started_at, 1_699_900_000)
        self.assertEqual(edited.ended_at, 1_699_900_900)
        self.assertEqual(edited.duration, 900)
        self.assertEqual(edited.note, "edited")
        self.assertEqual(edited.source, "manual")
        self.assertEqual(self.lib.game_stats(self.gid)["seconds"], 4500)
        self.assertEqual(self.lib.get_game(self.gid).last_played, 1_700_000_000)

        # Deleting the first session leaves only the second one.
        self.assertTrue(self.lib.delete_session(first))
        self.assertIsNone(self.lib.get_session(first))
        self.assertEqual(self.lib.game_stats(self.gid)["seconds"], 900)
        self.assertEqual(self.lib.get_game(self.gid).last_played, 1_699_900_000)
        self.assertFalse(self.lib.delete_session(999999))
        self.assertFalse(
            self.lib.update_session(999999, 1_700_000_000, 60, "missing")
        )

    def test_editing_potatovn_session_keeps_source_and_counting(self):
        self.lib.replace_external_sessions(
            self.gid, [(1_700_000_000, 3600)], source="potatovn"
        )
        pvn = [s for s in self.lib.sessions_for(self.gid) if s.source == "potatovn"][0]
        self.assertTrue(
            self.lib.update_session(pvn.id, 1_700_000_000, 7200, "日汇总修改")
        )
        updated = self.lib.get_session(pvn.id)
        self.assertEqual(updated.source, "potatovn")
        self.assertEqual(updated.duration, 7200)
        self.assertEqual(self.lib.game_stats(self.gid)["seconds"], 7200)

    def test_session_edit_validates_duration_and_start(self):
        with self.assertRaises(ValueError):
            self.lib.add_session(self.gid, 1_700_000_000, 0)
        with self.assertRaises(ValueError):
            self.lib.add_session(self.gid, 0, 60)
        sid = self.lib.add_session(self.gid, 1_700_000_000, 60)
        with self.assertRaises(ValueError):
            self.lib.update_session(sid, 1_700_000_000, 0)
        with self.assertRaises(ValueError):
            self.lib.update_session(sid, -5, 60)

    def test_parse_and_format_local_datetime(self):
        ts = parse_local_datetime("2026-12-23 20:30")
        self.assertIsNotNone(ts)
        self.assertEqual(format_local_datetime(ts), "2026-12-23 20:30")
        self.assertIsNotNone(parse_local_datetime("2026/12/23 20:30"))
        self.assertIsNotNone(parse_local_datetime("2026-12-23 20:30:15"))
        self.assertIsNone(parse_local_datetime(""))
        self.assertIsNone(parse_local_datetime("not a date"))
        self.assertIsNone(parse_local_datetime("2026-13-40 99:99"))


if __name__ == "__main__":
    unittest.main()
