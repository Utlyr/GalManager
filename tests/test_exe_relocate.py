"""Headless tests for missing executable detection and relocation."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import exe_relocate  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_PATH_CONFLICT,
    ERR_PATH_INVALID,
    ERR_PATH_MISSING,
    ERR_SYS_UNEXPECTED,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402


class RelocateTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.library = Library(self.root / "library.db")

    def tearDown(self) -> None:
        self.library.close()
        self.tmp.cleanup()

    def _assert_gm_error(
        self,
        ctx,
        code: str,
        stage_contains: str = "",
    ) -> GalManagerError:
        error = ctx.exception
        self.assertIsInstance(error, GalManagerError)
        self.assertEqual(error.error_code, code)
        self.assertTrue(error.message)
        self.assertTrue(error.stage)
        if stage_contains:
            self.assertIn(stage_contains, error.stage)
        self.assertEqual(len(error.request_id), 32)
        return error

    def _game_row(self, game_id: int) -> dict:
        row = self.library._db.execute(
            "SELECT * FROM games WHERE id = ?", (game_id,)
        ).fetchone()
        return dict(row) if row else {}

    def _add_game(
        self,
        name: str,
        exe_path: str | Path,
        **overrides,
    ) -> Game:
        fields = {
            "title": name,
            "exe_path": str(exe_path),
            "work_dir": "",
            "added_at": 1000,
        }
        fields.update(overrides)
        game_id = self.library.add_game(Game(**fields))
        return self.library.get_game(game_id)


class MissingDetectionTests(RelocateTestBase):
    def test_existing_file_directory_missing_and_empty_paths(self):
        existing = self.root / "normal.exe"
        existing.write_bytes(b"MZ")
        directory = self.root / "folder.exe"
        directory.mkdir()
        missing = self.root / "gone.exe"
        broken_link = self.root / "broken.exe"
        os.symlink(self.root / "nowhere.exe", broken_link)
        valid_link = self.root / "valid-link.exe"
        os.symlink(existing, valid_link)

        normal_game = Game(exe_path=str(existing))
        self.assertTrue(normal_game.exe_exists)
        self.assertFalse(normal_game.is_missing)
        self.assertFalse(normal_game.exe_missing)

        dir_game = Game(exe_path=str(directory))
        self.assertFalse(dir_game.exe_exists)
        self.assertTrue(dir_game.is_missing)
        self.assertTrue(dir_game.exe_missing)

        missing_game = Game(exe_path=str(missing))
        self.assertTrue(missing_game.is_missing)

        empty_game = Game(exe_path="")
        self.assertTrue(empty_game.is_missing)

        broken_game = Game(exe_path=str(broken_link))
        self.assertTrue(broken_game.is_missing)

        link_game = Game(exe_path=str(valid_link))
        self.assertFalse(link_game.is_missing)

    def test_relative_normalized_and_home_paths(self):
        relative_dir = self.root / "Games" / "Relative"
        relative_dir.mkdir(parents=True)
        relative_exe = relative_dir / "game.exe"
        relative_exe.write_bytes(b"MZ")

        old_cwd = os.getcwd()
        os.chdir(self.root)
        try:
            self.assertFalse(
                Game(exe_path="Games/Relative/game.exe").is_missing
            )
            self.assertFalse(
                Game(
                    exe_path="./Games/Other/../Relative/game.exe"
                ).is_missing
            )
            self.assertTrue(Game(exe_path="Games/Relative/none.exe").is_missing)
        finally:
            os.chdir(old_cwd)

        home_exe = self.root / "home-game.exe"
        home_exe.write_bytes(b"MZ")
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertFalse(Game(exe_path="~/home-game.exe").is_missing)

    def test_require_executable_raises_gm_path_0001_when_missing(self):
        missing = self.root / "missing.exe"
        game = Game(id=7, exe_path=str(missing))
        with self.assertRaises(GalManagerError) as ctx:
            exe_relocate.require_executable(game)
        error = self._assert_gm_error(ctx, ERR_PATH_MISSING, "exe_relocate")
        self.assertIn("重新定位", error.message)
        self.assertEqual(error.details["game_id"], 7)
        self.assertEqual(error.details["exe_path"], str(missing))

        existing = self.root / "present.exe"
        existing.write_bytes(b"MZ")
        present = Game(id=8, exe_path=str(existing))
        self.assertIs(exe_relocate.require_executable(present), present)


class MissingGamesBatchTests(RelocateTestBase):
    def test_library_and_service_list_only_missing_games_from_one_list(self):
        folder = self.root / "Games"
        folder.mkdir()
        normal_exe = folder / "normal.exe"
        normal_exe.write_bytes(b"MZ")
        directory_exe = folder / "directory.exe"
        directory_exe.mkdir()

        normal = self._add_game("Normal", normal_exe)
        missing = self._add_game("Missing", folder / "missing.exe")
        as_dir = self._add_game("Directory", directory_exe)

        original_list = self.library.list_games
        calls: list[int] = []

        def counted_list():
            calls.append(1)
            return original_list()

        with mock.patch.object(
            self.library, "list_games", side_effect=counted_list
        ):
            batch = self.library.missing_games()
        self.assertEqual(len(calls), 1)
        self.assertEqual({game.id for game in batch}, {missing.id, as_dir.id})
        self.assertNotIn(normal.id, {game.id for game in batch})

        with mock.patch.object(
            self.library, "missing_games", wraps=self.library.missing_games
        ) as wrapped:
            service_batch = exe_relocate.missing_games(self.library)
        self.assertEqual(wrapped.call_count, 1)
        self.assertEqual(
            {game.id for game in service_batch}, {missing.id, as_dir.id}
        )


class RelocateSuccessTests(RelocateTestBase):
    def _add_full_game(self) -> tuple[Game, int, int]:
        old_dir = self.root / "Games" / "OldGame"
        old_dir.mkdir(parents=True)
        old_exe = old_dir / "missing.exe"  # deliberately not created
        meta_json = json.dumps(
            {"title": "Meta Title", "tags": ["a", "b"]}, ensure_ascii=False
        )
        env_json = json.dumps({"LANG": "ja_JP.UTF-8", "CUSTOM": "1"})
        game = self._add_game(
            "Original Title",
            old_exe,
            title_source="manual",
            work_dir="",
            args='--foo "bar baz"',
            launch_mode="start",
            wine_binary="/usr/bin/wine",
            wine_prefix="/tmp/wine-prefix",
            locale="ja_JP.UTF-8",
            env_json=env_json,
            vndb_id="v12345",
            cover_path="/tmp/cover.png",
            meta_json=meta_json,
            engine="Siglus",
            favorite=1,
            completed=1,
            completed_at=123456,
            playtime_offset=3600,
            notes="important notes",
            added_at=2000,
            last_played=3000,
        )
        self.library.add_session(game.id, 1000, 600, note="manual note")
        collection_id = self.library.create_collection("收藏夹")
        self.library.add_game_to_collection(game.id, collection_id)
        self.library.add_save_path(
            game.id, "主存档", "linux", str(self.root / "saves"), True
        )
        self.library.set_auto_backup(game.id, False)
        self.library.add_snapshot(
            game.id,
            str(self.root / "snap.zip"),
            "manual",
            1500,
            123,
            2,
            "hash-abc",
            "snapshot note",
        )
        return self.library.get_game(game.id), collection_id, 600

    def test_success_updates_exe_and_work_dir_and_preserves_all_data(self):
        game, collection_id, session_seconds = self._add_full_game()
        before = game.to_row()
        new_dir = self.root / "Games" / "Relocated"
        new_dir.mkdir(parents=True)
        new_exe = new_dir / "NewGame.EXE"
        new_exe.write_bytes(b"MZ")
        # Mixed separators/dot segments must normalize to the same file.
        raw_new = f"{new_dir}/sub/.././NewGame.EXE"

        updated = exe_relocate.relocate_executable(
            self.library, game.id, raw_new
        )

        self.assertEqual(updated.id, game.id)
        self.assertEqual(updated.exe_path, os.path.normpath(str(new_exe)))
        self.assertEqual(updated.work_dir, str(new_dir))
        self.assertFalse(updated.is_missing)
        self.assertFalse(updated.exe_missing)
        self.assertIn(collection_id, updated.collection_ids)

        stored = self.library.get_game(game.id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.exe_path, os.path.normpath(str(new_exe)))
        self.assertEqual(stored.work_dir, str(new_dir))
        after = stored.to_row()
        for key, value in before.items():
            if key in {"exe_path", "work_dir"}:
                continue
            self.assertEqual(after[key], value, f"field {key} changed")
        self.assertEqual(stored.meta["title"], "Meta Title")
        self.assertEqual(stored.env["CUSTOM"], "1")

        sessions = self.library.sessions_for(game.id)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].duration, session_seconds)
        self.assertEqual(sessions[0].note, "manual note")
        listed = {item.id: item for item in self.library.list_games()}[game.id]
        self.assertEqual(listed.session_count, 1)
        self.assertEqual(listed.played_seconds, session_seconds + 3600)
        self.assertIn(
            collection_id,
            [collection.id for collection in self.library.collections_for_game(game.id)],
        )
        save_paths = self.library.list_save_paths(game.id)
        self.assertEqual(len(save_paths), 1)
        self.assertEqual(save_paths[0].label, "主存档")
        self.assertFalse(self.library.get_auto_backup(game.id))
        snapshots = self.library.list_snapshots(game.id)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].content_hash, "hash-abc")

    def test_relocate_to_own_original_path_succeeds_without_self_conflict(self):
        folder = self.root / "Games" / "Same"
        folder.mkdir(parents=True)
        exe = folder / "game.exe"
        exe.write_bytes(b"MZ")
        game = self._add_game("Same Game", exe, work_dir="", notes="keep")
        before = self._game_row(game.id)

        updated = exe_relocate.relocate_executable(
            self.library, game, f"{folder}/./game.exe"
        )

        self.assertEqual(updated.id, game.id)
        self.assertEqual(updated.exe_path, str(exe))
        self.assertEqual(updated.work_dir, str(folder))
        self.assertEqual(updated.notes, "keep")
        self.assertFalse(updated.is_missing)
        after = self._game_row(game.id)
        self.assertEqual(after["exe_path"], before["exe_path"])
        self.assertEqual(after["work_dir"], str(folder))

    def test_bat_and_lnk_extensions_are_case_insensitive(self):
        folder = self.root / "Games" / "Scripts"
        folder.mkdir(parents=True)
        bat = folder / "launch.BAT"
        bat.write_bytes(b"@echo off")
        lnk = folder / "shortcut.LnK"
        lnk.write_bytes(b"LNK")

        first = self._add_game("Bat Game", self.root / "missing1.exe")
        second = self._add_game("Lnk Game", self.root / "missing2.exe")
        relocated_first = exe_relocate.relocate_game(
            self.library, first.id, bat
        )
        relocated_second = exe_relocate.relocate_game(
            self.library, second.id, lnk
        )

        self.assertEqual(relocated_first.exe_path, str(bat))
        self.assertEqual(relocated_second.exe_path, str(lnk))
        self.assertEqual(relocated_first.work_dir, str(folder))
        self.assertEqual(relocated_second.work_dir, str(folder))
        self.assertFalse(relocated_first.is_missing)
        self.assertFalse(relocated_second.is_missing)

    def test_work_dir_preserved_only_when_custom_directory_is_valid(self):
        old_dir = self.root / "Games" / "Rules"
        old_dir.mkdir(parents=True)
        old_exe = old_dir / "missing.exe"
        new_dir = self.root / "Games" / "NewRules"
        new_dir.mkdir(parents=True)
        new_exe = new_dir / "new.exe"
        new_exe.write_bytes(b"MZ")

        equals_old_dir = self._add_game(
            "Equals old exe dir", old_exe, work_dir=str(old_dir)
        )
        missing_work = self._add_game(
            "Missing work dir",
            old_dir / "missing2.exe",
            work_dir=str(self.root / "does-not-exist"),
        )
        custom_dir = self.root / "CustomWork"
        custom_dir.mkdir()
        custom_work = self._add_game(
            "Custom work dir",
            old_dir / "missing3.exe",
            work_dir=str(custom_dir),
        )
        file_work = self.root / "work-is-file"
        file_work.write_bytes(b"x")
        invalid_work = self._add_game(
            "File work dir",
            old_dir / "missing4.exe",
            work_dir=str(file_work),
        )

        self.assertEqual(
            exe_relocate.relocate_executable(
                self.library, equals_old_dir.id, new_exe
            ).work_dir,
            str(new_dir),
        )
        other_new = new_dir / "new2.exe"
        other_new.write_bytes(b"MZ")
        self.assertEqual(
            exe_relocate.relocate_executable(
                self.library, missing_work.id, other_new
            ).work_dir,
            str(new_dir),
        )
        third_new = new_dir / "new3.exe"
        third_new.write_bytes(b"MZ")
        self.assertEqual(
            exe_relocate.relocate_executable(
                self.library, custom_work.id, third_new
            ).work_dir,
            str(custom_dir),
        )
        fourth_new = new_dir / "new4.exe"
        fourth_new.write_bytes(b"MZ")
        self.assertEqual(
            exe_relocate.relocate_executable(
                self.library, invalid_work.id, fourth_new
            ).work_dir,
            str(new_dir),
        )


class RelocateFailureTests(RelocateTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.old_dir = self.root / "Games" / "Old"
        self.old_dir.mkdir(parents=True)
        self.game = self._add_game(
            "Main Game",
            self.old_dir / "missing.exe",
            work_dir=str(self.old_dir),
            notes="keep me",
            title_source="manual",
        )

    def test_invalid_targets_raise_gm_path_0002_without_modifying_db(self):
        before = self._game_row(self.game.id)
        missing_target = self.root / "missing-target.exe"
        directory_target = self.root / "folder.exe"
        directory_target.mkdir()
        wrong_ext = self.root / "game.txt"
        wrong_ext.write_text("not executable")
        no_ext = self.root / "game"
        no_ext.write_text("not executable")

        cases = [
            (str(missing_target), "不存在", "missing"),
            (str(directory_target), "不是文件", "not_file"),
            (str(wrong_ext), "扩展名", "extension"),
            (str(no_ext), "扩展名", "extension"),
            ("", "请选择", "empty"),
            ("   ", "请选择", "empty"),
            (None, "请选择", "empty"),
        ]
        for target, message_part, reason in cases:
            with self.subTest(target=target):
                with self.assertRaises(GalManagerError) as ctx:
                    exe_relocate.relocate_executable(
                        self.library, self.game.id, target
                    )
                error = self._assert_gm_error(
                    ctx, ERR_PATH_INVALID, "exe_relocate.relocate"
                )
                self.assertIn(message_part, error.message)
                self.assertEqual(error.details["reason"], reason)
                self.assertEqual(self._game_row(self.game.id), before)
                self.assertTrue(self.library.get_game(self.game.id).is_missing)

    def test_unknown_game_raises_gm_path_0002(self):
        with self.assertRaises(GalManagerError) as ctx:
            exe_relocate.relocate_executable(
                self.library, 999999, self.old_dir / "whatever.exe"
            )
        error = self._assert_gm_error(ctx, ERR_PATH_INVALID, "exe_relocate.game")
        self.assertIn("游戏不存在", error.message)

        with self.assertRaises(GalManagerError) as ctx:
            exe_relocate.relocate_executable(
                self.library, Game(title="unsaved"), self.old_dir
            )
        self._assert_gm_error(ctx, ERR_PATH_INVALID, "exe_relocate.game")

    def test_conflict_with_other_game_rejected_including_alias_forms(self):
        other_dir = self.root / "Games" / "Other"
        other_dir.mkdir(parents=True)
        other_exe = other_dir / "other.exe"
        other_exe.write_bytes(b"MZ")
        other = self._add_game("Other Game", other_exe)
        alias = self.root / "alias.exe"
        os.symlink(other_exe, alias)

        current_before = self._game_row(self.game.id)
        other_before = self._game_row(other.id)
        targets = [
            str(other_exe),
            f"{other_dir}/./other.exe",
            str(alias),
        ]
        for target in targets:
            with self.subTest(target=target):
                with self.assertRaises(GalManagerError) as ctx:
                    exe_relocate.relocate_executable(
                        self.library, self.game.id, target
                    )
                error = self._assert_gm_error(
                    ctx, ERR_PATH_CONFLICT, "exe_relocate.relocate"
                )
                self.assertIn("其它游戏", error.message)
                self.assertEqual(error.details["conflict_game_id"], other.id)
                self.assertEqual(
                    error.details["conflict_exe_path"], str(other_exe)
                )
                self.assertEqual(self._game_row(self.game.id), current_before)
                self.assertEqual(self._game_row(other.id), other_before)

    def test_cancel_or_no_service_call_does_not_modify_data(self):
        before = self._game_row(self.game.id)
        # UI cancel simply does not invoke the service.
        self.assertEqual(self._game_row(self.game.id), before)
        # If a cancel/empty selection is passed to the service it is rejected
        # before any UPDATE is issued.
        with self.assertRaises(GalManagerError) as ctx:
            exe_relocate.relocate_executable(self.library, self.game.id, None)
        self._assert_gm_error(ctx, ERR_PATH_INVALID)
        self.assertEqual(self._game_row(self.game.id), before)
        self.assertEqual(self.library.sessions_for(self.game.id), [])
        self.assertEqual(self.library.list_save_paths(self.game.id), [])

    def test_database_errors_are_converted_and_do_not_partially_update(self):
        new_dir = self.root / "Games" / "Atomic"
        new_dir.mkdir(parents=True)
        new_exe = new_dir / "new.exe"
        new_exe.write_bytes(b"MZ")
        before = self._game_row(self.game.id)

        with mock.patch.object(
            self.library,
            "update_game",
            side_effect=sqlite3.IntegrityError("UNIQUE constraint failed"),
        ):
            with self.assertRaises(GalManagerError) as ctx:
                exe_relocate.relocate_executable(
                    self.library, self.game.id, new_exe
                )
        self._assert_gm_error(ctx, ERR_PATH_CONFLICT, "exe_relocate.relocate")
        self.assertEqual(self._game_row(self.game.id), before)

        with mock.patch.object(
            self.library,
            "update_game",
            side_effect=sqlite3.OperationalError("disk full"),
        ):
            with self.assertRaises(GalManagerError) as ctx:
                exe_relocate.relocate_executable(
                    self.library, self.game.id, new_exe
                )
        error = self._assert_gm_error(
            ctx, ERR_SYS_UNEXPECTED, "exe_relocate.relocate"
        )
        self.assertIn("保存重新定位结果失败", error.message)
        self.assertEqual(self._game_row(self.game.id), before)


if __name__ == "__main__":
    unittest.main()
