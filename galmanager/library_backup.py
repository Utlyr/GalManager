"""Full library backup export and import (overwrite restore).

The module is GTK-free and synchronous so it can run in a background worker
thread or in headless tests. A backup archive (``.gmbackup.zip``) contains:

* ``manifest.json``: format version, export time, app version and counts;
* ``library.db``: consistent snapshot made through the SQLite backup API;
* ``covers/``: cover files copied from the data directory;
* ``settings.json``: non-sensitive settings only (secrets are omitted).

Import fully validates the archive in a staging directory before touching the
live data. Before replacing the database, the current library is backed up via
:meth:`galmanager.db.Library.backup`; database and covers are replaced and any
failure rolls them back. On success the same :class:`Library` instance is
reopened in place (``library.reopen()``) and returned in the result, so callers
only need to rebuild UI views/clear image caches.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .db import Library
from .errors import (
    ERR_BACKUP_EXPORT,
    ERR_BACKUP_GAME_RUNNING,
    ERR_BACKUP_IMPORT,
    ERR_BACKUP_INVALID_MANIFEST,
    ERR_BACKUP_INVALID_ZIP,
    ERR_BACKUP_UNSAFE_ARCHIVE,
    GalManagerError,
    make_error,
)

MANIFEST_NAME = "manifest.json"
DATABASE_NAME = "library.db"
SETTINGS_NAME = "settings.json"
COVERS_PREFIX = "covers/"
MANIFEST_VERSION = 1
MANIFEST_FORMAT = "galmanager-backup"
BACKUP_SUFFIX = ".gmbackup.zip"
IMPORT_BACKUP_PREFIX = "library-before-import"
MANIFEST_MAX_BYTES = 5 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024

#: Key-name fragments treated as secrets in settings.json.
SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "token",
    "api_key",
    "apikey",
    "api-key",
    "secret",
    "password",
    "passwd",
    "credential",
    "private_key",
)

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass
class ExportResult:
    """Outcome of exporting a full library backup."""

    archive_path: str
    manifest: dict[str, Any]
    game_count: int
    session_count: int
    cover_count: int
    size_bytes: int = 0


@dataclass
class BackupValidation:
    """Outcome of validating a backup archive without touching live data."""

    archive_path: str
    manifest: dict[str, Any]
    game_count: int
    session_count: int
    cover_count: int
    has_settings: bool = False
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass
class ImportResult:
    """Outcome of an overwrite import.

    ``library`` is the same instance passed to :func:`import_backup`, reopened
    against the restored database. Callers should refresh views and clear
    image caches after updating their references if they keep copies.
    """

    archive_path: str
    library: Library
    backup_path: str
    game_count: int
    session_count: int
    cover_count: int
    settings_applied: int
    manifest: dict[str, Any]
    replaced_existing: bool = True


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def is_sensitive_key(key: str) -> bool:
    """Whether a settings key name looks like a secret (case-insensitive)."""
    lowered = str(key).lower()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def _sanitize_value(
    value: Any, removed: list[str], prefix: str = ""
) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            full_key = f"{prefix}.{key}" if prefix else key
            if is_sensitive_key(key):
                removed.append(full_key)
                continue
            cleaned[raw_key] = _sanitize_value(item, removed, full_key)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_value(item, removed, prefix) for item in value]
    return value


def sanitize_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``settings`` with secret-looking keys omitted."""
    if not isinstance(settings, dict):
        return {}
    return _sanitize_value(settings, [])


def _settings_mapping(settings: Any) -> dict[str, Any]:
    if settings is None:
        return {}
    if isinstance(settings, dict):
        return dict(settings)
    as_dict = getattr(settings, "as_dict", None)
    if callable(as_dict):
        try:
            values = as_dict()
        except Exception:
            return {}
        if isinstance(values, dict):
            return dict(values)
    return {}


def default_export_filename(now: float | None = None) -> str:
    """Suggested filename for a full library backup."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    return f"galmanager-backup-{stamp}{BACKUP_SUFFIX}"


def _is_unsafe_member_name(name: str) -> bool:
    if not isinstance(name, str) or not name or "\x00" in name:
        return True
    if name.startswith(("/", "\\")):
        return True
    if _DRIVE_RE.match(name):
        return True
    for part in name.replace("\\", "/").split("/"):
        if part == "..":
            return True
    return False


def _is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath(
            [str(path.resolve()), str(root.resolve())]
        ) == str(root.resolve())
    except (OSError, ValueError):
        return False


def _unsafe_error(message: str, details: dict[str, Any] | None = None) -> GalManagerError:
    return make_error(
        ERR_BACKUP_UNSAFE_ARCHIVE,
        message,
        stage="library_backup.validate",
        details=details,
    )


def _invalid_zip(message: str, details: dict[str, Any] | None = None) -> GalManagerError:
    return make_error(
        ERR_BACKUP_INVALID_ZIP,
        message,
        stage="library_backup.validate",
        details=details,
    )


def _invalid_manifest(
    message: str, details: dict[str, Any] | None = None
) -> GalManagerError:
    return make_error(
        ERR_BACKUP_INVALID_MANIFEST,
        message,
        stage="library_backup.validate",
        details=details,
    )


def _collect_cover_files(covers_root: Path) -> list[tuple[str, Path]]:
    """Regular files under covers/, relative POSIX paths, symlinks skipped."""
    if not covers_root.is_dir():
        return []

    def _ignore_walk_error(_exc: OSError) -> None:
        return None

    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(
        covers_root, followlinks=False, onerror=_ignore_walk_error
    ):
        base = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not (base / name).is_symlink()
        )
        for name in sorted(filenames):
            path = base / name
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                rel = path.relative_to(covers_root).as_posix()
            except (OSError, ValueError):
                continue
            found.append((rel, path))
    return found


# ----------------------------------------------------------------------
# export
# ----------------------------------------------------------------------
def export_backup(
    library: Library,
    settings: Any,
    destination: str | Path,
    *,
    covers_dir: Path | str | None = None,
) -> ExportResult:
    """Write a complete backup archive to ``destination``.

    The database is snapshotted through :meth:`Library.backup` (SQLite backup
    API), covers are copied from ``covers_dir`` (default: sibling of the DB),
    and sensitive settings keys are omitted from ``settings.json``.
    """
    dest = Path(destination)
    stage = "library_backup.export"
    temp_db: Path | None = None
    temp_zip: Path | None = None
    try:
        if dest.exists() and dest.is_dir():
            raise make_error(
                ERR_BACKUP_EXPORT,
                f"导出目标是一个目录，请指定备份文件路径：{dest}",
                stage=stage,
                details={"archive_path": str(dest)},
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        covers_root = (
            Path(covers_dir)
            if covers_dir is not None
            else Path(library.path).parent / "covers"
        )
        cover_files = _collect_cover_files(covers_root)

        temp_db = library.backup("library-export-tmp")
        stats = library.overall_stats()
        game_count = int(stats.get("games", 0))
        session_count = int(stats.get("sessions", 0))
        cover_count = len(cover_files)

        raw_settings = _settings_mapping(settings)
        removed: list[str] = []
        safe_settings = _sanitize_value(raw_settings, removed)
        manifest: dict[str, Any] = {
            "format": MANIFEST_FORMAT,
            "version": MANIFEST_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "app_version": __version__,
            "game_count": game_count,
            "session_count": session_count,
            "cover_count": cover_count,
            "settings_file": SETTINGS_NAME,
            "settings_sensitive_fields_removed": removed,
            "database_snapshot": "sqlite-backup-api",
        }

        fd, temp_name = tempfile.mkstemp(
            dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp"
        )
        os.close(fd)
        temp_zip = Path(temp_name)
        with zipfile.ZipFile(
            temp_zip, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            archive.write(temp_db, DATABASE_NAME)
            archive.writestr(
                SETTINGS_NAME,
                json.dumps(safe_settings, ensure_ascii=False, indent=2).encode(
                    "utf-8"
                ),
            )
            if cover_files:
                archive.writestr(COVERS_PREFIX, b"")
            for rel, path in cover_files:
                archive.write(path, f"{COVERS_PREFIX}{rel}")
        os.replace(temp_zip, dest)
        temp_zip = None
        return ExportResult(
            archive_path=str(dest),
            manifest=manifest,
            game_count=game_count,
            session_count=session_count,
            cover_count=cover_count,
            size_bytes=dest.stat().st_size,
        )
    except GalManagerError as exc:
        if exc.error_code == ERR_BACKUP_EXPORT:
            raise
        raise make_error(
            ERR_BACKUP_EXPORT,
            f"导出完整备份失败：{exc}",
            stage=stage,
            details={"archive_path": str(dest), "reason": str(exc)},
        ) from exc
    except (OSError, sqlite3.Error, zipfile.BadZipFile, ValueError) as exc:
        raise make_error(
            ERR_BACKUP_EXPORT,
            f"导出完整备份失败：{exc}",
            stage=stage,
            details={"archive_path": str(dest), "reason": str(exc)},
        ) from exc
    finally:
        if temp_zip is not None:
            try:
                temp_zip.unlink(missing_ok=True)
            except OSError:
                pass
        if temp_db is not None:
            try:
                temp_db.unlink(missing_ok=True)
            except OSError:
                pass
            for suffix in ("-wal", "-shm"):
                try:
                    Path(str(temp_db) + suffix).unlink(missing_ok=True)
                except OSError:
                    pass


# ----------------------------------------------------------------------
# validation
# ----------------------------------------------------------------------
def _read_archive_json(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, label: str
) -> Any:
    if info.file_size > MANIFEST_MAX_BYTES:
        raise _invalid_manifest(
            f"备份中的 {label} 过大，文件可能已损坏",
            {"member": info.filename, "size": info.file_size},
        )
    try:
        raw = archive.read(info)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise _invalid_zip(
            f"无法读取备份中的 {label}：{exc}", {"member": info.filename}
        ) from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _invalid_manifest(
            f"备份中的 {label} 不是有效的 JSON：{exc}",
            {"member": info.filename},
        ) from exc


def _validate_database_file(db_file: Path) -> tuple[int, int]:
    """Check SQLite validity/tables/migratability; returns (games, sessions)."""
    if not db_file.is_file():
        raise _invalid_manifest("备份中缺少 library.db")
    try:
        con = sqlite3.connect(str(db_file))
        try:
            check_rows = con.execute("PRAGMA quick_check").fetchall()
            if not check_rows or any(
                str(row[0]).lower() != "ok" for row in check_rows
            ):
                raise _invalid_manifest(
                    "备份中的数据库未通过完整性检查",
                    {"check": [str(row[0]) for row in check_rows][:5]},
                )
            tables = {
                str(row[0])
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing = sorted({"games", "sessions"} - tables)
            if missing:
                raise _invalid_manifest(
                    f"备份数据库缺少关键表：{', '.join(missing)}",
                    {"missing_tables": missing},
                )
        finally:
            con.close()
    except GalManagerError:
        raise
    except sqlite3.Error as exc:
        raise _invalid_manifest(
            f"备份中的数据库不是有效的 SQLite 文件：{exc}",
            {"database": DATABASE_NAME},
        ) from exc

    # Opening through Library verifies that old schemas can be migrated.
    try:
        probe = Library(db_file)
        try:
            probe.overall_stats()
        finally:
            probe.close()
    except GalManagerError as exc:
        raise _invalid_manifest(
            f"备份数据库无法打开或迁移：{exc}",
            {"database": DATABASE_NAME},
        ) from exc
    except (OSError, sqlite3.Error) as exc:
        raise _invalid_manifest(
            f"备份数据库无法打开：{exc}", {"database": DATABASE_NAME}
        ) from exc
    for suffix in ("-wal", "-shm"):
        try:
            Path(str(db_file) + suffix).unlink(missing_ok=True)
        except OSError:
            pass

    try:
        con = sqlite3.connect(str(db_file))
        try:
            games = int(con.execute("SELECT COUNT(*) FROM games").fetchone()[0])
            sessions = int(
                con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            )
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise _invalid_manifest(
            f"无法读取备份数据库统计：{exc}", {"database": DATABASE_NAME}
        ) from exc
    return games, sessions


def _extract_and_validate(
    archive_path: Path, staging_dir: Path
) -> BackupValidation:
    if not archive_path.is_file():
        raise _invalid_zip(
            f"备份文件不存在：{archive_path}", {"archive_path": str(archive_path)}
        )
    details = {"archive_path": str(archive_path)}
    try:
        archive = zipfile.ZipFile(archive_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise _invalid_zip(
            f"无法读取备份 zip 文件：{archive_path}（{exc}）", details
        ) from exc

    with archive:
        infos = archive.infolist()
        seen: set[str] = set()
        by_name: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            name = info.filename
            if _is_unsafe_member_name(name):
                raise _unsafe_error(
                    f"备份 zip 包含不安全路径：{name}",
                    {**details, "member": name},
                )
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and stat.S_ISLNK(mode):
                raise _unsafe_error(
                    f"备份 zip 包含符号链接成员：{name}",
                    {**details, "member": name},
                )
            if name in seen:
                raise _invalid_zip(
                    f"备份 zip 包含重复成员：{name}",
                    {**details, "member": name},
                )
            seen.add(name)
            by_name[name] = info

        if MANIFEST_NAME not in by_name:
            raise _invalid_manifest("备份缺少 manifest.json", details)
        if by_name[MANIFEST_NAME].is_dir():
            raise _invalid_manifest("备份中的 manifest.json 不是文件", details)
        manifest = _read_archive_json(archive, by_name[MANIFEST_NAME], MANIFEST_NAME)
        if not isinstance(manifest, dict):
            raise _invalid_manifest("备份 manifest.json 格式错误（应为 JSON 对象）", details)
        version = manifest.get("version")
        if (
            not isinstance(version, int)
            or isinstance(version, bool)
            or version < 1
            or version > MANIFEST_VERSION
        ):
            raise _invalid_manifest(
                f"不支持的备份版本：{version!r}",
                {**details, "manifest_version": version},
            )

        if DATABASE_NAME not in by_name:
            raise _invalid_manifest("备份缺少 library.db", details)
        if by_name[DATABASE_NAME].is_dir():
            raise _invalid_manifest("备份中的 library.db 不是文件", details)

        has_settings = SETTINGS_NAME in by_name
        imported_settings: dict[str, Any] = {}
        if has_settings:
            if by_name[SETTINGS_NAME].is_dir():
                raise _invalid_manifest("备份中的 settings.json 不是文件", details)
            raw_settings = _read_archive_json(
                archive, by_name[SETTINGS_NAME], SETTINGS_NAME
            )
            if not isinstance(raw_settings, dict):
                raise _invalid_manifest(
                    "备份 settings.json 格式错误（应为 JSON 对象）", details
                )
            imported_settings = raw_settings

        staged_db = staging_dir / DATABASE_NAME
        try:
            with archive.open(by_name[DATABASE_NAME], "r") as source, open(
                staged_db, "wb"
            ) as target:
                shutil.copyfileobj(source, target, CHUNK_SIZE)
        except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
            raise _invalid_zip(
                f"无法从备份中提取 library.db：{exc}", details
            ) from exc

        staged_covers = staging_dir / "covers"
        staged_covers.mkdir(parents=True, exist_ok=True)
        cover_count = 0
        for info in infos:
            name = info.filename
            if not name.startswith(COVERS_PREFIX) or info.is_dir():
                continue
            rel = name[len(COVERS_PREFIX):].replace("\\", "/")
            parts = [part for part in rel.split("/") if part not in ("", ".")]
            if not parts:
                continue
            target = staged_covers
            for part in parts:
                target = target / part
            if not _is_within(target, staged_covers):
                raise _unsafe_error(
                    f"封面路径越界：{name}",
                    {**details, "member": name},
                )
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, open(
                    target, "wb"
                ) as out:
                    shutil.copyfileobj(source, out, CHUNK_SIZE)
            except (zipfile.BadZipFile, RuntimeError) as exc:
                raise _invalid_zip(
                    f"无法从备份中提取封面 {name}：{exc}",
                    {**details, "member": name},
                ) from exc
            except OSError as exc:
                raise make_error(
                    ERR_BACKUP_IMPORT,
                    f"解压备份封面失败：{exc}",
                    stage="library_backup.import",
                    details={**details, "member": name},
                ) from exc
            cover_count += 1

    game_count, session_count = _validate_database_file(staged_db)
    return BackupValidation(
        archive_path=str(archive_path),
        manifest=manifest,
        game_count=game_count,
        session_count=session_count,
        cover_count=cover_count,
        has_settings=has_settings,
        settings=imported_settings,
    )


def validate_backup(archive_path: str | Path) -> BackupValidation:
    """Validate a backup archive without modifying any live data."""
    path = Path(archive_path)
    temp_dir: Path | None = None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix="galmanager-validate-"))
        return _extract_and_validate(path, temp_dir)
    except OSError as exc:
        raise _invalid_zip(
            f"校验备份失败：{exc}", {"archive_path": str(path)}
        ) from exc
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


# Descriptive alias for callers that prefer an explicit name.
validate_backup_archive = validate_backup


# ----------------------------------------------------------------------
# import (overwrite restore)
# ----------------------------------------------------------------------
def _remove_path(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    except OSError:
        pass


def _apply_settings(settings: Any, imported: dict[str, Any]) -> int:
    if settings is None:
        return 0
    safe = sanitize_settings(imported)
    updates = {
        key: value
        for key, value in safe.items()
        if not is_sensitive_key(str(key))
    }
    if not updates:
        return 0
    if isinstance(settings, dict):
        settings.update(updates)
        return len(updates)
    update = getattr(settings, "update", None)
    if callable(update):
        update(updates)
        return len(updates)
    return 0


def import_backup(
    library: Library,
    settings: Any,
    archive_path: str | Path,
    *,
    covers_dir: Path | str | None = None,
    running_ids: Iterable[int] | None = None,
) -> ImportResult:
    """Validate ``archive_path`` and overwrite the current library with it.

    * validates in a staging directory; failures never modify current data;
    * backs up the current database to ``backups/`` before replacing;
    * swaps DB and covers, rolling back on any failure;
    * preserves local sensitive settings while applying non-sensitive ones;
    * reopens the same ``Library`` object and returns it in the result.
    """
    stage = "library_backup.import"
    path = Path(archive_path)
    if running_ids is not None:
        active = [int(item) for item in running_ids]
        if active:
            raise make_error(
                ERR_BACKUP_GAME_RUNNING,
                "存在正在运行的游戏，无法导入覆盖当前库，请先退出游戏后再试",
                stage=stage,
                details={"running_ids": active},
            )

    root = Path(library.path).parent
    staging_dir: Path | None = None
    backup_path: Path | None = None
    try:
        try:
            root.mkdir(parents=True, exist_ok=True)
            staging_dir = Path(
                tempfile.mkdtemp(prefix=".galmanager-import-", dir=str(root))
            )
        except OSError as exc:
            raise make_error(
                ERR_BACKUP_IMPORT,
                f"无法创建导入临时目录：{exc}",
                stage=stage,
                details={"archive_path": str(path)},
            ) from exc

        validation = _extract_and_validate(path, staging_dir)

        try:
            backup_path = library.backup(IMPORT_BACKUP_PREFIX)
        except Exception as exc:
            raise make_error(
                ERR_BACKUP_IMPORT,
                f"导入前自动备份当前数据库失败，已取消导入：{exc}",
                stage=stage,
                details={"archive_path": str(path)},
            ) from exc

        db_path = Path(library.path)
        covers_target = (
            Path(covers_dir) if covers_dir is not None else root / "covers"
        )
        staged_db = staging_dir / DATABASE_NAME
        staged_covers = staging_dir / "covers"
        rollback_dir = staging_dir / "rollback"
        rollback_dir.mkdir(parents=True, exist_ok=True)
        rollback_db = rollback_dir / "library.db"
        old_covers = rollback_dir / "covers"
        db_moved = False
        new_db_installed = False
        new_covers_installed = False
        old_covers_saved = False
        rollback_errors: list[str] = []

        def rollback() -> None:
            nonlocal new_db_installed, new_covers_installed
            try:
                library.close()
            except Exception:
                pass
            if new_db_installed:
                for target in (
                    db_path,
                    Path(str(db_path) + "-wal"),
                    Path(str(db_path) + "-shm"),
                ):
                    try:
                        if target.exists() or target.is_symlink():
                            target.unlink()
                    except OSError as exc:
                        rollback_errors.append(str(exc))
            if db_moved and rollback_db.exists():
                try:
                    shutil.move(str(rollback_db), str(db_path))
                except OSError as exc:
                    rollback_errors.append(str(exc))
            for suffix in ("-wal", "-shm"):
                saved = rollback_dir / f"{rollback_db.name}{suffix}"
                if saved.exists():
                    try:
                        shutil.move(str(saved), str(db_path) + suffix)
                    except OSError as exc:
                        rollback_errors.append(str(exc))
            if new_covers_installed:
                _remove_path(covers_target)
            if old_covers_saved and old_covers.exists():
                try:
                    if covers_target.exists() or covers_target.is_symlink():
                        _remove_path(covers_target)
                    covers_target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(old_covers), str(covers_target))
                except OSError as exc:
                    rollback_errors.append(str(exc))

        try:
            library.close()
            if db_path.exists():
                shutil.move(str(db_path), str(rollback_db))
                db_moved = True
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(db_path) + suffix)
                if sidecar.exists():
                    shutil.move(
                        str(sidecar), str(rollback_dir / f"{rollback_db.name}{suffix}")
                    )
            for suffix in ("-wal", "-shm"):
                staged_sidecar = Path(str(staged_db) + suffix)
                if staged_sidecar.exists():
                    staged_sidecar.unlink()
            shutil.move(str(staged_db), str(db_path))
            new_db_installed = True

            covers_target.parent.mkdir(parents=True, exist_ok=True)
            if covers_target.exists() or covers_target.is_symlink():
                shutil.move(str(covers_target), str(old_covers))
                old_covers_saved = True
            if not staged_covers.exists():
                staged_covers.mkdir(parents=True, exist_ok=True)
            shutil.move(str(staged_covers), str(covers_target))
            new_covers_installed = True

            library.reopen()
        except Exception as exc:
            rollback()
            reopen_error = ""
            try:
                library.reopen()
            except Exception as reopen_exc:  # pragma: no cover - defensive
                reopen_error = str(reopen_exc)
            details: dict[str, Any] = {
                "archive_path": str(path),
                "backup_path": str(backup_path) if backup_path else "",
                "rolled_back": not rollback_errors,
            }
            if rollback_errors:
                details["rollback_errors"] = rollback_errors
            if reopen_error:
                details["reopen_error"] = reopen_error
            raise make_error(
                ERR_BACKUP_IMPORT,
                f"导入恢复失败，已回滚到导入前状态：{exc}",
                stage=stage,
                details=details,
            ) from exc

        settings_applied = _apply_settings(settings, validation.settings)
        return ImportResult(
            archive_path=str(path),
            library=library,
            backup_path=str(backup_path) if backup_path else "",
            game_count=validation.game_count,
            session_count=validation.session_count,
            cover_count=validation.cover_count,
            settings_applied=settings_applied,
            manifest=validation.manifest,
        )
    finally:
        if staging_dir is not None:
            shutil.rmtree(staging_dir, ignore_errors=True)
