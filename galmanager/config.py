"""Paths and persistent preferences."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

APP_DIR_NAME = "galmanager"

DEFAULTS = {
    # Wine
    "wine_binary": "wine",
    "default_prefix": "",
    "default_locale": "ja_JP.UTF-8",
    "wine_debug": "-all",
    # Library
    "sort_mode": "recent",
    "view_mode": "grid",
    "only_favorites": False,
    "completion_filter": "all",
    # Playtime tracking: "process" counts while the process lives, "focus"
    # counts only while the game window has focus (falls back to process
    # timing when no focus backend is available).
    "tracking_mode": "process",
    # Metadata
    "show_screenshots": True,
    "allow_suggestive": False,
    "vndb_token": "",
    # AI roast (OpenAI-compatible endpoint)
    "ai_base_url": "https://api.openai.com/v1",
    "ai_model": "gpt-4o-mini",
    "ai_api_key": "",
    "ai_roast": None,
    # AI annual reports cached per year: {"2026": {"text", "model", "ts", ...}}.
    "annual_ai_summaries": {},
    # PotatoVN import
    "potatovn_db_path": "",
    # UI
    "theme": "system",
    # Motion level: "off", "subtle" or "rich" (disabled automatically when
    # the desktop has reduced motion / animations turned off).
    "animations": "rich",
    "grid_columns": 5,
    "sidebar_width": 200,
    "window_width": 1180,
    "window_height": 800,
}

#: (preference value, display name) for the appearance setting.
THEMES: tuple[tuple[str, str], ...] = (
    ("system", "跟随系统"),
    ("light", "浅色"),
    ("dark", "深色"),
)

# Save protection defaults. Kept here so the UI, services and README share one
# source of truth instead of scattering magic numbers.
SAVE_BACKUP_KEEP = 20
AUTO_BACKUP_DEFAULT = True
DEFAULT_WINE_PREFIX = "~/.wine"


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    path = Path(base) / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    path = Path(base) / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def covers_dir() -> Path:
    path = data_dir() / "covers"
    path.mkdir(parents=True, exist_ok=True)
    return path


def screenshots_dir() -> Path:
    path = cache_dir() / "screenshots"
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "library.db"


def save_backups_dir(game_id: int | None = None) -> Path:
    """Directory holding save snapshot zips (optionally for one game)."""
    path = data_dir() / "save_backups"
    if game_id is not None:
        path = path / str(int(game_id))
    path.mkdir(parents=True, exist_ok=True)
    return path


def vndb_cache_dir() -> Path:
    path = cache_dir() / "vndb"
    path.mkdir(parents=True, exist_ok=True)
    return path


def ymgal_cache_dir() -> Path:
    path = cache_dir() / "ymgal"
    path.mkdir(parents=True, exist_ok=True)
    return path


class Settings:
    """Small JSON-backed preference store."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else (data_dir() / "settings.json")
        self._values = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            if isinstance(raw, dict):
                self._values.update(raw)
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._values, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def get(self, key: str, default=None):
        if key in self._values:
            return self._values[key]
        return DEFAULTS.get(key, default)

    def set(self, key: str, value) -> None:
        self._values[key] = value
        self.save()

    def update(self, values: dict) -> None:
        self._values.update(values)
        self.save()

    def as_dict(self) -> dict:
        return dict(self._values)


def discover_wine_binaries() -> list[str]:
    """Candidate wine launchers found on this system."""
    seen: list[str] = []
    for name in ("wine", "wine-stable", "wine-staging", "wine64"):
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            candidate = Path(directory) / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                text = str(candidate)
                if text not in seen:
                    seen.append(text)
                break
    if "wine" not in seen:
        seen.insert(0, "wine")
    return seen


def available_locales() -> list[str]:
    """Locales that exist on the system according to `locale -a`."""
    import subprocess

    try:
        out = subprocess.run(
            ["locale", "-a"], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ["C", "C.UTF-8"]
    locales = [line.strip() for line in out.splitlines() if line.strip()]
    return sorted({loc for loc in locales if not loc.startswith("C.")})
