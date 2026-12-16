"""Tests for focus tracking, collections, notes and session notes."""

from __future__ import annotations

import os
import signal
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import focus  # noqa: E402
from galmanager.config import Settings  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.focus import ActiveWindow  # noqa: E402
from galmanager.launcher import Launcher  # noqa: E402
from galmanager.markdown import parse_markdown, render_inline  # noqa: E402
from galmanager.models import Game  # noqa: E402


class FocusParserTests(unittest.TestCase):
    def test_parse_hyprland(self):
        raw = (
            '{"address":"0x1","mapped":true,"class":"game.exe",'
            '"title":"My Game","pid":4321}'
        )
        window = focus.parse_hyprland_active(raw)
        self.assertIsNotNone(window)
        self.assertEqual(window.pid, 4321)
        self.assertEqual(window.wm_class, "game.exe")
        self.assertEqual(window.title, "My Game")
        self.assertIsNone(focus.parse_hyprland_active("{}"))
        self.assertIsNone(focus.parse_hyprland_active("not json"))

    def test_parse_sway(self):
        raw = (
            '{"type":"root","focused":false,"nodes":['
            '{"type":"workspace","focused":false,"nodes":['
            '{"type":"con","focused":true,"pid":99,"name":"Sway Game",'
            '"window_properties":{"class":"game.exe"}}]}]}'
        )
        window = focus.parse_sway_active(raw)
        self.assertIsNotNone(window)
        self.assertEqual(window.pid, 99)
        self.assertEqual(window.wm_class, "game.exe")
        self.assertEqual(window.title, "Sway Game")

    def test_parse_xprop(self):
        self.assertEqual(
            focus.parse_xprop_active_id("_NET_ACTIVE_WINDOW(WINDOW): window id # 0x3a00007"),
            "0x3a00007",
        )
        self.assertEqual(focus.parse_xprop_active_id("_NET_ACTIVE_WINDOW: not found."), "")
        props = (
            '_NET_WM_PID = 1234\n'
            'WM_CLASS = "game.exe", "Game"\n'
            '_NET_WM_NAME = "星之梦"\n'
        )
        window = focus.parse_xprop_window(props)
        self.assertIsNotNone(window)
        self.assertEqual(window.pid, 1234)
        self.assertIn("game.exe", window.wm_class)
        self.assertEqual(window.title, "星之梦")

    def test_detect_backend_order(self):
        def which(name):
            return f"/usr/bin/{name}" if name in {"hyprctl", "xprop", "swaymsg"} else None

        self.assertEqual(
            focus.detect_backend({"HYPRLAND_INSTANCE_SIGNATURE": "x"}, which),
            "hyprland",
        )
        self.assertEqual(focus.detect_backend({"SWAYSOCK": "x"}, which), "sway")
        self.assertEqual(focus.detect_backend({"DISPLAY": ":0"}, which), "x11-xprop")
        self.assertIsNone(focus.detect_backend({}, which))

    def test_window_matches_pid_is_authoritative(self):
        window = ActiveWindow(pid=500, title="Same Title", wm_class="other")
        self.assertFalse(
            focus.window_matches(
                window,
                pids={100},
                marker="game.exe",
                window_hint_title="Same Title",
            )
        )
        self.assertTrue(
            focus.window_matches(window, pids={500}, marker="game.exe")
        )
        no_pid = ActiveWindow(pid=0, title="My Game", wm_class="game.exe")
        self.assertTrue(
            focus.window_matches(no_pid, pids=set(), marker="game.exe")
        )


class FocusTrackingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        self.lib = Library(base / "test.db")
        self.settings = Settings(base / "settings.json")
        self.game_exe = base / "fake game.exe"
        self.game_exe.write_text("#!/bin/sh\nsleep 20\n")
        self.game_exe.chmod(self.game_exe.stat().st_mode | stat.S_IEXEC)
        self.wine = base / "wine"
        self.wine.write_text("#!/bin/sh\nsleep 20\n")
        self.wine.chmod(self.wine.stat().st_mode | stat.S_IEXEC)
        self.gid = self.lib.add_game(
            Game(
                title="Fake Game",
                exe_path=str(self.game_exe),
                work_dir=str(base),
                wine_binary=str(self.wine),
            )
        )

    def tearDown(self):
        try:
            self.lib.close()
        finally:
            self.tmp.cleanup()

    def _launcher(self, monitor):
        launcher = Launcher(self.lib, self.settings, focus_monitor=monitor)
        launcher.start_watcher = lambda: None
        return launcher

    @staticmethod
    def _kill(run):
        try:
            os.killpg(run.pgid, signal.SIGKILL)
        except OSError:
            pass

    def test_focus_mode_only_counts_focused_time(self):
        class FakeMonitor:
            window = None

            def available(self):
                return True

            def active_window(self):
                return self.window

            def label(self):
                return "Fake"

        self.settings.set("tracking_mode", "focus")
        monitor = FakeMonitor()
        launcher = self._launcher(monitor)
        run = launcher.launch(self.lib.get_game(self.gid))
        try:
            self.assertTrue(run.focus_tracked)
            self.assertFalse(run.focus_fallback)
            monitor.window = ActiveWindow(pid=run.pid, title="Fake", wm_class="fake.exe")
            run.last_account = time.time() - 10
            launcher._tick(run)
            credited = run.credited_seconds
            self.assertGreaterEqual(credited, 7.5)
            self.assertTrue(run.last_focused)
            self.assertEqual(launcher.focus_state(self.gid), "focused")

            # Unfocused ticks do not add time.
            monitor.window = ActiveWindow(pid=1, title="Other", wm_class="kitty")
            before = run.credited_seconds
            run.last_account = time.time() - 10
            launcher._tick(run)
            self.assertAlmostEqual(run.credited_seconds, before, delta=0.01)
            self.assertFalse(run.last_focused)
            self.assertEqual(launcher.focus_state(self.gid), "unfocused")
        finally:
            self._kill(run)
            deadline = time.time() + 3
            while run.popen.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            launcher._tick(run)
        self.assertFalse(launcher.is_running(self.gid))
        sessions = self.lib.sessions_for(self.gid)
        self.assertEqual(len(sessions), 1)
        self.assertGreaterEqual(sessions[0].duration, 7)
        self.assertLess(sessions[0].duration, 15)

    def test_focus_mode_falls_back_to_process_timing(self):
        class UnavailableMonitor:
            def available(self):
                return False

            def active_window(self):
                return None

            def label(self):
                return "不可用"

        self.settings.set("tracking_mode", "focus")
        launcher = self._launcher(UnavailableMonitor())
        run = launcher.launch(self.lib.get_game(self.gid))
        try:
            self.assertFalse(run.focus_tracked)
            self.assertTrue(run.focus_fallback)
            self.assertEqual(launcher.focus_state(self.gid), "fallback")
            with self.lib._lock:
                self.lib._db.execute(
                    "UPDATE sessions SET started_at = ? WHERE id = ?",
                    (int(time.time()) - 30, run.session_id),
                )
                self.lib._db.commit()
            with self.lib._lock:
                row = self.lib._db.execute(
                    "SELECT credited_seconds FROM sessions WHERE id = ?",
                    (run.session_id,),
                ).fetchone()
            self.assertEqual(row["credited_seconds"], -1)
        finally:
            self._kill(run)
            deadline = time.time() + 3
            while run.popen.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            launcher._tick(run)
        self.assertFalse(launcher.is_running(self.gid))
        self.assertGreaterEqual(self.lib.game_stats(self.gid)["seconds"], 29)

    def test_stale_focus_session_uses_credited_seconds(self):
        sid = self.lib.start_session(self.gid, focus_tracked=True)
        self.lib.update_session_progress(sid, 45, int(time.time()))
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?",
                (int(time.time()) - 300, sid),
            )
            self.lib._db.commit()
        self.assertEqual(self.lib.close_stale_sessions(), 1)
        self.assertEqual(self.lib.game_stats(self.gid)["seconds"], 45)

    def test_process_mode_is_default_and_counts_process_time(self):
        launcher = self._launcher(focus.FocusMonitor(backend=""))
        run = launcher.launch(self.lib.get_game(self.gid))
        try:
            self.assertFalse(run.focus_tracked)
            self.assertFalse(run.focus_fallback)
            self.assertEqual(launcher.focus_state(self.gid), "process")
            with self.lib._lock:
                self.lib._db.execute(
                    "UPDATE sessions SET started_at = ? WHERE id = ?",
                    (int(time.time()) - 25, run.session_id),
                )
                self.lib._db.commit()
        finally:
            self._kill(run)
            deadline = time.time() + 3
            while run.popen.poll() is None and time.time() < deadline:
                time.sleep(0.05)
            launcher._tick(run)
        self.assertGreaterEqual(self.lib.game_stats(self.gid)["seconds"], 24)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def test_create_rename_delete_and_multiple_memberships(self):
        gid1 = self.lib.add_game(Game(title="A", exe_path="/tmp/a.exe"))
        gid2 = self.lib.add_game(Game(title="B", exe_path="/tmp/b.exe"))
        c1 = self.lib.create_collection("2026 通关")
        c2 = self.lib.create_collection("剧情神作")
        c3 = self.lib.create_collection("待补 CG")
        with self.assertRaises(ValueError):
            self.lib.create_collection("   ")
        with self.assertRaises(ValueError):
            self.lib.create_collection("剧情神作")

        self.lib.add_game_to_collection(gid1, c1)
        self.lib.add_game_to_collection(gid1, c2)
        self.lib.add_game_to_collection(gid2, c2)
        listed = self.lib.list_collections()
        counts = {c.name: c.game_count for c in listed}
        self.assertEqual(counts["2026 通关"], 1)
        self.assertEqual(counts["剧情神作"], 2)
        self.assertEqual(counts["待补 CG"], 0)

        games = {g.id: g for g in self.lib.list_games()}
        self.assertEqual(set(games[gid1].collection_ids), {c1, c2})
        self.assertEqual(games[gid2].collection_ids, [c2])
        self.assertEqual(
            {c.id for c in self.lib.collections_for_game(gid1)}, {c1, c2}
        )

        self.lib.set_game_collections(gid1, [c3])
        self.assertEqual(self.lib.get_game(gid1).collection_ids, [c3])

        self.assertTrue(self.lib.rename_collection(c2, "剧情神作收藏"))
        with self.assertRaises(ValueError):
            self.lib.rename_collection(c2, "待补 CG")
        names = {c.id: c.name for c in self.lib.list_collections()}
        self.assertEqual(names[c2], "剧情神作收藏")

        # Deleting a collection keeps the games.
        self.assertTrue(self.lib.delete_collection(c2))
        self.assertEqual(len(self.lib.list_games()), 2)
        self.assertEqual(self.lib.get_game(gid2).collection_ids, [])
        # Deleting a game removes its membership rows.
        self.lib.delete_game(gid1)
        self.assertEqual(self.lib.list_collections()[0].game_count, 0)


class NotesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def test_markdown_blocks_and_safety(self):
        blocks = parse_markdown(
            "# 标题\n\n**粗体** *斜体* `code` <script>alert(1)</script>\n\n"
            "- [x] 完成\n- 待办\n\n> 引用\n\n```\nline1\nline2\n```\n\n---\n"
        )
        kinds = [block.kind for block in blocks]
        self.assertEqual(
            kinds,
            ["heading", "paragraph", "list_item", "list_item", "quote", "code", "hr"],
        )
        paragraph = blocks[1]
        self.assertIn("<b>粗体</b>", paragraph.markup)
        self.assertIn("<i>斜体</i>", paragraph.markup)
        self.assertIn("<tt>code</tt>", paragraph.markup)
        self.assertIn("&lt;script&gt;", paragraph.markup)
        self.assertNotIn("<script>", paragraph.markup)
        self.assertEqual(blocks[2].marker, "☑")
        self.assertEqual(blocks[3].marker, "•")
        self.assertEqual(blocks[5].text, "line1\nline2")
        link = render_inline("[站](https://example.com/a?x=1&y=2)")
        self.assertIn('<a href="https://example.com/a?x=1&amp;y=2">站</a>', link)

    def test_long_markdown_notes_and_session_notes_persist(self):
        gid = self.lib.add_game(Game(title="Note Game", exe_path="/tmp/note.exe"))
        long_notes = "# 感想\n\n- 第一条\n- 第二条\n\n**避雷**：补丁 v1.2"
        self.lib.update_game(gid, notes=long_notes)
        self.assertEqual(self.lib.get_game(gid).notes, long_notes)

        sid = self.lib.start_session(gid)
        self.lib.end_session(sid, 0)
        sessions = self.lib.sessions_for(gid)
        self.assertEqual(sessions[0].note, "")
        self.assertTrue(self.lib.update_session_note(sid, "打到共通线"))
        self.assertEqual(self.lib.get_session(sid).note, "打到共通线")
        self.assertEqual(self.lib.sessions_for(gid)[0].note, "打到共通线")
        self.assertEqual(self.lib.recent_sessions()[0][0].note, "打到共通线")

        # Re-importing PotatoVN sessions keeps notes for matching dates.
        self.lib.replace_external_sessions(gid, [(1700000000, 1200)], source="potatovn")
        pvn = [s for s in self.lib.sessions_for(gid) if s.source == "potatovn"][0]
        self.lib.update_session_note(pvn.id, "日汇总备注")
        self.lib.replace_external_sessions(gid, [(1700000000, 1200)], source="potatovn")
        pvn = [s for s in self.lib.sessions_for(gid) if s.source == "potatovn"][0]
        self.assertEqual(pvn.note, "日汇总备注")

    def test_migrates_sessions_table_without_new_columns(self):
        path = Path(self.tmp.name) / "legacy.db"
        con = sqlite3.connect(path)
        con.executescript(
            """
            CREATE TABLE games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL DEFAULT '',
                title_source TEXT NOT NULL DEFAULT 'auto',
                exe_path TEXT NOT NULL UNIQUE,
                work_dir TEXT NOT NULL DEFAULT '',
                args TEXT NOT NULL DEFAULT '',
                launch_mode TEXT NOT NULL DEFAULT 'exec',
                wine_binary TEXT NOT NULL DEFAULT '',
                wine_prefix TEXT NOT NULL DEFAULT '',
                locale TEXT NOT NULL DEFAULT '',
                env_json TEXT NOT NULL DEFAULT '{}',
                vndb_id TEXT NOT NULL DEFAULT '',
                cover_path TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{}',
                engine TEXT NOT NULL DEFAULT '',
                favorite INTEGER NOT NULL DEFAULT 0,
                completed INTEGER NOT NULL DEFAULT 0,
                completed_at INTEGER NOT NULL DEFAULT 0,
                playtime_offset INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                added_at INTEGER NOT NULL DEFAULT 0,
                last_played INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                started_at INTEGER NOT NULL,
                ended_at INTEGER,
                duration INTEGER NOT NULL DEFAULT 0,
                exit_code INTEGER,
                heartbeat INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO games (title, exe_path) VALUES ('Legacy', '/tmp/legacy.exe');
            INSERT INTO sessions (game_id, started_at, ended_at, duration)
                VALUES (1, 1000, 1300, 300);
            """
        )
        con.commit()
        con.close()
        lib = Library(path)
        try:
            session = lib.sessions_for(1)[0]
            self.assertEqual(session.duration, 300)
            self.assertEqual(session.note, "")
            self.assertEqual(session.source, "local")
            gid = lib.create_collection("旧库合集")
            lib.add_game_to_collection(1, gid)
            self.assertEqual(lib.get_game(1).collection_ids, [gid])
            lib.update_session_note(session.id, "旧记录备注")
            self.assertEqual(lib.sessions_for(1)[0].note, "旧记录备注")
        finally:
            lib.close()


if __name__ == "__main__":
    unittest.main()
