"""Save snapshot (zip) creation, restore, deletion and retention policy.

The module is GTK-free so it can be driven from background workers and
headless tests. Snapshots are stored as ``data_dir()/save_backups/<game_id>/``
zip archives containing ``manifest.json`` plus the backed up files; metadata is
persisted through :class:`galmanager.db.Library`.
"""

from __future__ import annotations

import hashlib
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
from pathlib import Path
from typing import Any

from .config import SAVE_BACKUP_KEEP, save_backups_dir
from .db import Library
from .errors import (
    ERR_SAVE_ARCHIVE_UNSAFE,
    ERR_SAVE_INVALID_PATH,
    ERR_SAVE_RESTORE,
    ERR_SAVE_SNAPSHOT_CREATE,
    ERR_SAVE_SNAPSHOT_MISSING,
    ERR_SYS_UNEXPECTED,
    GalManagerError,
    make_error,
)
from .models import Game, SaveSnapshot
from .save_paths import (
    auto_backup_enabled,
    check_path_status,
    resolve_save_path,
)

TRIGGER_MANUAL = "manual"
TRIGGER_AUTO = "auto"
TRIGGER_PRE_RESTORE = "pre_restore"
VALID_TRIGGERS: tuple[str, ...] = (
    TRIGGER_MANUAL,
    TRIGGER_AUTO,
    TRIGGER_PRE_RESTORE,
)

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
MANIFEST_MAX_BYTES = 5 * 1024 * 1024
PAYLOAD_PREFIX = "files"
CHUNK_SIZE = 1024 * 1024
SNAPSHOT_KEEP = SAVE_BACKUP_KEEP

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass
class SnapshotCreateResult:
    """Result of a snapshot creation attempt.

    ``created`` is False when identical content matched the latest snapshot
    (``duplicate`` is True and ``snapshot`` points at the existing row).
    """

    snapshot: SaveSnapshot
    created: bool
    duplicate: bool = False
    skipped_paths: list[dict[str, Any]] = field(default_factory=list)

    @property
    def id(self) -> int:
        return self.snapshot.id

    @property
    def game_id(self) -> int:
        return self.snapshot.game_id

    @property
    def file_path(self) -> str:
        return self.snapshot.file_path

    @property
    def trigger_type(self) -> str:
        return self.snapshot.trigger_type

    @property
    def created_at(self) -> int:
        return self.snapshot.created_at

    @property
    def size_bytes(self) -> int:
        return self.snapshot.size_bytes

    @property
    def file_count(self) -> int:
        return self.snapshot.file_count

    @property
    def content_hash(self) -> str:
        return self.snapshot.content_hash

    @property
    def note(self) -> str:
        return self.snapshot.note


@dataclass
class RestoreResult:
    """Outcome of restoring one snapshot."""

    snapshot: SaveSnapshot
    restored_files: list[str] = field(default_factory=list)
    pre_restore_snapshot: SaveSnapshot | None = None
    skipped_paths: list[dict[str, Any]] = field(default_factory=list)


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def _require_game(library: Library, game: Game | int) -> Game:
    if isinstance(game, Game):
        if not game.id:
            raise make_error(
                ERR_SAVE_INVALID_PATH,
                "游戏尚未保存，无法操作存档快照",
                stage="save_backups.game",
            )
        if library.get_game(game.id) is None:
            raise make_error(
                ERR_SAVE_INVALID_PATH,
                f"游戏不存在：{game.id}",
                stage="save_backups.game",
                details={"game_id": game.id},
            )
        return game
    stored = library.get_game(int(game))
    if stored is None:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"游戏不存在：{game}",
            stage="save_backups.game",
            details={"game_id": game},
        )
    return stored


def _hash_file(path: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def _collect_directory_files(
    root: str,
) -> tuple[list[tuple[str, str]], list[dict[str, str]]]:
    """Recursively list regular files under ``root`` without following links."""
    found: list[tuple[str, str]] = []
    skipped: list[dict[str, str]] = []
    stack: list[tuple[str, str]] = [(root, "")]
    while stack:
        current, rel_base = stack.pop()
        try:
            with os.scandir(current) as iterator:
                entries = sorted(list(iterator), key=lambda item: item.name)
        except OSError as exc:
            skipped.append(
                {
                    "relative_path": rel_base,
                    "reason": f"无法读取目录：{exc}",
                }
            )
            continue
        subdirs: list[tuple[str, str]] = []
        for entry in entries:
            rel = f"{rel_base}/{entry.name}" if rel_base else entry.name
            try:
                if entry.is_symlink():
                    skipped.append(
                        {"relative_path": rel, "reason": "跳过符号链接"}
                    )
                    continue
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append((entry.path, rel))
                elif entry.is_file(follow_symlinks=False):
                    found.append((rel, entry.path))
                else:
                    skipped.append(
                        {"relative_path": rel, "reason": "跳过非普通文件"}
                    )
            except OSError as exc:
                skipped.append(
                    {"relative_path": rel, "reason": f"无法访问：{exc}"}
                )
        for item in reversed(sorted(subdirs)):
            stack.append(item)
    found.sort(key=lambda item: item[0])
    return found, skipped


def _collect_snapshot(
    library: Library, game: Game, settings=None
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[tuple[dict[str, Any], str]],
    list[dict[str, Any]],
]:
    records = [p for p in library.list_save_paths(game.id) if p.enabled]
    path_entries: list[dict[str, Any]] = []
    file_entries: list[dict[str, Any]] = []
    pending: list[tuple[dict[str, Any], str]] = []
    skipped_paths: list[dict[str, Any]] = []

    for index, record in enumerate(records):
        entry: dict[str, Any] = {
            "index": index,
            "save_path_id": record.id,
            "label": record.label,
            "path_type": record.path_type,
            "raw_path": record.raw_path,
            "resolved_path": "",
            "kind": "",
            "exists": False,
            "readable": False,
            "file_count": 0,
            "skip_reason": "",
            "skipped": [],
        }
        path_entries.append(entry)
        try:
            resolved = resolve_save_path(
                record.raw_path,
                record.path_type,
                game,
                settings,
                stage="save_backups.create_snapshot",
            )
        except GalManagerError as exc:
            entry["skip_reason"] = exc.message
            skipped_paths.append(
                {
                    "label": record.label,
                    "path_type": record.path_type,
                    "raw_path": record.raw_path,
                    "resolved_path": "",
                    "reason": exc.message,
                }
            )
            continue
        entry["resolved_path"] = resolved
        status = check_path_status(resolved)
        entry["exists"] = status.exists
        entry["readable"] = status.readable
        if not status.ok:
            reason = status.message or f"路径不可用：{resolved}"
            entry["skip_reason"] = reason
            skipped_paths.append(
                {
                    "label": record.label,
                    "path_type": record.path_type,
                    "raw_path": record.raw_path,
                    "resolved_path": resolved,
                    "reason": reason,
                }
            )
            continue

        if status.is_file:
            entry["kind"] = "file"
            try:
                size, digest = _hash_file(resolved)
            except OSError as exc:
                reason = f"无法读取文件：{exc}"
                entry["skip_reason"] = reason
                entry["skipped"].append({"relative_path": "", "reason": reason})
                skipped_paths.append(
                    {
                        "label": record.label,
                        "path_type": record.path_type,
                        "raw_path": record.raw_path,
                        "resolved_path": resolved,
                        "reason": reason,
                    }
                )
                continue
            file_entry = {
                "path_index": index,
                "relative_path": "",
                "original_path": resolved,
                "member": f"{PAYLOAD_PREFIX}/{index}",
                "size": size,
                "sha256": digest,
            }
            file_entries.append(file_entry)
            pending.append((file_entry, resolved))
            entry["file_count"] = 1
            continue

        if status.is_dir:
            entry["kind"] = "dir"
            found, skipped = _collect_directory_files(resolved)
            entry["skipped"] = skipped
            for rel, abs_path in found:
                try:
                    size, digest = _hash_file(abs_path)
                except OSError as exc:
                    entry["skipped"].append(
                        {
                            "relative_path": rel,
                            "reason": f"无法读取文件：{exc}",
                        }
                    )
                    continue
                file_entry = {
                    "path_index": index,
                    "relative_path": rel,
                    "original_path": abs_path,
                    "member": f"{PAYLOAD_PREFIX}/{index}/{rel}",
                    "size": size,
                    "sha256": digest,
                }
                file_entries.append(file_entry)
                pending.append((file_entry, abs_path))
                entry["file_count"] += 1
    return path_entries, file_entries, pending, skipped_paths


def _content_hash(file_entries: list[dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for item in sorted(
        file_entries, key=lambda item: (item["original_path"], item["relative_path"])
    ):
        digest.update(
            (
                f"{item['original_path']}\0{item['relative_path']}\0"
                f"{item['size']}\0{item['sha256']}\n"
            ).encode("utf-8")
        )
    return digest.hexdigest()


def _is_unsafe_member_name(name: str) -> bool:
    if not isinstance(name, str) or not name or "\x00" in name:
        return True
    if name.startswith(("/", "\\")):
        return True
    if _DRIVE_RE.match(name):
        return True
    normalized = name.replace("\\", "/")
    for part in normalized.split("/"):
        if part == "..":
            return True
    return False


def _normalize_relative_path(raw: Any, *, allow_empty: bool) -> str:
    if not isinstance(raw, str) or "\x00" in raw:
        raise _unsafe_archive("快照 manifest 包含非法相对路径", {"relative_path": raw})
    if raw == "":
        if allow_empty:
            return ""
        raise _unsafe_archive("快照 manifest 缺少相对路径", {"relative_path": raw})
    if raw.startswith(("/", "\\")) or _DRIVE_RE.match(raw):
        raise _unsafe_archive(
            f"快照 manifest 包含绝对路径：{raw}", {"relative_path": raw}
        )
    parts: list[str] = []
    for part in raw.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise _unsafe_archive(
                f"快照 manifest 包含路径穿越：{raw}", {"relative_path": raw}
            )
        parts.append(part)
    if not parts and not allow_empty:
        raise _unsafe_archive(
            "快照 manifest 包含空相对路径", {"relative_path": raw}
        )
    return "/".join(parts)


def _unsafe_archive(message: str, details: dict[str, Any] | None = None) -> GalManagerError:
    return make_error(
        ERR_SAVE_ARCHIVE_UNSAFE,
        message,
        stage="save_backups.validate_snapshot",
        details=details,
    )


def _corrupt_snapshot(
    message: str, details: dict[str, Any] | None = None
) -> GalManagerError:
    return make_error(
        ERR_SAVE_SNAPSHOT_MISSING,
        message,
        stage="save_backups.validate_snapshot",
        details=details,
    )


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _validate_snapshot(
    record: SaveSnapshot,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate the archive and manifest, returning (manifest, restore plan).

    Raises GM-SAVE-0006 for missing/corrupt snapshots and GM-SAVE-0007 for
    unsafe archive contents (path traversal, absolute names, symlinks).
    """
    path = record.file_path
    details = {"snapshot_id": record.id, "file_path": path}
    if not path or not os.path.isfile(path):
        raise make_error(
            ERR_SAVE_SNAPSHOT_MISSING,
            f"快照文件不存在或已被删除：{path or '(空路径)'}",
            stage="save_backups.validate_snapshot",
            details=details,
        )
    try:
        with zipfile.ZipFile(path, "r") as archive:
            names: set[str] = set()
            for info in archive.infolist():
                name = info.filename
                if _is_unsafe_member_name(name):
                    raise _unsafe_archive(
                        f"快照 zip 包含不安全路径：{name}",
                        {**details, "member": name},
                    )
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode and stat.S_ISLNK(mode):
                    raise _unsafe_archive(
                        f"快照 zip 包含符号链接成员：{name}",
                        {**details, "member": name},
                    )
                if name in names:
                    raise _corrupt_snapshot(
                        f"快照 zip 包含重复成员：{name}",
                        {**details, "member": name},
                    )
                names.add(name)
            if MANIFEST_NAME not in names:
                raise _corrupt_snapshot(
                    "快照缺少 manifest.json，文件可能已损坏", details
                )
            manifest_info = archive.getinfo(MANIFEST_NAME)
            if manifest_info.file_size > MANIFEST_MAX_BYTES:
                raise _corrupt_snapshot(
                    "快照 manifest.json 过大，文件可能已损坏", details
                )
            try:
                manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
            except (
                OSError,
                KeyError,
                UnicodeDecodeError,
                ValueError,
                zipfile.BadZipFile,
            ) as exc:
                raise _corrupt_snapshot(
                    f"快照 manifest.json 无法读取或格式错误：{exc}", details
                ) from exc
    except zipfile.BadZipFile as exc:
        raise _corrupt_snapshot(
            f"快照 zip 文件损坏或无法读取：{path}", details
        ) from exc
    except OSError as exc:
        raise _corrupt_snapshot(f"无法读取快照文件：{exc}", details) from exc

    if not isinstance(manifest, dict):
        raise _corrupt_snapshot("快照 manifest 格式错误：根节点应为对象", details)
    version = manifest.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != MANIFEST_VERSION:
        raise _corrupt_snapshot(
            f"不支持的快照 manifest 版本：{version!r}", details
        )
    paths_raw = manifest.get("paths")
    files_raw = manifest.get("files")
    if not isinstance(paths_raw, list) or not isinstance(files_raw, list):
        raise _corrupt_snapshot("快照 manifest 缺少 paths/files 列表", details)

    paths_by_index: dict[int, dict[str, Any]] = {}
    for item in paths_raw:
        if not isinstance(item, dict):
            raise _corrupt_snapshot("快照 manifest 路径条目格式错误", details)
        idx = item.get("index")
        if not isinstance(idx, int) or isinstance(idx, bool) or idx in paths_by_index:
            raise _corrupt_snapshot(
                f"快照 manifest 路径索引无效或重复：{idx!r}", details
            )
        kind = item.get("kind")
        if kind not in ("dir", "file", ""):
            raise _corrupt_snapshot(
                f"快照 manifest 路径类型无效：{kind!r}", details
            )
        resolved = item.get("resolved_path")
        if not isinstance(resolved, str) or not resolved or not os.path.isabs(resolved):
            # Skipped entries (path failed to resolve at creation time) have no
            # usable mapping and must not be referenced by any file entry.
            if kind in ("", None) and str(item.get("skip_reason") or "").strip():
                paths_by_index[idx] = item
                continue
            raise _corrupt_snapshot(
                f"快照 manifest 路径映射无效：{resolved!r}", details
            )
        paths_by_index[idx] = item

    used_members: set[str] = set()
    targets: set[str] = set()
    hash_parts: list[str] = []
    plan: list[dict[str, Any]] = []
    for item in files_raw:
        if not isinstance(item, dict):
            raise _corrupt_snapshot("快照 manifest 文件条目格式错误", details)
        idx = item.get("path_index")
        if not isinstance(idx, int) or idx not in paths_by_index:
            raise _corrupt_snapshot(
                f"快照 manifest 文件引用了不存在的路径索引：{idx!r}", details
            )
        path_entry = paths_by_index[idx]
        kind = path_entry.get("kind")
        if kind not in ("dir", "file"):
            raise _corrupt_snapshot(
                "快照 manifest 文件引用了未成功备份的路径", details
            )
        rel = _normalize_relative_path(
            item.get("relative_path", ""), allow_empty=(kind == "file")
        )
        member = item.get("member")
        if not isinstance(member, str) or not member or member not in names:
            raise _corrupt_snapshot(
                f"快照缺少文件成员：{member!r}", {**details, "member": member}
            )
        if member == MANIFEST_NAME or member in used_members:
            raise _corrupt_snapshot(
                f"快照文件成员无效或重复：{member}", {**details, "member": member}
            )
        used_members.add(member)
        size = item.get("size")
        sha = item.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise _corrupt_snapshot("快照 manifest 文件大小无效", details)
        if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            raise _corrupt_snapshot("快照 manifest 文件哈希无效", details)
        root = os.path.normpath(path_entry["resolved_path"])
        if kind == "file":
            if rel:
                raise _unsafe_archive(
                    "单文件快照的相对路径必须为空", {"relative_path": rel}
                )
            target = root
        else:
            if not rel:
                raise _corrupt_snapshot("目录快照文件缺少相对路径", details)
            target = os.path.normpath(os.path.join(root, rel))
            if not _is_within(target, root):
                raise _unsafe_archive(
                    f"快照文件路径超出目标目录：{rel}",
                    {**details, "relative_path": rel},
                )
        if target in targets:
            raise _corrupt_snapshot(
                f"快照包含重复目标文件：{target}", details
            )
        targets.add(target)
        original = item.get("original_path")
        if not isinstance(original, str) or not original:
            original = target
        hash_parts.append(f"{original}\0{rel}\0{size}\0{sha.lower()}\n")
        plan.append(
            {
                "target": target,
                "root": root,
                "member": member,
                "size": size,
                "sha256": sha.lower(),
                "relative_path": rel,
                "kind": kind,
            }
        )

    declared_hash = manifest.get("content_hash")
    expected_hash = hashlib.sha256(
        "".join(sorted(hash_parts)).encode("utf-8")
    ).hexdigest()
    if declared_hash and declared_hash != expected_hash:
        raise _corrupt_snapshot(
            "快照内容哈希校验失败，文件可能已损坏",
            {**details, "declared": declared_hash, "computed": expected_hash},
        )
    return manifest, plan


# ----------------------------------------------------------------------
# creation
# ----------------------------------------------------------------------
def create_snapshot(
    library: Library,
    game: Game | int,
    trigger_type: str = TRIGGER_MANUAL,
    *,
    settings=None,
    note: str = "",
    dedupe: bool = True,
    prune: bool = True,
    backup_dir: str | Path | None = None,
    created_at: int | None = None,
) -> SnapshotCreateResult:
    """Create a zip snapshot of all enabled save paths for ``game``.

    Missing/unreadable paths are skipped and recorded in the manifest instead
    of aborting the whole backup. When the collected content hash matches the
    latest stored snapshot (and its zip still exists) no duplicate archive is
    written and the existing snapshot is returned with ``duplicate=True``.
    """
    stage = "save_backups.create_snapshot"
    trigger = str(trigger_type or "").strip()
    if trigger not in VALID_TRIGGERS:
        raise make_error(
            ERR_SAVE_SNAPSHOT_CREATE,
            f"不支持的快照触发类型：{trigger_type!r}",
            stage=stage,
            details={"trigger_type": trigger_type},
        )
    stored_game = _require_game(library, game)
    path_entries, file_entries, pending, skipped_paths = _collect_snapshot(
        library, stored_game, settings
    )
    if not path_entries:
        raise make_error(
            ERR_SAVE_SNAPSHOT_CREATE,
            "尚未配置启用的存档路径，无法创建快照",
            stage=stage,
            details={
                "game_id": stored_game.id,
                "reason": "no_paths",
                "skipped_paths": [],
            },
        )
    if not file_entries:
        reasons = "；".join(
            f"{item.get('label') or item.get('raw_path') or item.get('resolved_path')}: "
            f"{item.get('reason', '')}"
            for item in skipped_paths
        )
        if not reasons:
            reasons = "配置的存档路径为空（没有文件）"
        raise make_error(
            ERR_SAVE_SNAPSHOT_CREATE,
            f"没有可备份的存档文件：{reasons}",
            stage=stage,
            details={
                "game_id": stored_game.id,
                "reason": "no_files",
                "skipped_paths": skipped_paths,
            },
        )

    content_hash = _content_hash(file_entries)
    if dedupe:
        latest = library.latest_snapshot(stored_game.id)
        if (
            latest is not None
            and latest.content_hash == content_hash
            and latest.file_path
            and os.path.isfile(latest.file_path)
        ):
            return SnapshotCreateResult(
                snapshot=latest,
                created=False,
                duplicate=True,
                skipped_paths=skipped_paths,
            )

    timestamp = int(created_at if created_at is not None else time.time())
    destination_dir = (
        Path(backup_dir).expanduser()
        if backup_dir is not None
        else save_backups_dir(stored_game.id)
    )
    manifest = {
        "version": MANIFEST_VERSION,
        "created_at": timestamp,
        "game_id": stored_game.id,
        "trigger": trigger,
        "note": str(note or ""),
        "content_hash": content_hash,
        "paths": path_entries,
        "files": sorted(
            file_entries,
            key=lambda item: (item["original_path"], item["relative_path"]),
        ),
    }
    temp_path: str | None = None
    dest_path: str | None = None
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(timestamp))
        base = f"snapshot-{stamp}-{trigger}-{content_hash[:8]}"
        dest = destination_dir / f"{base}.zip"
        counter = 1
        while dest.exists():
            dest = destination_dir / f"{base}-{counter}.zip"
            counter += 1
        dest_path = str(dest)
        fd, temp_path = tempfile.mkstemp(
            dir=str(destination_dir), prefix=".snapshot-", suffix=".tmp"
        )
        os.close(fd)
        with zipfile.ZipFile(
            temp_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2),
            )
            for item, source in pending:
                archive.write(source, arcname=item["member"])
        os.replace(temp_path, dest_path)
        temp_path = None
        size_bytes = os.path.getsize(dest_path)
        try:
            snapshot_id = library.add_snapshot(
                stored_game.id,
                dest_path,
                trigger,
                timestamp,
                size_bytes,
                len(file_entries),
                content_hash,
                str(note or ""),
            )
        except sqlite3.Error as exc:
            _unlink_quiet(dest_path)
            raise make_error(
                ERR_SAVE_SNAPSHOT_CREATE,
                f"保存快照记录失败：{exc}",
                stage=stage,
                details={"game_id": stored_game.id, "file_path": dest_path},
            ) from exc
        except Exception:
            _unlink_quiet(dest_path)
            raise
    except GalManagerError:
        if temp_path:
            _unlink_quiet(temp_path)
        raise
    except OSError as exc:
        if temp_path:
            _unlink_quiet(temp_path)
        raise make_error(
            ERR_SAVE_SNAPSHOT_CREATE,
            f"创建存档快照失败：{exc}",
            stage=stage,
            details={
                "game_id": stored_game.id,
                "backup_dir": str(destination_dir),
            },
        ) from exc

    record = library.get_snapshot(snapshot_id)
    if record is None:  # pragma: no cover - defensive
        raise make_error(
            ERR_SAVE_SNAPSHOT_CREATE,
            "创建快照后无法读取记录",
            stage=stage,
            details={"game_id": stored_game.id, "snapshot_id": snapshot_id},
        )
    if prune:
        prune_snapshots(library, stored_game.id, keep=SNAPSHOT_KEEP)
    return SnapshotCreateResult(
        snapshot=record,
        created=True,
        duplicate=False,
        skipped_paths=skipped_paths,
    )


# ----------------------------------------------------------------------
# listing / deletion / retention
# ----------------------------------------------------------------------
def list_snapshots(library: Library, game_id: int) -> list[SaveSnapshot]:
    """List snapshots newest first (created_at DESC, id DESC)."""
    return library.list_snapshots(int(game_id))


def get_snapshot(library: Library, snapshot_id: int) -> SaveSnapshot | None:
    return library.get_snapshot(int(snapshot_id))


def snapshot_file_available(snapshot: SaveSnapshot) -> bool:
    return bool(snapshot.file_path) and os.path.isfile(snapshot.file_path)


def _unlink_quiet(path: str | Path | None) -> None:
    if not path:
        return
    try:
        os.unlink(str(path))
    except OSError:
        pass


def delete_snapshot(library: Library, snapshot_id: int) -> bool:
    """Delete one snapshot record and its zip file."""
    stage = "save_backups.delete_snapshot"
    record = library.get_snapshot(int(snapshot_id))
    if record is None:
        raise make_error(
            ERR_SAVE_SNAPSHOT_MISSING,
            f"快照不存在：{snapshot_id}",
            stage=stage,
            details={"snapshot_id": snapshot_id},
        )
    if record.file_path and os.path.lexists(record.file_path):
        try:
            os.unlink(record.file_path)
        except OSError as exc:
            raise make_error(
                ERR_SYS_UNEXPECTED,
                f"删除快照文件失败：{record.file_path}（{exc}）",
                stage=stage,
                details={
                    "snapshot_id": record.id,
                    "file_path": record.file_path,
                },
            ) from exc
    deleted = library.delete_snapshot(record.id)
    parent = Path(record.file_path).parent if record.file_path else None
    if parent is not None and parent.is_dir():
        try:
            parent.rmdir()
        except OSError:
            pass
    return deleted


def prune_snapshots(
    library: Library,
    game_id: int,
    keep: int = SNAPSHOT_KEEP,
    *,
    protect_ids: set[int] | tuple[int, ...] = (),
) -> int:
    """Delete oldest snapshots beyond ``keep``; returns number removed."""
    limit = max(0, int(keep))
    protected = {int(item) for item in protect_ids}
    records = library.list_snapshots(int(game_id))
    removed = 0
    kept = 0
    for record in records:
        if kept < limit or record.id in protected:
            kept += 1
            continue
        _unlink_quiet(record.file_path)
        if library.delete_snapshot(record.id):
            removed += 1
    # Try to clean empty per-game directory.
    if records:
        parents = {Path(item.file_path).parent for item in records if item.file_path}
        for parent in parents:
            if parent.is_dir():
                try:
                    parent.rmdir()
                except OSError:
                    pass
    return removed


def cleanup_game_snapshots(library: Library, game_id: int) -> int:
    """Remove all snapshot records and zip files belonging to one game."""
    records = library.list_snapshots(int(game_id))
    parents: set[Path] = set()
    for record in records:
        if record.file_path:
            parents.add(Path(record.file_path).parent)
        _unlink_quiet(record.file_path)
        library.delete_snapshot(record.id)
    for parent in parents:
        if not parent.is_dir():
            continue
        if parent.parent.name == "save_backups":
            shutil.rmtree(parent, ignore_errors=True)
        else:
            try:
                parent.rmdir()
            except OSError:
                pass
    return len(records)


# ----------------------------------------------------------------------
# restore
# ----------------------------------------------------------------------
def _restore_unsafe(message: str, details: dict[str, Any] | None = None) -> GalManagerError:
    return make_error(
        ERR_SAVE_ARCHIVE_UNSAFE,
        message,
        stage="save_backups.restore_snapshot",
        details=details,
    )


def _validate_restore_target(item: dict[str, Any]) -> None:
    """Reject targets that escape the mapped root via symlinks or path shape."""
    target = item["target"]
    root = os.path.normpath(item["root"])
    kind = item["kind"]
    rel = str(item.get("relative_path") or "")
    details = {
        "target": target,
        "root": root,
        "relative_path": rel,
    }
    if kind == "dir":
        if not _is_within(os.path.normpath(target), root):
            raise _restore_unsafe(
                f"恢复目标路径超出存档目录：{target}", details
            )
        root_real = os.path.realpath(root)
        current = root
        for part in [part for part in rel.split("/") if part][:-1]:
            current = os.path.join(current, part)
            if os.path.islink(current):
                raise _restore_unsafe(
                    f"恢复目标路径包含符号链接，已拒绝：{current}", details
                )
            if os.path.lexists(current) and not os.path.isdir(current):
                raise make_error(
                    ERR_SAVE_RESTORE,
                    f"恢复目标父路径不是目录，无法写入：{current}",
                    stage="save_backups.restore_snapshot",
                    details=details,
                )
        parent = os.path.dirname(target) or "."
        if os.path.isdir(target) and not os.path.islink(target):
            raise make_error(
                ERR_SAVE_RESTORE,
                f"恢复目标路径是目录，无法写入文件：{target}",
                stage="save_backups.restore_snapshot",
                details=details,
            )
        parent_real = os.path.realpath(parent)
        if not _is_within(parent_real, root_real):
            raise _restore_unsafe(
                f"恢复目标父目录经符号链接指向存档目录之外：{parent}",
                details,
            )
        if os.path.islink(target):
            target_real = os.path.realpath(target)
            if not _is_within(target_real, root_real):
                raise _restore_unsafe(
                    f"恢复目标文件符号链接指向存档目录之外：{target}",
                    details,
                )
        return

    # Single file: root is the target file itself.
    if os.path.isdir(target) and not os.path.islink(target):
        raise make_error(
            ERR_SAVE_RESTORE,
            f"恢复目标路径是目录，无法写入文件：{target}",
            stage="save_backups.restore_snapshot",
            details=details,
        )
    if os.path.islink(target):
        raise _restore_unsafe(
            f"恢复目标文件是符号链接，已拒绝写入：{target}",
            details,
        )


def _extract_member(
    archive: zipfile.ZipFile,
    plan_item: dict[str, Any],
) -> str | None:
    _validate_restore_target(plan_item)
    target = plan_item["target"]
    parent = os.path.dirname(target) or "."
    os.makedirs(parent, exist_ok=True)
    # Re-check after creating parents so a symlink swapped in is not followed.
    _validate_restore_target(plan_item)
    fd, temp_path = tempfile.mkstemp(
        dir=parent, prefix=".gm-restore-", suffix=".tmp"
    )
    try:
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(fd, "wb") as out:
            with archive.open(plan_item["member"], "r") as source:
                while True:
                    chunk = source.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
            out.flush()
            try:
                os.fsync(out.fileno())
            except OSError:
                pass
        if total != plan_item["size"] or digest.hexdigest() != plan_item["sha256"]:
            raise _corrupt_snapshot(
                f"快照文件校验失败：{plan_item['member']}",
                {
                    "member": plan_item["member"],
                    "expected_size": plan_item["size"],
                    "actual_size": total,
                },
            )
        os.replace(temp_path, target)
        return target
    except BaseException:
        _unlink_quiet(temp_path)
        raise


def _backup_existing_target(target: str, backup_dir: str, index: int) -> Any:
    if not os.path.lexists(target):
        return None
    if os.path.islink(target):
        return ("link", os.readlink(target))
    backup_path = os.path.join(backup_dir, f"original-{index}")
    shutil.copy2(target, backup_path)
    return backup_path


def _rollback_targets(existing: dict[str, Any], written: list[str]) -> None:
    for target in reversed(written):
        original = existing.get(target)
        try:
            if original is None:
                if os.path.lexists(target) and not os.path.isdir(target):
                    os.unlink(target)
            elif isinstance(original, tuple) and original[0] == "link":
                if os.path.lexists(target):
                    if os.path.islink(target) or os.path.isfile(target):
                        os.unlink(target)
                    elif os.path.isdir(target):
                        shutil.rmtree(target, ignore_errors=True)
                os.symlink(original[1], target)
            else:
                shutil.copy2(original, target)
        except OSError:
            pass


def restore_snapshot(
    library: Library,
    snapshot_id: int,
    *,
    settings=None,
    create_pre_restore: bool = True,
    prune: bool = True,
) -> RestoreResult:
    """Restore a snapshot back to its original path mapping.

    A ``pre_restore`` snapshot of the current save state is written first when
    current save paths contain files. Directory snapshots merge/overwrite only
    files present in the snapshot (unrelated files are kept); single-file
    snapshots overwrite the mapped file. Existing targets are backed up to a
    temporary directory and rolled back if any write fails.
    """
    stage = "save_backups.restore_snapshot"
    record = library.get_snapshot(int(snapshot_id))
    if record is None:
        raise make_error(
            ERR_SAVE_SNAPSHOT_MISSING,
            f"快照不存在：{snapshot_id}",
            stage=stage,
            details={"snapshot_id": snapshot_id},
        )
    game = library.get_game(record.game_id)
    if game is None:
        raise make_error(
            ERR_SAVE_SNAPSHOT_MISSING,
            f"快照对应的游戏不存在：{record.game_id}",
            stage=stage,
            details={"snapshot_id": record.id, "game_id": record.game_id},
        )
    manifest, plan = _validate_snapshot(record)
    for item in plan:
        if item.get("root"):
            _validate_restore_target(item)
            continue
        target = item["target"]
        if os.path.isdir(target) and not os.path.islink(target):
            raise make_error(
                ERR_SAVE_RESTORE,
                f"恢复目标路径是目录，无法写入文件：{target}",
                stage=stage,
                details={"snapshot_id": record.id, "target": target},
            )

    pre_restore_snapshot: SaveSnapshot | None = None
    if create_pre_restore:
        try:
            created = create_snapshot(
                library,
                game,
                TRIGGER_PRE_RESTORE,
                settings=settings,
                note=f"恢复快照 #{record.id} 前的自动备份",
                dedupe=False,
                prune=False,
            )
            pre_restore_snapshot = created.snapshot
        except GalManagerError as exc:
            reason = exc.details.get("reason")
            if exc.error_code == ERR_SAVE_SNAPSHOT_CREATE and reason in (
                "no_paths",
                "no_files",
            ):
                pre_restore_snapshot = None
            else:
                raise make_error(
                    ERR_SAVE_RESTORE,
                    f"恢复前创建当前状态快照失败：{exc.message}",
                    stage=stage,
                    details={
                        "snapshot_id": record.id,
                        "pre_restore_error": exc.to_dict(),
                    },
                ) from exc

    backup_tmp = tempfile.mkdtemp(prefix="gm-restore-")
    existing: dict[str, Any] = {}
    written: list[str] = []
    restored_files: list[str] = []
    try:
        try:
            for index, item in enumerate(plan):
                existing[item["target"]] = _backup_existing_target(
                    item["target"], backup_tmp, index
                )
        except OSError as exc:
            raise make_error(
                ERR_SAVE_RESTORE,
                f"备份当前存档文件失败，已中止恢复：{exc}",
                stage=stage,
                details={"snapshot_id": record.id},
            ) from exc

        try:
            with zipfile.ZipFile(record.file_path, "r") as archive:
                for item in plan:
                    target = _extract_member(archive, item)
                    if target is not None:
                        written.append(target)
                        restored_files.append(target)
        except GalManagerError:
            _rollback_targets(existing, written)
            raise
        except zipfile.BadZipFile as exc:
            _rollback_targets(existing, written)
            raise make_error(
                ERR_SAVE_SNAPSHOT_MISSING,
                f"恢复失败：快照 zip 文件损坏（{exc}）",
                stage=stage,
                details={"snapshot_id": record.id},
            ) from exc
        except (OSError, KeyError, RuntimeError, ValueError) as exc:
            _rollback_targets(existing, written)
            raise make_error(
                ERR_SAVE_RESTORE,
                f"恢复快照失败（已回滚到操作前状态）：{exc}",
                stage=stage,
                details={"snapshot_id": record.id},
            ) from exc
    finally:
        shutil.rmtree(backup_tmp, ignore_errors=True)

    if pre_restore_snapshot is not None and prune:
        prune_snapshots(
            library,
            record.game_id,
            keep=SNAPSHOT_KEEP,
            protect_ids={record.id, pre_restore_snapshot.id},
        )
    return RestoreResult(
        snapshot=record,
        restored_files=restored_files,
        pre_restore_snapshot=pre_restore_snapshot,
        skipped_paths=[],
    )


# ----------------------------------------------------------------------
# automatic backup entry points
# ----------------------------------------------------------------------
def _auto_backup(
    library: Library,
    game: Game | int,
    settings=None,
    *,
    note: str,
) -> SnapshotCreateResult | None:
    stored_game = _require_game(library, game)
    if not auto_backup_enabled(library, stored_game.id):
        return None
    enabled = [p for p in library.list_save_paths(stored_game.id) if p.enabled]
    if not enabled:
        return None
    return create_snapshot(
        library,
        stored_game,
        TRIGGER_AUTO,
        settings=settings,
        note=note,
    )


def auto_backup_before_launch(
    library: Library, game: Game | int, settings=None
) -> SnapshotCreateResult | None:
    """Create an auto snapshot before launching (None when disabled/unconfigured)."""
    return _auto_backup(
        library, game, settings, note="启动游戏前自动备份"
    )


def auto_backup_after_play(
    library: Library, game: Game | int, settings=None
) -> SnapshotCreateResult | None:
    """Create an auto snapshot after the game exits (deduped by content hash)."""
    return _auto_backup(
        library, game, settings, note="游戏结束后自动备份"
    )
