"""Detect missing game executables and relocate them safely."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .db import Library
from .errors import (
    ERR_PATH_CONFLICT,
    ERR_PATH_INVALID,
    ERR_PATH_MISSING,
    ERR_SYS_UNEXPECTED,
    make_error,
)
from .models import Game

ALLOWED_EXECUTABLE_EXTENSIONS: tuple[str, ...] = (".exe", ".bat", ".lnk")


def normalize_executable_path(path: str | os.PathLike[str] | None) -> str:
    """Expand ``~`` and return a normalized absolute path without symlink resolution."""
    raw = str(path or "")
    if not raw.strip():
        return ""
    return os.path.normpath(os.path.abspath(os.path.expanduser(raw)))


def _path_identity(path: str | os.PathLike[str] | None) -> str:
    """Comparison key that also catches symlink aliases for existing paths."""
    normalized = normalize_executable_path(path)
    if not normalized:
        return ""
    try:
        if os.path.exists(normalized):
            return os.path.realpath(normalized)
    except OSError:
        pass
    return normalized


def executable_available(game_or_path: Game | str | os.PathLike[str] | None) -> bool:
    """Whether a game or path points to an existing regular file."""
    if isinstance(game_or_path, Game):
        raw = game_or_path.exe_path
    else:
        raw = game_or_path
    path = normalize_executable_path(raw)
    return bool(path) and os.path.isfile(path)


def is_executable_missing(game: Game) -> bool:
    return not executable_available(game)


def require_executable(
    game: Game, *, stage: str = "exe_relocate.check"
) -> Game:
    """Raise GM-PATH-0001 when the game executable is missing or not a file."""
    if is_executable_missing(game):
        resolved = normalize_executable_path(game.exe_path)
        raise make_error(
            ERR_PATH_MISSING,
            f"游戏可执行文件不存在，请重新定位：{resolved or '（未配置路径）'}",
            stage=stage,
            details={
                "game_id": game.id,
                "exe_path": game.exe_path,
                "resolved_path": resolved,
            },
        )
    return game


check_executable = require_executable


def missing_games(library: Library) -> list[Game]:
    """Return games whose executable is currently missing or invalid."""
    return library.missing_games()


def _require_game(library: Library, game: Game | int) -> Game:
    game_id = game.id if isinstance(game, Game) else int(game)
    if not game_id:
        raise make_error(
            ERR_PATH_INVALID,
            "游戏尚未保存，无法重新定位可执行文件",
            stage="exe_relocate.game",
            details={"game_id": game_id},
        )
    stored = library.get_game(game_id)
    if stored is None:
        raise make_error(
            ERR_PATH_INVALID,
            f"游戏不存在：{game_id}",
            stage="exe_relocate.game",
            details={"game_id": game_id},
        )
    return stored


def validate_relocation_target(
    new_path: str | os.PathLike[str] | None,
    *,
    stage: str = "exe_relocate.validate",
) -> str:
    """Validate a relocation target and return its normalized path."""
    raw = str(new_path or "")
    if not raw.strip():
        raise make_error(
            ERR_PATH_INVALID,
            "请选择有效的可执行文件路径",
            stage=stage,
            details={"raw_path": raw, "reason": "empty"},
        )
    resolved = normalize_executable_path(raw)
    if not os.path.exists(resolved):
        raise make_error(
            ERR_PATH_INVALID,
            f"可执行文件不存在：{resolved}",
            stage=stage,
            details={
                "raw_path": raw,
                "resolved_path": resolved,
                "reason": "missing",
            },
        )
    if not os.path.isfile(resolved):
        raise make_error(
            ERR_PATH_INVALID,
            f"目标路径不是文件（可能是目录）：{resolved}",
            stage=stage,
            details={
                "raw_path": raw,
                "resolved_path": resolved,
                "reason": "not_file",
            },
        )
    suffix = Path(resolved).suffix.lower()
    if suffix not in ALLOWED_EXECUTABLE_EXTENSIONS:
        allowed = "/".join(ALLOWED_EXECUTABLE_EXTENSIONS)
        raise make_error(
            ERR_PATH_INVALID,
            f"不支持的可执行文件扩展名（仅支持 {allowed}）：{resolved}",
            stage=stage,
            details={
                "raw_path": raw,
                "resolved_path": resolved,
                "reason": "extension",
                "suffix": suffix,
            },
        )
    return resolved


def find_conflict(library: Library, game_id: int, target_path: str) -> Game | None:
    """Find another game whose normalized exe path matches the target."""
    identity = _path_identity(target_path)
    for other in library.list_games():
        if other.id == game_id:
            continue
        if not str(other.exe_path or "").strip():
            continue
        if _path_identity(other.exe_path) == identity:
            return other
    return None


def resolve_work_dir(game: Game, new_exe_path: str) -> str:
    """Keep a valid custom work_dir; otherwise use the new executable's directory."""
    new_dir = str(Path(new_exe_path).parent)
    if not str(game.work_dir or "").strip():
        return new_dir
    old_work = normalize_executable_path(game.work_dir)
    if not old_work or not os.path.isdir(old_work):
        return new_dir
    old_exe = normalize_executable_path(game.exe_path)
    if old_exe:
        old_exe_dir = str(Path(old_exe).parent)
        if _path_identity(old_work) == _path_identity(old_exe_dir):
            return new_dir
    return game.work_dir


def relocate_executable(
    library: Library,
    game: Game | int,
    new_path: str | os.PathLike[str] | None,
) -> Game:
    """Validate and update a game's executable path and work directory.

    All validation happens before the single UPDATE, so invalid or conflicting
    targets leave every game field untouched. Other game data is never part of
    the update statement and is therefore preserved.
    """
    current = _require_game(library, game)
    resolved = validate_relocation_target(new_path, stage="exe_relocate.relocate")

    conflict = find_conflict(library, current.id, resolved)
    if conflict is not None:
        title = conflict.display_title or conflict.title or f"#{conflict.id}"
        raise make_error(
            ERR_PATH_CONFLICT,
            f"目标可执行文件已被其它游戏使用：{conflict.exe_path}（{title}）",
            stage="exe_relocate.relocate",
            details={
                "game_id": current.id,
                "resolved_path": resolved,
                "conflict_game_id": conflict.id,
                "conflict_title": title,
                "conflict_exe_path": conflict.exe_path,
                "conflict_resolved_path": _path_identity(conflict.exe_path),
            },
        )

    work_dir = resolve_work_dir(current, resolved)
    try:
        library.update_game(
            current.id,
            exe_path=resolved,
            work_dir=work_dir,
        )
    except sqlite3.IntegrityError as exc:
        raise make_error(
            ERR_PATH_CONFLICT,
            f"目标可执行文件与其它游戏冲突：{resolved}",
            stage="exe_relocate.relocate",
            details={"game_id": current.id, "resolved_path": resolved},
        ) from exc
    except sqlite3.Error as exc:
        raise make_error(
            ERR_SYS_UNEXPECTED,
            f"保存重新定位结果失败：{exc}",
            stage="exe_relocate.relocate",
            details={"game_id": current.id, "resolved_path": resolved},
        ) from exc

    updated = library.get_game(current.id)
    if updated is None:
        raise make_error(
            ERR_SYS_UNEXPECTED,
            "保存重新定位结果后无法读取游戏记录",
            stage="exe_relocate.relocate",
            details={"game_id": current.id},
        )
    return updated


def relocate_game(
    library: Library,
    game: Game | int,
    new_path: str | os.PathLike[str] | None,
) -> Game:
    """Alias for :func:`relocate_executable`."""
    return relocate_executable(library, game, new_path)
