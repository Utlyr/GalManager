"""Headless tests for annual report UI helpers and page worker logic."""

from __future__ import annotations

import inspect
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.errors import (  # noqa: E402
    ERR_ANNUAL_AI_REQUEST,
    ERR_ANNUAL_PDF_RENDER,
    ERR_ANNUAL_UI,
    GalManagerError,
)
from galmanager.ui import annual_report as ui_module  # noqa: E402


class _FakeSettings:
    def __init__(self, values=None) -> None:
        self.values = dict(values or {})

    def get(self, key: str, default=None):
        return self.values.get(key, default)

    def set(self, key: str, value) -> None:
        self.values[key] = value

    def update(self, values: dict) -> None:
        self.values.update(values)


class _FakeApp:
    def __init__(self, settings=None, library=None) -> None:
        self.settings = settings or _FakeSettings()
        self.library = library
        self.window = None
        self.toasts: list[tuple[str, int]] = []
        self.thumbnail_calls: list[str] = []

    def cover_thumbnail(self, path: str, callback=None):
        self.thumbnail_calls.append(path)
        return None


def _sample_report(year: int = 2025) -> dict:
    return {
        "year": year,
        "available_years": [year, year - 1],
        "generated_at": 1767225600,
        "overview": {
            "total_seconds": 5400,
            "session_count": 3,
            "games_played": 1,
            "active_days": 2,
            "completed_games": 1,
            "added_games": 1,
            "favorite_games": 1,
        },
        "monthly": [
            {
                "month": month,
                "seconds": 1800 if month == 3 else 0,
                "sessions": 1 if month == 3 else 0,
            }
            for month in range(1, 13)
        ],
        "daily": {f"{year}-03-01": 3600, f"{year}-03-02": 1800},
        "weekday_seconds": [0, 0, 0, 0, 0, 3600, 1800],
        "weekday_names": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "top_weekday": "周六",
        "period_seconds": {"凌晨": 0, "上午": 1800, "下午": 0, "晚上": 3600},
        "top_period": "晚上",
        "top_month": 3,
        "top_games": [
            {
                "game_id": 1,
                "title": "测试游戏",
                "seconds": 5400,
                "sessions": 3,
                "cover_path": "",
                "rating": 8.5,
                "brand": "测试品牌",
            }
        ],
        "completed_list": [
            {
                "game_id": 1,
                "title": "测试游戏",
                "completed_at": 1767225600,
                "date": f"{year}-03-02",
            }
        ],
        "bests": {
            "longest_session": {
                "game_id": 1,
                "title": "测试游戏",
                "seconds": 3600,
                "started_at": 1767225600,
                "date": f"{year}-03-01",
            },
            "longest_game": {
                "game_id": 1,
                "title": "测试游戏",
                "seconds": 5400,
                "sessions": 3,
            },
            "most_sessions_game": {
                "game_id": 1,
                "title": "测试游戏",
                "sessions": 3,
                "seconds": 5400,
            },
            "highest_rated_game": {
                "game_id": 1,
                "title": "测试游戏",
                "rating": 8.5,
                "seconds": 5400,
            },
            "earliest_session": None,
            "latest_session": None,
        },
        "brands": [{"name": "测试品牌", "seconds": 5400, "games": 1}],
        "tags": [
            {"name": "Romance", "label": "恋爱", "seconds": 7200, "games": 1}
        ],
        "duration_distribution": [
            {
                "label": "<30 分钟",
                "min_seconds": 0,
                "max_seconds": 1800,
                "count": 1,
                "seconds": 1200,
            },
            {
                "label": "≥4 小时",
                "min_seconds": 14400,
                "max_seconds": None,
                "count": 1,
                "seconds": 16200,
            },
        ],
    }


def _display_available() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk

        if not Gtk.init_check():
            return False
        try:
            Adw.init()
        except Exception:
            pass
        return True
    except Exception:
        return False


class FormattingHelperTests(unittest.TestCase):
    def test_year_label_and_default_pdf_filename(self) -> None:
        self.assertEqual(ui_module.format_year_label(2026), "2026 年")
        self.assertEqual(ui_module.format_year_label("2025"), "2025 年")
        self.assertEqual(
            ui_module.default_pdf_filename(2026),
            "GalManager-2026-年度报告.pdf",
        )
        self.assertIn("GalManager-", ui_module.default_pdf_filename("bad"))

    def test_ensure_pdf_path_appends_suffix(self) -> None:
        self.assertEqual(ui_module.ensure_pdf_path("/tmp/report"), "/tmp/report.pdf")
        self.assertEqual(ui_module.ensure_pdf_path("/tmp/report.PDF"), "/tmp/report.PDF")
        self.assertEqual(
            ui_module.ensure_pdf_path("/tmp/年度报告.pdf"),
            "/tmp/年度报告.pdf",
        )
        self.assertEqual(ui_module.ensure_pdf_path("   "), "")

    def test_format_annual_duration(self) -> None:
        self.assertEqual(ui_module.format_annual_duration(0), "0 分钟")
        self.assertEqual(ui_module.format_annual_duration(None), "0 分钟")
        self.assertEqual(ui_module.format_annual_duration(-10), "0 分钟")
        self.assertEqual(ui_module.format_annual_duration(30), "30 秒")
        self.assertEqual(ui_module.format_annual_duration(90), "1 分钟")
        self.assertEqual(ui_module.format_annual_duration(3600), "1 小时")
        self.assertEqual(ui_module.format_annual_duration(3660), "1 小时 1 分")

    def test_format_ui_error_keeps_domain_code_and_wraps_plain_errors(self) -> None:
        error = GalManagerError(
            ERR_ANNUAL_PDF_RENDER,
            "PDF 渲染失败：字体不可用",
            stage="test",
        )
        text = ui_module.format_ui_error(error, "PDF 导出失败")
        self.assertIn("PDF 渲染失败：字体不可用", text)
        self.assertIn(ERR_ANNUAL_PDF_RENDER, text)

        plain = ui_module.format_ui_error(OSError("磁盘已满"), "PDF 导出失败")
        self.assertIn("PDF 导出失败", plain)
        self.assertIn("磁盘已满", plain)
        self.assertIn(ERR_ANNUAL_UI, plain)
        empty = ui_module.format_ui_error(ValueError(""), "导出失败")
        self.assertIn(ERR_ANNUAL_UI, empty)

    def test_ai_card_state_transitions(self) -> None:
        state = ui_module.ai_card_state
        self.assertEqual(state(False), "unconfigured")
        self.assertEqual(state(True), "idle")
        self.assertEqual(state(True, "", True, ""), "loading")
        self.assertEqual(state(True, "", False, "boom"), "error")
        self.assertEqual(state(True, "cached", False, ""), "cached")
        self.assertEqual(state(False, "cached", False, ""), "cached")

    def test_report_is_empty(self) -> None:
        self.assertTrue(ui_module.report_is_empty(None))
        empty = _sample_report()
        for key in empty["overview"]:
            empty["overview"][key] = 0
        empty["top_games"] = []
        empty["completed_list"] = []
        self.assertTrue(ui_module.report_is_empty(empty))
        non_empty = _sample_report()
        self.assertFalse(ui_module.report_is_empty(non_empty))
        only_completed = dict(empty)
        only_completed["completed_list"] = [{"title": "x"}]
        self.assertFalse(ui_module.report_is_empty(only_completed))

    def test_normalize_monthly_handles_malformed_input(self) -> None:
        normalized = ui_module.normalize_monthly(
            [
                {"month": 3, "seconds": 120, "sessions": 2},
                "bad",
                {"month": 99, "seconds": -5},
                {"month": 12, "seconds": "30"},
            ]
        )
        self.assertEqual(len(normalized), 12)
        self.assertEqual(normalized[2], {"month": 3, "seconds": 120, "sessions": 2})
        self.assertEqual(normalized[11]["seconds"], 30)
        self.assertEqual(normalized[0], {"month": 1, "seconds": 0, "sessions": 0})
        self.assertEqual(len(ui_module.normalize_monthly(None)), 12)

    def test_heatmap_levels_and_theme_colors(self) -> None:
        self.assertEqual(ui_module.heatmap_level(0, 1000), 0)
        self.assertEqual(ui_module.heatmap_level(10, 0), 0)
        levels = [
            ui_module.heatmap_level(value, 1000)
            for value in (1, 50, 300, 900, 1000)
        ]
        self.assertEqual(levels[0], 1)
        self.assertEqual(levels[-1], 4)
        self.assertEqual(levels, sorted(levels))
        light = ui_module.heatmap_color(4, dark=False)
        dark = ui_module.heatmap_color(4, dark=True)
        self.assertNotEqual(light, dark)
        self.assertEqual(len(light), 4)
        self.assertEqual(len(dark), 4)
        self.assertNotEqual(
            ui_module.monthly_chart_colors(False)["bar"],
            ui_module.monthly_chart_colors(True)["bar"],
        )

    def test_format_best_entry(self) -> None:
        self.assertIsNone(ui_module.format_best_entry("longest_game", None))
        title, detail = ui_module.format_best_entry(
            "longest_session",
            {
                "title": "某作",
                "seconds": 3600,
                "started_at": 1767225600,
                "date": "2026-01-01",
            },
        )
        self.assertEqual(title, "某作")
        self.assertIn("1 小时", detail)
        self.assertIn("2026-01-01", detail)
        title, detail = ui_module.format_best_entry(
            "most_sessions_game",
            {"title": "某作", "sessions": 4, "seconds": 7200},
        )
        self.assertEqual(title, "某作")
        self.assertIn("4 次", detail)
        title, detail = ui_module.format_best_entry(
            "highest_rated_game",
            {"title": "某作", "rating": 9.2, "seconds": 7200},
        )
        self.assertEqual(title, "某作")
        self.assertIn("9.2", detail)

    def test_ai_summary_meta_and_cached_summary(self) -> None:
        entry = {"text": "总结", "model": "gpt-test", "ts": 1767225600}
        meta = ui_module.ai_summary_meta(entry)
        self.assertIn("gpt-test", meta)
        self.assertIn("生成于", meta)
        self.assertEqual(ui_module.ai_summary_meta(None), "")
        settings = _FakeSettings(
            {"annual_ai_summaries": {"2025": entry, "2024": {"text": ""}}}
        )
        cached = ui_module.cached_ai_summary(settings, 2025)
        self.assertIsInstance(cached, dict)
        self.assertEqual(cached["text"], "总结")
        self.assertIsNone(ui_module.cached_ai_summary(settings, 2024))
        self.assertIsNone(ui_module.cached_ai_summary(settings, 2023))

    def test_is_dialog_cancelled(self) -> None:
        self.assertTrue(ui_module.is_dialog_cancelled(None))
        self.assertTrue(ui_module.is_dialog_cancelled(RuntimeError("dismissed")))
        self.assertTrue(ui_module.is_dialog_cancelled(RuntimeError("用户取消")))
        self.assertFalse(ui_module.is_dialog_cancelled(RuntimeError("permission denied")))

    def test_module_uses_async_workers_and_services(self) -> None:
        source = inspect.getsource(ui_module)
        self.assertIn("run_async(", source)
        self.assertIn("annual_report.build_annual_report", source)
        self.assertIn("annual_pdf.export_annual_pdf", source)
        self.assertIn("annual_ai.generate_summary", source)
        self.assertIn("Gtk.FileDialog", source)
        self.assertIn("GalManager-{value}-年度报告.pdf", source)


class AnnualPageSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not _display_available():
            raise unittest.SkipTest("GTK display unavailable for page smoke tests")

    def test_page_tag_and_controls(self) -> None:
        page = ui_module.AnnualReportPage(_FakeApp())
        self.assertEqual(page.get_tag(), "annual")
        self.assertEqual(page.get_title(), "年度报告")
        self.assertIsNotNone(page._year_dropdown)
        self.assertFalse(page._export_button.get_sensitive())
        with mock.patch.object(ui_module, "run_async", lambda *a, **k: None):
            page.refresh()
        self.assertTrue(page._report_loading)

    def test_worker_generation_token_ignores_stale_year(self) -> None:
        page = ui_module.AnnualReportPage(_FakeApp())
        tasks = []

        def fake_run_async(work, on_done=None, on_error=None):
            tasks.append((work, on_done, on_error))
            return None

        def fake_build(_library, year, now=None):
            report = _sample_report(int(year))
            report["available_years"] = [int(year), int(year) - 1]
            return report

        with mock.patch.object(ui_module, "run_async", fake_run_async), mock.patch.object(
            ui_module.annual_report, "build_annual_report", side_effect=fake_build
        ):
            page._start_report_load(2024)
            page._start_report_load(2025)
            self.assertEqual(len(tasks), 2)
            stale_report = tasks[0][0]()
            tasks[0][1](stale_report)
            self.assertIsNone(page._report)
            fresh_report = tasks[1][0]()
            tasks[1][1](fresh_report)
            self.assertEqual(page._report_year, 2025)
            self.assertEqual(page._report["year"], 2025)
            self.assertTrue(page._export_button.get_sensitive())
            self.assertIn(2025, page._available_years)
            self.assertIn(2024, page._available_years)

    def test_empty_year_render_and_export_stays_enabled(self) -> None:
        settings = _FakeSettings({"ai_api_key": ""})
        page = ui_module.AnnualReportPage(_FakeApp(settings=settings))
        empty = _sample_report(2023)
        for key in empty["overview"]:
            empty["overview"][key] = 0
        empty["monthly"] = [
            {"month": month, "seconds": 0, "sessions": 0} for month in range(1, 13)
        ]
        empty["daily"] = {}
        empty["top_games"] = []
        empty["completed_list"] = []
        empty["bests"] = {key: None for key in empty["bests"]}
        empty["brands"] = []
        empty["tags"] = []
        empty["duration_distribution"] = []
        page._report = empty
        page._report_year = 2023
        page._available_years = [2023]
        page._sync_year_dropdown()
        page._render_report()
        page._update_controls()
        self.assertTrue(page._export_button.get_sensitive())
        self.assertTrue(ui_module.report_is_empty(empty))

    def test_ai_generation_saves_cache_on_main_callback(self) -> None:
        settings = _FakeSettings(
            {
                "ai_base_url": "https://example.invalid/v1",
                "ai_model": "gpt-test",
                "ai_api_key": "sk-test",
            }
        )
        app = _FakeApp(settings=settings)
        page = ui_module.AnnualReportPage(app)
        report = _sample_report(2025)
        page._report = report
        page._report_year = 2025
        page._available_years = [2025]
        page._render_report()
        tasks = []

        def fake_run_async(work, on_done=None, on_error=None):
            tasks.append((work, on_done, on_error))
            return None

        def fake_generate(_report, base_url, model, api_key):
            self.assertEqual(base_url, "https://example.invalid/v1")
            self.assertEqual(model, "gpt-test")
            self.assertEqual(api_key, "sk-test")
            return "年度总结正文"

        with mock.patch.object(ui_module, "run_async", fake_run_async), mock.patch.object(
            ui_module.annual_ai, "generate_summary", side_effect=fake_generate
        ):
            page._start_ai_generation()
            self.assertEqual(len(tasks), 1)
            self.assertTrue(page._ai_loading)
            result = tasks[0][0]()
            tasks[0][1](result)
            self.assertFalse(page._ai_loading)
            cached = settings.values["annual_ai_summaries"]["2025"]
            self.assertEqual(cached["text"], "年度总结正文")
            self.assertEqual(cached["model"], "gpt-test")

    def test_ai_generation_error_shows_code_and_stops_loading(self) -> None:
        settings = _FakeSettings(
            {
                "ai_base_url": "https://example.invalid/v1",
                "ai_model": "gpt-test",
                "ai_api_key": "sk-test",
            }
        )
        page = ui_module.AnnualReportPage(_FakeApp(settings=settings))
        page._report = _sample_report(2025)
        page._report_year = 2025
        page._available_years = [2025]
        page._render_report()
        tasks = []

        def fake_run_async(work, on_done=None, on_error=None):
            tasks.append((work, on_done, on_error))
            return None

        def fail_generate(*_args, **_kwargs):
            raise GalManagerError(
                ERR_ANNUAL_AI_REQUEST,
                "AI 年度总结生成失败：网络不可用",
                stage="test",
            )

        with mock.patch.object(ui_module, "run_async", fake_run_async), mock.patch.object(
            ui_module.annual_ai, "generate_summary", side_effect=fail_generate
        ):
            page._start_ai_generation()
            with self.assertRaises(GalManagerError):
                tasks[0][0]()
            tasks[0][2](
                GalManagerError(
                    ERR_ANNUAL_AI_REQUEST,
                    "AI 年度总结生成失败：网络不可用",
                    stage="test",
                )
            )
            self.assertFalse(page._ai_loading)
            self.assertIn(ERR_ANNUAL_AI_REQUEST, page._ai_error)

    def test_pdf_export_runs_in_worker_and_passes_cached_summary(self) -> None:
        settings = _FakeSettings(
            {
                "annual_ai_summaries": {
                    "2025": {
                        "text": "缓存总结",
                        "model": "gpt-test",
                        "ts": 1767225600,
                        "signature": "sig",
                    }
                }
            }
        )
        page = ui_module.AnnualReportPage(_FakeApp(settings=settings))
        report = _sample_report(2025)
        page._report = report
        page._report_year = 2025
        page._render_report()
        tasks = []
        captured = {}

        def fake_run_async(work, on_done=None, on_error=None):
            tasks.append((work, on_done, on_error))
            return None

        def fake_export(report_arg, path_arg, ai_summary=None, generated_at=None):
            captured["report"] = report_arg
            captured["path"] = path_arg
            captured["ai_summary"] = ai_summary
            return path_arg

        with mock.patch.object(ui_module, "run_async", fake_run_async), mock.patch.object(
            ui_module.annual_pdf, "export_annual_pdf", side_effect=fake_export
        ):
            page._start_pdf_export(report, 2025, "/tmp/out.pdf")
            self.assertTrue(page._exporting)
            self.assertEqual(len(tasks), 1)
            output = tasks[0][0]()
            self.assertEqual(output, "/tmp/out.pdf")
            self.assertEqual(captured["path"], "/tmp/out.pdf")
            self.assertIs(captured["report"], report)
            self.assertEqual(captured["ai_summary"]["text"], "缓存总结")
            tasks[0][1](output)
            self.assertFalse(page._exporting)
            self.assertTrue(page._export_button.get_sensitive())

    def test_pdf_export_failure_restores_button(self) -> None:
        page = ui_module.AnnualReportPage(_FakeApp())
        report = _sample_report(2025)
        page._report = report
        page._report_year = 2025
        page._render_report()
        tasks = []

        def fake_run_async(work, on_done=None, on_error=None):
            tasks.append((work, on_done, on_error))
            return None

        with mock.patch.object(ui_module, "run_async", fake_run_async):
            page._start_pdf_export(report, 2025, "/tmp/out.pdf")
            tasks[0][2](
                GalManagerError(
                    ERR_ANNUAL_PDF_RENDER,
                    "PDF 渲染失败：字体异常",
                    stage="test",
                )
            )
            self.assertFalse(page._exporting)
            self.assertTrue(page._export_button.get_sensitive())


if __name__ == "__main__":
    unittest.main()
