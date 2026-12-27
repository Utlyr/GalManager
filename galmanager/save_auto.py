"""Background orchestration for automatic save backups.

The module is GTK-free: the UI layer supplies callbacks and marshals them back
to the GTK main thread itself.  A snapshot attempt never raises into the caller
and never blocks the launch / stop flow; failures are logged and delivered to
``on_error`` for a toast.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from . import save_backups
from .db import Library

LOGGER = logging.getLogger("galmanager-save-auto")

PHASE_BEFORE = "before_launch"
PHASE_AFTER = "after_play"
VALID_PHASES: tuple[str, ...] = (PHASE_BEFORE, PHASE_AFTER)


class AutoBackupManager:
    """Runs pre-launch / post-play automatic snapshots off the caller thread."""

    def __init__(
        self,
        library: Library,
        settings=None,
        *,
        on_result: Callable[[int, str, object], None] | None = None,
        on_error: Callable[[int, str, BaseException], None] | None = None,
    ) -> None:
        self.library = library
        self.settings = settings
        self._on_result = on_result
        self._on_error = on_error
        self._lock = threading.RLock()
        self._game_locks: dict[int, threading.RLock] = {}
        self._threads: set[threading.Thread] = set()

    def _game_lock(self, game_id: int) -> threading.RLock:
        with self._lock:
            lock = self._game_locks.get(game_id)
            if lock is None:
                lock = threading.RLock()
                self._game_locks[game_id] = lock
            return lock

    def trigger(self, game_id: int, phase: str) -> threading.Thread:
        """Start one background automatic backup attempt.

        Returns immediately with the worker thread.  Deferred until the worker
        runs: the auto-backup toggle / configured paths / game existence checks
        are all performed inside the service layer so the caller (usually the
        GTK thread) does no filesystem or database work.
        """
        game_id = int(game_id)
        if phase not in VALID_PHASES:
            raise ValueError(f"unknown auto backup phase: {phase!r}")

        def worker() -> None:
            current = threading.current_thread()
            try:
                lock = self._game_lock(game_id)
                with lock:
                    # The game may have been removed while it was running.
                    if self.library.get_game(game_id) is None:
                        return
                    if phase == PHASE_BEFORE:
                        result = save_backups.auto_backup_before_launch(
                            self.library, game_id, self.settings
                        )
                    else:
                        result = save_backups.auto_backup_after_play(
                            self.library, game_id, self.settings
                        )
                if result is not None:
                    self._dispatch(self._on_result, game_id, phase, result)
            except Exception as exc:  # noqa: BLE001 - backup must not break launch
                LOGGER.warning(
                    "自动存档备份失败：game_id=%s phase=%s error=%s",
                    game_id,
                    phase,
                    exc,
                )
                self._dispatch(self._on_error, game_id, phase, exc)
            finally:
                with self._lock:
                    self._threads.discard(current)

        thread = threading.Thread(
            target=worker,
            name=f"galmanager-auto-backup-{game_id}-{phase}",
            daemon=True,
        )
        with self._lock:
            self._threads.add(thread)
        thread.start()
        return thread

    @staticmethod
    def _dispatch(callback, *args) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:  # pragma: no cover - UI callback must not kill worker
            LOGGER.exception("自动备份回调执行失败")

    def wait(self, timeout: float = 5.0) -> bool:
        """Join all spawned workers (used by tests and orderly shutdown)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                threads = list(self._threads)
            if not threads:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            for thread in threads:
                thread.join(min(remaining, 0.2))
                with self._lock:
                    if thread not in self._threads:
                        break
