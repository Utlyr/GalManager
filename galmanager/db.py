"""SQLite persistence layer."""

from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from pathlib import Path

from .config import AUTO_BACKUP_DEFAULT
from .errors import ERR_DB_MIGRATION, GalManagerError
from .models import Collection, Game, SavePath, SaveSnapshot, Session

SCHEMA_VERSION = 6

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS games (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT    NOT NULL DEFAULT '',
    title_source TEXT    NOT NULL DEFAULT 'auto',
    exe_path     TEXT    NOT NULL UNIQUE,
    work_dir     TEXT    NOT NULL DEFAULT '',
    args         TEXT    NOT NULL DEFAULT '',
    launch_mode  TEXT    NOT NULL DEFAULT 'exec',
    wine_binary  TEXT    NOT NULL DEFAULT '',
    wine_prefix  TEXT    NOT NULL DEFAULT '',
    locale       TEXT    NOT NULL DEFAULT '',
    env_json     TEXT    NOT NULL DEFAULT '{}',
    vndb_id      TEXT    NOT NULL DEFAULT '',
    cover_path   TEXT    NOT NULL DEFAULT '',
    meta_json    TEXT    NOT NULL DEFAULT '{}',
    engine       TEXT    NOT NULL DEFAULT '',
    favorite     INTEGER NOT NULL DEFAULT 0,
    completed    INTEGER NOT NULL DEFAULT 0,
    completed_at INTEGER NOT NULL DEFAULT 0,
    playtime_offset INTEGER NOT NULL DEFAULT 0,
    notes        TEXT    NOT NULL DEFAULT '',
    added_at     INTEGER NOT NULL DEFAULT 0,
    last_played  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id          INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    started_at       INTEGER NOT NULL,
    ended_at         INTEGER,
    duration         INTEGER NOT NULL DEFAULT 0,
    exit_code        INTEGER,
    heartbeat        INTEGER NOT NULL DEFAULT 0,
    source           TEXT    NOT NULL DEFAULT 'local',
    note             TEXT    NOT NULL DEFAULT '',
    credited_seconds INTEGER NOT NULL DEFAULT -1
);

CREATE INDEX IF NOT EXISTS idx_sessions_game ON sessions(game_id);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);

CREATE TABLE IF NOT EXISTS collections (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    created_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS game_collections (
    game_id       INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    added_at      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (game_id, collection_id)
);

CREATE INDEX IF NOT EXISTS idx_game_collections_collection
    ON game_collections(collection_id);

CREATE TABLE IF NOT EXISTS meta_cache (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    ts    INTEGER NOT NULL
);
"""

SAVE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS game_save_paths (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id    INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    label      TEXT    NOT NULL DEFAULT '',
    path_type  TEXT    NOT NULL DEFAULT 'linux',
    raw_path   TEXT    NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_game_save_paths_game
    ON game_save_paths(game_id);

CREATE TABLE IF NOT EXISTS save_snapshots (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id      INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    file_path    TEXT    NOT NULL,
    trigger_type TEXT    NOT NULL DEFAULT 'manual',
    created_at   INTEGER NOT NULL DEFAULT 0,
    size_bytes   INTEGER NOT NULL DEFAULT 0,
    file_count   INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT    NOT NULL DEFAULT '',
    note         TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_save_snapshots_game
    ON save_snapshots(game_id, created_at);

CREATE TABLE IF NOT EXISTS game_save_settings (
    game_id     INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
    auto_backup INTEGER NOT NULL DEFAULT 1,
    updated_at  INTEGER NOT NULL DEFAULT 0
);
"""

CREATE_SQL = CREATE_SQL + SAVE_SCHEMA_SQL

GAME_COLUMNS = (
    "id, title, title_source, exe_path, work_dir, args, launch_mode, wine_binary, "
    "wine_prefix, locale, env_json, vndb_id, cover_path, meta_json, engine, "
    "favorite, completed, completed_at, playtime_offset, notes, added_at, last_played"
)


class Library:
    """Thread-safe gateway to the SQLite database."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15)
        self._db.row_factory = sqlite3.Row
        try:
            with self._lock:
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA foreign_keys=ON")
                self._db.execute("PRAGMA synchronous=NORMAL")
                self._db.executescript(CREATE_SQL)
                self._migrate()
                self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                self._db.commit()
        except sqlite3.Error as exc:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
            raise GalManagerError(
                ERR_DB_MIGRATION,
                f"数据库打开或迁移失败：{self.path}（{exc}）",
                stage="db.migrate",
                details={"path": str(self.path)},
            ) from exc

    def _migrate(self) -> None:
        """Add columns introduced after the initial schema to old databases."""
        # Newer tables are created with IF NOT EXISTS so older databases and
        # repeated opens stay idempotent and never lose existing rows.
        self._db.executescript(SAVE_SCHEMA_SQL)
        columns = {
            row["name"] for row in self._db.execute("PRAGMA table_info(games)").fetchall()
        }
        if "completed" not in columns:
            self._db.execute(
                "ALTER TABLE games ADD COLUMN completed INTEGER NOT NULL DEFAULT 0"
            )
        if "completed_at" not in columns:
            self._db.execute(
                "ALTER TABLE games ADD COLUMN completed_at INTEGER NOT NULL DEFAULT 0"
            )
        if "playtime_offset" not in columns:
            self._db.execute(
                "ALTER TABLE games ADD COLUMN playtime_offset INTEGER NOT NULL DEFAULT 0"
            )
        session_columns = {
            row["name"]
            for row in self._db.execute("PRAGMA table_info(sessions)").fetchall()
        }
        if "source" not in session_columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN source TEXT NOT NULL DEFAULT 'local'"
            )
        if "note" not in session_columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN note TEXT NOT NULL DEFAULT ''"
            )
        if "credited_seconds" not in session_columns:
            self._db.execute(
                "ALTER TABLE sessions ADD COLUMN credited_seconds INTEGER NOT NULL DEFAULT -1"
            )

    # ------------------------------------------------------------------
    # games
    # ------------------------------------------------------------------
    def list_games(self) -> list[Game]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {GAME_COLUMNS} FROM games ORDER BY added_at DESC"
            ).fetchall()
            games = [Game(**{k: row[k] for k in row.keys()}) for row in rows]
            stats = {
                row["game_id"]: row
                for row in self._db.execute(
                    """
                    SELECT game_id,
                           COALESCE(SUM(CASE WHEN ended_at IS NOT NULL THEN duration ELSE 0 END), 0) AS total,
                           COUNT(*) AS cnt,
                           MIN(started_at) AS first,
                           MAX(started_at) AS last
                    FROM sessions GROUP BY game_id
                    """
                )
            }
            collections: dict[int, list[int]] = {}
            for row in self._db.execute(
                "SELECT game_id, collection_id FROM game_collections "
                "ORDER BY collection_id"
            ):
                collections.setdefault(row["game_id"], []).append(row["collection_id"])
        for game in games:
            row = stats.get(game.id)
            if row:
                game.session_count = int(row["cnt"] or 0)
                game.first_played = int(row["first"] or 0)
            tracked = int(row["total"] or 0) if row else 0
            game.played_seconds = max(0, tracked + int(game.playtime_offset or 0))
            game.collection_ids = collections.get(game.id, [])
        return games

    def missing_games(self) -> list[Game]:
        """Games whose executable path is missing or not a regular file."""
        return [game for game in self.list_games() if game.is_missing]

    def get_game(self, game_id: int) -> Game | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {GAME_COLUMNS} FROM games WHERE id = ?", (game_id,)
            ).fetchone()
            if row is None:
                return None
            collection_ids = [
                int(item["collection_id"])
                for item in self._db.execute(
                    "SELECT collection_id FROM game_collections "
                    "WHERE game_id = ? ORDER BY collection_id",
                    (game_id,),
                )
            ]
        game = Game(**{k: row[k] for k in row.keys()})
        game.collection_ids = collection_ids
        return game

    def find_by_exe(self, exe_path: str) -> Game | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {GAME_COLUMNS} FROM games WHERE exe_path = ?", (exe_path,)
            ).fetchone()
        return Game(**{k: row[k] for k in row.keys()}) if row else None

    def add_game(self, game: Game) -> int:
        data = game.to_row()
        keys = ", ".join(data)
        placeholders = ", ".join("?" for _ in data)
        with self._lock:
            cur = self._db.execute(
                f"INSERT INTO games ({keys}) VALUES ({placeholders})",
                tuple(data.values()),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def update_game(self, game_id: int, **fields) -> None:
        if not fields:
            return
        if "favorite" in fields:
            fields["favorite"] = int(bool(fields["favorite"]))
        if "completed" in fields:
            fields["completed"] = int(bool(fields["completed"]))
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            self._db.execute(
                f"UPDATE games SET {assignments} WHERE id = ?",
                (*fields.values(), game_id),
            )
            self._db.commit()

    def delete_game(self, game_id: int) -> None:
        with self._lock:
            rows = self._db.execute(
                "SELECT file_path FROM save_snapshots WHERE game_id = ?", (game_id,)
            ).fetchall()
            snapshot_files = [str(row["file_path"]) for row in rows if row["file_path"]]
            self._db.execute("DELETE FROM games WHERE id = ?", (game_id,))
            self._db.commit()
        self._cleanup_snapshot_files(int(game_id), snapshot_files)

    def _cleanup_snapshot_files(self, game_id: int, file_paths: list[str]) -> None:
        """Remove snapshot zip files after their rows were cascade-deleted."""
        parents: set[Path] = set()
        for raw in file_paths:
            path = Path(raw)
            parents.add(path.parent)
            try:
                if path.is_file() or path.is_symlink():
                    path.unlink()
            except OSError:
                # Best effort: a stale file must not keep the game undeletable.
                pass
        default_dir = self.path.parent / "save_backups" / str(game_id)
        if default_dir.is_dir():
            shutil.rmtree(default_dir, ignore_errors=True)
        for parent in parents:
            if parent.is_dir() and parent.name == str(game_id):
                if parent.parent.name == "save_backups":
                    shutil.rmtree(parent, ignore_errors=True)
                else:
                    try:
                        parent.rmdir()
                    except OSError:
                        pass

    def set_playtime(self, game_id: int, total_seconds: int) -> None:
        """Set a game's total playtime to an explicit value.

        Tracked session time is kept intact; the difference is stored as an
        offset on the game so future play sessions continue to accumulate.
        """
        total = max(0, int(total_seconds))
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(SUM(duration), 0) AS total FROM sessions "
                "WHERE game_id = ? AND ended_at IS NOT NULL",
                (game_id,),
            ).fetchone()
            tracked = int(row["total"] or 0) if row else 0
            self._db.execute(
                "UPDATE games SET playtime_offset = ? WHERE id = ?",
                (total - tracked, game_id),
            )
            self._db.commit()

    def touch_played(self, game_id: int, ts: int | None = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE games SET last_played = ? WHERE id = ?",
                (ts or int(time.time()), game_id),
            )
            self._db.commit()

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------
    def start_session(self, game_id: int, focus_tracked: bool = False) -> int:
        now = int(time.time())
        credited = 0 if focus_tracked else -1
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO sessions (game_id, started_at, heartbeat, credited_seconds) "
                "VALUES (?, ?, ?, ?)",
                (game_id, now, now, credited),
            )
            self._db.execute(
                "UPDATE games SET last_played = ? WHERE id = ?", (now, game_id)
            )
            self._db.commit()
            return int(cur.lastrowid)

    def heartbeat(self, session_id: int, credited_seconds: int | None = None) -> None:
        now = int(time.time())
        with self._lock:
            if credited_seconds is None:
                self._db.execute(
                    "UPDATE sessions SET heartbeat = ? WHERE id = ? AND ended_at IS NULL",
                    (now, session_id),
                )
            else:
                self._db.execute(
                    "UPDATE sessions SET heartbeat = ?, credited_seconds = ? "
                    "WHERE id = ? AND ended_at IS NULL",
                    (now, max(0, int(credited_seconds)), session_id),
                )
            self._db.commit()

    def update_session_progress(
        self, session_id: int, credited_seconds: int, heartbeat: int | None = None
    ) -> None:
        """Persist focus-tracked progress so crashes keep only focused time."""
        hb = int(heartbeat if heartbeat is not None else time.time())
        with self._lock:
            self._db.execute(
                "UPDATE sessions SET heartbeat = ?, credited_seconds = ? "
                "WHERE id = ? AND ended_at IS NULL",
                (hb, max(0, int(credited_seconds)), session_id),
            )
            self._db.commit()

    def mark_session_process_mode(self, session_id: int) -> None:
        """Switch an open session back to raw process timing (fallback)."""
        with self._lock:
            self._db.execute(
                "UPDATE sessions SET credited_seconds = -1 "
                "WHERE id = ? AND ended_at IS NULL",
                (session_id,),
            )
            self._db.commit()

    def end_session(
        self,
        session_id: int,
        exit_code: int | None = None,
        duration: int | None = None,
    ) -> int:
        now = int(time.time())
        with self._lock:
            row = self._db.execute(
                "SELECT started_at, credited_seconds FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            stored_credited = int(row["credited_seconds"]) if row else -1
            if duration is not None:
                final = max(0, int(duration))
            elif row is None:
                final = 0
            elif stored_credited >= 0:
                final = stored_credited
            else:
                final = max(0, now - int(row["started_at"]))
            credited_value = final if stored_credited >= 0 else -1
            self._db.execute(
                "UPDATE sessions SET ended_at = ?, duration = ?, exit_code = ?, "
                "credited_seconds = ? WHERE id = ?",
                (now, final, exit_code, credited_value, session_id),
            )
            self._db.commit()
        return final

    def open_sessions(self) -> list[Session]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, game_id, started_at, ended_at, duration, exit_code, "
                "source, note FROM sessions WHERE ended_at IS NULL"
            ).fetchall()
        return [
            Session(
                id=row["id"],
                game_id=row["game_id"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                duration=row["duration"],
                exit_code=row["exit_code"],
                source=row["source"] or "local",
                note=row["note"] or "",
            )
            for row in rows
        ]

    def close_stale_sessions(self) -> int:
        """Sessions left open by a crash are closed at their last heartbeat."""
        closed = 0
        with self._lock:
            rows = self._db.execute(
                "SELECT id, started_at, heartbeat, credited_seconds FROM sessions "
                "WHERE ended_at IS NULL"
            ).fetchall()
            for row in rows:
                started = int(row["started_at"])
                end = max(started, int(row["heartbeat"] or started))
                credited = (
                    int(row["credited_seconds"])
                    if row["credited_seconds"] is not None
                    else -1
                )
                if credited >= 0:
                    duration = credited
                else:
                    duration = end - started
                self._db.execute(
                    "UPDATE sessions SET ended_at = ?, duration = ? WHERE id = ?",
                    (end, max(0, duration), row["id"]),
                )
                closed += 1
            self._db.commit()
        return closed

    def game_stats(self, game_id: int) -> dict:
        with self._lock:
            row = self._db.execute(
                """
                SELECT COALESCE(SUM(CASE WHEN ended_at IS NOT NULL THEN duration ELSE 0 END), 0) AS total,
                       COUNT(CASE WHEN ended_at IS NOT NULL THEN 1 END) AS cnt,
                       MIN(started_at) AS first,
                       MAX(started_at) AS last
                FROM sessions WHERE game_id = ?
                """,
                (game_id,),
            ).fetchone()
            extra = self._db.execute(
                "SELECT playtime_offset FROM games WHERE id = ?", (game_id,)
            ).fetchone()
        tracked = int(row["total"] or 0)
        offset = int(extra["playtime_offset"] or 0) if extra else 0
        return {
            "seconds": max(0, tracked + offset),
            "sessions": int(row["cnt"] or 0),
            "first": int(row["first"] or 0),
            "last": int(row["last"] or 0),
        }

    def sessions_for(self, game_id: int, limit: int = 20) -> list[Session]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, game_id, started_at, ended_at, duration, exit_code, "
                "source, note FROM sessions WHERE game_id = ? AND ended_at IS NOT NULL "
                "ORDER BY started_at DESC LIMIT ?",
                (game_id, limit),
            ).fetchall()
        return [
            Session(
                id=row["id"],
                game_id=row["game_id"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                duration=row["duration"],
                exit_code=row["exit_code"],
                source=row["source"] or "local",
                note=row["note"] or "",
            )
            for row in rows
        ]

    def get_session(self, session_id: int) -> Session | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, game_id, started_at, ended_at, duration, exit_code, "
                "source, note FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return Session(
            id=row["id"],
            game_id=row["game_id"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            duration=row["duration"],
            exit_code=row["exit_code"],
            source=row["source"] or "local",
            note=row["note"] or "",
        )

    def update_session_note(self, session_id: int, note: str) -> bool:
        text = str(note or "").strip()
        with self._lock:
            cur = self._db.execute(
                "UPDATE sessions SET note = ? WHERE id = ?", (text, session_id)
            )
            self._db.commit()
            return cur.rowcount > 0

    def _refresh_last_played_locked(self, game_id: int) -> None:
        """Keep games.last_played in sync with the latest session start."""
        row = self._db.execute(
            "SELECT MAX(started_at) AS latest FROM sessions WHERE game_id = ?",
            (game_id,),
        ).fetchone()
        latest = int(row["latest"] or 0) if row else 0
        self._db.execute(
            "UPDATE games SET last_played = ? WHERE id = ?", (latest, game_id)
        )

    def add_session(
        self,
        game_id: int,
        started_at: int,
        duration: int,
        note: str = "",
        source: str = "manual",
    ) -> int:
        """Add a finished play session manually (or with an explicit source)."""
        seconds = int(duration)
        if seconds <= 0:
            raise ValueError("duration must be positive")
        started = int(started_at)
        if started <= 0:
            raise ValueError("started_at must be positive")
        ended = started + seconds
        text = str(note or "").strip()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO sessions "
                "(game_id, started_at, ended_at, duration, exit_code, heartbeat, "
                "source, note) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)",
                (game_id, started, ended, seconds, ended, str(source or "manual"), text),
            )
            self._refresh_last_played_locked(game_id)
            self._db.commit()
            return int(cur.lastrowid)

    def update_session(
        self,
        session_id: int,
        started_at: int,
        duration: int,
        note: str = "",
    ) -> bool:
        """Edit the start time, duration and note of a finished session."""
        seconds = int(duration)
        if seconds <= 0:
            raise ValueError("duration must be positive")
        started = int(started_at)
        if started <= 0:
            raise ValueError("started_at must be positive")
        ended = started + seconds
        text = str(note or "").strip()
        with self._lock:
            row = self._db.execute(
                "SELECT game_id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return False
            game_id = int(row["game_id"])
            self._db.execute(
                "UPDATE sessions SET started_at = ?, ended_at = ?, duration = ?, "
                "heartbeat = ?, note = ? WHERE id = ?",
                (started, ended, seconds, ended, text, session_id),
            )
            self._refresh_last_played_locked(game_id)
            self._db.commit()
            return True

    def delete_session(self, session_id: int) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT game_id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return False
            game_id = int(row["game_id"])
            self._db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self._refresh_last_played_locked(game_id)
            self._db.commit()
            return True

    def recent_sessions(self, limit: int = 30) -> list[tuple[Session, str]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT s.id, s.game_id, s.started_at, s.ended_at, s.duration, "
                "s.exit_code, s.source, s.note, g.title, g.meta_json "
                "FROM sessions s JOIN games g ON g.id = s.game_id "
                "WHERE s.ended_at IS NOT NULL ORDER BY s.started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for row in rows:
            title = row["title"]
            if not title:
                title = Game(meta_json=row["meta_json"] or "{}").meta.get("title", "") or "未命名"
            out.append(
                (
                    Session(
                        id=row["id"],
                        game_id=row["game_id"],
                        started_at=row["started_at"],
                        ended_at=row["ended_at"],
                        duration=row["duration"],
                        exit_code=row["exit_code"],
                        source=row["source"] or "local",
                        note=row["note"] or "",
                    ),
                    title,
                )
            )
        return out

    def daily_totals(self, days: int = 14) -> list[tuple[str, int]]:
        """Playtime per day for the last `days` days, oldest first."""
        now = time.localtime()
        start_of_today = int(
            time.mktime(
                (now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, now.tm_wday, now.tm_yday, -1)
            )
        )
        buckets: dict[str, int] = {}
        for i in range(days - 1, -1, -1):
            day = time.localtime(start_of_today - i * 86400)
            buckets[time.strftime("%Y-%m-%d", day)] = 0
        since = start_of_today - (days - 1) * 86400
        with self._lock:
            rows = self._db.execute(
                "SELECT started_at, duration FROM sessions "
                "WHERE ended_at IS NOT NULL AND started_at >= ?",
                (since,),
            ).fetchall()
        for row in rows:
            key = time.strftime("%Y-%m-%d", time.localtime(int(row["started_at"])))
            if key in buckets:
                buckets[key] += int(row["duration"] or 0)
        return list(buckets.items())

    def backup(self, prefix: str = "library-backup") -> Path:
        """Write a consistent copy of the live database into backups/."""
        backup_dir = self.path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = backup_dir / f"{prefix}-{stamp}.db"
        counter = 1
        while dest.exists():
            dest = backup_dir / f"{prefix}-{stamp}-{counter}.db"
            counter += 1
        with self._lock:
            target = sqlite3.connect(str(dest))
            try:
                self._db.backup(target)
            finally:
                target.close()
        return dest

    def replace_external_sessions(
        self,
        game_id: int,
        sessions: list[tuple[int, int]],
        source: str = "potatovn",
        last_played: int = 0,
    ) -> dict:
        """Replace imported sessions for one game, keeping other records intact.

        `sessions` is a list of ``(started_at, duration_seconds)`` tuples.
        Rows previously imported with the same `source` are replaced, while
        local sessions and the game's playtime_offset are left untouched. That
        makes repeated imports idempotent and lets newer PotatoVN data update
        the total by the difference in imported playtime.
        """
        with self._lock:
            row = self._db.execute(
                "SELECT playtime_offset, last_played FROM games WHERE id = ?", (game_id,)
            ).fetchone()
            if row is None:
                return {}
            offset = int(row["playtime_offset"] or 0)
            previous = self._db.execute(
                "SELECT COALESCE(SUM(duration), 0) AS total FROM sessions "
                "WHERE game_id = ? AND source = ? AND ended_at IS NOT NULL",
                (game_id, source),
            ).fetchone()
            previous_seconds = int(previous["total"] or 0)
            existing_notes = {
                int(item["started_at"]): item["note"] or ""
                for item in self._db.execute(
                    "SELECT started_at, note FROM sessions "
                    "WHERE game_id = ? AND source = ? AND note != ''",
                    (game_id, source),
                )
            }
            self._db.execute(
                "DELETE FROM sessions WHERE game_id = ? AND source = ?",
                (game_id, source),
            )
            inserted = 0
            imported_seconds = 0
            latest_started = 0
            for started_at, duration in sessions:
                seconds = int(duration or 0)
                if seconds <= 0:
                    continue
                started = int(started_at)
                ended = started + seconds
                self._db.execute(
                    "INSERT INTO sessions "
                    "(game_id, started_at, ended_at, duration, exit_code, heartbeat, "
                    "source, note) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)",
                    (
                        game_id,
                        started,
                        ended,
                        seconds,
                        started,
                        source,
                        existing_notes.get(started, ""),
                    ),
                )
                inserted += 1
                imported_seconds += seconds
                latest_started = max(latest_started, started)
            new_tracked = self._db.execute(
                "SELECT COALESCE(SUM(duration), 0) AS total FROM sessions "
                "WHERE game_id = ? AND ended_at IS NOT NULL",
                (game_id,),
            ).fetchone()
            latest_played = max(
                int(row["last_played"] or 0),
                int(last_played or 0),
                latest_started,
            )
            self._db.execute(
                "UPDATE games SET last_played = ? WHERE id = ?",
                (latest_played, game_id),
            )
            self._db.commit()
            tracked_seconds = int(new_tracked["total"] or 0)
            return {
                "game_id": game_id,
                "inserted": inserted,
                "imported_seconds": imported_seconds,
                "previous_seconds": previous_seconds,
                "delta_seconds": imported_seconds - previous_seconds,
                "total_seconds": max(0, tracked_seconds + offset),
                "offset": offset,
            }

    def play_habits(self) -> dict:
        """Aggregate session timings into playful habit insights."""
        with self._lock:
            rows = self._db.execute(
                "SELECT started_at, duration, source FROM sessions WHERE ended_at IS NOT NULL"
            ).fetchall()
        count = 0
        total = 0
        longest = 0
        weekdays = [0] * 7
        periods = {"凌晨": 0, "上午": 0, "下午": 0, "晚上": 0}
        days: set[str] = set()
        for row in rows:
            started = int(row["started_at"] or 0)
            duration = max(0, int(row["duration"] or 0))
            count += 1
            total += duration
            if duration > longest:
                longest = duration
            local = time.localtime(started)
            weekdays[local.tm_wday] += duration
            # Imported daily summaries have no real launch time-of-day, so they
            # only contribute to date-based insights (weekday / active days).
            if (row["source"] or "local") == "local":
                hour = local.tm_hour
                if hour < 6:
                    periods["凌晨"] += duration
                elif hour < 12:
                    periods["上午"] += duration
                elif hour < 18:
                    periods["下午"] += duration
                else:
                    periods["晚上"] += duration
            days.add(time.strftime("%Y-%m-%d", local))
        names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        top_weekday = "—"
        if count:
            index = max(range(7), key=lambda i: weekdays[i])
            top_weekday = names[index]
        top_period = "—"
        if count and any(periods.values()):
            top_period = max(periods, key=lambda key: periods[key])
        return {
            "sessions": count,
            "tracked_seconds": total,
            "longest": longest,
            "average": total // count if count else 0,
            "active_days": len(days),
            "weekdays": weekdays,
            "weekday_names": names,
            "top_weekday": top_weekday,
            "periods": periods,
            "top_period": top_period,
        }

    def overall_stats(self) -> dict:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS games, "
                "COALESCE(SUM(favorite), 0) AS favorites, "
                "COALESCE(SUM(completed), 0) AS completed, "
                "COALESCE(SUM(playtime_offset), 0) AS offset FROM games"
            ).fetchone()
            sess = self._db.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(duration), 0) AS total "
                "FROM sessions WHERE ended_at IS NOT NULL"
            ).fetchone()
        return {
            "games": int(row["games"]),
            "favorites": int(row["favorites"]),
            "completed": int(row["completed"]),
            "sessions": int(sess["cnt"]),
            "seconds": max(0, int(sess["total"] or 0) + int(row["offset"] or 0)),
        }

    # ------------------------------------------------------------------
    # annual report read-only queries
    # ------------------------------------------------------------------
    def annual_sessions(self, start_ts: int, end_ts: int) -> list[dict]:
        """Ended sessions whose started_at falls in [start_ts, end_ts)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, game_id, started_at, ended_at, duration, source "
                "FROM sessions WHERE ended_at IS NOT NULL "
                "AND started_at >= ? AND started_at < ? "
                "ORDER BY started_at ASC, id ASC",
                (int(start_ts), int(end_ts)),
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "game_id": int(row["game_id"]),
                "started_at": int(row["started_at"] or 0),
                "ended_at": int(row["ended_at"] or 0),
                "duration": int(row["duration"] or 0),
                "source": row["source"] or "local",
            }
            for row in rows
        ]

    def annual_games(self) -> list[dict]:
        """Public game metadata needed for annual aggregation (no notes/paths)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, title, cover_path, meta_json, favorite, completed, "
                "completed_at, added_at FROM games"
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "title": row["title"] or "",
                "cover_path": row["cover_path"] or "",
                "meta_json": row["meta_json"] or "{}",
                "favorite": bool(row["favorite"]),
                "completed": bool(row["completed"]),
                "completed_at": int(row["completed_at"] or 0),
                "added_at": int(row["added_at"] or 0),
            }
            for row in rows
        ]

    def annual_year_sources(self) -> dict:
        """Timestamps that can contribute a year to the available year list."""
        with self._lock:
            started = [
                int(row["started_at"])
                for row in self._db.execute(
                    "SELECT DISTINCT started_at FROM sessions "
                    "WHERE ended_at IS NOT NULL AND started_at > 0"
                )
            ]
            completed = [
                int(row["completed_at"])
                for row in self._db.execute(
                    "SELECT DISTINCT completed_at FROM games "
                    "WHERE completed_at > 0"
                )
            ]
            added = [
                int(row["added_at"])
                for row in self._db.execute(
                    "SELECT DISTINCT added_at FROM games WHERE added_at > 0"
                )
            ]
        return {
            "session_starts": started,
            "completed_ats": completed,
            "added_ats": added,
        }

    # ------------------------------------------------------------------
    # collections
    # ------------------------------------------------------------------
    def list_collections(self) -> list[Collection]:
        with self._lock:
            rows = self._db.execute(
                "SELECT c.id, c.name, c.created_at, "
                "COUNT(gc.game_id) AS game_count FROM collections c "
                "LEFT JOIN game_collections gc ON gc.collection_id = c.id "
                "GROUP BY c.id ORDER BY c.created_at ASC, c.id ASC"
            ).fetchall()
        return [
            Collection(
                id=int(row["id"]),
                name=row["name"],
                created_at=int(row["created_at"] or 0),
                game_count=int(row["game_count"] or 0),
            )
            for row in rows
        ]

    def create_collection(self, name: str) -> int:
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("合集名称不能为空")
        if len(clean) > 60:
            raise ValueError("合集名称太长了（最多 60 个字符）")
        now = int(time.time())
        with self._lock:
            exists = self._db.execute(
                "SELECT id FROM collections WHERE name = ? COLLATE NOCASE", (clean,)
            ).fetchone()
            if exists:
                raise ValueError("已存在同名合集")
            cur = self._db.execute(
                "INSERT INTO collections (name, created_at) VALUES (?, ?)",
                (clean, now),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def rename_collection(self, collection_id: int, name: str) -> bool:
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("合集名称不能为空")
        if len(clean) > 60:
            raise ValueError("合集名称太长了（最多 60 个字符）")
        with self._lock:
            exists = self._db.execute(
                "SELECT id FROM collections WHERE name = ? COLLATE NOCASE AND id != ?",
                (clean, collection_id),
            ).fetchone()
            if exists:
                raise ValueError("已存在同名合集")
            cur = self._db.execute(
                "UPDATE collections SET name = ? WHERE id = ?", (clean, collection_id)
            )
            self._db.commit()
            return cur.rowcount > 0

    def delete_collection(self, collection_id: int) -> bool:
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM collections WHERE id = ?", (collection_id,)
            )
            self._db.commit()
            return cur.rowcount > 0

    def collections_for_game(self, game_id: int) -> list[Collection]:
        with self._lock:
            rows = self._db.execute(
                "SELECT c.id, c.name, c.created_at FROM collections c "
                "JOIN game_collections gc ON gc.collection_id = c.id "
                "WHERE gc.game_id = ? ORDER BY c.created_at ASC, c.id ASC",
                (game_id,),
            ).fetchall()
        return [
            Collection(
                id=int(row["id"]),
                name=row["name"],
                created_at=int(row["created_at"] or 0),
            )
            for row in rows
        ]

    def add_game_to_collection(self, game_id: int, collection_id: int) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO game_collections "
                "(game_id, collection_id, added_at) VALUES (?, ?, ?)",
                (game_id, collection_id, int(time.time())),
            )
            self._db.commit()

    def remove_game_from_collection(self, game_id: int, collection_id: int) -> None:
        with self._lock:
            self._db.execute(
                "DELETE FROM game_collections WHERE game_id = ? AND collection_id = ?",
                (game_id, collection_id),
            )
            self._db.commit()

    def set_game_collections(self, game_id: int, collection_ids: list[int]) -> None:
        wanted = sorted({int(cid) for cid in collection_ids})
        now = int(time.time())
        with self._lock:
            self._db.execute(
                "DELETE FROM game_collections WHERE game_id = ?", (game_id,)
            )
            for collection_id in wanted:
                self._db.execute(
                    "INSERT OR IGNORE INTO game_collections "
                    "(game_id, collection_id, added_at) VALUES (?, ?, ?)",
                    (game_id, collection_id, now),
                )
            self._db.commit()

    # ------------------------------------------------------------------
    # save paths and per-game save settings
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_save_path(row: sqlite3.Row) -> SavePath:
        return SavePath(
            id=int(row["id"]),
            game_id=int(row["game_id"]),
            label=row["label"] or "",
            path_type=row["path_type"] or "linux",
            raw_path=row["raw_path"] or "",
            enabled=bool(row["enabled"]),
            created_at=int(row["created_at"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )

    def list_save_paths(self, game_id: int) -> list[SavePath]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, game_id, label, path_type, raw_path, enabled, "
                "created_at, updated_at FROM game_save_paths "
                "WHERE game_id = ? ORDER BY id ASC",
                (game_id,),
            ).fetchall()
        return [self._row_to_save_path(row) for row in rows]

    def get_save_path(self, path_id: int) -> SavePath | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, game_id, label, path_type, raw_path, enabled, "
                "created_at, updated_at FROM game_save_paths WHERE id = ?",
                (path_id,),
            ).fetchone()
        return self._row_to_save_path(row) if row else None

    def add_save_path(
        self,
        game_id: int,
        label: str,
        path_type: str,
        raw_path: str,
        enabled: bool = True,
    ) -> int:
        now = int(time.time())
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO game_save_paths "
                "(game_id, label, path_type, raw_path, enabled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    game_id,
                    str(label or ""),
                    str(path_type or "linux"),
                    str(raw_path or ""),
                    int(bool(enabled)),
                    now,
                    now,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def update_save_path(self, path_id: int, **fields) -> bool:
        allowed = {"label", "path_type", "raw_path", "enabled"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_save_path(path_id) is not None
        if "enabled" in updates:
            updates["enabled"] = int(bool(updates["enabled"]))
        updates["updated_at"] = int(time.time())
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._lock:
            cur = self._db.execute(
                f"UPDATE game_save_paths SET {assignments} WHERE id = ?",
                (*updates.values(), path_id),
            )
            self._db.commit()
            return cur.rowcount > 0

    def delete_save_path(self, path_id: int) -> bool:
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM game_save_paths WHERE id = ?", (path_id,)
            )
            self._db.commit()
            return cur.rowcount > 0

    def get_auto_backup(self, game_id: int) -> bool:
        """Whether automatic save backup is enabled for a game (default on)."""
        with self._lock:
            row = self._db.execute(
                "SELECT auto_backup FROM game_save_settings WHERE game_id = ?",
                (game_id,),
            ).fetchone()
        if row is None:
            return bool(AUTO_BACKUP_DEFAULT)
        return bool(row["auto_backup"])

    def set_auto_backup(self, game_id: int, enabled: bool) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO game_save_settings (game_id, auto_backup, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(game_id) DO UPDATE SET "
                "auto_backup = excluded.auto_backup, updated_at = excluded.updated_at",
                (game_id, int(bool(enabled)), int(time.time())),
            )
            self._db.commit()

    # ------------------------------------------------------------------
    # save snapshots
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> SaveSnapshot:
        return SaveSnapshot(
            id=int(row["id"]),
            game_id=int(row["game_id"]),
            file_path=row["file_path"] or "",
            trigger_type=row["trigger_type"] or "manual",
            created_at=int(row["created_at"] or 0),
            size_bytes=int(row["size_bytes"] or 0),
            file_count=int(row["file_count"] or 0),
            content_hash=row["content_hash"] or "",
            note=row["note"] or "",
        )

    def add_snapshot(
        self,
        game_id: int,
        file_path: str,
        trigger_type: str,
        created_at: int,
        size_bytes: int,
        file_count: int,
        content_hash: str,
        note: str = "",
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO save_snapshots "
                "(game_id, file_path, trigger_type, created_at, size_bytes, "
                "file_count, content_hash, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(game_id),
                    str(file_path or ""),
                    str(trigger_type or "manual"),
                    int(created_at or 0),
                    int(size_bytes or 0),
                    int(file_count or 0),
                    str(content_hash or ""),
                    str(note or ""),
                ),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def get_snapshot(self, snapshot_id: int) -> SaveSnapshot | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, game_id, file_path, trigger_type, created_at, "
                "size_bytes, file_count, content_hash, note "
                "FROM save_snapshots WHERE id = ?",
                (int(snapshot_id),),
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

    def list_snapshots(self, game_id: int) -> list[SaveSnapshot]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, game_id, file_path, trigger_type, created_at, "
                "size_bytes, file_count, content_hash, note "
                "FROM save_snapshots WHERE game_id = ? "
                "ORDER BY created_at DESC, id DESC",
                (int(game_id),),
            ).fetchall()
        return [self._row_to_snapshot(row) for row in rows]

    def latest_snapshot(self, game_id: int) -> SaveSnapshot | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, game_id, file_path, trigger_type, created_at, "
                "size_bytes, file_count, content_hash, note "
                "FROM save_snapshots WHERE game_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (int(game_id),),
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

    def delete_snapshot(self, snapshot_id: int) -> bool:
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM save_snapshots WHERE id = ?", (int(snapshot_id),)
            )
            self._db.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # generic metadata cache
    # ------------------------------------------------------------------
    def cache_get(self, key: str, max_age: int) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT value, ts FROM meta_cache WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        if int(time.time()) - int(row["ts"]) > max_age:
            return None
        return row["value"]

    def cache_put(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO meta_cache (key, value, ts) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, ts = excluded.ts",
                (key, value, int(time.time())),
            )
            self._db.commit()

    def reopen(self) -> None:
        """Close and reopen the database connection (e.g. after restoring files)."""
        with self._lock:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
        self.__init__(self.path)

    def close(self) -> None:
        with self._lock:
            self._db.close()
