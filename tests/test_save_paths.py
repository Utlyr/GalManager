"""Headless tests for save path persistence, resolution and discovery."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import save_paths  # noqa: E402
from galmanager.config import Settings  # noqa: E402
from galmanager.db import SCHEMA_VERSION, Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_SAVE_DUPLICATE_PATH,
    ERR_SAVE_INVALID_PATH,
    ERR_SAVE_PATH_UNAVAILABLE,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402


class SavePathTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "library.db"
        self.settings = Settings(self.root / "settings.json")
        self.library = Library(self.db_path)
        self.game_dir = self.root / "Games" / "MyGame"
        self.game_dir.mkdir(parents=True)
        self.exe = self.game_dir / "game.exe"
        self.exe.write_bytes(b"MZ")
        self.game_id = self.library.add_game(
            Game(title="MyGame", exe_path=str(self.exe), work_dir="")
        )
        self.game = self.library.get_game(self.game_id)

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
        self.assertTrue(error.request_id)
        return error

    def _add_second_game(self, name: str = "OtherGame") -> Game:
        folder = self.root / "Games" / name
        folder.mkdir(parents=True, exist_ok=True)
        exe = folder / "game.exe"
        exe.write_bytes(b"MZ")
        game_id = self.library.add_game(
            Game(title=name, exe_path=str(exe), work_dir="")
        )
        return self.library.get_game(game_id)


class ErrorObjectTests(unittest.TestCase):
    def test_error_fields_and_dict(self):
        error = GalManagerError(
            ERR_SAVE_INVALID_PATH,
            "路径无效",
            stage="save_paths.add_path",
            details={"raw_path": "bad"},
        )
        self.assertEqual(error.error_code, ERR_SAVE_INVALID_PATH)
        self.assertEqual(error.message, "路径无效")
        self.assertIn(ERR_SAVE_INVALID_PATH, str(error))
        self.assertEqual(len(error.request_id), 32)
        data = error.to_dict()
        self.assertEqual(data["error_code"], ERR_SAVE_INVALID_PATH)
        self.assertEqual(data["stage"], "save_paths.add_path")
        self.assertEqual(data["details"], {"raw_path": "bad"})


class MigrationTests(unittest.TestCase):
    def test_fresh_database_schema_v6(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "library.db"
            library = Library(db_path)
            try:
                self.assertEqual(SCHEMA_VERSION, 6)
                self.assertEqual(
                    library._db.execute("PRAGMA user_version").fetchone()[0], 6
                )
                tables = {
                    row[0]
                    for row in library._db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertIn("game_save_paths", tables)
                self.assertIn("save_snapshots", tables)
                self.assertIn("game_save_settings", tables)
                path_cols = {
                    row[1]
                    for row in library._db.execute(
                        "PRAGMA table_info(game_save_paths)"
                    )
                }
                self.assertTrue(
                    {
                        "game_id",
                        "label",
                        "path_type",
                        "raw_path",
                        "enabled",
                        "created_at",
                        "updated_at",
                    }.issubset(path_cols)
                )
                snapshot_cols = {
                    row[1]
                    for row in library._db.execute(
                        "PRAGMA table_info(save_snapshots)"
                    )
                }
                self.assertTrue(
                    {
                        "id",
                        "game_id",
                        "file_path",
                        "trigger_type",
                        "created_at",
                        "size_bytes",
                        "file_count",
                        "content_hash",
                        "note",
                    }.issubset(snapshot_cols)
                )
            finally:
                library.close()

    def test_upgrades_old_schema_database_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            con = sqlite3.connect(str(db_path))
            try:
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
                        notes TEXT NOT NULL DEFAULT '',
                        added_at INTEGER NOT NULL DEFAULT 0,
                        last_played INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE sessions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                        started_at INTEGER NOT NULL,
                        ended_at INTEGER,
                        duration INTEGER NOT NULL DEFAULT 0,
                        exit_code INTEGER,
                        heartbeat INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE collections (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        created_at INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE game_collections (
                        game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                        collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                        added_at INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (game_id, collection_id)
                    );
                    CREATE TABLE meta_cache (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        ts INTEGER NOT NULL
                    );
                    INSERT INTO games (title, exe_path, added_at)
                        VALUES ('Legacy Game', '/games/legacy.exe', 123);
                    INSERT INTO sessions (game_id, started_at, ended_at, duration)
                        VALUES (1, 100, 200, 100);
                    PRAGMA user_version=5;
                    """
                )
                con.commit()
            finally:
                con.close()

            library = Library(db_path)
            try:
                game = library.get_game(1)
                self.assertIsNotNone(game)
                self.assertEqual(game.title, "Legacy Game")
                self.assertEqual(game.exe_path, "/games/legacy.exe")
                self.assertEqual(game.added_at, 123)
                sessions = library.sessions_for(1)
                self.assertEqual(len(sessions), 1)
                self.assertEqual(sessions[0].source, "local")
                self.assertEqual(sessions[0].note, "")
                tables = {
                    row[0]
                    for row in library._db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                for table in (
                    "game_save_paths",
                    "save_snapshots",
                    "game_save_settings",
                ):
                    self.assertIn(table, tables)
                path_id = library.add_save_path(
                    1, "主存档", "linux", "/games/save", True
                )
                self.assertEqual(library.get_save_path(path_id).label, "主存档")
                library.set_auto_backup(1, False)
                self.assertFalse(library.get_auto_backup(1))
            finally:
                library.close()

            reopened = Library(db_path)
            try:
                self.assertEqual(len(reopened.list_save_paths(1)), 1)
                self.assertFalse(reopened.get_auto_backup(1))
                self.assertEqual(reopened.get_game(1).title, "Legacy Game")
                self.assertEqual(
                    reopened._db.execute("PRAGMA user_version").fetchone()[0], 6
                )
            finally:
                reopened.close()



class PathResolutionTests(SavePathTestBase):
    def test_linux_absolute_directory_and_file(self):
        directory = self.root / "Saves" / "MyGame"
        directory.mkdir(parents=True)
        file_path = directory / "save.dat"
        file_path.write_bytes(b"x")
        self.assertEqual(
            save_paths.resolve_save_path(str(directory), "linux", self.game),
            os.path.normpath(str(directory)),
        )
        self.assertEqual(
            save_paths.resolve_save_path(
                str(directory) + "/./sub/../save.dat", "linux", self.game
            ),
            os.path.normpath(str(file_path)),
        )

    def test_linux_absolute_expands_home(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            resolved = save_paths.resolve_save_path(
                "~/savedata", "linux", self.game
            )
        self.assertEqual(resolved, str(self.root / "savedata"))

    def test_relative_uses_work_dir_then_exe_directory(self):
        work_dir = self.root / "Work"
        work_dir.mkdir()
        game = self.library.get_game(self.game_id)
        self.assertEqual(
            save_paths.resolve_save_path("savedata", "relative", game),
            str(self.game_dir / "savedata"),
        )
        self.assertEqual(
            save_paths.resolve_save_path("sub\\save", "relative", game),
            str(self.game_dir / "sub" / "save"),
        )
        game.work_dir = str(work_dir)
        self.assertEqual(
            save_paths.resolve_save_path("savedata", "relative", game),
            str(work_dir / "savedata"),
        )

    def test_wine_prefix_fallback_chain(self):
        prefix_game = self.root / "prefix-game"
        prefix_default = self.root / "prefix-default"
        game = self.library.get_game(self.game_id)
        game.wine_prefix = str(prefix_game)
        self.assertEqual(
            save_paths.resolve_save_path(
                r"C:\Users\user\Saved Games\MyGame", "wine", game, self.settings
            ),
            str(prefix_game / "drive_c" / "Users" / "user" / "Saved Games" / "MyGame"),
        )
        # Mixed separators and lowercase drive letter are accepted.
        self.assertEqual(
            save_paths.resolve_save_path(
                "c:/Users/user/save", "wine", game, self.settings
            ),
            str(prefix_game / "drive_c" / "Users" / "user" / "save"),
        )

        game.wine_prefix = ""
        self.settings.set("default_prefix", str(prefix_default))
        self.assertEqual(
            save_paths.resolve_save_path(
                r"C:\Users\user\Saved Games", "wine", game, self.settings
            ),
            str(prefix_default / "drive_c" / "Users" / "user" / "Saved Games"),
        )

        self.settings.set("default_prefix", "")
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            self.assertEqual(
                save_paths.resolve_save_path(
                    r"C:\Users\user\Saved Games", "wine", game, self.settings
                ),
                str(
                    self.root
                    / ".wine"
                    / "drive_c"
                    / "Users"
                    / "user"
                    / "Saved Games"
                ),
            )

    def test_wine_non_c_drive_uses_dosdevices_symlink(self):
        prefix = self.root / "prefix"
        dosdevices = prefix / "dosdevices"
        dosdevices.mkdir(parents=True)
        drive_target = self.root / "drive_d"
        drive_target.mkdir()
        os.symlink(drive_target, dosdevices / "d:")
        game = self.library.get_game(self.game_id)
        game.wine_prefix = str(prefix)
        self.assertEqual(
            save_paths.resolve_save_path(
                r"D:\Games\MyGame\save", "wine", game, self.settings
            ),
            str(drive_target / "Games" / "MyGame" / "save"),
        )
        self.assertEqual(
            save_paths.resolve_save_path(
                r"E:\save", "wine", game, self.settings
            ),
            str(dosdevices / "e:" / "save"),
        )

    def test_invalid_path_inputs_raise_gm_save_0001(self):
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.resolve_save_path("savedata", "linux", self.game)
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.resolve_save_path(
                str(self.root / "abs"), "relative", self.game
            )
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.resolve_save_path("savedata", "windows", self.game)
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.resolve_save_path("   ", "linux", self.game)
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.resolve_save_path(
                r"Users\user\Saved Games", "wine", self.game
            )
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.resolve_save_path("C:relative", "wine", self.game)
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)


class SavePathServiceTests(SavePathTestBase):
    def test_crud_and_status(self):
        saves_dir = self.game_dir / "savedata"
        saves_dir.mkdir()
        record = save_paths.add_path(
            self.library,
            self.game,
            label="主存档",
            path_type="relative",
            raw_path="savedata",
        )
        self.assertEqual(record.game_id, self.game_id)
        self.assertEqual(record.label, "主存档")
        self.assertEqual(record.path_type, "relative")
        self.assertEqual(record.raw_path, "savedata")
        self.assertTrue(record.enabled)
        self.assertGreater(record.created_at, 0)

        infos = save_paths.list_paths(self.library, self.game, self.settings)
        self.assertEqual(len(infos), 1)
        info = infos[0]
        self.assertEqual(info.id, record.id)
        self.assertEqual(info.label, "主存档")
        self.assertEqual(info.resolved_path, str(saves_dir))
        self.assertTrue(info.status.exists)
        self.assertTrue(info.status.readable)
        self.assertTrue(info.status.is_dir)
        self.assertTrue(info.status.ok)
        self.assertIn("可用", info.status.message)

        updated = save_paths.update_path(
            self.library,
            self.game,
            record.id,
            label="备用存档",
            raw_path="save",
        )
        self.assertEqual(updated.label, "备用存档")
        self.assertEqual(updated.raw_path, "save")
        disabled = save_paths.set_path_enabled(
            self.library, self.game, record.id, False
        )
        self.assertFalse(disabled.enabled)
        self.assertFalse(
            save_paths.list_paths(self.library, self.game)[0].enabled
        )
        enabled = save_paths.set_path_enabled(
            self.library, self.game, record.id, True
        )
        self.assertTrue(enabled.enabled)

        # Changing path type without changing raw path is validated too.
        changed = save_paths.update_path(
            self.library,
            self.game,
            record.id,
            path_type="linux",
            raw_path=str(self.root / "absolute-save"),
        )
        self.assertEqual(changed.path_type, "linux")
        self.assertEqual(changed.raw_path, str(self.root / "absolute-save"))

        other = self._add_second_game()
        self.assertFalse(save_paths.delete_path(self.library, other.id, record.id))
        self.assertTrue(save_paths.delete_path(self.library, self.game_id, record.id))
        self.assertEqual(save_paths.list_paths(self.library, self.game), [])
        self.assertFalse(save_paths.delete_path(self.library, self.game_id, record.id))

    def test_duplicate_resolved_path_rejected(self):
        save_dir = self.game_dir / "saves"
        save_dir.mkdir()
        first = save_paths.add_path(
            self.library, self.game, "主存档", "relative", "saves"
        )
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.add_path(
                self.library,
                self.game,
                "重复1",
                "linux",
                str(save_dir),
            )
        error = self._assert_gm_error(
            ctx, ERR_SAVE_DUPLICATE_PATH, "save_paths.add_path"
        )
        self.assertEqual(error.details["resolved_path"], str(save_dir))
        self.assertEqual(error.details["existing_id"], first.id)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.add_path(
                self.library, self.game, "重复2", "relative", "saves/../saves"
            )
        self._assert_gm_error(ctx, ERR_SAVE_DUPLICATE_PATH)

        alias = self.game_dir / "alias"
        os.symlink(save_dir, alias)
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.add_path(
                self.library, self.game, "重复3", "relative", "alias"
            )
        self._assert_gm_error(ctx, ERR_SAVE_DUPLICATE_PATH)

        second = save_paths.add_path(
            self.library, self.game, "另一个", "relative", "other"
        )
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.update_path(
                self.library, self.game, second.id, raw_path="saves"
            )
        self._assert_gm_error(ctx, ERR_SAVE_DUPLICATE_PATH, "save_paths.update_path")

        # Editing the same record without changing its resolved path is fine.
        renamed = save_paths.update_path(
            self.library, self.game, first.id, label="改名"
        )
        self.assertEqual(renamed.label, "改名")

        # The same resolved path is only rejected within one game.
        other = self._add_second_game()
        other_record = save_paths.add_path(
            self.library,
            other,
            "共用路径",
            "linux",
            str(save_dir),
        )
        self.assertEqual(other_record.game_id, other.id)

    def test_missing_and_unreadable_path_status(self):
        missing = self.root / "does-not-exist"
        record = save_paths.add_path(
            self.library, self.game, "缺失", "linux", str(missing)
        )
        info = save_paths.list_paths(self.library, self.game)[0]
        self.assertEqual(info.id, record.id)
        self.assertFalse(info.status.exists)
        self.assertFalse(info.status.readable)
        self.assertFalse(info.status.ok)
        self.assertIn("不存在", info.status.message)
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.require_readable_path(missing, stage="save_paths.backup")
        error = self._assert_gm_error(
            ctx, ERR_SAVE_PATH_UNAVAILABLE, "save_paths.backup"
        )
        self.assertEqual(error.details["resolved_path"], str(missing))
        self.assertFalse(error.details["exists"])

        if os.geteuid() == 0:
            return
        locked = self.root / "locked"
        locked.mkdir()
        locked.chmod(0)
        try:
            status = save_paths.check_path_status(locked)
            self.assertTrue(status.exists)
            self.assertFalse(status.readable)
            self.assertIn("不可读", status.message)
            with self.assertRaises(GalManagerError) as ctx:
                save_paths.require_readable_path(locked)
            self._assert_gm_error(ctx, ERR_SAVE_PATH_UNAVAILABLE)
        finally:
            locked.chmod(0o755)

    def test_auto_backup_toggle_persists_and_defaults_on(self):
        self.assertTrue(save_paths.auto_backup_enabled(self.library, self.game_id))
        self.assertFalse(
            save_paths.set_auto_backup_enabled(self.library, self.game, False)
        )
        self.assertFalse(save_paths.auto_backup_enabled(self.library, self.game_id))
        self.assertTrue(
            save_paths.set_auto_backup_enabled(self.library, self.game, True)
        )
        save_paths.set_auto_backup_enabled(self.library, self.game, False)

        self.library.close()
        self.library = Library(self.db_path)
        self.assertFalse(save_paths.auto_backup_enabled(self.library, self.game_id))
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.set_auto_backup_enabled(self.library, 999999, True)
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

    def test_delete_game_cascades_save_paths_and_settings(self):
        game = Game(title="Cascade", exe_path=str(self.root / "c.game"))
        game_id = self.library.add_game(game)
        path_id = self.library.add_save_path(game_id, "主存档", "linux", "/tmp/x")
        self.library.set_auto_backup(game_id, False)
        self.library.delete_game(game_id)
        self.assertEqual(self.library.list_save_paths(game_id), [])
        self.assertIsNone(self.library.get_save_path(path_id))
        self.assertTrue(self.library.get_auto_backup(game_id))
        con = sqlite3.connect(str(self.db_path))
        try:
            self.assertEqual(
                con.execute(
                    "SELECT COUNT(*) FROM game_save_paths WHERE game_id = ?",
                    (game_id,),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                con.execute(
                    "SELECT COUNT(*) FROM game_save_settings WHERE game_id = ?",
                    (game_id,),
                ).fetchone()[0],
                0,
            )
        finally:
            con.close()

    def test_invalid_record_and_game_errors(self):
        with self.assertRaises(GalManagerError) as ctx:
            save_paths.add_path(self.library, 999999, "x", "linux", "/tmp/x")
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.update_path(self.library, self.game, 999999, label="x")
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        with self.assertRaises(GalManagerError) as ctx:
            save_paths.add_path(self.library, self.game, "", "linux", "")
        self._assert_gm_error(ctx, ERR_SAVE_INVALID_PATH)

        default_label = save_paths.add_path(
            self.library, self.game, "", "linux", "/tmp/save-default-label"
        )
        self.assertEqual(default_label.label, "存档")


class CandidateDiscoveryTests(SavePathTestBase):
    def test_discovers_game_directory_save_subdirs_without_writing(self):
        for name in ("savedata", "save", "saves", "userdata", "存档", "SaveData"):
            (self.game_dir / name).mkdir()
        (self.game_dir / "other").mkdir()
        (self.game_dir / "save_file").write_text("not a directory")
        self.game.wine_prefix = str(self.root / "empty-prefix")

        candidates = save_paths.discover_candidates(self.game, self.settings)
        by_resolved = {item.resolved_path: item for item in candidates}
        expected = {
            str(self.game_dir / name)
            for name in ("savedata", "save", "saves", "userdata", "存档", "SaveData")
        }
        self.assertEqual(set(by_resolved), expected)
        for item in candidates:
            self.assertEqual(item.path_type, "relative")
            self.assertEqual(item.source, "game")
            self.assertEqual(
                item.resolved_path,
                str(self.game_dir / item.raw_path),
            )
            self.assertTrue(item.exists)
        self.assertEqual(self.library.list_save_paths(self.game_id), [])

    def test_work_dir_candidates_and_exe_dir_fallback(self):
        work_dir = self.root / "Work"
        work_dir.mkdir()
        (work_dir / "savedata").mkdir()
        (self.game_dir / "save").mkdir()
        self.game.work_dir = str(work_dir)
        self.game.wine_prefix = str(self.root / "empty-prefix")

        candidates = save_paths.discover_candidates(self.game, self.settings)
        resolved = {item.resolved_path: item for item in candidates}
        work_candidate = resolved[str(work_dir / "savedata")]
        self.assertEqual(work_candidate.path_type, "relative")
        self.assertEqual(work_candidate.raw_path, "savedata")
        exe_candidate = resolved[str(self.game_dir / "save")]
        self.assertEqual(exe_candidate.path_type, "linux")
        self.assertEqual(exe_candidate.raw_path, str(self.game_dir / "save"))

    def test_discovers_wine_saved_games_and_documents_children(self):
        prefix = self.root / "prefix"
        alice = prefix / "drive_c" / "users" / "alice"
        (alice / "Saved Games").mkdir(parents=True)
        documents = alice / "Documents"
        documents.mkdir()
        (documents / "MyGame").mkdir()  # similar title, empty
        random_dir = documents / "RandomSaves"
        random_dir.mkdir()
        (random_dir / "save.dat").write_text("data")  # non-empty
        (documents / "EmptyOther").mkdir()  # empty, unrelated
        huge = documents / "MyGameHuge"
        huge.mkdir()
        for index in range(save_paths.CANDIDATE_MAX_TOP_ENTRIES + 1):
            (huge / f"f{index}").write_text("x")
        bob = prefix / "drive_c" / "users" / "bob" / "Saved Games"
        bob.mkdir(parents=True)
        huge_saved_games = (
            prefix / "drive_c" / "users" / "charlie" / "Saved Games"
        )
        huge_saved_games.mkdir(parents=True)
        for index in range(save_paths.CANDIDATE_MAX_TOP_ENTRIES + 1):
            (huge_saved_games / f"f{index}").write_text("x")

        self.game.wine_prefix = str(prefix)
        candidates = save_paths.discover_candidates(self.game, self.settings)
        wine_candidates = [item for item in candidates if item.source == "wine"]
        by_resolved = {item.resolved_path: item for item in wine_candidates}

        self.assertIn(str(alice / "Saved Games"), by_resolved)
        self.assertIn(str(bob), by_resolved)
        self.assertIn(str(documents / "MyGame"), by_resolved)
        self.assertIn(str(random_dir), by_resolved)
        self.assertNotIn(str(documents / "EmptyOther"), by_resolved)
        self.assertNotIn(str(huge), by_resolved)
        self.assertNotIn(str(huge_saved_games), by_resolved)
        self.assertNotIn(str(documents), by_resolved)

        for item in wine_candidates:
            self.assertEqual(item.path_type, "wine")
            self.assertTrue(item.raw_path.startswith("C:\\"))
            self.assertNotEqual(item.resolved_path, str(documents))
            self.assertEqual(
                save_paths.resolve_save_path(
                    item.raw_path, item.path_type, self.game, self.settings
                ),
                item.resolved_path,
            )
        self.assertEqual(self.library.list_save_paths(self.game_id), [])

    def test_skips_huge_game_directory_save_candidates(self):
        (self.game_dir / "savedata").mkdir()
        huge_saves = self.game_dir / "saves"
        huge_saves.mkdir()
        for index in range(save_paths.CANDIDATE_MAX_TOP_ENTRIES + 1):
            (huge_saves / f"f{index}").write_text("x")
        self.game.wine_prefix = str(self.root / "empty-prefix")

        candidates = save_paths.discover_candidates(self.game, self.settings)
        resolved = {item.resolved_path for item in candidates}
        self.assertIn(str(self.game_dir / "savedata"), resolved)
        self.assertNotIn(str(huge_saves), resolved)

    def test_wine_discovery_uses_default_prefix_fallback(self):
        prefix = self.root / "default-prefix"
        saved = prefix / "drive_c" / "users" / "user" / "Saved Games"
        saved.mkdir(parents=True)
        self.game.wine_prefix = ""
        self.settings.set("default_prefix", str(prefix))
        candidates = save_paths.discover_candidates(self.game, self.settings)
        wine_paths = {item.resolved_path for item in candidates if item.source == "wine"}
        self.assertIn(str(saved), wine_paths)


if __name__ == "__main__":
    unittest.main()
