"""Tests for the annual report PDF export service."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

import cairo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import annual_pdf  # noqa: E402
from galmanager.annual_pdf import export_annual_pdf  # noqa: E402
from galmanager.annual_report import build_annual_report  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_ANNUAL_PDF_RENDER,
    ERR_ANNUAL_PDF_WRITE,
    ERROR_CODES,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402


def local_ts(year: int, month: int, day: int, hour: int = 12) -> int:
    return int(time.mktime((year, month, day, hour, 0, 0, 0, 0, -1)))


def pdf_page_count(data: bytes) -> int:
    """Count page objects, also handling Cairo's compressed object streams."""
    chunks = [data]
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            chunks.append(zlib.decompress(match.group(1)))
        except zlib.error:
            continue
    combined = b"\n".join(chunks)
    return len(re.findall(rb"/Type\s*/Page\b", combined))


def make_cover_png(path: Path, width: int = 60, height: int = 90) -> Path:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surface)
    cr.set_source_rgb(0.98, 0.55, 0.68)
    cr.paint()
    cr.set_source_rgb(0.72, 0.63, 1.0)
    cr.rectangle(width * 0.2, height * 0.3, width * 0.6, height * 0.4)
    cr.fill()
    surface.write_to_png(str(path))
    return path


def build_sample_report(cover_path: str = "", ai_profile: bool = True) -> dict:
    daily = {}
    for month in range(1, 13):
        for day in range(10):
            key = f"2026-{month:02d}-{day + 1:02d}"
            daily[key] = (month * (day + 1)) * 120
    report = {
        "year": 2026,
        "available_years": [2026, 2025],
        "generated_at": local_ts(2026, 12, 31),
        "overview": {
            "total_seconds": 123456,
            "session_count": 87,
            "games_played": 9,
            "active_days": 123,
            "completed_games": 3,
            "added_games": 5,
            "favorite_games": 2,
        },
        "monthly": [
            {"month": month, "seconds": month * 1000, "sessions": month}
            for month in range(1, 13)
        ],
        "daily": daily,
        "weekday_seconds": [1000, 2000, 3000, 4000, 5000, 6000, 7000],
        "weekday_names": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "top_weekday": "周日",
        "period_seconds": {
            "凌晨": 100,
            "上午": 2000,
            "下午": 5000,
            "晚上": 8000,
        },
        "top_period": "晚上",
        "top_month": 12,
        "top_games": [
            {
                "game_id": index,
                "title": f"测试中文游戏名称很长很长{index}",
                "seconds": 10000 - index * 500,
                "sessions": 10 - index,
                "cover_path": cover_path if index == 0 else "",
                "rating": 8.5,
                "brand": "测试品牌",
            }
            for index in range(8)
        ],
        "completed_list": [
            {
                "game_id": 1,
                "title": "通关游戏甲",
                "completed_at": local_ts(2026, 3, 1),
                "date": "2026-03-01",
            },
            {
                "game_id": 2,
                "title": "通关游戏乙",
                "completed_at": local_ts(2026, 8, 1),
                "date": "2026-08-01",
            },
        ],
        "bests": {
            "longest_session": {
                "game_id": 1,
                "title": "游戏甲",
                "seconds": 9000,
                "started_at": local_ts(2026, 1, 1),
                "date": "2026-01-01",
            },
            "longest_game": {
                "game_id": 1,
                "title": "游戏甲",
                "seconds": 10000,
                "sessions": 4,
            },
            "most_sessions_game": {
                "game_id": 1,
                "title": "游戏甲",
                "seconds": 10000,
                "sessions": 12,
            },
            "highest_rated_game": {
                "game_id": 1,
                "title": "游戏甲",
                "rating": 9.2,
                "seconds": 10000,
            },
            "earliest_session": {
                "game_id": 1,
                "title": "游戏甲",
                "seconds": 600,
                "started_at": local_ts(2026, 1, 1),
                "date": "2026-01-01",
            },
            "latest_session": {
                "game_id": 1,
                "title": "游戏甲",
                "seconds": 600,
                "started_at": local_ts(2026, 12, 30),
                "date": "2026-12-30",
            },
        },
        "brands": [
            {"name": "品牌A", "seconds": 5000, "games": 2},
            {"name": "品牌B", "seconds": 3000, "games": 1},
        ],
        "tags": [
            {
                "name": "ADV",
                "label": "文字冒险 ADV",
                "seconds": 4000,
                "games": 2,
            }
        ],
        "duration_distribution": [
            {
                "label": "<30 分钟",
                "min_seconds": 0,
                "max_seconds": 1800,
                "count": 3,
                "seconds": 1000,
            },
            {
                "label": "2-4 小时",
                "min_seconds": 7200,
                "max_seconds": 14400,
                "count": 2,
                "seconds": 20000,
            },
        ],
    }
    if ai_profile:
        report["ai_profile"] = {"year": 2026}
    return report


def build_empty_report(year: int = 2026) -> dict:
    daily = {}
    for month in range(1, 13):
        for day in range(1, 29):
            daily[f"{year}-{month:02d}-{day:02d}"] = 0
    return {
        "year": year,
        "available_years": [year],
        "generated_at": local_ts(year, 1, 1),
        "overview": {
            "total_seconds": 0,
            "session_count": 0,
            "games_played": 0,
            "active_days": 0,
            "completed_games": 0,
            "added_games": 0,
            "favorite_games": 0,
        },
        "monthly": [
            {"month": month, "seconds": 0, "sessions": 0}
            for month in range(1, 13)
        ],
        "daily": daily,
        "weekday_seconds": [0] * 7,
        "weekday_names": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "top_weekday": "—",
        "period_seconds": {"凌晨": 0, "上午": 0, "下午": 0, "晚上": 0},
        "top_period": "—",
        "top_month": 0,
        "top_games": [],
        "completed_list": [],
        "bests": {},
        "brands": [],
        "tags": [],
        "duration_distribution": [],
    }


class AnnualPdfTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def assert_valid_pdf(self, path: Path, *, min_size: int = 5000, max_pages=None):
        self.assertTrue(path.is_file(), f"PDF 文件不存在: {path}")
        data = path.read_bytes()
        self.assertEqual(data[:5], b"%PDF-")
        self.assertTrue(data.rstrip().endswith(b"%%EOF"))
        self.assertGreater(len(data), min_size)
        pages = pdf_page_count(data)
        self.assertGreaterEqual(pages, 2)
        if max_pages is not None:
            self.assertLessEqual(pages, max_pages)
        return data, pages

    def test_full_report_export_is_valid_multipage_pdf(self):
        cover = make_cover_png(self.tmp / "cover.png")
        report = build_sample_report(str(cover))
        target = self.tmp / "nested" / "dir" / "report.pdf"
        ai_summary = {
            "text": (
                "【年度剪影】\n这是 **2026** 年的一段旅程。\n\n"
                "【时光刻度】\n这一年一共游玩了许多故事。\n\n"
                "【致新的一年】\n愿继续与好故事相遇。"
            ),
            "model": "gpt-annual-test",
            "ts": local_ts(2026, 12, 31),
            "signature": "abc123",
        }
        result = export_annual_pdf(
            report,
            target,
            ai_summary=ai_summary,
            generated_at=local_ts(2026, 12, 31),
        )
        self.assertEqual(result, target)
        self.assertTrue(target.parent.is_dir())
        data, pages = self.assert_valid_pdf(target, min_size=10_000)
        self.assertGreaterEqual(pages, 3)
        self.assertLess(len(data), 8 * 1024 * 1024)

    def test_ai_summary_accepts_plain_text_and_none(self):
        report = build_sample_report()
        text_target = self.tmp / "text.pdf"
        export_annual_pdf(
            report, text_target, ai_summary="一段纯文本的年度总结。\n\n第二段。"
        )
        self.assert_valid_pdf(text_target)

        none_target = self.tmp / "no_ai.pdf"
        export_annual_pdf(report, none_target, ai_summary=None)
        self.assert_valid_pdf(none_target)

        bad_target = self.tmp / "bad_ai.pdf"
        export_annual_pdf(report, bad_target, ai_summary=12345)
        self.assert_valid_pdf(bad_target)

    def test_empty_year_report_generates_valid_pdf(self):
        report = build_empty_report()
        target = self.tmp / "empty.pdf"
        export_annual_pdf(report, target, ai_summary=None)
        self.assert_valid_pdf(target)

    def test_no_ai_text_and_no_covers(self):
        report = build_sample_report()
        for item in report["top_games"]:
            item["cover_path"] = ""
        target = self.tmp / "nocover.pdf"
        export_annual_pdf(report, target, ai_summary="", include_covers=False)
        self.assert_valid_pdf(target)

    def test_missing_and_corrupt_covers_degrade_safely(self):
        corrupt = self.tmp / "corrupt.png"
        corrupt.write_bytes(b"this is not a real png image")
        directory_cover = self.tmp / "cover_dir"
        directory_cover.mkdir()
        report = build_sample_report(str(corrupt))
        report["top_games"][1]["cover_path"] = str(self.tmp / "missing.png")
        report["top_games"][2]["cover_path"] = str(directory_cover)
        # Sensitive fields must be ignored even if they look like cover paths.
        valid = make_cover_png(self.tmp / "valid.png")
        report["top_games"][3]["exe_path"] = str(valid)
        target = self.tmp / "degraded.pdf"
        export_annual_pdf(report, target, ai_summary="短总结")
        self.assert_valid_pdf(target)

    def test_long_title_and_long_ai_text_paginate(self):
        report = build_sample_report()
        report["top_games"][0]["title"] = "超长游戏名" * 120
        report["top_games"][1]["title"] = "VeryLongTitleWithoutSpaces" * 40
        report["completed_list"][0]["title"] = "超长通关游戏名称" * 80
        long_ai = "\n\n".join(
            ["【年度剪影】\n" + "这是一段很长的中文年度总结。" * 120] * 8
        )
        target = self.tmp / "long.pdf"
        export_annual_pdf(report, target, ai_summary=long_ai)
        _, pages = self.assert_valid_pdf(target)
        self.assertGreaterEqual(pages, 4)

    def test_chinese_filename_and_unicode_content(self):
        report = build_sample_report()
        report["top_games"][0]["title"] = "千恋＊万花 完整收藏版"
        report["brands"][0]["name"] = "ゆずソフト"
        target = self.tmp / "GalManager-2026-年度报告 最终版.pdf"
        result = export_annual_pdf(
            report, target, ai_summary="年度总结：一起走过的四季。"
        )
        self.assertEqual(result, target)
        self.assert_valid_pdf(target)

    def test_malformed_report_fields_do_not_crash(self):
        report = {
            "year": "bad-year",
            "overview": "not-a-dict",
            "monthly": ["bad", None, {"month": "x"}],
            "daily": "not-a-dict",
            "weekday_seconds": ["x", None],
            "period_seconds": [],
            "top_games": [None, "bad", {"title": 123, "seconds": "x"}],
            "completed_list": ("bad",),
            "bests": "not-a-dict",
            "brands": [{"name": None}],
            "tags": [{"label": ""}],
            "duration_distribution": [{}],
        }
        target = self.tmp / "malformed.pdf"
        export_annual_pdf(report, target, ai_summary={"no_text": True})
        self.assert_valid_pdf(target)

    def test_generated_at_accepts_datetime_and_invalid_falls_back(self):
        report = build_sample_report()
        from datetime import datetime

        target = self.tmp / "datetime.pdf"
        export_annual_pdf(
            report, target, generated_at=datetime(2026, 12, 31, 12, 0)
        )
        self.assert_valid_pdf(target)

        target2 = self.tmp / "badtime.pdf"
        export_annual_pdf(report, target2, generated_at="not-a-time")
        self.assert_valid_pdf(target2)

    def test_empty_target_path_raises_write_error(self):
        report = build_empty_report()
        for bad_path in (None, "", "   "):
            with self.subTest(path=bad_path):
                with self.assertRaises(GalManagerError) as ctx:
                    export_annual_pdf(report, bad_path)
                err = ctx.exception
                self.assertEqual(err.error_code, ERR_ANNUAL_PDF_WRITE)
                self.assertEqual(err.error_code, "GM-APDF-0002")
                self.assertIn("路径", err.message)
                self.assertIn(err.error_code, str(err))

    def test_target_directory_and_file_parent_raise_write_error(self):
        report = build_empty_report()
        with self.assertRaises(GalManagerError) as ctx:
            export_annual_pdf(report, self.tmp)
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_PDF_WRITE)
        self.assertIn("目录", ctx.exception.message)

        blocker = self.tmp / "blocker"
        blocker.write_text("file", encoding="utf-8")
        with self.assertRaises(GalManagerError) as ctx:
            export_annual_pdf(report, blocker / "out.pdf")
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_PDF_WRITE)
        self.assertIn("上级路径", ctx.exception.message)

    def test_unwritable_directory_raises_write_error(self):
        report = build_empty_report()
        locked = self.tmp / "locked"
        locked.mkdir()
        locked.chmod(0o555)
        try:
            with self.assertRaises(GalManagerError) as ctx:
                export_annual_pdf(report, locked / "out.pdf")
            self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_PDF_WRITE)
            self.assertEqual(ctx.exception.error_code, "GM-APDF-0002")
            self.assertIn("写入权限", ctx.exception.message)
            self.assertFalse((locked / "out.pdf").exists())
        finally:
            locked.chmod(0o755)

    def test_render_failure_maps_to_render_error_and_cleans_temp(self):
        report = build_sample_report()
        target = self.tmp / "broken.pdf"
        with mock.patch.object(
            annual_pdf._PDFDocument,
            "render",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(GalManagerError) as ctx:
                export_annual_pdf(report, target)
        err = ctx.exception
        self.assertEqual(err.error_code, ERR_ANNUAL_PDF_RENDER)
        self.assertEqual(err.error_code, "GM-APDF-0001")
        self.assertIn("渲染失败", err.message)
        self.assertIn("boom", err.message)
        self.assertFalse(target.exists())
        leftovers = list(self.tmp.glob(".annual-pdf-*.pdf"))
        self.assertEqual(leftovers, [])

    def test_error_codes_are_registered(self):
        self.assertIn("GM-APDF-0001", ERROR_CODES)
        self.assertIn("GM-APDF-0002", ERROR_CODES)
        self.assertEqual(ERR_ANNUAL_PDF_RENDER, "GM-APDF-0001")
        self.assertEqual(ERR_ANNUAL_PDF_WRITE, "GM-APDF-0002")
        self.assertIn(ERR_ANNUAL_PDF_RENDER, ERROR_CODES)
        self.assertIn(ERR_ANNUAL_PDF_WRITE, ERROR_CODES)

    def test_integration_with_build_annual_report(self):
        db_path = self.tmp / "library.db"
        lib = Library(db_path)
        try:
            meta = {
                "rating": 8.8,
                "tags": [{"name": "ADV", "rating": 3.0}],
            }
            game = Game(
                title="集成测试游戏",
                exe_path="/games/demo.exe",
                work_dir="/games",
                args="",
                env_json="{}",
                cover_path="",
                meta_json=json.dumps(meta, ensure_ascii=False),
                favorite=1,
                completed=1,
                completed_at=local_ts(2026, 6, 1),
                notes="secret note",
                added_at=local_ts(2026, 1, 1),
            )
            game_id = lib.add_game(game)
            lib.add_session(game_id, local_ts(2026, 6, 15), 3600, source="manual")
            lib.add_session(game_id, local_ts(2026, 7, 15), 1800, source="PotatoVN")
            report = build_annual_report(
                lib, 2026, now=local_ts(2026, 12, 31)
            )
        finally:
            lib.close()
        target = self.tmp / "integration.pdf"
        export_annual_pdf(
            report,
            target,
            ai_summary="【年度剪影】\n集成测试年度总结。",
            generated_at=local_ts(2026, 12, 31),
        )
        self.assert_valid_pdf(target)


if __name__ == "__main__":
    unittest.main()
