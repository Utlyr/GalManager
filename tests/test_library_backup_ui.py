"""Headless tests for the settings-page library backup UI logic."""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.config import Settings  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_BACKUP_EXPORT,
    ERR_BACKUP_IMPORT,
    make_error,
)
from galmanager.ui import prefs as prefs_module  # noqa: E402
from galmanager.ui import widgets as widgets_module  # noqa: E402
from galmanager.ui.prefs import PreferencesDialog, _readable_error, ensure_backup_path  # noqa: E402
from galmanager.ui.window import MainWindow  # noqa: E402


class BackupPathHelperTests(unittest.TestCase):
    def test_ensure_backup_path_appends_suffix(self):
        self.assertEqual(
            ensure_backup_path("/tmp/library-backup"),
            "/tmp/library-backup.gmbackup.zip",
        )
        self.assertEqual(
            ensure_backup_path("/tmp/library-backup.gmbackup.zip"),
            "/tmp/library-backup.gmbackup.zip",
        )
        self.assertEqual(
            ensure_backup_path("/tmp/library-backup.zip"),
            "/tmp/library-backup.zip",
        )
        self.assertEqual(
            ensure_backup_path("/tmp/library-backup.ZIP"),
            "/tmp/library-backup.ZIP",
        )
        self.assertEqual(ensure_backup_path("   "), "")

    def test_readable_error_keeps_domain_code_and_wraps_plain_errors(self):
        error = make_error(ERR_BACKUP_EXPORT, "导出完整备份失败：磁盘已满", stage="test")
        text = _readable_error(error, "兜底")
        self.assertIn("导出完整备份失败", text)
        self.assertIn(ERR_BACKUP_EXPORT, text)
        self.assertEqual(
            _readable_error(OSError("permission denied"), "导出完整备份失败"),
            "导出完整备份失败：permission denied",
        )


class RunningGameCheckTests(unittest.TestCase):
    class _FakePrefs:
        def __init__(self, running_ids):
            self.status: list[tuple[str, bool]] = []
            self.toasts: list[tuple[str, int]] = []

            def toast(text, timeout=4):
                self.toasts.append((text, timeout))

            self.app = types.SimpleNamespace(
                launcher=types.SimpleNamespace(running_ids=lambda: set(running_ids)),
                window=types.SimpleNamespace(toast=toast),
            )

        def _set_backup_status(self, text, error=False):
            self.status.append((text, error))

    def test_running_game_blocks_import_with_registered_error(self):
        fake = self._FakePrefs({7})
        allowed = PreferencesDialog._check_no_running_games(fake)
        self.assertFalse(allowed)
        self.assertTrue(fake.status)
        text, is_error = fake.status[-1]
        self.assertTrue(is_error)
        self.assertIn("GM-BAK-0005", text)
        self.assertIn("正在运行", text)
        self.assertTrue(fake.toasts)
        self.assertIn("GM-BAK-0005", fake.toasts[-1][0])

    def test_no_running_game_allows_import(self):
        fake = self._FakePrefs(set())
        self.assertTrue(PreferencesDialog._check_no_running_games(fake))
        self.assertEqual(fake.status, [])
        self.assertEqual(fake.toasts, [])


class _FakePage:
    def __init__(self, name, calls):
        self.name = name
        self.calls = calls

    def refresh(self):
        self.calls.append(self.name)


class _FakeNav:
    def __init__(self, visible, calls):
        self.visible = visible
        self.calls = calls

    def get_visible_page(self):
        return self.visible

    def pop(self):
        self.calls.append("nav.pop")

    def remove(self, page):
        self.calls.append(("nav.remove", page))


class _FakeApp:
    def __init__(self, library, old_library):
        self.library = library
        self.calls: list[str] = []
        self.settings = types.SimpleNamespace(
            get=lambda key, default=None: "new-token"
            if key == "vndb_token"
            else default
        )
        self.client = types.SimpleNamespace(token="old-token")
        self.launcher = types.SimpleNamespace(library=old_library)

    def clear_image_caches(self):
        self.calls.append("clear_image_caches")

    def apply_theme(self):
        self.calls.append("apply_theme")

    def apply_motion(self):
        self.calls.append("apply_motion")


class _FakeLibrary:
    def __init__(self, games):
        self.games = games

    def get_game(self, game_id):
        return self.games.get(game_id)


class _FakeWindow:
    def __init__(self, app, *, detail_id=None, detail_exists=False, detail_visible=True):
        self.app = app
        self.calls: list = []
        self._library = _FakePage("library", self.calls)
        self._stats_page = _FakePage("stats", self.calls)
        self._brands_page = _FakePage("brands", self.calls)
        self._detail_page = _FakePage("detail", self.calls) if detail_id is not None else None
        self._detail_page_id = detail_id
        self._nav = _FakeNav(
            self._detail_page if detail_visible else object(), self.calls
        )
        self._auto_backup = types.SimpleNamespace(library=None)

    def toast(self, *_args, **_kwargs):
        pass


class LibraryReloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(Path(self.tmp.name) / "settings.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _window(self, games, **kwargs):
        old_library = types.SimpleNamespace()
        app = _FakeApp(_FakeLibrary(games), old_library)
        app.settings = types.SimpleNamespace(
            get=lambda key, default=None: "new-token"
            if key == "vndb_token"
            else self.settings.get(key, default)
        )
        window = _FakeWindow(app, **kwargs)
        window._auto_backup.library = old_library
        return app, old_library, window

    def test_reload_refreshes_all_pages_and_rebinds_library(self):
        app, old_library, window = self._window(
            {1: object()}, detail_id=1, detail_exists=True, detail_visible=True
        )
        MainWindow.on_library_reloaded(window)

        self.assertIn("clear_image_caches", app.calls)
        self.assertIn("apply_theme", app.calls)
        self.assertIn("apply_motion", app.calls)
        self.assertEqual(app.client.token, "new-token")
        self.assertIs(app.launcher.library, app.library)
        self.assertIs(window._auto_backup.library, app.library)
        for name in ("detail", "library", "brands", "stats"):
            self.assertIn(name, window.calls)
        self.assertNotIn("nav.pop", window.calls)
        self.assertEqual(window._detail_page_id, 1)

    def test_reload_closes_visible_detail_for_removed_game(self):
        app, _old, window = self._window(
            {}, detail_id=99, detail_exists=False, detail_visible=True
        )
        MainWindow.on_library_reloaded(window)
        self.assertIn("nav.pop", window.calls)
        self.assertNotIn("detail", window.calls)
        self.assertIsNone(window._detail_page)
        self.assertIsNone(window._detail_page_id)
        self.assertIn("library", window.calls)
        self.assertEqual(app.client.token, "new-token")

    def test_reload_removes_hidden_detail_for_removed_game(self):
        _app, _old, window = self._window(
            {}, detail_id=99, detail_exists=False, detail_visible=False
        )
        hidden_detail = window._detail_page
        MainWindow.on_library_reloaded(window)
        self.assertIn(("nav.remove", hidden_detail), window.calls)
        self.assertNotIn("nav.pop", window.calls)
        self.assertIsNone(window._detail_page)
        self.assertIsNone(window._detail_page_id)


class _FakeButton:
    def __init__(self):
        self.sensitive = True

    def set_sensitive(self, value):
        self.sensitive = bool(value)


class _FakeStatusLabel:
    def __init__(self):
        self.label = ""
        self.classes: set[str] = set()

    def set_label(self, text):
        self.label = text

    def add_css_class(self, name):
        self.classes.add(name)

    def remove_css_class(self, name):
        self.classes.discard(name)


class _PrefsHarness:
    def __init__(self, library):
        self._closed = False
        self._backup_busy = False
        self._export_button = _FakeButton()
        self._import_button = _FakeButton()
        self._backup_status = _FakeStatusLabel()
        self.toasts: list[tuple[str, int]] = []
        self.window_calls: list[str] = []
        self.app = types.SimpleNamespace(
            library=library,
            settings=types.SimpleNamespace(),
            launcher=types.SimpleNamespace(running_ids=lambda: set()),
            window=types.SimpleNamespace(
                toast=lambda text, timeout=4: self.toasts.append((text, timeout)),
                on_library_reloaded=lambda: self.window_calls.append("reloaded"),
            ),
        )
        self._reload_settings_fields = lambda: self.window_calls.append(
            "reload_fields"
        )
        self._set_backup_busy = types.MethodType(
            PreferencesDialog._set_backup_busy, self
        )
        self._set_backup_status = types.MethodType(
            PreferencesDialog._set_backup_status, self
        )


class RunAsyncTests(unittest.TestCase):
    def _run(self, func, **callbacks):
        idle = types.SimpleNamespace(idle_add=lambda callback, *args: callback())
        with mock.patch.object(widgets_module, "GLib", idle):
            thread = widgets_module.run_async(func, **callbacks)
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        return thread

    def test_error_callback_receives_original_exception(self):
        delivered = []

        def fail():
            raise OSError("permission denied")

        self._run(fail, on_error=delivered.append)
        self.assertEqual(len(delivered), 1)
        self.assertIsInstance(delivered[0], OSError)
        self.assertIn("permission denied", str(delivered[0]))

    def test_success_callback_receives_result(self):
        delivered = []
        self._run(lambda: 42, on_done=delivered.append)
        self.assertEqual(delivered, [42])


class BackupActionCallbackTests(unittest.TestCase):
    def _call_start(self, method, harness, path, **patches):
        threads = []

        def wrapped_async(func, on_done=None, on_error=None):
            thread = widgets_module.run_async(func, on_done, on_error)
            threads.append(thread)
            return thread

        idle = types.SimpleNamespace(idle_add=lambda callback, *args: callback())
        with (
            mock.patch.object(widgets_module, "GLib", idle),
            mock.patch.object(prefs_module, "run_async", wrapped_async),
            mock.patch.multiple(prefs_module, **patches),
        ):
            method(harness, path)
            for thread in threads:
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())

    def test_export_failure_restores_controls_and_shows_error(self):
        harness = _PrefsHarness(object())
        error = make_error(
            ERR_BACKUP_EXPORT,
            "导出完整备份失败：目标是一个目录",
            stage="library_backup.export",
        )
        self._call_start(
            PreferencesDialog._start_export,
            harness,
            "/tmp/backup-dir",
            export_backup=mock.Mock(side_effect=error),
        )
        self.assertFalse(harness._backup_busy)
        self.assertTrue(harness._export_button.sensitive)
        self.assertTrue(harness._import_button.sensitive)
        self.assertIn(ERR_BACKUP_EXPORT, harness._backup_status.label)
        self.assertIn("目标是一个目录", harness._backup_status.label)
        self.assertIn("error", harness._backup_status.classes)
        self.assertTrue(harness.toasts)
        self.assertIn(ERR_BACKUP_EXPORT, harness.toasts[-1][0])

    def test_export_failure_with_plain_exception_is_readable(self):
        harness = _PrefsHarness(object())
        self._call_start(
            PreferencesDialog._start_export,
            harness,
            "/tmp/backup.zip",
            export_backup=mock.Mock(side_effect=OSError("disk full")),
        )
        self.assertFalse(harness._backup_busy)
        self.assertTrue(harness._export_button.sensitive)
        self.assertTrue(harness._import_button.sensitive)
        self.assertIn("导出完整备份失败", harness._backup_status.label)
        self.assertIn("disk full", harness._backup_status.label)
        self.assertTrue(harness.toasts)
        self.assertIn("disk full", harness.toasts[-1][0])

    def test_export_success_shows_path_and_restores_controls(self):
        harness = _PrefsHarness(object())
        result = types.SimpleNamespace(
            archive_path="/tmp/galmanager-backup.gmbackup.zip",
            game_count=2,
            session_count=3,
            cover_count=1,
        )
        self._call_start(
            PreferencesDialog._start_export,
            harness,
            "/tmp/galmanager-backup.gmbackup.zip",
            export_backup=mock.Mock(return_value=result),
        )
        self.assertFalse(harness._backup_busy)
        self.assertTrue(harness._export_button.sensitive)
        self.assertIn(result.archive_path, harness._backup_status.label)
        self.assertIn(result.archive_path, harness.toasts[-1][0])

    def test_import_failure_restores_controls_without_reload(self):
        harness = _PrefsHarness(object())
        error = make_error(
            ERR_BACKUP_IMPORT,
            "导入恢复失败，已回滚到导入前状态：invalid archive",
            stage="library_backup.import",
        )
        self._call_start(
            PreferencesDialog._start_import,
            harness,
            "/tmp/bad.gmbackup.zip",
            import_backup=mock.Mock(side_effect=error),
        )
        self.assertFalse(harness._backup_busy)
        self.assertTrue(harness._export_button.sensitive)
        self.assertTrue(harness._import_button.sensitive)
        self.assertIn(ERR_BACKUP_IMPORT, harness._backup_status.label)
        self.assertIn("error", harness._backup_status.classes)
        self.assertTrue(harness.toasts)
        self.assertIn(ERR_BACKUP_IMPORT, harness.toasts[-1][0])
        self.assertNotIn("reloaded", harness.window_calls)

    def test_import_success_reloads_window_and_summarizes(self):
        library = object()
        harness = _PrefsHarness(library)
        result = types.SimpleNamespace(
            library=library,
            game_count=4,
            session_count=10,
            cover_count=2,
            settings_applied=3,
            backup_path="/data/backups/library-before-import.db",
        )
        self._call_start(
            PreferencesDialog._start_import,
            harness,
            "/tmp/good.gmbackup.zip",
            import_backup=mock.Mock(return_value=result),
        )
        self.assertFalse(harness._backup_busy)
        self.assertTrue(harness._export_button.sensitive)
        self.assertIn("reload_fields", harness.window_calls)
        self.assertIn("reloaded", harness.window_calls)
        self.assertIn("导入完成", harness._backup_status.label)
        self.assertIn(result.backup_path, harness._backup_status.label)
        self.assertTrue(harness.toasts)
        self.assertIn(result.backup_path, harness.toasts[-1][0])


if __name__ == "__main__":
    unittest.main()
