"""Headless tests for background auto-backup orchestration and save UI helpers."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import save_paths  # noqa: E402
from galmanager.config import Settings  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_SAVE_SNAPSHOT_CREATE,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402
from galmanager.save_auto import (  # noqa: E402
    PHASE_AFTER,
    PHASE_BEFORE,
    AutoBackupManager,
)
from galmanager import save_backups  # noqa: E402


class AutoBackupManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ, {"XDG_DATA_HOME": str(self.root)}
        )
        self.env.start()
        self.data_dir = self.root / "galmanager"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings = Settings(self.data_dir / "settings.json")
        self.library = Library(self.data_dir / "library.db")
        self.game_dir = self.root / "Games" / "MyGame"
        self.game_dir.mkdir(parents=True)
        self.exe = self.game_dir / "game.exe"
        self.exe.write_bytes(b"MZ")
        self.game_id = self.library.add_game(
            Game(title="MyGame", exe_path=str(self.exe), work_dir="")
        )
        self.game = self.library.get_game(self.game_id)
        self.save_dir = self.root / "Saves" / "MyGame"
        self.save_dir.mkdir(parents=True)
        self.save_file = self.save_dir / "save.dat"
        self.save_file.write_bytes(b"v1")
        save_paths.add_path(
            self.library,
            self.game,
            label="主存档",
            path_type="linux",
            raw_path=str(self.save_dir),
            settings=self.settings,
        )
        self.results: list = []
        self.errors: list = []

    def tearDown(self) -> None:
        self.library.close()
        self.env.stop()
        self.tmp.cleanup()

    def _manager(self) -> AutoBackupManager:
        return AutoBackupManager(
            self.library,
            self.settings,
            on_result=lambda *args: self.results.append(args),
            on_error=lambda *args: self.errors.append(args),
        )

    def test_before_launch_creates_auto_snapshot_in_background(self) -> None:
        manager = self._manager()
        thread = manager.trigger(self.game_id, PHASE_BEFORE)
        self.assertTrue(thread.name.startswith("galmanager-"))
        self.assertTrue(manager.wait(5.0))
        self.assertEqual(self.errors, [])
        self.assertEqual(len(self.results), 1)
        game_id, phase, result = self.results[0]
        self.assertEqual(game_id, self.game_id)
        self.assertEqual(phase, PHASE_BEFORE)
        self.assertTrue(result.created)
        snapshots = save_backups.list_snapshots(self.library, self.game_id)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].trigger_type, save_backups.TRIGGER_AUTO)
        self.assertIn("启动", snapshots[0].note)

    def test_after_play_unchanged_content_is_deduplicated(self) -> None:
        manager = self._manager()
        manager.trigger(self.game_id, PHASE_BEFORE)
        self.assertTrue(manager.wait(5.0))
        self.results.clear()

        manager.trigger(self.game_id, PHASE_AFTER)
        self.assertTrue(manager.wait(5.0))
        self.assertEqual(self.errors, [])
        self.assertEqual(len(self.results), 1)
        _game_id, phase, result = self.results[0]
        self.assertEqual(phase, PHASE_AFTER)
        self.assertFalse(result.created)
        self.assertTrue(result.duplicate)
        self.assertEqual(
            len(save_backups.list_snapshots(self.library, self.game_id)), 1
        )

    def test_after_play_changed_content_creates_new_snapshot(self) -> None:
        manager = self._manager()
        manager.trigger(self.game_id, PHASE_BEFORE)
        self.assertTrue(manager.wait(5.0))
        self.results.clear()

        self.save_file.write_bytes(b"v2")
        manager.trigger(self.game_id, PHASE_AFTER)
        self.assertTrue(manager.wait(5.0))
        self.assertEqual(self.errors, [])
        _game_id, phase, result = self.results[0]
        self.assertEqual(phase, PHASE_AFTER)
        self.assertTrue(result.created)
        snapshots = save_backups.list_snapshots(self.library, self.game_id)
        self.assertEqual(len(snapshots), 2)
        self.assertIn("结束", snapshots[0].note)

    def test_disabled_auto_backup_is_skipped(self) -> None:
        save_paths.set_auto_backup_enabled(self.library, self.game, False)
        manager = self._manager()
        manager.trigger(self.game_id, PHASE_AFTER)
        self.assertTrue(manager.wait(5.0))
        self.assertEqual(self.results, [])
        self.assertEqual(self.errors, [])
        self.assertEqual(
            save_backups.list_snapshots(self.library, self.game_id), []
        )

    def test_failure_is_reported_without_raising(self) -> None:
        self.save_file.unlink()
        manager = self._manager()
        manager.trigger(self.game_id, PHASE_BEFORE)
        self.assertTrue(manager.wait(5.0))
        self.assertEqual(self.results, [])
        self.assertEqual(len(self.errors), 1)
        game_id, phase, error = self.errors[0]
        self.assertEqual(game_id, self.game_id)
        self.assertEqual(phase, PHASE_BEFORE)
        self.assertIsInstance(error, GalManagerError)
        self.assertEqual(error.error_code, ERR_SAVE_SNAPSHOT_CREATE)

    def test_removed_game_is_skipped_silently(self) -> None:
        self.library.delete_game(self.game_id)
        manager = self._manager()
        manager.trigger(self.game_id, PHASE_AFTER)
        self.assertTrue(manager.wait(5.0))
        self.assertEqual(self.results, [])
        self.assertEqual(self.errors, [])

    def test_invalid_phase_raises(self) -> None:
        manager = self._manager()
        with self.assertRaises(ValueError):
            manager.trigger(self.game_id, "unknown")


class SavePanelHelperTest(unittest.TestCase):
    def test_format_size(self) -> None:
        from galmanager.ui.save_panel import format_size

        self.assertEqual(format_size(0), "0 B")
        self.assertEqual(format_size(1536), "1.5 KB")
        self.assertEqual(format_size(5 * 1024 * 1024), "5.0 MB")

    def test_labels(self) -> None:
        from galmanager.ui import save_panel

        self.assertEqual(save_panel.snapshot_trigger_label("manual"), "手动")
        self.assertEqual(save_panel.snapshot_trigger_label("auto"), "自动")
        self.assertEqual(save_panel.snapshot_trigger_label("pre_restore"), "恢复前")
        self.assertEqual(save_panel.snapshot_trigger_class("manual"), "chip-accent")
        self.assertEqual(save_panel.path_type_label("wine"), "Wine 路径（C:\\...）")

    def test_format_operation_error(self) -> None:
        from galmanager.ui.save_panel import format_operation_error

        error = GalManagerError("GM-SAVE-0002", "该存档路径已存在")
        text = format_operation_error(error)
        self.assertIn("该存档路径已存在", text)
        self.assertIn("GM-SAVE-0002", text)
        self.assertEqual(format_operation_error(ValueError("boom")), "boom")
