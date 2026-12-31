"""Tests for the AI annual summary service (fully mocked, no network)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import ai, annual_ai  # noqa: E402
from galmanager.annual_ai import (  # noqa: E402
    ANNUAL_PROMPT_VERSION,
    CACHE_SETTINGS_KEY,
    build_annual_messages,
    build_annual_profile,
    build_summary_signature,
    clear_cached_summary,
    generate_summary,
    generate_summary_for_settings,
    is_ai_configured,
    is_cached_summary_stale,
    missing_ai_config_fields,
    read_ai_config,
    read_cached_summary,
    require_ai_config,
    save_cached_summary,
)
from galmanager.config import Settings  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_ANNUAL_AI_CONFIG,
    ERR_ANNUAL_AI_DATA,
    ERR_ANNUAL_AI_REQUEST,
    ERROR_CODES,
    GalManagerError,
)

SECRET_KEY = "sk-super-secret-key-987654"
SECRET_NOTE = "非常私密的备注内容"
SECRET_EXE = "/home/player/secret/game.exe"
SECRET_WORK = "/home/player/secret/workdir"
SECRET_ARG = "--secret-launch-arg"
SECRET_ENV = '{"SECRET_ENV_TOKEN": "abc123"}'
SECRET_COVER = "/home/player/covers/secret-cover.png"
SECRET_VNDB = "vndb-secret-token-xyz"


def make_report(year: int = 2026) -> dict:
    return {
        "year": year,
        "available_years": [year],
        "generated_at": 1767225600,
        "overview": {
            "total_seconds": 36000,
            "session_count": 12,
            "games_played": 3,
            "active_days": 8,
            "completed_games": 1,
            "added_games": 2,
            "favorite_games": 1,
        },
        "monthly": [
            {"month": month, "seconds": 3000 * month, "sessions": month}
            for month in range(1, 13)
        ],
        "daily": {"2026-01-01": 3600},
        "weekday_seconds": [3600, 0, 7200, 0, 0, 0, 25200],
        "weekday_names": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        "top_weekday": "周日",
        "period_seconds": {"凌晨": 0, "上午": 3600, "下午": 7200, "晚上": 25200},
        "top_period": "晚上",
        "top_month": 12,
        "top_games": [
            {
                "game_id": 1,
                "title": "星之梦",
                "seconds": 21600,
                "sessions": 6,
                "rating": 8.6,
                "brand": "Key",
                "cover_path": SECRET_COVER,
                "exe_path": SECRET_EXE,
                "notes": SECRET_NOTE,
                "work_dir": SECRET_WORK,
            }
        ],
        "completed_list": [
            {
                "game_id": 1,
                "title": "星之梦",
                "completed_at": 1767000000,
                "date": "2026-12-29",
                "notes": SECRET_NOTE,
            }
        ],
        "bests": {
            "longest_session": {
                "game_id": 1,
                "title": "星之梦",
                "seconds": 7200,
                "started_at": 1767000000,
                "date": "2026-12-29",
                "exe_path": SECRET_EXE,
            },
            "longest_game": {
                "game_id": 1,
                "title": "星之梦",
                "seconds": 21600,
                "sessions": 6,
            },
            "most_sessions_game": {
                "game_id": 1,
                "title": "星之梦",
                "sessions": 6,
                "seconds": 21600,
            },
            "highest_rated_game": {
                "game_id": 1,
                "title": "星之梦",
                "rating": 8.6,
                "seconds": 21600,
            },
            "earliest_session": None,
            "latest_session": None,
        },
        "brands": [{"name": "Key", "seconds": 21600, "games": 1}],
        "tags": [{"name": "Romance", "label": "恋爱", "seconds": 23400, "games": 1}],
        "duration_distribution": [
            {
                "label": "1-2 小时",
                "min_seconds": 3600,
                "max_seconds": 7200,
                "count": 6,
                "seconds": 21600,
            }
        ],
        # Poisoned fields that must never leave the device.
        "exe_path": SECRET_EXE,
        "work_dir": SECRET_WORK,
        "notes": SECRET_NOTE,
        "args": SECRET_ARG,
        "env_json": SECRET_ENV,
        "ai_api_key": SECRET_KEY,
        "vndb_token": SECRET_VNDB,
        "cover_path": SECRET_COVER,
    }


class AnnualAITestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings_path = Path(self._tmp.name) / "settings.json"
        self.settings = Settings(self.settings_path)
        self.settings.update(
            {
                "ai_base_url": "https://api.example.test/v1",
                "ai_model": "test-model",
                "ai_api_key": SECRET_KEY,
            }
        )

    def tearDown(self):
        self._tmp.cleanup()


class ConfigTests(AnnualAITestBase):
    def test_uses_same_settings_keys(self):
        self.assertEqual(
            read_ai_config(self.settings),
            ("https://api.example.test/v1", "test-model", SECRET_KEY),
        )
        self.assertTrue(is_ai_configured(self.settings))
        self.assertEqual(missing_ai_config_fields(self.settings), [])
        self.assertEqual(
            require_ai_config(self.settings),
            ("https://api.example.test/v1", "test-model", SECRET_KEY),
        )

    def test_missing_each_field_raises_aa1001_without_secret(self):
        for key, label in (
            ("ai_base_url", "接口地址"),
            ("ai_model", "模型名称"),
            ("ai_api_key", "API Key"),
        ):
            settings = Settings(Path(self._tmp.name) / f"{key}.json")
            settings.update(
                {
                    "ai_base_url": "https://api.example.test/v1",
                    "ai_model": "test-model",
                    "ai_api_key": SECRET_KEY,
                }
            )
            settings.set(key, "")
            self.assertFalse(is_ai_configured(settings))
            with self.assertRaises(GalManagerError) as ctx:
                require_ai_config(settings)
            exc = ctx.exception
            self.assertEqual(exc.error_code, ERR_ANNUAL_AI_CONFIG)
            self.assertEqual(exc.error_code, "GM-AAI-0001")
            self.assertIn(label, exc.message)
            self.assertIn("未配置", exc.message)
            self.assertNotIn(SECRET_KEY, str(exc))

    def test_generate_summary_missing_config_raises_before_call(self):
        called = []
        with self.assertRaises(GalManagerError) as ctx:
            generate_summary(
                make_report(),
                "",
                "test-model",
                SECRET_KEY,
                chat_fn=lambda *a, **k: called.append(1) or "x",
            )
        self.assertEqual(ctx.exception.error_code, "GM-AAI-0001")
        self.assertEqual(called, [])
        self.assertIn("接口地址", ctx.exception.message)
        self.assertNotIn(SECRET_KEY, str(ctx.exception))

    def test_error_codes_registered(self):
        self.assertIn(ERR_ANNUAL_AI_CONFIG, ERROR_CODES)
        self.assertIn(ERR_ANNUAL_AI_REQUEST, ERROR_CODES)
        self.assertIn(ERR_ANNUAL_AI_DATA, ERROR_CODES)


class ProfileAndPromptTests(unittest.TestCase):
    def test_profile_strips_sensitive_fields_and_paths(self):
        profile = build_annual_profile(make_report())
        dumped = json.dumps(profile, ensure_ascii=False)
        for forbidden in (
            "exe_path",
            "work_dir",
            "notes",
            "args",
            "env_json",
            "ai_api_key",
            "vndb_token",
            "cover_path",
        ):
            self.assertNotIn(forbidden, dumped)
        for secret in (
            SECRET_KEY,
            SECRET_NOTE,
            SECRET_EXE,
            SECRET_WORK,
            SECRET_ARG,
            SECRET_ENV,
            SECRET_COVER,
            SECRET_VNDB,
        ):
            self.assertNotIn(secret, dumped)
        self.assertEqual(profile["year"], 2026)
        self.assertEqual(profile["overview"]["total_seconds"], 36000)
        self.assertEqual(profile["top_games"][0]["title"], "星之梦")
        self.assertEqual(profile["top_games"][0]["rating"], 8.6)
        self.assertEqual(profile["top_games"][0]["brand"], "Key")
        self.assertEqual(profile["tags"][0]["label"], "恋爱")

    def test_profile_handles_non_dict_and_poisoned_nested(self):
        self.assertEqual(build_annual_profile(None)["year"], 0)
        poisoned = {
            "year": 2025,
            "overview": {"total_seconds": 10, "ai_api_key": SECRET_KEY},
            "top_games": [
                {
                    "title": "Game",
                    "seconds": 10,
                    "cover_path": SECRET_COVER,
                    "nested": {"notes": SECRET_NOTE},
                }
            ],
            "brands": [{"name": "B", "seconds": 10, "games": 1, "work_dir": SECRET_WORK}],
        }
        profile = build_annual_profile(poisoned)
        dumped = json.dumps(profile, ensure_ascii=False)
        for secret in (SECRET_KEY, SECRET_COVER, SECRET_NOTE, SECRET_WORK):
            self.assertNotIn(secret, dumped)
        self.assertNotIn("nested", dumped)

    def test_messages_are_chinese_data_grounded_and_clean(self):
        reported = make_report(2026)
        profile = build_annual_profile(reported)
        messages = build_annual_messages(profile, 2026)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        system = messages[0]["content"]
        user = messages[1]["content"]
        combined = system + "\n" + user
        self.assertIn("中文", system)
        self.assertIn("编造", system)
        self.assertIn("禁止编造", system)
        self.assertIn("【年度剪影】", system)
        self.assertIn("2026", user)
        self.assertIn("星之梦", user)
        self.assertIn("Key", user)
        for secret in (
            SECRET_KEY,
            SECRET_NOTE,
            SECRET_EXE,
            SECRET_WORK,
            SECRET_ARG,
            SECRET_ENV,
            SECRET_COVER,
            SECRET_VNDB,
        ):
            self.assertNotIn(secret, combined)
        self.assertNotIn("cover_path", combined)
        self.assertNotIn("exe_path", combined)

    def test_messages_with_year_and_empty_profile(self):
        messages = build_annual_messages({}, 2019)
        self.assertIn("2019", messages[1]["content"])
        self.assertEqual(json.loads(messages[1]["content"].split("\n", 1)[1].split("\n\n")[0])["overview"]["total_seconds"], 0)

    def test_signature_deterministic_and_whitelist_only(self):
        report = make_report(2026)
        sig1 = build_summary_signature(report)
        sig2 = build_summary_signature(build_annual_profile(report))
        self.assertEqual(sig1, sig2)
        changed = make_report(2026)
        changed["overview"]["total_seconds"] += 1
        self.assertNotEqual(sig1, build_summary_signature(changed))
        poisoned = dict(report)
        poisoned["notes"] = "another note"
        poisoned["exe_path"] = "/another/path.exe"
        self.assertEqual(sig1, build_summary_signature(poisoned))
        self.assertEqual(len(sig1), 16)


class GenerationTests(AnnualAITestBase):
    def test_generate_summary_uses_injected_boundary_and_safe_prompt(self):
        calls = []

        def fake_chat(base_url, model, api_key, messages, timeout=75):
            calls.append((base_url, model, api_key, messages, timeout))
            return "  这是 AI 生成的年度总结。  "

        text = generate_summary(
            make_report(),
            "https://api.example.test/v1",
            "test-model",
            SECRET_KEY,
            chat_fn=fake_chat,
            timeout=42,
        )
        self.assertEqual(text, "这是 AI 生成的年度总结。")
        self.assertEqual(len(calls), 1)
        base_url, model, api_key, messages, timeout = calls[0]
        self.assertEqual(base_url, "https://api.example.test/v1")
        self.assertEqual(model, "test-model")
        self.assertEqual(api_key, SECRET_KEY)
        self.assertEqual(timeout, 42)
        combined = json.dumps(messages, ensure_ascii=False)
        self.assertNotIn(SECRET_KEY, combined)
        self.assertNotIn(SECRET_NOTE, combined)
        self.assertNotIn(SECRET_EXE, combined)
        self.assertNotIn(SECRET_COVER, combined)
        self.assertIn("星之梦", combined)

    def test_default_boundary_reuses_ai_chat_completion_protocol(self):
        captured = {}

        class FakeResponse:
            def __init__(self, payload):
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._payload

        def fake_urlopen(request, timeout=75):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = request.data.decode("utf-8")
            captured["timeout"] = timeout
            payload = {
                "choices": [{"message": {"content": "默认协议生成的总结"}}]
            }
            return FakeResponse(json.dumps(payload).encode("utf-8"))

        with mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_urlopen):
            text = generate_summary(
                make_report(),
                "https://api.example.test/v1",
                "test-model",
                SECRET_KEY,
            )
        self.assertEqual(text, "默认协议生成的总结")
        self.assertEqual(
            captured["url"], "https://api.example.test/v1/chat/completions"
        )
        body = captured["body"]
        self.assertNotIn(SECRET_KEY, body)
        self.assertNotIn(SECRET_NOTE, body)
        self.assertNotIn(SECRET_EXE, body)
        self.assertIn("星之梦", body)

    def test_ai_error_and_network_error_map_to_aa1002(self):
        error_cases = [
            ai.AIError(f"AI 接口返回 500：内部错误 {SECRET_KEY}"),
            TimeoutError("timed out"),
            OSError("connection refused"),
            RuntimeError(f"boom {SECRET_KEY}"),
        ]
        for exc in error_cases:
            def failing(*args, _exc=exc, **kwargs):
                raise _exc

            with self.assertRaises(GalManagerError) as ctx:
                generate_summary(
                    make_report(),
                    "https://api.example.test/v1",
                    "test-model",
                    SECRET_KEY,
                    chat_fn=failing,
                )
            err = ctx.exception
            self.assertEqual(err.error_code, ERR_ANNUAL_AI_REQUEST)
            self.assertEqual(err.error_code, "GM-AAI-0002")
            self.assertIn("AI 年度总结生成失败", err.message)
            self.assertEqual(err.stage, "annual_ai.generate_summary")
            self.assertNotIn(SECRET_KEY, err.message)
            self.assertNotIn(SECRET_KEY, str(err))

    def test_invalid_json_and_empty_response_errors(self):
        class FakeResponse:
            def __init__(self, payload):
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._payload

        with mock.patch.object(
            ai.urllib.request,
            "urlopen",
            return_value=FakeResponse(b"<html>not json</html>"),
        ):
            with self.assertRaises(GalManagerError) as ctx:
                generate_summary(
                    make_report(),
                    "https://api.example.test/v1",
                    "test-model",
                    SECRET_KEY,
                )
        self.assertEqual(ctx.exception.error_code, "GM-AAI-0002")
        self.assertIn("不是有效 JSON", ctx.exception.message)

        with mock.patch.object(
            ai.urllib.request,
            "urlopen",
            return_value=FakeResponse(
                json.dumps(
                    {"choices": [{"message": {"content": "   "}}]}
                ).encode("utf-8")
            ),
        ):
            with self.assertRaises(GalManagerError) as ctx:
                generate_summary(
                    make_report(),
                    "https://api.example.test/v1",
                    "test-model",
                    SECRET_KEY,
                )
        self.assertEqual(ctx.exception.error_code, "GM-AAI-0002")

        def empty_chat(*args, **kwargs):
            return "   "

        with self.assertRaises(GalManagerError) as ctx:
            generate_summary(
                make_report(),
                "https://api.example.test/v1",
                "test-model",
                SECRET_KEY,
                chat_fn=empty_chat,
            )
        self.assertEqual(ctx.exception.error_code, "GM-AAI-0002")
        self.assertIn("空内容", ctx.exception.message)

    def test_http_error_from_protocol_maps_to_aa1002(self):
        import urllib.error

        http_error = urllib.error.HTTPError(
            "https://api.example.test/v1/chat/completions",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(
                json.dumps({"error": {"message": "rate limited"}}).encode("utf-8")
            ),
        )
        with mock.patch.object(ai.urllib.request, "urlopen", side_effect=http_error):
            with self.assertRaises(GalManagerError) as ctx:
                generate_summary(
                    make_report(),
                    "https://api.example.test/v1",
                    "test-model",
                    SECRET_KEY,
                )
        self.assertEqual(ctx.exception.error_code, "GM-AAI-0002")
        self.assertIn("429", ctx.exception.message)
        self.assertNotIn(SECRET_KEY, str(ctx.exception))

    def test_non_dict_report_raises_aa1003(self):
        with self.assertRaises(GalManagerError) as ctx:
            generate_summary(
                "not-a-report",
                "https://api.example.test/v1",
                "test-model",
                SECRET_KEY,
                chat_fn=lambda *a, **k: "x",
            )
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_AI_DATA)

    def test_messages_redact_secret_even_if_it_appears_in_profile(self):
        report = make_report(2026)
        report["top_games"][0]["title"] = f"提到的密钥 {SECRET_KEY}"
        seen = []

        def fake_chat(base_url, model, api_key, messages, timeout=75):
            seen.extend(messages)
            return "ok"

        generate_summary(
            report,
            "https://api.example.test/v1",
            "test-model",
            SECRET_KEY,
            chat_fn=fake_chat,
        )
        combined = json.dumps(seen, ensure_ascii=False)
        self.assertNotIn(SECRET_KEY, combined)


class CacheTests(AnnualAITestBase):
    def test_cache_persists_per_year_and_preserves_other_settings(self):
        self.settings.set("theme", "dark")
        save_cached_summary(
            self.settings,
            2025,
            "2025 的总结",
            "model-a",
            "sig-2025",
            ts=1767225600,
        )
        entry_2026 = save_cached_summary(
            self.settings,
            2026,
            "2026 的总结",
            "model-b",
            "sig-2026",
            ts=1767312000,
        )
        self.assertEqual(entry_2026["text"], "2026 的总结")
        self.assertEqual(entry_2026["model"], "model-b")
        self.assertEqual(entry_2026["ts"], 1767312000)
        self.assertEqual(entry_2026["signature"], "sig-2026")
        self.assertEqual(entry_2026["prompt_version"], ANNUAL_PROMPT_VERSION)

        raw_text = self.settings_path.read_text("utf-8")
        raw = json.loads(raw_text)
        self.assertEqual(raw["theme"], "dark")
        self.assertEqual(
            set(raw[CACHE_SETTINGS_KEY].keys()), {"2025", "2026"}
        )
        cache_dump = json.dumps(raw[CACHE_SETTINGS_KEY], ensure_ascii=False)
        self.assertNotIn(SECRET_KEY, cache_dump)
        self.assertNotIn("api_key", cache_dump)

        reloaded = Settings(self.settings_path)
        self.assertEqual(read_cached_summary(reloaded, 2025)["text"], "2025 的总结")
        self.assertEqual(read_cached_summary(reloaded, 2026)["text"], "2026 的总结")
        self.assertEqual(reloaded.get("theme"), "dark")
        self.assertIsNone(read_cached_summary(reloaded, 2024))

    def test_overwrite_and_clear_single_year(self):
        save_cached_summary(self.settings, 2025, "old", "m1", "s1", ts=100)
        save_cached_summary(self.settings, 2026, "keep", "m2", "s2", ts=200)
        save_cached_summary(self.settings, 2025, "new", "m3", "s3", ts=300)
        self.assertEqual(read_cached_summary(self.settings, 2025)["text"], "new")
        self.assertEqual(read_cached_summary(self.settings, 2026)["text"], "keep")
        self.assertTrue(clear_cached_summary(self.settings, 2025))
        self.assertIsNone(read_cached_summary(self.settings, 2025))
        self.assertEqual(read_cached_summary(self.settings, 2026)["text"], "keep")
        self.assertFalse(clear_cached_summary(self.settings, 2025))

    def test_corrupted_cache_tolerated(self):
        for bad in ("not-a-dict", [1, 2], 123, None):
            self.settings.set(CACHE_SETTINGS_KEY, bad)
            self.assertIsNone(read_cached_summary(self.settings, 2026))
        self.settings.set(CACHE_SETTINGS_KEY, {"2026": "broken"})
        self.assertIsNone(read_cached_summary(self.settings, 2026))
        self.settings.set(
            CACHE_SETTINGS_KEY,
            {
                "2026": {
                    "text": "ok",
                    "ts": "bad-ts",
                    "prompt_version": "bad",
                    "model": 123,
                    "signature": None,
                },
                "2025": {"text": "   "},
            },
        )
        entry = read_cached_summary(self.settings, 2026)
        self.assertEqual(entry["text"], "ok")
        self.assertEqual(entry["ts"], 0)
        self.assertEqual(entry["prompt_version"], 0)
        self.assertEqual(entry["model"], "123")
        self.assertIsNone(read_cached_summary(self.settings, 2025))
        # Saving over corrupted cache still works.
        save_cached_summary(self.settings, 2026, "fresh", "m", "s", ts=5)
        self.assertEqual(read_cached_summary(self.settings, 2026)["text"], "fresh")

    def test_save_rejects_empty_text_and_wraps_settings_errors(self):
        with self.assertRaises(GalManagerError) as ctx:
            save_cached_summary(self.settings, 2026, "  ", "m", "s")
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_AI_DATA)

        class BrokenSettings:
            def get(self, key, default=None):
                return {}

            def set(self, key, value):
                raise OSError("disk full")

        with self.assertRaises(GalManagerError) as ctx:
            save_cached_summary(BrokenSettings(), 2026, "text", "m", "s", ts=1)
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_AI_DATA)
        self.assertIn("缓存保存失败", ctx.exception.message)

    def test_invalid_year_key_raises_aa1003(self):
        for bad in (None, True, "abc", 0):
            with self.assertRaises(GalManagerError) as ctx:
                read_cached_summary(self.settings, bad)
            self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_AI_DATA)

    def test_generate_for_settings_caches_and_regenerates(self):
        calls = []

        def fake_chat(base_url, model, api_key, messages, timeout=75):
            calls.append(len(calls) + 1)
            return f"第 {len(calls)} 版年度总结"

        entry = generate_summary_for_settings(
            self.settings,
            make_report(2026),
            chat_fn=fake_chat,
            now=1767312000,
        )
        self.assertEqual(entry["text"], "第 1 版年度总结")
        self.assertEqual(entry["ts"], 1767312000)
        self.assertEqual(entry["model"], "test-model")
        self.assertEqual(
            entry["signature"], build_summary_signature(make_report(2026))
        )
        self.assertEqual(len(calls), 1)

        # Existing cache is returned when regeneration is not requested.
        cached = generate_summary_for_settings(
            self.settings,
            make_report(2026),
            chat_fn=fake_chat,
            regenerate=False,
        )
        self.assertEqual(cached["text"], "第 1 版年度总结")
        self.assertEqual(len(calls), 1)

        # Regenerating overwrites the same year only.
        entry2 = generate_summary_for_settings(
            self.settings,
            make_report(2026),
            chat_fn=fake_chat,
            regenerate=True,
            now=1767400000,
        )
        self.assertEqual(entry2["text"], "第 2 版年度总结")
        self.assertEqual(len(calls), 2)
        self.assertEqual(read_cached_summary(self.settings, 2026)["text"], "第 2 版年度总结")
        saved = json.loads(self.settings_path.read_text("utf-8"))
        cache_dump = json.dumps(saved[CACHE_SETTINGS_KEY], ensure_ascii=False)
        self.assertNotIn(SECRET_KEY, cache_dump)
        self.assertNotIn("第 1 版年度总结", cache_dump)

        # Another year is independent.
        other = generate_summary_for_settings(
            self.settings,
            make_report(2025),
            chat_fn=fake_chat,
            now=1767400100,
        )
        self.assertEqual(other["text"], "第 3 版年度总结")
        self.assertEqual(read_cached_summary(self.settings, 2026)["text"], "第 2 版年度总结")
        self.assertEqual(read_cached_summary(self.settings, 2025)["text"], "第 3 版年度总结")

    def test_generate_for_settings_unconfigured_does_not_call_chat(self):
        settings = Settings(Path(self._tmp.name) / "unconfigured.json")
        settings.set("ai_api_key", "")
        called = []
        with self.assertRaises(GalManagerError) as ctx:
            generate_summary_for_settings(
                settings,
                make_report(2026),
                chat_fn=lambda *a, **k: called.append(1) or "x",
            )
        self.assertEqual(ctx.exception.error_code, ERR_ANNUAL_AI_CONFIG)
        self.assertEqual(called, [])

    def test_cache_staleness_helper(self):
        report = make_report(2026)
        profile = build_annual_profile(report)
        fresh = {"signature": build_summary_signature(profile)}
        self.assertFalse(is_cached_summary_stale(fresh, profile))
        self.assertTrue(is_cached_summary_stale({"signature": "old"}, profile))
        self.assertTrue(is_cached_summary_stale(None, profile))
        self.assertTrue(is_cached_summary_stale({"signature": ""}, profile))
        changed = make_report(2026)
        changed["overview"]["session_count"] += 1
        self.assertTrue(is_cached_summary_stale(fresh, changed))


class ModuleBoundaryTests(unittest.TestCase):
    def test_module_has_no_gtk_dependency(self):
        source = Path(annual_ai.__file__).read_text("utf-8")
        self.assertNotIn("gi.repository", source)
        self.assertNotIn("import gi", source)


if __name__ == "__main__":
    unittest.main()
