"""Tests for the annual report data aggregation service."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import annual_report  # noqa: E402
from galmanager.annual_report import (  # noqa: E402
    build_ai_profile,
    build_annual_report,
    normalize_year,
)
from galmanager.db import SCHEMA_VERSION, Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_ANNUAL_REPORT,
    ERR_ANNUAL_YEAR,
    ERROR_CODES,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402


def local_ts(
    year: int,
    month: int,
    day: int,
    hour: int = 12,
    minute: int = 0,
) -> int:
    return int(time.mktime((year, month, day, hour, minute, 0, 0, 0, -1)))


def game_row(
    title: str,
    *,
    added_at: int,
    meta: dict | None = None,
    meta_json: str | None = None,
    cover_path: str = "",
    favorite: bool = False,
    completed: bool = False,
    completed_at: int = 0,
    exe_path: str | None = None,
    notes: str = "",
    work_dir: str = "",
    args: str = "",
    env_json: str = "{}",
) -> Game:
    if meta_json is None:
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
    return Game(
        title=title,
        exe_path=exe_path or f"/games/{title}.exe",
        work_dir=work_dir,
        args=args,
        env_json=env_json,
        cover_path=cover_path,
        meta_json=meta_json,
        favorite=int(favorite),
        completed=int(completed),
        completed_at=completed_at,
        notes=notes,
        added_at=added_at,
    )


class AnnualReportTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "library.db"
        self.lib = Library(self.db_path)

    def tearDown(self):
        self.lib.close()
        self._tmp.cleanup()

    def add_game(self, title: str, **kwargs) -> int:
        if "added_at" not in kwargs:
            kwargs["added_at"] = local_ts(2024, 1, 1)
        return self.lib.add_game(game_row(title, **kwargs))

    def add_session(
        self,
        game_id: int,
        started_at: int,
        duration: int,
        source: str = "local",
    ) -> int:
        return self.lib.add_session(
            game_id, started_at, duration, source=source
        )

    def insert_open_session(self, game_id: int, started_at: int, duration: int):
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "INSERT INTO sessions (game_id, started_at, ended_at, duration, source) "
                "VALUES (?, ?, NULL, ?, 'local')",
                (game_id, started_at, duration),
            )
            conn.commit()
        finally:
            conn.close()


class AnnualReportTests(AnnualReportTestBase):
    def _seed_full_2024(self):
        org = {
            "orgId": "100",
            "name": "Type-Moon",
            "chineseName": "型月",
        }
        alpha_meta = {
            "rating": 8.5,
            "tags": [
                {"name": "Romance", "rating": 2.5},
                {"name": "Romance", "rating": 3.0},
                {"name": "Comedy", "rating": 2.5},
                {"name": "Hidden", "rating": 3.0, "spoiler": True},
                {"name": "Low", "rating": 1.0},
            ],
            "ymgal": {"organization": org},
        }
        beta_meta = {
            "rating": 9.2,
            "tags": [{"name": "Romance", "rating": 2.5}],
            "developers": [{"name": "Type-Moon", "original": "TYPE-MOON"}],
        }
        delta_meta = {
            "rating": 7.0,
            "tags": [{"name": "UnknownTag", "rating": 2.0}],
        }
        alpha = self.add_game(
            "Alpha",
            added_at=local_ts(2024, 1, 5, 10),
            meta=alpha_meta,
            cover_path="/covers/alpha.png",
            favorite=True,
            completed=True,
            completed_at=local_ts(2024, 12, 20, 10),
            notes="secret note",
            work_dir="/secret/work",
            args="--secret-arg",
            env_json='{"SECRET_ENV": "1"}',
            exe_path="/secret/alpha.exe",
        )
        beta = self.add_game(
            "Beta",
            added_at=local_ts(2024, 2, 1, 10),
            meta=beta_meta,
            cover_path="/covers/beta.png",
        )
        gamma = self.add_game(
            "Gamma",
            added_at=local_ts(2023, 3, 1, 10),
            favorite=True,
            completed=True,
            completed_at=local_ts(2023, 5, 1, 10),
        )
        delta = self.add_game(
            "Delta",
            added_at=local_ts(2024, 3, 1, 10),
            meta=delta_meta,
            completed=True,
            completed_at=local_ts(2025, 1, 2, 10),
        )
        self.add_game("Unused", added_at=local_ts(2022, 4, 1, 10))
        self.add_game(
            "Old Finished",
            added_at=local_ts(2020, 4, 1, 10),
            completed=True,
            completed_at=local_ts(2021, 4, 2, 10),
        )

        # 2024 sessions: G1 4, G2 1, G4 1
        self.add_session(alpha, local_ts(2024, 1, 10, 23, 30), 3600, "local")
        self.add_session(alpha, local_ts(2024, 3, 5, 8, 0), 1800, "manual")
        self.add_session(alpha, local_ts(2024, 3, 5, 9, 0), 7200, "PotatoVN")
        self.add_session(alpha, local_ts(2024, 12, 31, 23, 0), 7200, "local")
        self.add_session(beta, local_ts(2024, 3, 5, 23, 0), 5400, "local")
        self.add_session(delta, local_ts(2024, 6, 1, 10, 0), 600, "manual")
        # Excluded: previous year, next year, open session, offset.
        self.add_session(alpha, local_ts(2023, 12, 31, 23, 50), 1200, "local")
        self.add_session(beta, local_ts(2025, 1, 1, 0, 10), 900, "local")
        self.insert_open_session(alpha, local_ts(2024, 7, 1, 10, 0), 5000)
        self.lib.update_game(alpha, playtime_offset=999999)
        self.add_session(gamma, local_ts(2023, 6, 1, 12, 0), 800, "manual")
        return alpha, beta, gamma, delta

    def test_full_year_dimensions(self):
        self._seed_full_2024()
        now_ts = local_ts(2027, 6, 15, 12)
        report = build_annual_report(self.lib, 2024, now=now_ts)

        self.assertEqual(report["year"], 2024)
        self.assertEqual(report["generated_at"], now_ts)
        self.assertEqual(
            report["available_years"],
            [2027, 2025, 2024, 2023, 2022, 2021, 2020],
        )

        overview = report["overview"]
        self.assertEqual(overview["total_seconds"], 25800)
        self.assertEqual(overview["session_count"], 6)
        self.assertEqual(overview["games_played"], 3)
        self.assertEqual(overview["active_days"], 4)
        self.assertEqual(overview["completed_games"], 1)
        self.assertEqual(overview["added_games"], 3)
        self.assertEqual(overview["favorite_games"], 1)

        monthly = report["monthly"]
        self.assertEqual(len(monthly), 12)
        self.assertEqual(monthly[0], {"month": 1, "seconds": 3600, "sessions": 1})
        self.assertEqual(monthly[2], {"month": 3, "seconds": 14400, "sessions": 3})
        self.assertEqual(monthly[5], {"month": 6, "seconds": 600, "sessions": 1})
        self.assertEqual(monthly[11], {"month": 12, "seconds": 7200, "sessions": 1})
        self.assertEqual(sum(item["seconds"] for item in monthly), 25800)
        self.assertEqual(report["top_month"], 3)

        daily = report["daily"]
        self.assertEqual(len(daily), 366)
        self.assertEqual(daily["2024-01-10"], 3600)
        self.assertEqual(daily["2024-03-05"], 14400)
        self.assertEqual(daily["2024-06-01"], 600)
        self.assertEqual(daily["2024-12-31"], 7200)
        self.assertEqual(daily["2024-02-29"], 0)

        self.assertEqual(
            report["weekday_seconds"], [0, 21600, 3600, 0, 0, 600, 0]
        )
        self.assertEqual(report["weekday_names"][0], "周一")
        self.assertEqual(report["top_weekday"], "周二")
        self.assertEqual(
            report["period_seconds"],
            {"凌晨": 0, "上午": 9600, "下午": 0, "晚上": 16200},
        )
        self.assertEqual(report["top_period"], "晚上")

        top_games = report["top_games"]
        self.assertEqual([item["title"] for item in top_games], ["Alpha", "Beta", "Delta"])
        alpha = top_games[0]
        self.assertEqual(alpha["seconds"], 19800)
        self.assertEqual(alpha["sessions"], 4)
        self.assertEqual(alpha["cover_path"], "/covers/alpha.png")
        self.assertEqual(alpha["rating"], 8.5)
        self.assertEqual(alpha["brand"], "型月")
        self.assertEqual(top_games[1]["brand"], "型月")
        self.assertEqual(top_games[2]["brand"], "未知品牌")
        self.assertEqual(top_games[2]["rating"], 7.0)

        self.assertEqual(len(report["completed_list"]), 1)
        completed = report["completed_list"][0]
        self.assertEqual(completed["title"], "Alpha")
        self.assertEqual(completed["date"], "2024-12-20")
        self.assertEqual(
            completed["completed_at"], local_ts(2024, 12, 20, 10)
        )

        bests = report["bests"]
        self.assertEqual(bests["longest_session"]["title"], "Alpha")
        self.assertEqual(bests["longest_session"]["seconds"], 7200)
        self.assertEqual(bests["longest_session"]["date"], "2024-03-05")
        self.assertEqual(bests["longest_game"]["title"], "Alpha")
        self.assertEqual(bests["longest_game"]["seconds"], 19800)
        self.assertEqual(bests["most_sessions_game"]["title"], "Alpha")
        self.assertEqual(bests["most_sessions_game"]["sessions"], 4)
        self.assertEqual(bests["highest_rated_game"]["title"], "Beta")
        self.assertEqual(bests["highest_rated_game"]["rating"], 9.2)
        self.assertEqual(bests["earliest_session"]["date"], "2024-01-10")
        self.assertEqual(bests["latest_session"]["date"], "2024-12-31")

        brands = report["brands"]
        self.assertEqual(brands[0], {"name": "型月", "seconds": 25200, "games": 2})
        self.assertEqual(brands[1], {"name": "未知品牌", "seconds": 600, "games": 1})

        tags = report["tags"]
        self.assertEqual(tags[0]["name"], "Romance")
        self.assertEqual(tags[0]["label"], "恋爱")
        self.assertEqual(tags[0]["seconds"], 28800)
        self.assertEqual(tags[0]["games"], 2)
        self.assertEqual(tags[1]["name"], "Comedy")
        self.assertEqual(tags[1]["label"], "搞笑")
        self.assertEqual(tags[1]["seconds"], 21600)
        self.assertEqual(tags[2]["name"], "UnknownTag")
        self.assertEqual(tags[2]["label"], "UnknownTag")
        self.assertEqual(tags[2]["seconds"], 2400)
        tag_names = {item["name"] for item in tags}
        self.assertNotIn("Hidden", tag_names)
        self.assertNotIn("Low", tag_names)

        distribution = report["duration_distribution"]
        self.assertEqual(len(distribution), 5)
        self.assertEqual(
            [(item["label"], item["count"], item["seconds"]) for item in distribution],
            [
                ("<30 分钟", 1, 600),
                ("30-60 分钟", 1, 1800),
                ("1-2 小时", 2, 9000),
                ("2-4 小时", 2, 14400),
                ("≥4 小时", 0, 0),
            ],
        )
        self.assertEqual(distribution[0]["min_seconds"], 0)
        self.assertEqual(distribution[0]["max_seconds"], 1800)
        self.assertIsNone(distribution[-1]["max_seconds"])

    def test_report_and_ai_profile_do_not_leak_sensitive_fields(self):
        self._seed_full_2024()
        report = build_annual_report(
            self.lib, 2024, now=local_ts(2027, 6, 15, 12)
        )
        raw = json.dumps(report, ensure_ascii=False)
        for forbidden in (
            "/secret/alpha.exe",
            "/secret/work",
            "--secret-arg",
            "SECRET_ENV",
            "secret note",
            "exe_path",
            "work_dir",
            "env_json",
            "notes",
        ):
            self.assertNotIn(forbidden, raw)

        profile = report["ai_profile"]
        self.assertEqual(profile, build_ai_profile(report))
        profile_raw = json.dumps(profile, ensure_ascii=False)
        self.assertNotIn("cover_path", profile_raw)
        self.assertNotIn("/covers/alpha.png", profile_raw)
        self.assertEqual(profile["top_games"][0]["title"], "Alpha")
        self.assertEqual(profile["top_games"][0]["brand"], "型月")

        poisoned = json.loads(json.dumps(report, ensure_ascii=False))
        poisoned["api_api_key"] = "sk-secret-key"
        poisoned["overview"]["exe_path"] = "/secret/game.exe"
        poisoned["top_games"][0]["cover_path"] = "/secret/cover.png"
        poisoned["top_games"][0]["notes"] = "private note"
        poisoned["bests"]["longest_session"]["work_dir"] = "/secret/work"
        poisoned["bests"]["longest_game"]["env_json"] = "{}"
        sanitized = build_ai_profile(poisoned)
        sanitized_raw = json.dumps(sanitized, ensure_ascii=False)
        for forbidden in (
            "sk-secret-key",
            "/secret",
            "private note",
            "cover_path",
            "exe_path",
            "notes",
            "work_dir",
            "env_json",
        ):
            self.assertNotIn(forbidden, sanitized_raw)

    def test_leap_year_common_year_and_empty_year_structure(self):
        now_ts = local_ts(2027, 1, 1, 0, 0)
        leap = build_annual_report(self.lib, 2024, now=now_ts)
        self.assertEqual(len(leap["daily"]), 366)
        self.assertEqual(next(iter(leap["daily"])), "2024-01-01")
        self.assertEqual(list(leap["daily"])[-1], "2024-12-31")

        common = build_annual_report(self.lib, 2025, now=now_ts)
        self.assertEqual(len(common["daily"]), 365)
        self.assertEqual(list(common["daily"])[-1], "2025-12-31")

        empty = build_annual_report(self.lib, 2019, now=now_ts)
        self.assertEqual(empty["year"], 2019)
        self.assertEqual(empty["overview"], {
            "total_seconds": 0,
            "session_count": 0,
            "games_played": 0,
            "active_days": 0,
            "completed_games": 0,
            "added_games": 0,
            "favorite_games": 0,
        })
        self.assertEqual(len(empty["monthly"]), 12)
        self.assertTrue(all(item == {"month": i, "seconds": 0, "sessions": 0}
                            for i, item in enumerate(empty["monthly"], 1)))
        self.assertEqual(len(empty["daily"]), 365)
        self.assertTrue(all(seconds == 0 for seconds in empty["daily"].values()))
        self.assertEqual(empty["weekday_seconds"], [0] * 7)
        self.assertEqual(empty["weekday_names"][-1], "周日")
        self.assertEqual(empty["top_weekday"], "—")
        self.assertEqual(
            empty["period_seconds"],
            {"凌晨": 0, "上午": 0, "下午": 0, "晚上": 0},
        )
        self.assertEqual(empty["top_period"], "—")
        self.assertEqual(empty["top_month"], 0)
        self.assertEqual(empty["top_games"], [])
        self.assertEqual(empty["completed_list"], [])
        self.assertEqual(
            empty["bests"],
            {
                "longest_session": None,
                "longest_game": None,
                "most_sessions_game": None,
                "highest_rated_game": None,
                "earliest_session": None,
                "latest_session": None,
            },
        )
        self.assertEqual(empty["brands"], [])
        self.assertEqual(empty["tags"], [])
        self.assertEqual(len(empty["duration_distribution"]), 5)
        self.assertTrue(all(item["count"] == 0 and item["seconds"] == 0
                            for item in empty["duration_distribution"]))
        self.assertEqual(empty["ai_profile"]["year"], 2019)
        json.dumps(empty, ensure_ascii=False)

    def test_weekday_and_period_boundaries(self):
        game_id = self.add_game("Hours", added_at=local_ts(2024, 1, 1))
        for hour in (5, 6, 11, 12, 17, 18, 23):
            self.add_session(
                game_id, local_ts(2024, 5, 6, hour, 0), 100, "manual"
            )
        report = build_annual_report(
            self.lib, 2024, now=local_ts(2027, 1, 1)
        )
        self.assertEqual(
            report["period_seconds"],
            {"凌晨": 100, "上午": 200, "下午": 200, "晚上": 200},
        )
        self.assertEqual(report["top_period"], "上午")
        # 2024-05-06 is a Monday.
        self.assertEqual(report["weekday_seconds"][0], 700)
        self.assertEqual(report["top_weekday"], "周一")

    def test_duration_distribution_boundaries(self):
        game_id = self.add_game("Bins", added_at=local_ts(2023, 1, 1))
        durations = [1799, 1800, 3599, 3600, 7199, 7200, 14399, 14400]
        for index, duration in enumerate(durations):
            self.add_session(
                game_id,
                local_ts(2023, 1, 1 + index, 12, 0),
                duration,
                "manual",
            )
        report = build_annual_report(
            self.lib, 2023, now=local_ts(2027, 1, 1)
        )
        distribution = report["duration_distribution"]
        self.assertEqual([item["count"] for item in distribution], [1, 2, 2, 2, 1])
        self.assertEqual(
            [item["seconds"] for item in distribution],
            [1799, 5399, 10799, 21599, 14400],
        )

    def test_completed_added_favorite_definitions(self):
        played = self.add_game(
            "Played Favorite",
            added_at=local_ts(2024, 2, 1),
            favorite=True,
        )
        unplayed = self.add_game(
            "Unplayed Favorite",
            added_at=local_ts(2024, 3, 1),
            favorite=True,
            completed=True,
            completed_at=local_ts(2024, 4, 1),
        )
        self.add_game(
            "Completed Last Year",
            added_at=local_ts(2023, 3, 1),
            completed=True,
            completed_at=local_ts(2023, 4, 1),
        )
        self.add_session(played, local_ts(2024, 5, 1, 10, 0), 1200, "local")

        report = build_annual_report(
            self.lib, 2024, now=local_ts(2027, 1, 1)
        )
        self.assertEqual(report["overview"]["completed_games"], 1)
        self.assertEqual(report["overview"]["added_games"], 2)
        self.assertEqual(report["overview"]["favorite_games"], 1)
        self.assertEqual(report["completed_list"][0]["title"], "Unplayed Favorite")

    def test_top_games_limit_and_tie_order(self):
        titles = ["Zeta", "Alpha"]
        tie = []
        for title in titles:
            game_id = self.add_game(title, added_at=local_ts(2022, 1, 1))
            self.add_session(game_id, local_ts(2022, 1, 2, 12, 0), 1200, "manual")
            tie.append(game_id)
        top_id = self.add_game("Highest", added_at=local_ts(2022, 1, 1))
        self.add_session(top_id, local_ts(2022, 1, 3, 12, 0), 2400, "manual")
        for index in range(9):
            game_id = self.add_game(f"Extra{index}", added_at=local_ts(2022, 1, 1))
            self.add_session(
                game_id,
                local_ts(2022, 1, 4 + index, 12, 0),
                100 + index * 10,
                "manual",
            )
        report = build_annual_report(
            self.lib, 2022, now=local_ts(2027, 1, 1)
        )
        top_games = report["top_games"]
        self.assertEqual(len(top_games), 10)
        self.assertEqual(top_games[0]["title"], "Highest")
        self.assertEqual(top_games[1]["title"], "Alpha")
        self.assertEqual(top_games[2]["title"], "Zeta")
        seconds = [item["seconds"] for item in top_games]
        self.assertEqual(seconds, sorted(seconds, reverse=True))

    def test_available_years_sorted_includes_current_and_validation(self):
        game_id = self.add_game(
            "Years",
            added_at=local_ts(2021, 2, 1),
            completed=True,
            completed_at=local_ts(2020, 3, 1),
        )
        self.add_session(game_id, local_ts(2019, 4, 1, 12, 0), 600, "manual")
        self.add_session(game_id, local_ts(2023, 4, 1, 12, 0), 600, "manual")

        years = annual_report.available_years(
            self.lib, now=local_ts(2027, 6, 1)
        )
        self.assertEqual(years, [2027, 2023, 2021, 2020, 2019])
        self.assertEqual(years, sorted(set(years), reverse=True))

        default_report = build_annual_report(
            self.lib, now=local_ts(2026, 8, 1)
        )
        self.assertEqual(default_report["year"], 2026)
        self.assertIn(2026, default_report["available_years"])
        self.assertEqual(
            build_annual_report(
                self.lib, "2023", now=local_ts(2027, 1, 1)
            )["year"],
            2023,
        )

        self.assertEqual(normalize_year(" 2024 ", now=local_ts(2027, 1, 1)), 2024)
        self.assertEqual(normalize_year(None, now=local_ts(2027, 1, 1)), 2027)
        for bad in (0, -1, 1969, 9999, "abc", "", "20.24", 2024.5, True, [], None):
            if bad is None:
                continue
            with self.subTest(bad=bad):
                with self.assertRaises(GalManagerError) as ctx:
                    normalize_year(bad)
                self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_YEAR)
                self.assertIn("GM-ANN-0002", str(ctx.exception))
        with self.assertRaises(GalManagerError) as ctx:
            build_annual_report(self.lib, "not-a-year")
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_YEAR)
        with self.assertRaises(GalManagerError) as ctx:
            annual_report.available_years(self.lib, now="bad-now")
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_YEAR)

    def test_corrupt_meta_unknown_brand_and_no_global_state_change(self):
        corrupt = self.add_game(
            "Broken Meta",
            added_at=local_ts(2024, 1, 1),
            meta_json="{broken json",
            cover_path="",
        )
        no_meta = self.add_game("No Meta", added_at=local_ts(2024, 1, 2))
        self.add_session(corrupt, local_ts(2024, 2, 2, 10, 0), 900, "manual")
        self.add_session(no_meta, local_ts(2024, 2, 3, 10, 0), 300, "potatovn")

        report = build_annual_report(
            self.lib, 2024, now=local_ts(2027, 1, 1)
        )
        self.assertEqual(report["overview"]["total_seconds"], 1200)
        self.assertEqual(report["overview"]["session_count"], 2)
        self.assertEqual(len(report["top_games"]), 2)
        self.assertTrue(all(game["brand"] == "未知品牌" for game in report["top_games"]))
        self.assertTrue(
            all(item["name"] == "未知品牌" and item["seconds"] == 1200
                and item["games"] == 2 for item in report["brands"])
        )
        self.assertTrue(all(game["rating"] is None for game in report["top_games"]))
        self.assertEqual(report["tags"], [])
        self.assertIsNone(report["bests"]["highest_rated_game"])

        conn = sqlite3.connect(str(self.db_path))
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        finally:
            conn.close()
        self.assertEqual(SCHEMA_VERSION, 6)
        self.assertEqual(version, 6)
        self.assertNotIn("annual_report", tables)
        self.assertIn("games", tables)
        self.assertIn("sessions", tables)

    def test_error_codes_registered_and_query_failure_wrapper(self):
        self.assertIn(ERR_ANNUAL_REPORT, ERROR_CODES)
        self.assertIn(ERR_ANNUAL_YEAR, ERROR_CODES)
        self.assertEqual(ERR_ANNUAL_REPORT, "GM-ANN-0001")
        self.assertEqual(ERR_ANNUAL_YEAR, "GM-ANN-0002")

        class BrokenLibrary:
            def annual_year_sources(self):
                raise sqlite3.OperationalError("database is locked")

            def annual_sessions(self, start_ts, end_ts):
                raise sqlite3.OperationalError("database is locked")

        with self.assertRaises(GalManagerError) as ctx:
            annual_report.available_years(BrokenLibrary())
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_REPORT)
        self.assertEqual(ctx.exception.stage, "annual_report.available_years")
        self.assertIn("GM-ANN-0001", str(ctx.exception))

        with self.assertRaises(GalManagerError) as ctx:
            build_annual_report(
                BrokenLibrary(), 2024, now=local_ts(2027, 1, 1)
            )
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_REPORT)
        self.assertEqual(ctx.exception.stage, "annual_report.build")


if __name__ == "__main__":
    unittest.main()
