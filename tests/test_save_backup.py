"""Headless tests for save snapshot creation, restore, deletion and retention."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import save_backups, save_paths  # noqa: E402
from galmanager.config import Settings  # noqa: E402
from galmanager.db import Library  # noqa: E402
from galmanager.errors import (  # noqa: E402
    ERR_SAVE_ARCHIVE_UNSAFE,
    ERR_SAVE_SNAPSHOT_CREATE,
    ERR_SAVE_SNAPSHOT_MISSING,
    GalManagerError,
)
from galmanager.models import Game  # noqa: E402


class SaveBackupTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(
            os.environ, {"XDG_DATA_HOME": str(self.root)}
        )
        self.env.start()
        self.data_dir = self.root / "galmanager"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "library.db"
        self.settings = Settings(self.data_dir / "settings.json")
        self.library = Library(self.db_path)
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

    def tearDown(self) -> None:
        self.library.close()
        self.env.stop()
        self.tmp.cleanup()

    def _assert_gm_error(self, ctx, code: str, stage_contains: str = "") -> GalManagerError:
        error = ctx.exception
        self.assertIsInstance(error, GalManagerError)
        self.assertEqual(error.error_code, code)
        self.assertTrue(error.message)
        self.assertTrue(error.stage)
        if stage_contains:
            self.assertIn(stage_contains, error.stage)
        self.assertTrue(error.request_id)
        return error

    def _add_dir_path(self, raw: str | None = None, label: str = "主存档"):
        return save_paths.add_path(
            self.library,
            self.game,
            label=label,
            path_type="linux",
            raw_path=str(self.save_dir if raw is None else raw),
        )

    def _add_second_game(self, name: str = "OtherGame") -> Game:
        folder = self.root / "Games" / name
        folder.mkdir(parents=True, exist_ok=True)
        exe = folder / "game.exe"
        exe.write_bytes(b"MZ")
        gid = self.library.add_game(
            Game(title=name, exe_path=str(exe), work_dir="")
        )
        return self.library.get_game(gid)


class SnapshotCreationTests(SaveBackupTestBase):
    def test_creates_directory_and_single_file_snapshot_with_manifest(self):
        (self.save_dir / "a.dat").write_bytes(b"alpha")
        (self.save_dir / "sub").mkdir()
        (self.save_dir / "sub" / "存档.bin").write_bytes(b"beta-data")
        single_file = self.root / "single.sav"
        single_file.write_bytes(b"single")
        self._add_dir_path()
        save_paths.add_path(
            self.library,
            self.game,
            label="单文件",
            path_type="linux",
            raw_path=str(single_file),
        )
        missing = self.root / "missing-save"
        self._add_dir_path(str(missing), "缺失路径")

        result = save_backups.create_snapshot(
            self.library, self.game, "manual", note="手动备份"
        )
        self.assertTrue(result.created)
        self.assertFalse(result.duplicate)
        self.assertEqual(result.trigger_type, "manual")
        self.assertEqual(result.file_count, 3)
        self.assertEqual(result.note, "手动备份")
        self.assertGreater(result.size_bytes, 0)
        self.assertEqual(len(result.content_hash), 64)
        self.assertEqual(len(result.skipped_paths), 1)
        self.assertIn("不存在", result.skipped_paths[0]["reason"])

        zip_path = Path(result.file_path)
        self.assertTrue(zip_path.is_file())
        self.assertEqual(zip_path.parent, self.data_dir / "save_backups" / str(self.game_id))
        with zipfile.ZipFile(zip_path, "r") as archive:
            names = set(archive.namelist())
            self.assertIn("manifest.json", names)
            self.assertEqual(len(names), 4)
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["game_id"], self.game_id)
        self.assertEqual(manifest["trigger"], "manual")
        self.assertEqual(manifest["content_hash"], result.content_hash)
        self.assertGreater(manifest["created_at"], 0)
        self.assertEqual(len(manifest["files"]), 3)
        rels = {item["relative_path"] for item in manifest["files"]}
        self.assertEqual(rels, {"", "a.dat", "sub/存档.bin"})
        for item in manifest["files"]:
            self.assertIn(item["member"], names)
            self.assertEqual(len(item["sha256"]), 64)
            self.assertGreaterEqual(item["size"], 0)
        self.assertEqual(len(manifest["paths"]), 3)
        skipped = [item for item in manifest["paths"] if item["skip_reason"]]
        self.assertEqual(len(skipped), 1)
        self.assertFalse(skipped[0]["exists"])
        self.assertEqual(skipped[0]["raw_path"], str(missing))

        listed = save_backups.list_snapshots(self.library, self.game_id)
        self.assertEqual([item.id for item in listed], [result.id])

    def test_content_dedupe_and_trigger_validation(self):
        (self.save_dir / "a.dat").write_bytes(b"v1")
        self._add_dir_path()
        first = save_backups.create_snapshot(self.library, self.game)
        self.assertTrue(first.created)
        second = save_backups.create_snapshot(self.library, self.game)
        self.assertFalse(second.created)
        self.assertTrue(second.duplicate)
        self.assertEqual(second.id, first.id)
        self.assertEqual(
            len(save_backups.list_snapshots(self.library, self.game_id)), 1
        )

        (self.save_dir / "a.dat").write_bytes(b"v2")
        third = save_backups.create_snapshot(self.library, self.game)
        self.assertTrue(third.created)
        self.assertNotEqual(third.id, first.id)
        self.assertNotEqual(third.content_hash, first.content_hash)
        self.assertEqual(
            len(save_backups.list_snapshots(self.library, self.game_id)), 2
        )

        with self.assertRaises(GalManagerError) as ctx:
            save_backups.create_snapshot(self.library, self.game, "weird")
        self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_CREATE)

    def test_auto_backup_helpers_respect_toggle_and_dedupe(self):
        (self.save_dir / "a.dat").write_bytes(b"v1")
        self._add_dir_path()
        first = save_backups.auto_backup_before_launch(
            self.library, self.game, self.settings
        )
        self.assertIsNotNone(first)
        self.assertEqual(first.trigger_type, "auto")
        self.assertTrue(first.created)
        again = save_backups.auto_backup_after_play(self.library, self.game)
        self.assertIsNotNone(again)
        self.assertFalse(again.created)
        self.assertTrue(again.duplicate)
        self.assertEqual(
            len(save_backups.list_snapshots(self.library, self.game_id)), 1
        )

        save_paths.set_auto_backup_enabled(self.library, self.game, False)
        self.assertIsNone(
            save_backups.auto_backup_before_launch(self.library, self.game)
        )

        other = self._add_second_game()
        self.assertIsNone(save_backups.auto_backup_before_launch(self.library, other))

    def test_skipped_parse_failed_path_snapshot_is_restorable(self):
        (self.save_dir / "a.dat").write_bytes(b"alpha")
        self._add_dir_path()
        # Bypass add_path validation to simulate an invalid persisted config.
        self.library.add_save_path(self.game_id, "解析失败", "linux", "", True)
        result = save_backups.create_snapshot(self.library, self.game)
        self.assertTrue(result.created)
        self.assertEqual(result.file_count, 1)
        self.assertEqual(len(result.skipped_paths), 1)
        zip_path = Path(result.file_path)
        with zipfile.ZipFile(zip_path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        bad_entry = next(
            item for item in manifest["paths"] if item["raw_path"] == ""
        )
        self.assertEqual(bad_entry["resolved_path"], "")
        self.assertEqual(bad_entry["kind"], "")
        self.assertTrue(bad_entry["skip_reason"])

        (self.save_dir / "a.dat").write_bytes(b"changed")
        restored = save_backups.restore_snapshot(
            self.library, result.id, create_pre_restore=False
        )
        self.assertEqual((self.save_dir / "a.dat").read_bytes(), b"alpha")
        self.assertEqual(restored.restored_files, [str(self.save_dir / "a.dat")])

    def test_missing_paths_and_no_paths(self):
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.create_snapshot(self.library, self.game)
        error = self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_CREATE)
        self.assertEqual(error.details["reason"], "no_paths")

        self._add_dir_path(str(self.root / "nope"), "缺失")
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.create_snapshot(self.library, self.game)
        error = self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_CREATE)
        self.assertEqual(error.details["reason"], "no_files")
        self.assertEqual(len(error.details["skipped_paths"]), 1)
        self.assertIn("不存在", error.details["skipped_paths"][0]["reason"])
        self.assertEqual(save_backups.list_snapshots(self.library, self.game_id), [])


class SnapshotRestoreTests(SaveBackupTestBase):
    def test_restore_creates_pre_restore_and_merges_files(self):
        self._add_dir_path()
        (self.save_dir / "a.dat").write_bytes(b"v1")
        (self.save_dir / "sub").mkdir()
        (self.save_dir / "sub" / "b.dat").write_bytes(b"b1")
        snapshot = save_backups.create_snapshot(
            self.library, self.game, "manual"
        ).snapshot
        session_id = self.library.add_session(self.game_id, 1000, 60, "备注")
        note_before = self.library.get_game(self.game_id).notes

        (self.save_dir / "a.dat").write_bytes(b"v2")
        (self.save_dir / "unrelated.dat").write_bytes(b"keep-me")

        restored = save_backups.restore_snapshot(self.library, snapshot.id)
        self.assertEqual(restored.snapshot.id, snapshot.id)
        self.assertEqual((self.save_dir / "a.dat").read_bytes(), b"v1")
        self.assertEqual((self.save_dir / "sub" / "b.dat").read_bytes(), b"b1")
        self.assertEqual(
            (self.save_dir / "unrelated.dat").read_bytes(), b"keep-me"
        )
        self.assertIsNotNone(restored.pre_restore_snapshot)
        self.assertEqual(
            restored.pre_restore_snapshot.trigger_type, "pre_restore"
        )
        self.assertEqual(len(restored.restored_files), 2)
        listed = save_backups.list_snapshots(self.library, self.game_id)
        self.assertEqual(len(listed), 2)
        self.assertIn("pre_restore", {item.trigger_type for item in listed})

        # Game record and play sessions stay untouched.
        game = self.library.get_game(self.game_id)
        self.assertEqual(game.notes, note_before)
        self.assertEqual(len(self.library.sessions_for(self.game_id)), 1)
        self.assertEqual(self.library.get_session(session_id).note, "备注")

        # The pre_restore snapshot can bring the newer save back.
        save_backups.restore_snapshot(
            self.library, restored.pre_restore_snapshot.id
        )
        self.assertEqual((self.save_dir / "a.dat").read_bytes(), b"v2")

    def test_single_file_restore(self):
        single = self.root / "one.sav"
        single.write_bytes(b"original")
        save_paths.add_path(
            self.library,
            self.game,
            label="单文件",
            path_type="linux",
            raw_path=str(single),
        )
        snapshot = save_backups.create_snapshot(self.library, self.game).snapshot
        single.write_bytes(b"changed")
        result = save_backups.restore_snapshot(self.library, snapshot.id)
        self.assertEqual(single.read_bytes(), b"original")
        self.assertEqual(result.restored_files, [str(single)])
        self.assertIsNotNone(result.pre_restore_snapshot)

    def test_restore_rejects_symlink_parent_escape(self):
        self._add_dir_path()
        (self.save_dir / "sub").mkdir()
        (self.save_dir / "sub" / "data.dat").write_bytes(b"orig")
        (self.save_dir / "keep.dat").write_bytes(b"keep")
        snapshot = save_backups.create_snapshot(self.library, self.game).snapshot

        outside = self.root / "outside"
        outside.mkdir()
        shutil.rmtree(self.save_dir / "sub")
        os.symlink(outside, self.save_dir / "sub")
        (self.save_dir / "keep.dat").write_bytes(b"changed")

        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(
                self.library, snapshot.id, create_pre_restore=False
            )
        self._assert_gm_error(ctx, ERR_SAVE_ARCHIVE_UNSAFE)
        self.assertFalse((outside / "data.dat").exists())
        # Preflight rejection happens before any file is written.
        self.assertEqual(
            (self.save_dir / "keep.dat").read_bytes(), b"changed"
        )
        self.assertFalse((self.save_dir / "sub" / "data.dat").exists())

    def test_restore_rejects_single_file_symlink_escape(self):
        single = self.root / "one.sav"
        single.write_bytes(b"original")
        save_paths.add_path(
            self.library,
            self.game,
            label="单文件",
            path_type="linux",
            raw_path=str(single),
        )
        snapshot = save_backups.create_snapshot(self.library, self.game).snapshot
        outside_file = self.root / "elsewhere.sav"
        outside_file.write_bytes(b"outside")
        single.unlink()
        os.symlink(outside_file, single)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(
                self.library, snapshot.id, create_pre_restore=False
            )
        self._assert_gm_error(ctx, ERR_SAVE_ARCHIVE_UNSAFE)
        self.assertEqual(outside_file.read_bytes(), b"outside")

    def test_restore_failure_rolls_back_and_missing_snapshot_errors(self):
        self._add_dir_path()
        (self.save_dir / "a.dat").write_bytes(b"a1")
        (self.save_dir / "b.dat").write_bytes(b"b1")
        snapshot = save_backups.create_snapshot(self.library, self.game).snapshot
        original_zip = Path(snapshot.file_path)
        with zipfile.ZipFile(original_zip, "r") as archive:
            manifest_raw = archive.read("manifest.json")
            manifest = json.loads(manifest_raw.decode("utf-8"))
            payloads = {
                item["member"]: archive.read(item["member"])
                for item in manifest["files"]
            }
        # Corrupt the second payload while keeping manifest hashes unchanged.
        ordered = sorted(
            manifest["files"],
            key=lambda item: (item["original_path"], item["relative_path"]),
        )
        tampered_member = ordered[1]["member"]
        payloads[tampered_member] = b"XY"
        with zipfile.ZipFile(original_zip, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", manifest_raw)
            for member, data in payloads.items():
                archive.writestr(member, data)

        (self.save_dir / "a.dat").write_bytes(b"new-a")
        (self.save_dir / "b.dat").write_bytes(b"new-b")
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(
                self.library, snapshot.id, create_pre_restore=False
            )
        error = self._assert_gm_error(
            ctx, ERR_SAVE_SNAPSHOT_MISSING, "save_backups."
        )
        self.assertIn("校验失败", error.message)
        self.assertEqual((self.save_dir / "a.dat").read_bytes(), b"new-a")
        self.assertEqual((self.save_dir / "b.dat").read_bytes(), b"new-b")

        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, 999999)
        self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_MISSING)

        os.unlink(original_zip)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, snapshot.id)
        self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_MISSING)

    def test_rejects_unsafe_and_corrupt_archives(self):
        self._add_dir_path()
        (self.save_dir / "a.dat").write_bytes(b"a1")
        good = save_backups.create_snapshot(self.library, self.game).snapshot

        def _insert_zip(trigger: str, builder) -> int:
            path = self.data_dir / "save_backups" / str(self.game_id) / f"{trigger}.zip"
            builder(path)
            return self.library.add_snapshot(
                self.game_id, str(path), trigger, 100, path.stat().st_size, 1, "hash", ""
            )

        def _traversal(path: Path) -> None:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("../evil.txt", b"x")

        unsafe_id = _insert_zip("traversal", _traversal)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, unsafe_id)
        self._assert_gm_error(ctx, ERR_SAVE_ARCHIVE_UNSAFE)

        def _absolute(path: Path) -> None:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("/tmp/evil.txt", b"x")

        unsafe_id = _insert_zip("absolute", _absolute)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, unsafe_id)
        self._assert_gm_error(ctx, ERR_SAVE_ARCHIVE_UNSAFE)

        def _symlink_member(path: Path) -> None:
            info = zipfile.ZipInfo("files/0/link")
            info.external_attr = (0o120777 << 16)
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(info, b"/etc/passwd")

        unsafe_id = _insert_zip("symlink", _symlink_member)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, unsafe_id)
        self._assert_gm_error(ctx, ERR_SAVE_ARCHIVE_UNSAFE)

        def _no_manifest(path: Path) -> None:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("files/0/a.dat", b"a1")

        corrupt_id = _insert_zip("no-manifest", _no_manifest)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, corrupt_id)
        self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_MISSING)

        def _manifest_traversal(path: Path) -> None:
            manifest = {
                "version": 1,
                "created_at": 1,
                "game_id": self.game_id,
                "trigger": "manual",
                "note": "",
                "content_hash": "",
                "paths": [
                    {
                        "index": 0,
                        "resolved_path": str(self.save_dir),
                        "kind": "dir",
                    }
                ],
                "files": [
                    {
                        "path_index": 0,
                        "relative_path": "../outside.dat",
                        "original_path": str(self.save_dir / "a.dat"),
                        "member": "files/0/a.dat",
                        "size": 2,
                        "sha256": "0" * 64,
                    }
                ],
            }
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("files/0/a.dat", b"a1")

        bad_id = _insert_zip("manifest-traversal", _manifest_traversal)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, bad_id)
        self._assert_gm_error(ctx, ERR_SAVE_ARCHIVE_UNSAFE)

        def _broken_zip(path: Path) -> None:
            path.write_bytes(b"not a zip")

        broken_id = _insert_zip("broken", _broken_zip)
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.restore_snapshot(self.library, broken_id)
        self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_MISSING)

        # Good snapshot is still restorable after all failures.
        save_backups.restore_snapshot(self.library, good.id)


class SnapshotDeletionRetentionTests(SaveBackupTestBase):
    def test_delete_snapshot_removes_file_and_record(self):
        self._add_dir_path()
        (self.save_dir / "a.dat").write_bytes(b"a1")
        snapshot = save_backups.create_snapshot(self.library, self.game).snapshot
        zip_path = Path(snapshot.file_path)
        self.assertTrue(zip_path.exists())
        self.assertTrue(save_backups.delete_snapshot(self.library, snapshot.id))
        self.assertFalse(zip_path.exists())
        self.assertEqual(save_backups.list_snapshots(self.library, self.game_id), [])
        with self.assertRaises(GalManagerError) as ctx:
            save_backups.delete_snapshot(self.library, snapshot.id)
        self._assert_gm_error(ctx, ERR_SAVE_SNAPSHOT_MISSING)

    def test_retention_keeps_latest_20_snapshots(self):
        self._add_dir_path()
        created_ids: list[int] = []
        for index in range(22):
            (self.save_dir / "a.dat").write_bytes(f"v{index}".encode())
            result = save_backups.create_snapshot(
                self.library,
                self.game,
                "manual",
                created_at=1_700_000_000 + index,
            )
            self.assertTrue(result.created)
            created_ids.append(result.id)
        listed = save_backups.list_snapshots(self.library, self.game_id)
        self.assertEqual(len(listed), 20)
        kept_ids = {item.id for item in listed}
        self.assertNotIn(created_ids[0], kept_ids)
        self.assertNotIn(created_ids[1], kept_ids)
        self.assertIn(created_ids[-1], kept_ids)
        self.assertIn(created_ids[2], kept_ids)
        backup_dir = self.data_dir / "save_backups" / str(self.game_id)
        zips = list(backup_dir.glob("*.zip"))
        self.assertEqual(len(zips), 20)
        # Ordering is newest first.
        self.assertEqual(listed[0].id, created_ids[-1])

    def test_prune_respects_protected_ids(self):
        self._add_dir_path()
        ids: list[int] = []
        for index in range(4):
            (self.save_dir / "a.dat").write_bytes(f"v{index}".encode())
            ids.append(
                save_backups.create_snapshot(
                    self.library,
                    self.game,
                    created_at=1_700_000_000 + index,
                    prune=False,
                ).id
            )
        removed = save_backups.prune_snapshots(
            self.library, self.game_id, keep=2, protect_ids={ids[0]}
        )
        self.assertEqual(removed, 1)
        kept = {item.id for item in save_backups.list_snapshots(self.library, self.game_id)}
        self.assertEqual(kept, {ids[0], ids[2], ids[3]})

    def test_delete_game_cascades_snapshots_and_files(self):
        self._add_dir_path()
        (self.save_dir / "a.dat").write_bytes(b"a1")
        snapshot = save_backups.create_snapshot(self.library, self.game).snapshot
        zip_path = Path(snapshot.file_path)
        self.assertTrue(zip_path.exists())
        path_id = self.library.list_save_paths(self.game_id)[0].id

        self.library.delete_game(self.game_id)

        self.assertEqual(save_backups.list_snapshots(self.library, self.game_id), [])
        self.assertIsNone(self.library.get_snapshot(snapshot.id))
        self.assertIsNone(self.library.get_save_path(path_id))
        self.assertFalse(zip_path.exists())
        self.assertFalse(
            (self.data_dir / "save_backups" / str(self.game_id)).exists()
        )

    def test_cleanup_game_snapshots_service(self):
        self._add_dir_path()
        (self.save_dir / "a.dat").write_bytes(b"a1")
        save_backups.create_snapshot(self.library, self.game)
        removed = save_backups.cleanup_game_snapshots(self.library, self.game_id)
        self.assertEqual(removed, 1)
        self.assertEqual(save_backups.list_snapshots(self.library, self.game_id), [])
        self.assertIsNotNone(self.library.get_game(self.game_id))
        self.assertFalse(
            (self.data_dir / "save_backups" / str(self.game_id)).exists()
        )


if __name__ == "__main__":
    unittest.main()
