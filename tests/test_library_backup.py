"""Headless tests for full library backup export / import."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import __version__, library_backup  # noqa: E402
from galmanager.config import Settings  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_BACKUP_EXPORT,
    ERR_BACKUP_GAME_RUNNING,
    ERR_BACKUP_IMPORT,
    ERR_BACKUP_INVALID_MANIFEST,
    ERR_BACKUP_INVALID_ZIP,
    ERR_BACKUP_UNSAFE_ARCHIVE,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402

SECRET_API_KEY = "sk-TEST-SECRET-API-KEY-9f2a"
SECRET_VNDB_TOKEN = "vndb-TEST-SECRET-TOKEN-7c1b"


class LibraryBackupTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ, {"XDG_DATA_HOME": str(self.root)}
        )
        self.env.start()
        self.libraries: list[Library] = []

    def tearDown(self) -> None:
        for library in self.libraries:
            try:
                library.close()
            except Exception:
                pass
        self.env.stop()
        self.tmp.cleanup()

    def _assert_gm_error(self, ctx, code: str) -> GalManagerError:
        error = ctx.exception
        self.assertIsInstance(error, GalManagerError)
        self.assertEqual(error.error_code, code)
        self.assertTrue(error.message)
        self.assertTrue(error.stage)
        self.assertTrue(error.request_id)
        return error

    def _make_library(
        self,
        name: str,
        game_titles: tuple[str, ...] = ("Game One",),
        cover_files: tuple[str, ...] = ("cover-a.jpg",),
    ) -> tuple[Library, Path, Path]:
        data_dir = self.root / name
        data_dir.mkdir(parents=True, exist_ok=True)
        covers = data_dir / "covers"
        covers.mkdir(parents=True, exist_ok=True)
        for index, filename in enumerate(cover_files):
            (covers / filename).write_bytes(f"cover-data-{index}".encode())
        library = Library(data_dir / "library.db")
        self.libraries.append(library)
        for index, title in enumerate(game_titles):
            exe = self.root / f"{name}-{index}.exe"
            exe.write_bytes(b"MZ")
            gid = library.add_game(
                Game(
                    title=title,
                    exe_path=str(exe),
                    work_dir=str(self.root),
                    notes=f"note-{title}",
                    cover_path=str(covers / cover_files[0]),
                )
            )
            library.add_session(gid, 1_700_000_000 + index, 60 + index, f"session-{title}")
        return library, data_dir, covers

    def _settings(self, data_dir: Path, **extra) -> Settings:
        settings = Settings(data_dir / "settings.json")
        values = {
            "ai_api_key": SECRET_API_KEY,
            "vndb_token": SECRET_VNDB_TOKEN,
            "theme": "dark",
            "sort_mode": "title",
            "wishlist_secret": "nested-secret-value",
        }
        values.update(extra)
        settings.update(values)
        return settings


class ExportTests(LibraryBackupTestBase):
    def test_export_contents_manifest_db_settings_and_covers(self) -> None:
        library, data_dir, covers = self._make_library(
            "source", ("Alpha", "Beta"), ("a.jpg", "b.png")
        )
        settings = self._settings(data_dir)
        dest = self.root / "out" / library_backup.default_export_filename()
        result = library_backup.export_backup(library, settings, dest)

        self.assertEqual(result.archive_path, str(dest))
        self.assertTrue(dest.is_file())
        self.assertEqual(result.game_count, 2)
        self.assertEqual(result.session_count, 2)
        self.assertEqual(result.cover_count, 2)
        self.assertEqual(result.size_bytes, dest.stat().st_size)

        with zipfile.ZipFile(dest, "r") as archive:
            names = set(archive.namelist())
            self.assertIn("manifest.json", names)
            self.assertIn("library.db", names)
            self.assertIn("settings.json", names)
            self.assertIn("covers/a.jpg", names)
            self.assertIn("covers/b.png", names)
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            self.assertEqual(manifest["version"], 1)
            self.assertEqual(manifest["app_version"], __version__)
            self.assertEqual(manifest["game_count"], 2)
            self.assertEqual(manifest["session_count"], 2)
            self.assertEqual(manifest["cover_count"], 2)
            self.assertIn("exported_at", manifest)
            self.assertNotIn(SECRET_API_KEY, archive.read("manifest.json").decode())
            self.assertNotIn(SECRET_VNDB_TOKEN, archive.read("manifest.json").decode())

            settings_payload = json.loads(
                archive.read("settings.json").decode("utf-8")
            )
            self.assertNotIn("ai_api_key", settings_payload)
            self.assertNotIn("vndb_token", settings_payload)
            self.assertNotIn("wishlist_secret", settings_payload)
            self.assertEqual(settings_payload["theme"], "dark")
            self.assertEqual(settings_payload["sort_mode"], "title")

            for member in archive.namelist():
                payload = archive.read(member)
                self.assertNotIn(SECRET_API_KEY.encode(), payload, member)
                self.assertNotIn(SECRET_VNDB_TOKEN.encode(), payload, member)
                self.assertNotIn(b"nested-secret-value", payload, member)

            db_bytes = archive.read("library.db")
        db_file = self.root / "extracted.db"
        db_file.write_bytes(db_bytes)
        con = sqlite3.connect(str(db_file))
        try:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("games", tables)
            self.assertIn("sessions", tables)
            titles = {
                row[0]
                for row in con.execute("SELECT title FROM games ORDER BY title")
            }
            self.assertEqual(titles, {"Alpha", "Beta"})
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 2
            )
        finally:
            con.close()

        # Temporary export snapshot in backups/ is cleaned up.
        backups = list((data_dir / "backups").glob("*")) if (data_dir / "backups").exists() else []
        self.assertEqual(backups, [])

    def test_export_to_directory_fails_with_gm_code(self) -> None:
        library, data_dir, _covers = self._make_library("source")
        settings = self._settings(data_dir)
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.export_backup(library, settings, data_dir)
        self._assert_gm_error(ctx, ERR_BACKUP_EXPORT)


class ImportOverwriteTests(LibraryBackupTestBase):
    def test_import_overwrites_db_covers_creates_backup_and_preserves_secrets(
        self,
    ) -> None:
        source_lib, source_dir, _source_covers = self._make_library(
            "source", ("Imported A", "Imported B"), ("new-cover.jpg",)
        )
        source_settings = self._settings(source_dir)
        archive = self.root / "backup.gmbackup.zip"
        library_backup.export_backup(
            source_lib, source_settings, archive
        )

        target_lib, target_dir, target_covers = self._make_library(
            "target", ("Original Game",), ("old-cover.jpg",)
        )
        target_settings = self._settings(
            target_dir,
            ai_api_key="local-ai-secret",
            vndb_token="local-vndb-secret",
            theme="light",
        )
        self.assertTrue((target_covers / "old-cover.jpg").exists())

        result = library_backup.import_backup(
            target_lib, target_settings, archive
        )

        self.assertIs(result.library, target_lib)
        self.assertEqual(result.game_count, 2)
        self.assertEqual(result.session_count, 2)
        self.assertEqual(result.cover_count, 1)
        self.assertTrue(Path(result.backup_path).is_file())
        self.assertIn("library-before-import", Path(result.backup_path).name)
        self.assertEqual(
            Path(result.backup_path).parent, target_dir / "backups"
        )

        titles = {game.title for game in target_lib.list_games()}
        self.assertEqual(titles, {"Imported A", "Imported B"})
        self.assertEqual(
            {session.note for session, _title in target_lib.recent_sessions(10)},
            {"session-Imported A", "session-Imported B"},
        )
        self.assertTrue((target_covers / "new-cover.jpg").is_file())
        self.assertFalse((target_covers / "old-cover.jpg").exists())

        # Local secrets kept; non-sensitive settings from backup applied.
        self.assertEqual(target_settings.get("ai_api_key"), "local-ai-secret")
        self.assertEqual(target_settings.get("vndb_token"), "local-vndb-secret")
        self.assertEqual(target_settings.get("theme"), "dark")
        self.assertEqual(target_settings.get("sort_mode"), "title")

        # Pre-import backup contains the original library and is restorable.
        backup_db = Path(result.backup_path)
        con = sqlite3.connect(str(backup_db))
        try:
            titles_before = {
                row[0] for row in con.execute("SELECT title FROM games")
            }
            self.assertEqual(titles_before, {"Original Game"})
        finally:
            con.close()
        restored = Library(backup_db)
        self.libraries.append(restored)
        self.assertEqual(
            [game.title for game in restored.list_games()], ["Original Game"]
        )

    def test_import_preserves_local_settings_when_backup_has_empty_secrets(self) -> None:
        source_lib, source_dir, _ = self._make_library("source", ("Imported",))
        # Simulate a hand-crafted backup with empty or stale secret fields.
        archive = self.root / "backup.zip"
        library_backup.export_backup(
            source_lib, self._settings(source_dir), archive
        )
        tampered = self.root / "tampered.zip"
        with zipfile.ZipFile(archive, "r") as src, zipfile.ZipFile(
            tampered, "w", zipfile.ZIP_DEFLATED
        ) as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == "settings.json":
                    data = json.dumps(
                        {
                            "ai_api_key": "",
                            "vndb_token": "backup-token",
                            "theme": "system",
                        }
                    ).encode()
                dst.writestr(info, data)

        target_lib, target_dir, _ = self._make_library("target", ("Old",))
        target_settings = self._settings(
            target_dir, ai_api_key="local-ai", vndb_token="local-vndb"
        )
        library_backup.import_backup(target_lib, target_settings, tampered)
        self.assertEqual(target_settings.get("ai_api_key"), "local-ai")
        self.assertEqual(target_settings.get("vndb_token"), "local-vndb")
        self.assertEqual(target_settings.get("theme"), "system")
        self.assertEqual(
            [game.title for game in target_lib.list_games()], ["Imported"]
        )

    def test_import_blocks_when_game_running(self) -> None:
        target_lib, _target_dir, target_covers = self._make_library(
            "target", ("Original",), ("old.jpg",)
        )
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(
                target_lib,
                None,
                self.root / "whatever.zip",
                running_ids=[1, 2],
            )
        self._assert_gm_error(ctx, ERR_BACKUP_GAME_RUNNING)
        self.assertEqual(
            [game.title for game in target_lib.list_games()], ["Original"]
        )
        self.assertTrue((target_covers / "old.jpg").is_file())

    def test_import_rolls_back_db_and_covers_when_reopen_fails(self) -> None:
        source_lib, source_dir, _ = self._make_library(
            "source", ("Imported",), ("new.jpg",)
        )
        archive = self.root / "backup.zip"
        library_backup.export_backup(
            source_lib, self._settings(source_dir), archive
        )
        target_lib, target_dir, target_covers = self._make_library(
            "target", ("Original",), ("old.jpg",)
        )
        target_settings = self._settings(target_dir, theme="light")

        original_reopen = Library.reopen
        calls = {"count": 0}

        def flaky_reopen(self: Library) -> None:
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated reopen failure")
            return original_reopen(self)

        with mock.patch.object(Library, "reopen", flaky_reopen):
            with self.assertRaises(GalManagerError) as ctx:
                library_backup.import_backup(
                    target_lib, target_settings, archive
                )
        error = self._assert_gm_error(ctx, ERR_BACKUP_IMPORT)
        self.assertTrue(error.details.get("rolled_back"))
        self.assertTrue(Path(error.details["backup_path"]).is_file())

        self.assertEqual(
            [game.title for game in target_lib.list_games()], ["Original"]
        )
        self.assertTrue((target_covers / "old.jpg").is_file())
        self.assertFalse((target_covers / "new.jpg").exists())
        self.assertEqual(len(target_lib.recent_sessions(10)), 1)
        self.assertEqual(target_lib.recent_sessions(10)[0][0].note, "session-Original")
        # Original settings were not modified on failure.
        self.assertEqual(target_settings.get("theme"), "light")


class ImportValidationTests(LibraryBackupTestBase):
    def _target(self) -> tuple[Library, Path, Path, Settings]:
        library, data_dir, covers = self._make_library(
            "target", ("Keep Me",), ("keep.jpg",)
        )
        settings = self._settings(data_dir, theme="light")
        return library, data_dir, covers, settings

    def _assert_unchanged(
        self, library: Library, covers: Path, settings: Settings
    ) -> None:
        self.assertEqual(
            [game.title for game in library.list_games()], ["Keep Me"]
        )
        self.assertTrue((covers / "keep.jpg").is_file())
        self.assertEqual(settings.get("theme"), "light")

    def _write_zip(self, path: Path, members: dict[str, bytes]) -> Path:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        return path

    def _valid_db_bytes(self) -> bytes:
        lib, _dir, _covers = self._make_library("valid-src", ("Valid",))
        snapshot = lib.backup("valid-src-snapshot")
        try:
            return snapshot.read_bytes()
        finally:
            snapshot.unlink(missing_ok=True)

    def test_rejects_invalid_zip_without_touching_data(self) -> None:
        library, _data, covers, settings = self._target()
        bad = self.root / "bad.zip"
        bad.write_bytes(b"definitely not a zip")
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, bad)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_ZIP)
        self._assert_unchanged(library, covers, settings)

        missing = self.root / "missing.zip"
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, missing)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_ZIP)
        self._assert_unchanged(library, covers, settings)

    def test_rejects_missing_manifest_and_missing_database(self) -> None:
        library, _data, covers, settings = self._target()
        db_bytes = self._valid_db_bytes()

        no_manifest = self._write_zip(
            self.root / "no-manifest.zip", {"library.db": db_bytes}
        )
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, no_manifest)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_MANIFEST)
        self._assert_unchanged(library, covers, settings)

        manifest = json.dumps({"version": 1}).encode()
        no_db = self._write_zip(
            self.root / "no-db.zip", {"manifest.json": manifest}
        )
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, no_db)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_MANIFEST)
        self._assert_unchanged(library, covers, settings)

        bad_manifest = self._write_zip(
            self.root / "bad-manifest.zip",
            {"manifest.json": b"{not json", "library.db": db_bytes},
        )
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, bad_manifest)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_MANIFEST)
        self._assert_unchanged(library, covers, settings)

    def test_rejects_invalid_sqlite_and_missing_key_tables(self) -> None:
        library, _data, covers, settings = self._target()
        manifest = json.dumps({"version": 1}).encode()

        corrupt_db = self._write_zip(
            self.root / "corrupt-db.zip",
            {"manifest.json": manifest, "library.db": b"not sqlite at all"},
        )
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, corrupt_db)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_MANIFEST)
        self._assert_unchanged(library, covers, settings)

        incomplete = self.root / "incomplete.db"
        con = sqlite3.connect(str(incomplete))
        try:
            con.execute("CREATE TABLE games (id INTEGER PRIMARY KEY)")
            con.commit()
        finally:
            con.close()
        missing_sessions = self._write_zip(
            self.root / "missing-sessions.zip",
            {"manifest.json": manifest, "library.db": incomplete.read_bytes()},
        )
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, missing_sessions)
        self._assert_gm_error(ctx, ERR_BACKUP_INVALID_MANIFEST)
        self._assert_unchanged(library, covers, settings)

    def test_rejects_path_traversal_and_symlink_members(self) -> None:
        library, _data, covers, settings = self._target()
        manifest = json.dumps({"version": 1}).encode()
        db_bytes = self._valid_db_bytes()

        for member in ("../evil.txt", "/tmp/evil.txt", "covers/../../evil.txt"):
            archive = self._write_zip(
                self.root / "unsafe.zip",
                {
                    "manifest.json": manifest,
                    "library.db": db_bytes,
                    member: b"evil",
                },
            )
            with self.assertRaises(GalManagerError) as ctx:
                library_backup.import_backup(library, settings, archive)
            self._assert_gm_error(ctx, ERR_BACKUP_UNSAFE_ARCHIVE)
            self._assert_unchanged(library, covers, settings)

        symlink_zip = self.root / "symlink.zip"
        info = zipfile.ZipInfo("covers/link.jpg")
        info.external_attr = (0o120777 << 16)
        with zipfile.ZipFile(symlink_zip, "w") as archive:
            archive.writestr("manifest.json", manifest)
            archive.writestr("library.db", db_bytes)
            archive.writestr(info, b"/etc/passwd")
        with self.assertRaises(GalManagerError) as ctx:
            library_backup.import_backup(library, settings, symlink_zip)
        self._assert_gm_error(ctx, ERR_BACKUP_UNSAFE_ARCHIVE)
        self._assert_unchanged(library, covers, settings)
        self.assertFalse((self.root / "evil.txt").exists())

    def test_validate_backup_helper(self) -> None:
        source_lib, source_dir, _ = self._make_library(
            "source", ("A", "B"), ("c.jpg", "d.jpg")
        )
        archive = self.root / "backup.zip"
        library_backup.export_backup(
            source_lib, self._settings(source_dir), archive
        )
        info = library_backup.validate_backup(archive)
        self.assertEqual(info.game_count, 2)
        self.assertEqual(info.session_count, 2)
        self.assertEqual(info.cover_count, 2)
        self.assertTrue(info.has_settings)
        self.assertEqual(info.manifest["version"], 1)
        self.assertNotIn("ai_api_key", info.settings)

    def test_default_export_filename(self) -> None:
        name = library_backup.default_export_filename(1_700_000_000)
        self.assertTrue(name.endswith(".gmbackup.zip"))
        self.assertIn("galmanager-backup-", name)


if __name__ == "__main__":
    unittest.main()
