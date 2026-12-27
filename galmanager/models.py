"""Data model objects."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field


@dataclass
class Game:
    id: int = 0
    title: str = ""
    title_source: str = "auto"  # auto | vndb | manual
    exe_path: str = ""
    work_dir: str = ""
    args: str = ""
    launch_mode: str = "exec"  # exec | start
    wine_binary: str = ""
    wine_prefix: str = ""
    locale: str = ""
    env_json: str = "{}"
    vndb_id: str = ""
    cover_path: str = ""
    meta_json: str = "{}"
    engine: str = ""
    favorite: int = 0
    completed: int = 0
    completed_at: int = 0
    playtime_offset: int = 0
    notes: str = ""
    added_at: int = 0
    last_played: int = 0

    # -- derived, filled by the library when listing ---------------------
    played_seconds: int = 0
    session_count: int = 0
    first_played: int = 0
    is_running: bool = False
    collection_ids: list[int] = field(default_factory=list)

    @property
    def meta(self) -> dict:
        try:
            data = json.loads(self.meta_json or "{}")
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    @property
    def env(self) -> dict:
        try:
            data = json.loads(self.env_json or "{}")
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    @property
    def exe_exists(self) -> bool:
        raw = str(self.exe_path or "")
        if not raw.strip():
            return False
        path = os.path.normpath(os.path.abspath(os.path.expanduser(raw)))
        return os.path.isfile(path)

    @property
    def is_missing(self) -> bool:
        """Whether the executable is missing or is not a regular file."""
        return not self.exe_exists

    @property
    def exe_missing(self) -> bool:
        """Read-only alias for :attr:`is_missing`."""
        return self.is_missing

    @property
    def display_title(self) -> str:
        return self.title or (self.meta.get("title") or "").strip() or _stem(self.exe_path)

    @property
    def alt_title(self) -> str:
        return (self.meta.get("alttitle") or "").strip()

    @property
    def vndb_url(self) -> str:
        return f"https://vndb.org/{self.vndb_id}" if self.vndb_id else ""

    @property
    def playtime_text(self) -> str:
        return format_duration(self.played_seconds)

    def to_row(self) -> dict:
        return {
            "title": self.title,
            "title_source": self.title_source,
            "exe_path": self.exe_path,
            "work_dir": self.work_dir,
            "args": self.args,
            "launch_mode": self.launch_mode,
            "wine_binary": self.wine_binary,
            "wine_prefix": self.wine_prefix,
            "locale": self.locale,
            "env_json": self.env_json,
            "vndb_id": self.vndb_id,
            "cover_path": self.cover_path,
            "meta_json": self.meta_json,
            "engine": self.engine,
            "favorite": int(self.favorite),
            "completed": int(bool(self.completed)),
            "completed_at": int(self.completed_at or 0),
            "playtime_offset": int(self.playtime_offset or 0),
            "notes": self.notes,
            "added_at": self.added_at or int(time.time()),
            "last_played": self.last_played,
        }


@dataclass
class Session:
    id: int
    game_id: int
    started_at: int
    ended_at: int | None = None
    duration: int = 0
    exit_code: int | None = None
    source: str = "local"
    note: str = ""


@dataclass
class Collection:
    id: int = 0
    name: str = ""
    created_at: int = 0
    game_count: int = 0


@dataclass
class SavePath:
    id: int = 0
    game_id: int = 0
    label: str = ""
    path_type: str = "linux"
    raw_path: str = ""
    enabled: bool = True
    created_at: int = 0
    updated_at: int = 0


@dataclass
class SaveSnapshot:
    id: int = 0
    game_id: int = 0
    file_path: str = ""
    trigger_type: str = "manual"
    created_at: int = 0
    size_bytes: int = 0
    file_count: int = 0
    content_hash: str = ""
    note: str = ""


def _stem(path: str) -> str:
    from pathlib import Path

    try:
        return Path(path).stem
    except Exception:  # pragma: no cover - defensive
        return path


def format_duration(seconds: int | float | None) -> str:
    """Human readable duration: '12 分钟', '3 小时 20 分'."""
    total = int(seconds or 0)
    if total <= 0:
        return "未游玩"
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        if minutes:
            return f"{hours} 小时 {minutes} 分"
        return f"{hours} 小时"
    if minutes:
        return f"{minutes} 分钟"
    return f"{sec} 秒"


def format_clock(seconds: int | float | None) -> str:
    """Stopwatch style: 1:02:03."""
    total = max(0, int(seconds or 0))
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def format_timestamp(ts: int | None, fmt: str = "%Y-%m-%d") -> str:
    if not ts:
        return "—"
    return time.strftime(fmt, time.localtime(ts))


_DATE_TIME_FORMATS = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
)


def format_local_datetime(ts: int | float | None) -> str:
    """Format a timestamp for the manual play-session editor."""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts or 0)))


def parse_local_datetime(text: str | None) -> int | None:
    """Parse a local ``YYYY-MM-DD HH:MM`` timestamp; return None if invalid."""
    raw = str(text or "").strip()
    if not raw:
        return None
    for fmt in _DATE_TIME_FORMATS:
        try:
            parsed = time.strptime(raw, fmt)
            ts = int(time.mktime(parsed))
        except (ValueError, OverflowError, OSError):
            continue
        if ts > 0:
            return ts
    return None


def split_playtime(seconds: int | float | None) -> tuple[int, int, int]:
    """Split a duration into (hours, minutes, seconds)."""
    total = max(0, int(seconds or 0))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return hours, minutes, secs
