"""Save path resolution, per-game configuration and candidate discovery.

This module is intentionally free of GTK imports so it can be unit tested
headlessly and reused by background workers.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_WINE_PREFIX
from .db import Library
from .errors import (
    ERR_SAVE_DUPLICATE_PATH,
    ERR_SAVE_INVALID_PATH,
    ERR_SAVE_PATH_UNAVAILABLE,
    ERR_SYS_UNEXPECTED,
    GalManagerError,
    make_error,
)
from .models import Game, SavePath

PATH_TYPE_LINUX = "linux"
PATH_TYPE_WINE = "wine"
PATH_TYPE_RELATIVE = "relative"
VALID_PATH_TYPES: tuple[str, ...] = (
    PATH_TYPE_LINUX,
    PATH_TYPE_WINE,
    PATH_TYPE_RELATIVE,
)

# Candidate discovery bounds. Directories above these limits are considered
# obviously huge and are never suggested as save locations.
CANDIDATE_MAX_TOP_ENTRIES = 200
CANDIDATE_MAX_TOTAL_ENTRIES = 2000

_SAVE_DIR_PATTERN = re.compile(
    r"^(?:save|saves|savedata|save[_\-\s]?data|userdata|存档)"
    r"(?:[_\-\s]*(?:data|saves?|存档|backup))?$",
    re.IGNORECASE,
)
_WINE_DRIVE_RE = re.compile(r"^([A-Za-z]):(.*)$", re.DOTALL)
_NAME_NOISE_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


@dataclass
class SavePathStatus:
    """Filesystem status of a resolved save path."""

    resolved_path: str
    exists: bool
    readable: bool
    is_file: bool = False
    is_dir: bool = False
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.exists and self.readable and (self.is_file or self.is_dir)


@dataclass
class SavePathInfo:
    """A configured save path together with its resolved path and status."""

    save_path: SavePath
    resolved_path: str
    status: SavePathStatus

    @property
    def id(self) -> int:
        return self.save_path.id

    @property
    def game_id(self) -> int:
        return self.save_path.game_id

    @property
    def label(self) -> str:
        return self.save_path.label

    @property
    def path_type(self) -> str:
        return self.save_path.path_type

    @property
    def raw_path(self) -> str:
        return self.save_path.raw_path

    @property
    def enabled(self) -> bool:
        return self.save_path.enabled


@dataclass
class SaveCandidate:
    """A discovered save location candidate; never persisted automatically."""

    label: str
    path_type: str
    raw_path: str
    resolved_path: str
    source: str = "game"
    exists: bool = True


# ----------------------------------------------------------------------
# validation and resolution
# ----------------------------------------------------------------------
def normalize_path_type(value: str, *, stage: str = "save_paths.resolve_path") -> str:
    text = str(value or "").strip().lower()
    if text not in VALID_PATH_TYPES:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"不支持的存档路径类型：{value!r}（应为 linux / wine / relative）",
            stage=stage,
            details={"path_type": value},
        )
    return text


def resolve_wine_prefix(game: Game, settings=None) -> Path:
    """Resolve the Wine prefix: game.wine_prefix -> default_prefix -> ~/.wine."""
    raw = str(getattr(game, "wine_prefix", "") or "").strip()
    if not raw and settings is not None:
        raw = str(settings.get("default_prefix", "") or "").strip()
    if not raw:
        raw = DEFAULT_WINE_PREFIX
    expanded = os.path.expanduser(raw)
    return Path(os.path.abspath(expanded))


def _relative_base(game: Game, *, stage: str) -> Path:
    """Base directory for relative save paths.

    ``work_dir`` wins when configured because it is the process working
    directory used by the launcher; otherwise the directory containing the
    game executable is used.
    """
    work_dir = str(getattr(game, "work_dir", "") or "").strip()
    exe_path = str(getattr(game, "exe_path", "") or "").strip()
    if work_dir:
        raw = os.path.expanduser(work_dir)
    elif exe_path:
        raw = os.path.dirname(os.path.expanduser(exe_path))
    else:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            "无法解析相对存档路径：游戏未设置工作目录或可执行文件路径",
            stage=stage,
        )
    if not raw:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"无法解析相对存档路径：游戏可执行文件路径没有目录：{exe_path}",
            stage=stage,
            details={"exe_path": exe_path},
        )
    return Path(os.path.abspath(raw))


def _parse_wine_path(raw: str, *, stage: str) -> tuple[str, list[str]]:
    text = str(raw).strip().replace("/", "\\")
    match = _WINE_DRIVE_RE.match(text)
    if not match:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"Wine 路径格式无效：{raw!r}（应类似 C:\\Users\\user\\Saved Games）",
            stage=stage,
            details={"raw_path": raw},
        )
    drive = match.group(1).lower()
    rest = match.group(2)
    if rest and not rest.startswith("\\"):
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"Wine 路径必须是盘符绝对路径：{raw!r}",
            stage=stage,
            details={"raw_path": raw},
        )
    parts = [part for part in rest.split("\\") if part not in ("", ".")]
    return drive, parts


def resolve_save_path(
    raw_path: str,
    path_type: str,
    game: Game,
    settings=None,
    *,
    stage: str = "save_paths.resolve_path",
) -> str:
    """Resolve a configured save path to an absolute Linux filesystem path.

    - ``linux``: absolute path (``~`` expanded), directory or single file.
    - ``wine``: ``C:\\...`` maps to ``<prefix>/drive_c/...``; other drives map
      through ``<prefix>/dosdevices/<letter>:`` (following the symlink when it
      exists). The prefix falls back ``game.wine_prefix`` -> setting
      ``default_prefix`` -> ``~/.wine``.
    - ``relative``: relative to ``game.work_dir`` when set, otherwise to the
      directory containing ``game.exe_path``.

    The returned path is normalized but is not required to exist.
    """
    ptype = normalize_path_type(path_type, stage=stage)
    raw = str(raw_path or "").strip()
    if not raw:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            "存档路径不能为空",
            stage=stage,
            details={"path_type": ptype},
        )

    if ptype == PATH_TYPE_LINUX:
        expanded = os.path.expanduser(raw)
        if not os.path.isabs(expanded):
            raise make_error(
                ERR_SAVE_INVALID_PATH,
                f"Linux 存档路径必须是绝对路径：{raw}",
                stage=stage,
                details={"raw_path": raw, "path_type": ptype},
            )
        return os.path.normpath(expanded)

    if ptype == PATH_TYPE_WINE:
        prefix = resolve_wine_prefix(game, settings)
        drive, parts = _parse_wine_path(raw, stage=stage)
        if drive == "c":
            base = prefix / "drive_c"
        else:
            dosdev = prefix / "dosdevices" / f"{drive}:"
            if os.path.islink(dosdev) or os.path.exists(dosdev):
                base = Path(os.path.realpath(dosdev))
            else:
                base = dosdev
        joined = os.path.join(str(base), *parts) if parts else str(base)
        return os.path.normpath(joined)

    # relative
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"相对存档路径不能是绝对路径：{raw}",
            stage=stage,
            details={"raw_path": raw, "path_type": ptype},
        )
    base = _relative_base(game, stage=stage)
    return os.path.normpath(os.path.join(str(base), expanded.replace("\\", "/")))


def check_path_status(resolved_path: str | Path) -> SavePathStatus:
    """Inspect existence and readability without raising on bad paths."""
    resolved = os.path.normpath(os.path.expanduser(str(resolved_path)))
    try:
        exists = os.path.exists(resolved)
    except OSError:
        exists = False
    if not exists:
        return SavePathStatus(
            resolved_path=resolved,
            exists=False,
            readable=False,
            message=f"路径不存在：{resolved}",
        )
    is_file = os.path.isfile(resolved)
    is_dir = os.path.isdir(resolved)
    if not (is_file or is_dir):
        return SavePathStatus(
            resolved_path=resolved,
            exists=True,
            readable=False,
            message=f"路径不是普通文件或目录：{resolved}",
        )
    readable = os.access(resolved, os.R_OK)
    if not readable:
        return SavePathStatus(
            resolved_path=resolved,
            exists=True,
            readable=False,
            is_file=is_file,
            is_dir=is_dir,
            message=f"路径不可读：{resolved}",
        )
    kind = "目录" if is_dir else "文件"
    return SavePathStatus(
        resolved_path=resolved,
        exists=True,
        readable=True,
        is_file=is_file,
        is_dir=is_dir,
        message=f"可用（{kind}）",
    )


def require_readable_path(
    resolved_path: str | Path, *, stage: str = "save_paths.check_path"
) -> SavePathStatus:
    """Return path status or raise GM-SAVE-0003 with a readable reason."""
    status = check_path_status(resolved_path)
    if not status.ok:
        raise make_error(
            ERR_SAVE_PATH_UNAVAILABLE,
            status.message or f"存档路径不存在或不可读：{status.resolved_path}",
            stage=stage,
            details={
                "resolved_path": status.resolved_path,
                "exists": status.exists,
                "readable": status.readable,
            },
        )
    return status


def _path_identity(resolved: str) -> str:
    """Comparison key for duplicate detection inside one game."""
    normalized = os.path.normpath(resolved)
    try:
        if os.path.exists(normalized):
            return os.path.normpath(os.path.realpath(normalized))
    except OSError:
        pass
    return normalized


# ----------------------------------------------------------------------
# CRUD helpers
# ----------------------------------------------------------------------
def _require_game(library: Library, game: Game | int) -> Game:
    if isinstance(game, Game):
        if not game.id:
            raise make_error(
                ERR_SAVE_INVALID_PATH,
                "游戏尚未保存，无法配置存档路径",
                stage="save_paths.game",
            )
        if library.get_game(game.id) is None:
            raise make_error(
                ERR_SAVE_INVALID_PATH,
                f"游戏不存在：{game.id}",
                stage="save_paths.game",
                details={"game_id": game.id},
            )
        return game
    stored = library.get_game(int(game))
    if stored is None:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"游戏不存在：{game}",
            stage="save_paths.game",
            details={"game_id": game},
        )
    return stored


def _assert_unique_path(
    library: Library,
    game: Game,
    resolved: str,
    *,
    exclude_id: int | None,
    settings=None,
    stage: str,
) -> None:
    identity = _path_identity(resolved)
    for existing in library.list_save_paths(game.id):
        if exclude_id is not None and existing.id == exclude_id:
            continue
        try:
            other = resolve_save_path(
                existing.raw_path,
                existing.path_type,
                game,
                settings,
                stage=stage,
            )
        except GalManagerError:
            continue
        if _path_identity(other) == identity:
            raise make_error(
                ERR_SAVE_DUPLICATE_PATH,
                f"该存档路径已存在（解析后路径重复）：{resolved}",
                stage=stage,
                details={
                    "resolved_path": resolved,
                    "existing_id": existing.id,
                    "existing_resolved_path": other,
                    "existing_raw_path": existing.raw_path,
                },
            )


def list_paths(library: Library, game: Game | int, settings=None) -> list[SavePathInfo]:
    """List configured paths with resolved path and filesystem status."""
    stored_game = _require_game(library, game)
    infos: list[SavePathInfo] = []
    for record in library.list_save_paths(stored_game.id):
        try:
            resolved = resolve_save_path(
                record.raw_path,
                record.path_type,
                stored_game,
                settings,
                stage="save_paths.list_paths",
            )
            status = check_path_status(resolved)
        except GalManagerError as exc:
            resolved = ""
            status = SavePathStatus(
                resolved_path="",
                exists=False,
                readable=False,
                message=f"路径配置无效：{exc.message}",
            )
        infos.append(SavePathInfo(save_path=record, resolved_path=resolved, status=status))
    return infos


def add_path(
    library: Library,
    game: Game | int,
    label: str = "",
    path_type: str = PATH_TYPE_LINUX,
    raw_path: str = "",
    enabled: bool = True,
    settings=None,
) -> SavePath:
    """Validate, deduplicate and persist a new save path for one game."""
    stage = "save_paths.add_path"
    stored_game = _require_game(library, game)
    ptype = normalize_path_type(path_type, stage=stage)
    raw = str(raw_path or "").strip()
    resolved = resolve_save_path(raw, ptype, stored_game, settings, stage=stage)
    _assert_unique_path(
        library,
        stored_game,
        resolved,
        exclude_id=None,
        settings=settings,
        stage=stage,
    )
    clean_label = str(label or "").strip() or "存档"
    try:
        path_id = library.add_save_path(
            stored_game.id, clean_label, ptype, raw, bool(enabled)
        )
    except sqlite3.Error as exc:
        raise make_error(
            ERR_SYS_UNEXPECTED,
            f"保存存档路径失败：{exc}",
            stage=stage,
            details={"game_id": stored_game.id, "raw_path": raw},
        ) from exc
    record = library.get_save_path(path_id)
    if record is None:  # pragma: no cover - defensive
        raise make_error(
            ERR_SYS_UNEXPECTED,
            "保存存档路径后无法读取记录",
            stage=stage,
            details={"game_id": stored_game.id, "path_id": path_id},
        )
    return record


def update_path(
    library: Library,
    game: Game | int,
    path_id: int,
    *,
    label: str | None = None,
    path_type: str | None = None,
    raw_path: str | None = None,
    enabled: bool | None = None,
    settings=None,
) -> SavePath:
    """Update fields of a configured path, rejecting resolved duplicates."""
    stage = "save_paths.update_path"
    stored_game = _require_game(library, game)
    record = library.get_save_path(int(path_id))
    if record is None or record.game_id != stored_game.id:
        raise make_error(
            ERR_SAVE_INVALID_PATH,
            f"存档路径配置不存在：{path_id}",
            stage=stage,
            details={"game_id": stored_game.id, "path_id": path_id},
        )
    new_type = (
        record.path_type
        if path_type is None
        else normalize_path_type(path_type, stage=stage)
    )
    new_raw = record.raw_path if raw_path is None else str(raw_path).strip()
    resolved = resolve_save_path(
        new_raw, new_type, stored_game, settings, stage=stage
    )
    _assert_unique_path(
        library,
        stored_game,
        resolved,
        exclude_id=record.id,
        settings=settings,
        stage=stage,
    )
    new_label = record.label if label is None else (str(label).strip() or "存档")
    new_enabled = record.enabled if enabled is None else bool(enabled)
    try:
        library.update_save_path(
            record.id,
            label=new_label,
            path_type=new_type,
            raw_path=new_raw,
            enabled=new_enabled,
        )
    except sqlite3.Error as exc:
        raise make_error(
            ERR_SYS_UNEXPECTED,
            f"更新存档路径失败：{exc}",
            stage=stage,
            details={"path_id": record.id},
        ) from exc
    updated = library.get_save_path(record.id)
    if updated is None:  # pragma: no cover - defensive
        raise make_error(
            ERR_SYS_UNEXPECTED,
            "更新存档路径后无法读取记录",
            stage=stage,
            details={"path_id": record.id},
        )
    return updated


def delete_path(library: Library, game_id: int, path_id: int) -> bool:
    """Delete a path record only when it belongs to the given game."""
    stage = "save_paths.delete_path"
    record = library.get_save_path(int(path_id))
    if record is None or record.game_id != int(game_id):
        return False
    try:
        return library.delete_save_path(int(path_id))
    except sqlite3.Error as exc:
        raise make_error(
            ERR_SYS_UNEXPECTED,
            f"删除存档路径失败：{exc}",
            stage=stage,
            details={"game_id": game_id, "path_id": path_id},
        ) from exc


def set_path_enabled(
    library: Library,
    game: Game | int,
    path_id: int,
    enabled: bool,
    settings=None,
) -> SavePath:
    return update_path(
        library, game, path_id, enabled=bool(enabled), settings=settings
    )


def auto_backup_enabled(library: Library, game_id: int) -> bool:
    """Return the persisted auto-backup toggle (default on)."""
    return library.get_auto_backup(int(game_id))


def set_auto_backup_enabled(
    library: Library, game: Game | int, enabled: bool
) -> bool:
    """Persist the per-game auto-backup toggle and return the stored value."""
    stage = "save_paths.set_auto_backup"
    stored_game = _require_game(library, game)
    try:
        library.set_auto_backup(stored_game.id, bool(enabled))
    except sqlite3.Error as exc:
        raise make_error(
            ERR_SYS_UNEXPECTED,
            f"保存自动备份开关失败：{exc}",
            stage=stage,
            details={"game_id": stored_game.id},
        ) from exc
    return bool(enabled)


# ----------------------------------------------------------------------
# candidate discovery (read-only, never writes to the database)
# ----------------------------------------------------------------------
def _is_save_dir_name(name: str) -> bool:
    return bool(_SAVE_DIR_PATTERN.fullmatch(str(name or "").strip()))


def _normalize_name(text: str) -> str:
    return _NAME_NOISE_RE.sub("", str(text or "").lower())


def _game_identifiers(game: Game) -> set[str]:
    candidates: list[str] = [str(game.title or "")]
    meta_title = str(game.meta.get("title") or "")
    if meta_title:
        candidates.append(meta_title)
    if game.exe_path:
        exe = Path(os.path.expanduser(game.exe_path))
        candidates.append(exe.parent.name)
        candidates.append(exe.stem)
    if game.work_dir:
        candidates.append(Path(os.path.expanduser(game.work_dir)).name)
    identifiers: set[str] = set()
    for item in candidates:
        normalized = _normalize_name(item)
        if len(normalized) >= 2:
            identifiers.add(normalized)
    return identifiers


def _is_similar_name(name: str, identifiers: set[str]) -> bool:
    normalized = _normalize_name(name)
    if len(normalized) < 2:
        return False
    for identifier in identifiers:
        if (
            normalized == identifier
            or normalized in identifier
            or identifier in normalized
        ):
            return True
    return False


def _scan_directory(path: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(path) as iterator:
            return list(iterator)
    except OSError:
        return []


def _directory_entries_and_too_large(path: Path) -> tuple[bool, bool]:
    """Return ``(has_entries, too_large)`` using a bounded tree walk."""
    top = _scan_directory(path)
    if not top:
        return False, False
    if len(top) > CANDIDATE_MAX_TOP_ENTRIES:
        return True, True
    visited = len(top)
    stack = [
        Path(entry.path)
        for entry in top
        if _entry_is_dir_no_follow(entry)
    ]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    visited += 1
                    if visited > CANDIDATE_MAX_TOTAL_ENTRIES:
                        return True, True
                    if _entry_is_dir_no_follow(entry):
                        stack.append(Path(entry.path))
        except OSError:
            continue
    return True, False


def _entry_is_dir_no_follow(entry: os.DirEntry) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _entry_is_dir(entry: os.DirEntry) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def _relative_base_or_none(game: Game) -> Path | None:
    try:
        return _relative_base(game, stage="save_paths.discover_candidates")
    except GalManagerError:
        return None


def _inside(path: str, base: Path | None) -> bool:
    if base is None:
        return False
    try:
        return os.path.commonpath([path, str(base)]) == str(base)
    except ValueError:
        return False


def _discover_game_dir_candidates(game: Game) -> list[SaveCandidate]:
    resolver_base = _relative_base_or_none(game)
    bases: list[Path] = []
    for raw in (game.work_dir, os.path.dirname(os.path.expanduser(game.exe_path or ""))):
        text = str(raw or "").strip()
        if not text:
            continue
        base = Path(os.path.abspath(os.path.expanduser(text)))
        if base not in bases and base.is_dir():
            bases.append(base)

    results: list[SaveCandidate] = []
    for base in bases:
        entries = sorted(_scan_directory(base), key=lambda item: item.name.lower())
        for entry in entries:
            if not _entry_is_dir(entry):
                continue
            if not _is_save_dir_name(entry.name):
                continue
            _, too_large = _directory_entries_and_too_large(Path(entry.path))
            if too_large:
                continue
            resolved = os.path.normpath(entry.path)
            if _inside(resolved, resolver_base):
                raw = os.path.relpath(resolved, str(resolver_base))
                path_type = PATH_TYPE_RELATIVE
            else:
                raw = resolved
                path_type = PATH_TYPE_LINUX
            results.append(
                SaveCandidate(
                    label=entry.name,
                    path_type=path_type,
                    raw_path=raw,
                    resolved_path=resolved,
                    source="game",
                    exists=True,
                )
            )
    return results


def _wine_raw_from_drive_c(prefix: Path, path: str) -> str | None:
    drive_c = os.path.normpath(os.path.join(str(prefix), "drive_c"))
    target = os.path.normpath(path)
    try:
        relative = os.path.relpath(target, drive_c)
    except ValueError:
        return None
    if relative == ".." or relative.startswith(f"..{os.sep}"):
        return None
    parts = [part for part in Path(relative).parts if part not in ("", ".")]
    if not parts:
        return "C:\\"
    return "C:\\" + "\\".join(parts)


def _discover_wine_candidates(game: Game, settings=None) -> list[SaveCandidate]:
    prefix = resolve_wine_prefix(game, settings)
    users_dir = prefix / "drive_c" / "users"
    if not users_dir.is_dir():
        return []
    identifiers = _game_identifiers(game)
    results: list[SaveCandidate] = []

    user_entries = sorted(_scan_directory(users_dir), key=lambda item: item.name.lower())
    for user_entry in user_entries:
        if not _entry_is_dir(user_entry):
            continue
        user_dir = Path(user_entry.path)

        saved_games = user_dir / "Saved Games"
        if saved_games.is_dir():
            _, too_large = _directory_entries_and_too_large(saved_games)
            if not too_large:
                resolved = os.path.normpath(str(saved_games))
                raw = _wine_raw_from_drive_c(prefix, resolved)
                if raw:
                    results.append(
                        SaveCandidate(
                            label="Saved Games",
                            path_type=PATH_TYPE_WINE,
                            raw_path=raw,
                            resolved_path=resolved,
                            source="wine",
                            exists=True,
                        )
                    )

        documents = user_dir / "Documents"
        if not documents.is_dir():
            continue
        doc_entries = sorted(
            _scan_directory(documents), key=lambda item: item.name.lower()
        )
        for entry in doc_entries:
            if not _entry_is_dir(entry):
                continue
            if entry.name in (".", ".."):
                continue
            candidate_path = Path(entry.path)
            has_entries, too_large = _directory_entries_and_too_large(candidate_path)
            if too_large:
                continue
            similar = _is_similar_name(entry.name, identifiers)
            if not (similar or has_entries):
                continue
            resolved = os.path.normpath(str(candidate_path))
            raw = _wine_raw_from_drive_c(prefix, resolved)
            if not raw:
                continue
            results.append(
                SaveCandidate(
                    label=entry.name,
                    path_type=PATH_TYPE_WINE,
                    raw_path=raw,
                    resolved_path=resolved,
                    source="wine",
                    exists=True,
                )
            )
    return results


def discover_candidates(game: Game, settings=None) -> list[SaveCandidate]:
    """List likely save locations without writing anything to the database."""
    candidates: list[SaveCandidate] = []
    seen: set[str] = set()
    for candidate in (
        _discover_game_dir_candidates(game)
        + _discover_wine_candidates(game, settings)
    ):
        identity = _path_identity(candidate.resolved_path)
        if identity in seen:
            continue
        seen.add(identity)
        candidates.append(candidate)
    return candidates
