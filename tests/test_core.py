"""Tests for the non-GUI parts: name clean-up, matching, storage, launching.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import matcher, scanner, service  # noqa: E402
from galmanager.config import Settings  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.launcher import Launcher  # noqa: E402
from galmanager.models import Game, format_duration, split_playtime  # noqa: E402


VN = {
    "id": "v1",
    "title": "Nagaruboshi -a wish star-",
    "alttitle": "流る星 -a wish star-",
    "titles": [{"lang": "ja", "title": "流る星 -a wish star-", "latin": None},
               {"lang": "zh-Hans", "title": "流转星 -a wish star-", "latin": None}],
    "aliases": ["Nagaruboshi"],
    "released": "2021-06-25",
    "rating": 80.1,
    "votecount": 120,
    "image": {"url": "https://t.vndb.org/cv/00/00000.jpg", "sexual": 0},
    "developers": [{"id": "p1", "name": "Nukuri", "original": "ぬくり"}],
}

VN_FANDISK = {
    "id": "v2",
    "title": "Nagaruboshi Fandisk.",
    "alttitle": "流る星 ふぁんでぃすく。",
    "titles": [],
    "aliases": [],
    "released": "2022-01-01",
    "rating": 70.0,
    "votecount": 5000,
    "image": {"url": "", "sexual": 0},
}


class ScannerTests(unittest.TestCase):
    def test_strips_packaging_noise(self):
        self.assertEqual(
            scanner.strip_noise("[Azarashi Soft] アマカノ3 甜蜜女友3 汉化硬盘版 [无码] [月ノ森汉化组]"),
            "アマカノ3 甜蜜女友3",
        )

    def test_keeps_hyphenated_titles(self):
        cleaned = scanner.strip_noise("9-nine-九次九日九重色")
        self.assertIn("9-nine", cleaned)
        self.assertIn("九次九日九重色", cleaned)

    def test_removes_versions_and_trial(self):
        self.assertEqual(scanner.strip_noise("NUKITASHI - Trial v1.02 [Win]"), "NUKITASHI")

    def test_splits_mixed_scripts(self):
        spins = scanner._split_scripts("アマカノ3 甜蜜女友3")
        self.assertIn("アマカノ3", spins)
        self.assertIn("甜蜜女友3", spins)

    def test_splits_single_mixed_token(self):
        spins = scanner._split_scripts("9-nine-九次九日九重色")
        self.assertIn("9-nine", spins)

    def test_bracket_original_title_is_a_clue(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "天使☆纷扰 RE-BOOT!（天使☆騒々 RE-BOOT！）"
            folder.mkdir()
            exe = folder / "tenshi.exe"
            exe.write_bytes(b"MZ")
            result = scanner.scan(str(exe))
            queries = result.query_list
            self.assertTrue(any("騒々" in q for q in queries), queries)
            self.assertIn("天使", " ".join(queries))

    def test_readme_title_is_mined(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Some Folder"
            folder.mkdir()
            exe = folder / "game.exe"
            exe.write_bytes(b"MZ")
            (folder / "readme.txt").write_text(
                "このゲームについて\nタイトル：星空鉄道とシロの旅\n", encoding="cp932"
            )
            result = scanner.scan(str(exe))
            self.assertIn("星空鉄道とシロの旅", result.readme_titles)
            self.assertTrue(result.candidates)

    def test_engine_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Game"
            folder.mkdir()
            (folder / "data.xp3").write_bytes(b"")
            self.assertIn("KiriKiri", scanner.detect_engine(folder))


class MatcherTests(unittest.TestCase):
    def test_normalize_accents_and_punctuation(self):
        self.assertEqual(matcher.normalize("Café Stella"), "cafestella")
        self.assertEqual(matcher.normalize("さくらの雲＊スカアレットの恋"), "さくらの雲すかあれっとの恋")
        self.assertEqual(matcher.normalize("サクラノ詩"), matcher.normalize("さくらの詩"))

    def test_exact_match_beats_fandisk(self):
        candidates = matcher.rank(
            ["Nagaruboshi"], [VN_FANDISK, VN], {"v1": "Nagaruboshi", "v2": "Nagaruboshi"}
        )
        self.assertEqual(candidates[0].vn["id"], "v1")
        self.assertGreater(candidates[0].score, candidates[1].score)

    def test_matches_chinese_title(self):
        candidates = matcher.rank(["流转星"], [VN, VN_FANDISK])
        self.assertEqual(candidates[0].vn["id"], "v1")
        self.assertEqual(candidates[0].matched_field, "标题")

    def test_is_confident_requires_gap(self):
        a = matcher.Candidate(vn=VN, score=0.95)
        b = matcher.Candidate(vn=VN_FANDISK, score=0.94)
        self.assertFalse(matcher.is_confident([a, b]))
        self.assertTrue(matcher.is_confident([a]))


class MetaTests(unittest.TestCase):
    def test_preferred_title_prefers_chinese(self):
        self.assertEqual(service.preferred_title(VN), "流转星 -a wish star-")

    def test_preferred_title_falls_back_to_original(self):
        meta = dict(VN, titles=[{"lang": "ja", "title": "流る星"}], alttitle="流る星", title="Nagaruboshi")
        self.assertEqual(service.preferred_title(meta), "流る星")

    def test_secondary_title(self):
        self.assertEqual(service.secondary_title(VN), "Nagaruboshi -a wish star-")

    def test_format_duration(self):
        self.assertEqual(format_duration(0), "未游玩")
        self.assertEqual(format_duration(90), "1 分钟")
        self.assertEqual(format_duration(3660), "1 小时 1 分")

    def test_split_playtime(self):
        self.assertEqual(split_playtime(0), (0, 0, 0))
        self.assertEqual(split_playtime(3661), (1, 1, 1))
        self.assertEqual(split_playtime(-5), (0, 0, 0))


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def test_add_and_fetch(self):
        gid = self.lib.add_game(Game(title="Test", exe_path="/tmp/a.exe"))
        game = self.lib.get_game(gid)
        self.assertIsNotNone(game)
        self.assertEqual(game.title, "Test")
        self.assertIsNotNone(self.lib.find_by_exe("/tmp/a.exe"))
        self.assertEqual(len(self.lib.list_games()), 1)

    def test_completed_flag(self):
        gid = self.lib.add_game(Game(title="Done", exe_path="/tmp/done.exe"))
        self.assertEqual(self.lib.get_game(gid).completed, 0)
        self.lib.update_game(gid, completed=True, completed_at=1700000000)
        game = self.lib.get_game(gid)
        self.assertEqual(game.completed, 1)
        self.assertEqual(game.completed_at, 1700000000)
        self.assertEqual(self.lib.overall_stats()["completed"], 1)
        self.lib.update_game(gid, completed=0, completed_at=0)
        self.assertEqual(self.lib.get_game(gid).completed, 0)
        self.assertEqual(self.lib.overall_stats()["completed"], 0)

    def test_edit_playtime_without_sessions(self):
        gid = self.lib.add_game(Game(title="Retro", exe_path="/tmp/retro.exe"))
        self.lib.set_playtime(gid, 7200)
        game = self.lib.list_games()[0]
        self.assertEqual(game.played_seconds, 7200)
        self.assertEqual(self.lib.game_stats(gid)["seconds"], 7200)
        self.assertEqual(self.lib.game_stats(gid)["sessions"], 0)
        stats = self.lib.overall_stats()
        self.assertEqual(stats["seconds"], 7200)
        self.assertEqual(stats["sessions"], 0)

    def test_edit_playtime_and_future_sessions(self):
        gid = self.lib.add_game(Game(title="Long", exe_path="/tmp/long.exe"))
        sid = self.lib.start_session(gid)
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?",
                (int(time.time()) - 120, sid),
            )
            self.lib._db.commit()
        self.lib.end_session(sid, 0)
        tracked = self.lib.game_stats(gid)["seconds"]
        self.assertGreaterEqual(tracked, 119)

        # Set an explicit total that includes past play before using GalManager.
        self.lib.set_playtime(gid, 36000)
        self.assertEqual(self.lib.list_games()[0].played_seconds, 36000)
        self.assertEqual(self.lib.game_stats(gid)["seconds"], 36000)
        self.assertEqual(self.lib.game_stats(gid)["sessions"], 1)
        self.assertEqual(self.lib.overall_stats()["seconds"], 36000)

        # Future tracked sessions add on top of the edited total.
        sid2 = self.lib.start_session(gid)
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?",
                (int(time.time()) - 30, sid2),
            )
            self.lib._db.commit()
        self.lib.end_session(sid2, 0)
        self.assertGreaterEqual(self.lib.game_stats(gid)["seconds"], 36029)
        self.assertEqual(
            self.lib.list_games()[0].played_seconds,
            self.lib.game_stats(gid)["seconds"],
        )

        # Lowering the total below tracked session time clamps the display at 0.
        self.lib.set_playtime(gid, 0)
        self.assertEqual(self.lib.game_stats(gid)["seconds"], 0)
        self.assertEqual(self.lib.list_games()[0].played_seconds, 0)
        self.assertEqual(self.lib.overall_stats()["seconds"], 0)

    def test_migrates_old_database(self):
        path = Path(self.tmp.name) / "old.db"
        con = sqlite3.connect(path)
        con.executescript(
            """
            CREATE TABLE games (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                title        TEXT    NOT NULL DEFAULT '',
                title_source TEXT    NOT NULL DEFAULT 'auto',
                exe_path     TEXT    NOT NULL UNIQUE,
                work_dir     TEXT    NOT NULL DEFAULT '',
                args         TEXT    NOT NULL DEFAULT '',
                launch_mode  TEXT    NOT NULL DEFAULT 'exec',
                wine_binary  TEXT    NOT NULL DEFAULT '',
                wine_prefix  TEXT    NOT NULL DEFAULT '',
                locale       TEXT    NOT NULL DEFAULT '',
                env_json     TEXT    NOT NULL DEFAULT '{}',
                vndb_id      TEXT    NOT NULL DEFAULT '',
                cover_path   TEXT    NOT NULL DEFAULT '',
                meta_json    TEXT    NOT NULL DEFAULT '{}',
                engine       TEXT    NOT NULL DEFAULT '',
                favorite     INTEGER NOT NULL DEFAULT 0,
                notes        TEXT    NOT NULL DEFAULT '',
                added_at     INTEGER NOT NULL DEFAULT 0,
                last_played  INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO games (title, exe_path) VALUES ('Old', '/tmp/old.exe');
            """
        )
        con.commit()
        con.close()
        lib = Library(path)
        try:
            games = lib.list_games()
            self.assertEqual(len(games), 1)
            self.assertEqual(games[0].completed, 0)
            self.assertEqual(games[0].playtime_offset, 0)
            lib.update_game(games[0].id, completed=1, completed_at=123)
            self.assertEqual(lib.get_game(games[0].id).completed, 1)
            self.assertEqual(lib.get_game(games[0].id).completed_at, 123)
            lib.set_playtime(games[0].id, 5400)
            self.assertEqual(lib.game_stats(games[0].id)["seconds"], 5400)
        finally:
            lib.close()

    def test_session_accounting(self):
        gid = self.lib.add_game(Game(title="Test", exe_path="/tmp/a.exe"))
        sid = self.lib.start_session(gid)
        self.assertEqual(len(self.lib.open_sessions()), 1)
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?", (int(time.time()) - 60, sid)
            )
            self.lib._db.commit()
        duration = self.lib.end_session(sid, 0)
        self.assertGreaterEqual(duration, 59)
        stats = self.lib.game_stats(gid)
        self.assertEqual(stats["sessions"], 1)
        self.assertGreaterEqual(stats["seconds"], 59)
        self.assertEqual(self.lib.overall_stats()["games"], 1)

    def test_stale_session_recovery_uses_heartbeat(self):
        gid = self.lib.add_game(Game(title="Test", exe_path="/tmp/a.exe"))
        sid = self.lib.start_session(gid)
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ?, heartbeat = ? WHERE id = ?",
                (int(time.time()) - 300, int(time.time()) - 180, sid),
            )
            self.lib._db.commit()
        self.assertEqual(self.lib.close_stale_sessions(), 1)
        self.assertGreaterEqual(self.lib.game_stats(gid)["seconds"], 119)

    def test_delete_game_cascades(self):
        gid = self.lib.add_game(Game(title="Test", exe_path="/tmp/a.exe"))
        sid = self.lib.start_session(gid)
        self.lib.end_session(sid, 0)
        self.lib.delete_game(gid)
        self.assertEqual(self.lib.list_games(), [])
        self.assertEqual(self.lib.recent_sessions(), [])

    def test_replace_external_sessions_is_idempotent_and_updates_delta(self):
        gid = self.lib.add_game(Game(title="Imported", exe_path="/tmp/imported.exe"))
        sid = self.lib.start_session(gid)
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?",
                (int(time.time()) - 60, sid),
            )
            self.lib._db.commit()
        self.lib.end_session(sid, 0)
        local_seconds = self.lib.game_stats(gid)["seconds"]
        future_played = int(time.time()) + 1000
        result = self.lib.replace_external_sessions(
            gid,
            [(1700000000, 1800), (1700086400, 3600)],
            last_played=future_played,
        )
        self.assertEqual(result["inserted"], 2)
        self.assertEqual(result["imported_seconds"], 5400)
        self.assertEqual(result["delta_seconds"], 5400)
        self.assertEqual(self.lib.game_stats(gid)["seconds"], local_seconds + 5400)
        sessions = self.lib.sessions_for(gid)
        self.assertEqual(sum(1 for s in sessions if s.source == "potatovn"), 2)
        self.assertEqual(sum(1 for s in sessions if s.source == "local"), 1)
        self.assertEqual(self.lib.get_game(gid).last_played, future_played)

        # Re-importing the same data replaces rows instead of duplicating them.
        same = self.lib.replace_external_sessions(
            gid,
            [(1700000000, 1800), (1700086400, 3600)],
            last_played=0,
        )
        self.assertEqual(same["delta_seconds"], 0)
        self.assertEqual(self.lib.game_stats(gid)["seconds"], local_seconds + 5400)
        self.assertEqual(
            sum(1 for s in self.lib.sessions_for(gid) if s.source == "potatovn"), 2
        )

        # Newer PotatoVN data changes total playtime by the difference only.
        updated = self.lib.replace_external_sessions(
            gid, [(1700000000, 600)], last_played=0
        )
        self.assertEqual(updated["delta_seconds"], 600 - 5400)
        pvn_rows = [s for s in self.lib.sessions_for(gid) if s.source == "potatovn"]
        self.assertEqual(len(pvn_rows), 1)
        self.assertEqual(pvn_rows[0].duration, 600)
        self.assertEqual(self.lib.game_stats(gid)["seconds"], local_seconds + 600)

    def test_backup_creates_readable_copy(self):
        gid = self.lib.add_game(Game(title="Backup", exe_path="/tmp/backup.exe"))
        self.lib.set_playtime(gid, 1234)
        backup = self.lib.backup("test-backup")
        self.assertTrue(backup.is_file())
        copy = Library(backup)
        try:
            self.assertEqual(copy.get_game(gid).title, "Backup")
            self.assertEqual(copy.game_stats(gid)["seconds"], 1234)
        finally:
            copy.close()

    def test_play_habits(self):
        gid = self.lib.add_game(Game(title="Habit", exe_path="/tmp/habit.exe"))
        ts = int(time.time()) - 7200
        sid = self.lib.start_session(gid)
        with self.lib._lock:
            self.lib._db.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?", (ts, sid)
            )
            self.lib._db.commit()
        self.lib.end_session(sid, 0)
        habits = self.lib.play_habits()
        local = time.localtime(ts)
        names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        self.assertEqual(habits["sessions"], 1)
        self.assertEqual(habits["active_days"], 1)
        self.assertEqual(habits["top_weekday"], names[local.tm_wday])
        hour = local.tm_hour
        expected_period = (
            "凌晨" if hour < 6 else "上午" if hour < 12 else "下午" if hour < 18 else "晚上"
        )
        self.assertEqual(habits["top_period"], expected_period)
        self.assertGreaterEqual(habits["longest"], 7199)
        self.assertGreaterEqual(habits["average"], 7199)
        self.assertEqual(len(habits["weekdays"]), 7)


class AITests(unittest.TestCase):
    def test_chat_completions_url_normalisation(self):
        from galmanager import ai

        self.assertEqual(
            ai.chat_completions_url("https://api.openai.com/v1"),
            "https://api.openai.com/v1/chat/completions",
        )
        self.assertEqual(
            ai.chat_completions_url("https://api.deepseek.com/v1/"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            ai.chat_completions_url("https://api.deepseek.com"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            ai.chat_completions_url("http://localhost:11434/v1/chat/completions"),
            "http://localhost:11434/v1/chat/completions",
        )
        with self.assertRaises(ai.AIError):
            ai.chat_completions_url("not-a-url")

    def test_profile_only_contains_public_game_data(self):
        from galmanager import ai

        game = Game(
            title="Secret Game",
            exe_path="/home/user/secret/game.exe",
            notes="my private note",
            played_seconds=5400,
            completed=1,
            favorite=1,
            meta_json=json.dumps(
                {
                    "rating": 81.2,
                    "released": "2020-05-01",
                    "tags": [
                        {"name": "Romance", "rating": 2.5, "spoiler": 0},
                        {"name": "Spoiler Tag", "rating": 3, "spoiler": 1},
                    ],
                }
            ),
        )
        idle = Game(title="Idle Game", exe_path="/home/user/idle.exe", played_seconds=0)
        profile = ai.build_profile([game, idle], {"sessions": 2})
        raw = json.dumps(profile, ensure_ascii=False)
        self.assertNotIn("/home/user", raw)
        self.assertNotIn("my private note", raw)
        self.assertEqual(profile["summary"]["total_games"], 2)
        self.assertEqual(profile["summary"]["played_games"], 1)
        self.assertEqual(profile["summary"]["completed_games"], 1)
        self.assertEqual(profile["summary"]["total_hours"], 1.5)
        self.assertEqual(profile["summary"]["sessions"], 2)
        played = next(row for row in profile["games"] if row["title"] == "Secret Game")
        self.assertEqual(played["hours"], 1.5)
        self.assertEqual(played["tags"], ["Romance"])
        self.assertEqual(played["year"], "2020")
        messages = ai.build_messages(profile)
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("毒舌", messages[0]["content"])
        self.assertIn("罪状清算", messages[0]["content"])
        self.assertIn("严厉", messages[1]["content"])
        self.assertIn("Secret Game", messages[1]["content"])

    def test_chat_completion_request_and_response(self):
        from unittest import mock

        from galmanager import ai

        class FakeResponse:
            def __init__(self, body: bytes) -> None:
                self.body = body

            def read(self) -> bytes:
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        body = json.dumps(
            {"choices": [{"message": {"content": "  犀利锐评  "}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        with mock.patch(
            "galmanager.ai.urllib.request.urlopen", return_value=FakeResponse(body)
        ) as mocked:
            text = ai.chat_completion(
                "https://example.com/v1",
                "test-model",
                "sk-test",
                [{"role": "user", "content": "hi"}],
            )
            self.assertEqual(text, "犀利锐评")
            request = mocked.call_args.args[0]
            self.assertEqual(
                request.full_url, "https://example.com/v1/chat/completions"
            )
            self.assertEqual(request.get_header("Authorization"), "Bearer sk-test")
            payload = json.loads(request.data.decode("utf-8"))
            self.assertEqual(payload["model"], "test-model")
            self.assertEqual(payload["messages"][0]["content"], "hi")

        with self.assertRaises(ai.AIError):
            ai.chat_completion("", "m", "k", [])
        with self.assertRaises(ai.AIError):
            ai.chat_completion("https://example.com/v1", "m", "", [])

    def test_chat_completion_surfaces_http_error(self):
        import io
        import urllib.error
        from unittest import mock

        from galmanager import ai

        error = urllib.error.HTTPError(
            "https://example.com/v1/chat/completions",
            401,
            "Unauthorized",
            {},
            io.BytesIO(
                json.dumps({"error": {"message": "Invalid API key"}}).encode("utf-8")
            ),
        )
        with mock.patch("galmanager.ai.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ai.AIError) as ctx:
                ai.chat_completion(
                    "https://example.com/v1", "m", "bad", [{"role": "user"}]
                )
        self.assertIn("401", str(ctx.exception))
        self.assertIn("Invalid API key", str(ctx.exception))

    def test_markdown_to_pango_escapes_and_formats(self):
        from galmanager import ai

        markup = ai.markdown_to_pango(
            "## 标题\n**粗体** *斜体* `code` <script>alert(1)</script>\n- 列表"
        )
        self.assertIn('<span weight="bold" size="large">标题</span>', markup)
        self.assertIn("<b>粗体</b>", markup)
        self.assertIn("<i>斜体</i>", markup)
        self.assertIn("<tt>code</tt>", markup)
        self.assertIn("&lt;script&gt;", markup)
        self.assertNotIn("<script>", markup)
        self.assertIn("• 列表", markup)


class PotatoVNTests(unittest.TestCase):
    def test_invalid_database_file_is_rejected(self):
        from galmanager import potatovn

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "not_pvn.db"
            path.write_bytes(b"not a litedb file")
            with self.assertRaises(potatovn.PotatoVNError):
                potatovn.parse_pvn_database(path)

    def test_daily_sessions_merge_records_and_parse_dates(self):
        from galmanager import potatovn

        records = [
            {
                "played_time": {"2025/5/7": 60, "2025/5/8": 30},
                "last_play_ms": 1740000000000,
                "play_count": 2,
            },
            {
                "played_time": {"2025/5/7": 15, "2025-05-09": 5},
                "last_play_ms": 1730000000000,
                "play_count": 1,
            },
        ]
        sessions, last_played, play_count = potatovn.daily_sessions_for(records)
        self.assertEqual(len(sessions), 3)
        self.assertEqual(sum(seconds for _ts, seconds in sessions), (75 + 30 + 5) * 60)
        self.assertEqual(play_count, 3)
        self.assertEqual(last_played, 1740000000)
        # Sorted by date.
        self.assertEqual([ts for ts, _s in sessions], sorted(ts for ts, _s in sessions))

    def test_matching_vndb_title_folder_and_skipping_unknown(self):
        from galmanager import potatovn

        games = [
            Game(id=1, title="白色相簿2", vndb_id="v7771", exe_path="/g/wa2/game.exe"),
            Game(
                id=2,
                title="保健室的老师与沉迷吹泡泡的助手",
                exe_path="/games/爱吹泡泡的助手/hokejyo.exe",
            ),
            Game(id=3, title="Summer Pockets", vndb_id="v20424", exe_path="/g/sp.exe"),
            Game(id=4, title="甜蜜女友2+", exe_path="/g/amakano.exe"),
        ]
        records = [
            {
                "name": "WHITE ALBUM2",
                "names": ["WHITE ALBUM2"],
                "ids": {"vndb": "7771"},
                "played_minutes": 540,
            },
            {
                "name": "爱吹泡泡的助手",
                "names": ["爱吹泡泡的助手"],
                "ids": {"vndb": ""},
                "played_minutes": 218,
            },
            {
                "name": "Summer Pockets REFLECTION BLUE",
                "names": ["Summer Pockets REFLECTION BLUE"],
                "ids": {"vndb": "20424"},
                "played_minutes": 87,
            },
            {
                "name": "Summer Pockets Ver2.1最终版",
                "names": ["Summer Pockets Ver2.1最终版"],
                "ids": {"vndb": ""},
                "played_minutes": 1394,
            },
            {
                "name": "甜蜜女友 2 +",
                "names": ["甜蜜女友 2 +"],
                "ids": {"vndb": ""},
                "played_minutes": 267,
            },
            {
                "name": "Narcissu 10th Anniversary Anthology Project",
                "names": ["Narcissu 10th Anniversary Anthology Project"],
                "ids": {"vndb": ""},
                "played_minutes": 188,
            },
        ]
        matches, skipped = potatovn.match_records_to_games(games, records)
        self.assertIn(1, matches)
        self.assertIn(2, matches)
        self.assertIn(4, matches)
        self.assertEqual(len(matches[3]), 2)
        self.assertEqual([rec["name"] for rec in skipped], [
            "Narcissu 10th Anniversary Anthology Project"
        ])

    def test_import_records_existing_games_and_reimport_updates(self):
        from galmanager import potatovn

        with tempfile.TemporaryDirectory() as tmp:
            lib = Library(Path(tmp) / "lib.db")
            try:
                gid = lib.add_game(
                    Game(title="Test Game", exe_path="/tmp/test/game.exe")
                )
                other = lib.add_game(Game(title="Other", exe_path="/tmp/other.exe"))
                base = {
                    "name": "Test Game",
                    "names": ["Test Game"],
                    "ids": {"vndb": ""},
                    "played_time": {"2025/1/1": 60, "2025/1/2": 30},
                    "played_minutes": 90,
                    "play_count": 0,
                    "last_play_ms": 1735800000000,
                }
                unknown = {
                    "name": "Missing Game",
                    "names": ["Missing Game"],
                    "ids": {"vndb": ""},
                    "played_time": {"2025/1/1": 30},
                    "played_minutes": 30,
                    "play_count": 0,
                    "last_play_ms": 0,
                }
                first = potatovn.import_pvn_records(lib, [base, unknown])
                self.assertEqual(first["updated_games"], 1)
                self.assertEqual(first["imported_sessions"], 2)
                self.assertEqual(first["imported_seconds"], 5400)
                self.assertEqual([item["name"] for item in first["skipped"]], ["Missing Game"])
                self.assertTrue(Path(first["backup"]).is_file())
                self.assertEqual(lib.game_stats(gid)["seconds"], 5400)
                self.assertEqual(lib.game_stats(other)["seconds"], 0)
                self.assertEqual(len(lib.sessions_for(gid)), 2)
                self.assertEqual(len(lib.list_games()), 2)

                updated = dict(
                    base,
                    played_time={"2025/1/1": 120, "2025/1/2": 30},
                    played_minutes=150,
                )
                second = potatovn.import_pvn_records(lib, [updated])
                self.assertEqual(second["delta_seconds"], 3600)
                self.assertEqual(lib.game_stats(gid)["seconds"], 9000)
                self.assertEqual(len(lib.sessions_for(gid)), 2)
                self.assertEqual(second["updated_games"], 1)
            finally:
                lib.close()


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.lib = Library(base / "test.db")
        self.settings = Settings(base / "settings.json")
        self.game_exe = base / "fake game.exe"
        self.game_exe.write_text("#!/bin/sh\nsleep 20\n")
        self.game_exe.chmod(self.game_exe.stat().st_mode | stat.S_IEXEC)
        self.wine = base / "wine"
        self.wine.write_text("#!/bin/sh\nsleep 20\n")
        self.wine.chmod(self.wine.stat().st_mode | stat.S_IEXEC)
        self.launcher = Launcher(self.lib, self.settings)
        self.finished = []
        self.launcher.on_finished.append(lambda gid, d, c: self.finished.append((gid, d, c)))
        self.gid = self.lib.add_game(
            Game(title="Fake", exe_path=str(self.game_exe), work_dir=str(base), wine_binary=str(self.wine))
        )

    def tearDown(self):
        self.launcher.stop(self.gid)
        time.sleep(0.5)
        self.lib.close()
        self.tmp.cleanup()

    def test_launch_and_stop_records_session(self):
        game = self.lib.get_game(self.gid)
        run = self.launcher.launch(game)
        self.assertGreater(run.pid, 0)
        self.assertTrue(self.launcher.is_running(self.gid))
        time.sleep(1.5)
        self.launcher.stop(self.gid)
        deadline = time.time() + 15
        while self.launcher.is_running(self.gid) and time.time() < deadline:
            time.sleep(0.2)
        self.assertFalse(self.launcher.is_running(self.gid))
        self.assertEqual(len(self.finished), 1)
        self.assertGreaterEqual(self.lib.game_stats(self.gid)["seconds"], 1)

    def test_double_launch_is_rejected(self):
        game = self.lib.get_game(self.gid)
        self.launcher.launch(game)
        from galmanager.launcher import LaunchError

        with self.assertRaises(LaunchError):
            self.launcher.launch(game)

    def test_uninstalled_locale_is_not_forced(self):
        from galmanager import launcher as launcher_mod

        game = Game(
            title="Locale",
            exe_path=str(self.game_exe),
            work_dir=str(Path(self.tmp.name)),
            wine_binary=str(self.wine),
            locale="xx_XX.UTF-8",
        )
        env = self.launcher.build_env(game)
        self.assertNotEqual(env.get("LC_ALL"), "xx_XX.UTF-8")
        self.assertNotEqual(env.get("LANG"), "xx_XX.UTF-8")
        self.assertTrue(any("语言环境" in w for w in self.launcher.preflight(game)))
        if launcher_mod._locale_supported("C.UTF-8"):
            game.locale = "C.UTF-8"
            env = self.launcher.build_env(game)
            self.assertEqual(env.get("LC_ALL"), "C.UTF-8")
            self.assertEqual(env.get("LANG"), "C.UTF-8")


if __name__ == "__main__":
    unittest.main()
