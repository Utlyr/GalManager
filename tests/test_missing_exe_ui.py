"""Headless tests for missing-executable UI helpers and window flows."""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.db import Library  # noqa: E402
from galmanager.errors import ERR_PATH_CONFLICT, make_error  # noqa: E402
from galmanager.models import Game  # noqa: E402
from galmanager.ui.window import (  # noqa: E402
    MainWindow,
    format_relocation_error,
    missing_games_summary,
    relocation_initial_folder,
)


class _FakeSettings:
    def __init__(self, values: dict) -> None:
        self.values = values

    def get(self, key: str, default=None):
        return self.values.get(key, default)


class MissingExeHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_format_relocation_error_includes_code_and_plain_fallback(self) -> None:
        error = make_error(ERR_PATH_CONFLICT, "目标可执行文件已被其它游戏使用", stage="test")
        text = format_relocation_error(error)
        self.assertIn("目标可执行文件已被其它游戏使用", text)
        self.assertIn(ERR_PATH_CONFLICT, text)
        self.assertEqual(
            format_relocation_error(ValueError("permission denied")),
            "重新定位失败：permission denied",
        )
        self.assertEqual(format_relocation_error(ValueError("")), "重新定位失败")

    def test_relocation_initial_folder_prefers_valid_locations(self) -> None:
        exe_dir = self.root / "exe-dir"
        work_dir = self.root / "work-dir"
        last_dir = self.root / "last-dir"
        for folder in (exe_dir, work_dir, last_dir):
            folder.mkdir()
        exe = exe_dir / "game.exe"
        exe.write_bytes(b"MZ")
        settings = _FakeSettings({"last_add_dir": str(last_dir)})

        game = Game(exe_path=str(exe), work_dir=str(work_dir))
        self.assertEqual(relocation_initial_folder(game, settings), str(exe_dir))

        gone_game = Game(exe_path=str(self.root / "gone" / "game.exe"), work_dir=str(work_dir))
        self.assertEqual(relocation_initial_folder(gone_game, settings), str(work_dir))

        only_last = Game(exe_path=str(self.root / "gone" / "game.exe"))
        self.assertEqual(relocation_initial_folder(only_last, settings), str(last_dir))

        fallback = relocation_initial_folder(only_last, _FakeSettings({}))
        if os.path.isdir(os.path.expanduser("~")):
            self.assertEqual(fallback, os.path.expanduser("~"))

    def test_missing_games_summary(self) -> None:
        self.assertEqual(missing_games_summary([]), "")
        two = [Game(id=1, title="Alpha", exe_path="/missing/a.exe"), Game(id=2, title="Beta", exe_path="/missing/b.exe")]
        text = missing_games_summary(two)
        self.assertIn("发现 2 个", text)
        self.assertIn("Alpha", text)
        self.assertIn("Beta", text)
        self.assertIn("重新定位", text)

        many = [Game(id=i, title=f"Game{i}", exe_path=f"/missing/{i}.exe") for i in range(5)]
        summary = missing_games_summary(many)
        self.assertIn("发现 5 个", summary)
        self.assertIn("Game0", summary)
        self.assertNotIn("Game4", summary)
        self.assertIn("等", summary)


class MissingExeWindowFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.library = Library(self.root / "library.db")
        self.missing = self._add_game("Missing Game", self.root / "gone" / "missing.exe")

    def tearDown(self) -> None:
        self.library.close()
        self.tmp.cleanup()

    def _add_game(self, name: str, exe_path: Path, **overrides) -> Game:
        fields = {"title": name, "exe_path": str(exe_path), "added_at": 1000}
        fields.update(overrides)
        game_id = self.library.add_game(Game(**fields))
        return self.library.get_game(game_id)

    def test_apply_relocation_updates_game_and_announces(self) -> None:
        new_dir = self.root / "moved"
        new_dir.mkdir()
        new_exe = new_dir / "game.exe"
        new_exe.write_bytes(b"MZ")
        changes: list[tuple] = []
        errors: list[tuple] = []
        fake = types.SimpleNamespace(
            app=types.SimpleNamespace(library=self.library),
            on_game_changed=lambda game_id, message=None: changes.append((game_id, message)),
            _show_error_dialog=lambda heading, body: errors.append((heading, body)),
        )
        updated = MainWindow.apply_relocation(fake, self.missing.id, str(new_exe))
        self.assertIsNotNone(updated)
        self.assertEqual(updated.exe_path, str(new_exe))
        self.assertFalse(updated.is_missing)
        self.assertEqual(errors, [])
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0][0], self.missing.id)
        self.assertIn("重新定位", changes[0][1])

    def test_apply_relocation_conflict_and_invalid_keep_data(self) -> None:
        other_exe = self.root / "other.exe"
        other_exe.write_bytes(b"MZ")
        other = self._add_game("Other Game", other_exe)
        changes: list[tuple] = []
        errors: list[tuple] = []
        fake = types.SimpleNamespace(
            app=types.SimpleNamespace(library=self.library),
            on_game_changed=lambda game_id, message=None: changes.append((game_id, message)),
            _show_error_dialog=lambda heading, body: errors.append((heading, body)),
        )
        result = MainWindow.apply_relocation(fake, self.missing.id, str(other_exe))
        self.assertIsNone(result)
        self.assertEqual(changes, [])
        self.assertIn(ERR_PATH_CONFLICT, errors[-1][1])
        self.assertEqual(self.library.get_game(self.missing.id).exe_path, self.missing.exe_path)

        result = MainWindow.apply_relocation(fake, self.missing.id, str(self.root / "nope.exe"))
        self.assertIsNone(result)
        self.assertIn("不存在", errors[-1][1])
        self.assertEqual(self.library.get_game(self.missing.id).exe_path, self.missing.exe_path)
        self.assertEqual(self.library.get_game(other.id).exe_path, str(other_exe))

    def test_play_game_blocks_missing_executable_and_prompts(self) -> None:
        launched: list = []
        prompted: list[Game] = []
        toasts: list[str] = []
        fake = types.SimpleNamespace(
            app=types.SimpleNamespace(
                library=self.library,
                launcher=types.SimpleNamespace(
                    is_running=lambda _gid: False,
                    launch=lambda game: launched.append(game),
                ),
            ),
            _prompt_missing_executable=lambda game: prompted.append(game),
            toast=lambda text, timeout=4: toasts.append(text),
        )
        MainWindow.play_game(fake, self.missing)
        self.assertEqual([game.id for game in prompted], [self.missing.id])
        self.assertEqual(launched, [])

    def test_check_missing_paths_dedupes_auto_and_reports_manual(self) -> None:
        toasts: list[tuple[str, int]] = []
        dialogs: list[list[Game]] = []
        fake = types.SimpleNamespace(
            app=types.SimpleNamespace(library=self.library),
            _known_missing_ids=set(),
            _library=None,
            _suppress_missing_check=False,
            toast=lambda text, timeout=4: toasts.append((text, timeout)),
            _show_missing_games_dialog=lambda games: dialogs.append(games),
        )
        found = MainWindow.check_missing_paths(fake, manual=False)
        self.assertEqual([game.id for game in found], [self.missing.id])
        self.assertEqual(len(toasts), 1)
        self.assertIn("Missing Game", toasts[0][0])
        self.assertIn("重新定位", toasts[0][0])

        MainWindow.check_missing_paths(fake, manual=False)
        self.assertEqual(len(toasts), 1)

        MainWindow.check_missing_paths(fake, manual=True)
        self.assertEqual(len(dialogs), 1)
        self.assertEqual([game.id for game in dialogs[0]], [self.missing.id])

    def test_check_missing_paths_manual_all_valid_is_quiet_until_manual(self) -> None:
        exe = self.root / "ok.exe"
        exe.write_bytes(b"MZ")
        self._add_game("Working Game", exe)
        self.library.delete_game(self.missing.id)
        toasts: list[tuple[str, int]] = []
        fake = types.SimpleNamespace(
            app=types.SimpleNamespace(library=self.library),
            _known_missing_ids=set(),
            _library=None,
            _suppress_missing_check=False,
            toast=lambda text, timeout=4: toasts.append((text, timeout)),
            _show_missing_games_dialog=lambda games: self.fail("no dialog expected"),
        )
        self.assertEqual(MainWindow.check_missing_paths(fake, manual=False), [])
        self.assertEqual(toasts, [])
        self.assertEqual(MainWindow.check_missing_paths(fake, manual=True), [])
        self.assertEqual(len(toasts), 1)
        self.assertIn("均有效", toasts[0][0])


if __name__ == "__main__":
    unittest.main()
