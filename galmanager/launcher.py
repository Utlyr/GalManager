"""Launch games through Wine and track how long they run."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .db import Library
from .models import Game


class LaunchError(Exception):
    pass


@dataclass
class RunningGame:
    game_id: int
    session_id: int
    pid: int
    pgid: int
    started_at: float
    marker: str
    launch_mode: str = "exec"
    popen: subprocess.Popen | None = None
    exit_code: int | None = None
    stopping: bool = False
    last_heartbeat: float = field(default_factory=time.time)

    @property
    def elapsed(self) -> float:
        return max(0.0, time.time() - self.started_at)


def _proc_state(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
    except OSError:
        return ""
    try:
        return data.rsplit(b")", 1)[1].split()[0].decode("ascii", "replace")
    except (IndexError, ValueError):
        return ""


def pid_alive(pid: int) -> bool:
    state = _proc_state(pid)
    return bool(state) and state != "Z"


_LOCALE_CACHE: tuple[float, set[str]] | None = None


def _system_locales() -> set[str]:
    """Normalized `locale -a` output, cached for a minute."""
    global _LOCALE_CACHE
    now = time.time()
    if _LOCALE_CACHE is not None and now - _LOCALE_CACHE[0] < 60:
        return _LOCALE_CACHE[1]
    try:
        out = subprocess.run(
            ["locale", "-a"], capture_output=True, text=True, timeout=3
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    values = {
        re.sub(r"[-.]", "", line.strip().lower())
        for line in out.splitlines()
        if line.strip()
    }
    _LOCALE_CACHE = (now, values)
    return values


def _normalize_locale(name: str) -> str:
    return re.sub(r"[-.]", "", name.strip().lower())


def _locale_supported(locale: str) -> bool:
    """Whether `locale` is installed on the system.

    Wine uses the process locale to convert Unix paths.  Forcing an
    uninstalled locale (for example ja_JP.UTF-8 on a system with only
    zh_CN.utf8) breaks paths containing CJK characters and makes games fail
    to start.  When `locale -a` cannot be read we optimistically keep it.
    """
    locale = (locale or "").strip()
    if not locale:
        return False
    if locale == "POSIX":
        return True
    available = _system_locales()
    if not available:
        return True
    return _normalize_locale(locale) in available


def _wine_pids(basename: str) -> list[int]:
    """PIDs of Windows programs run by Wine whose command line names `basename`.

    Only processes whose executable is a Wine loader are considered, so a
    terminal or editor that merely mentions "game.exe" is never touched.
    """
    if not basename:
        return []
    needle = basename.casefold()
    pattern = re.compile(r"(^|[/\s\"'=])" + re.escape(needle) + r"($|[\s\"'])")
    hits: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return hits
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == os.getpid():
            continue
        if _proc_state(pid) in ("Z", ""):
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        if not raw:
            continue
        cmdline = raw.replace(b"\0", b" ").decode("utf-8", "replace")
        if needle not in cmdline.casefold():
            continue
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        if "wine" not in os.path.basename(exe).lower():
            continue
        normalized = cmdline.replace("\\", "/")
        if pattern.search(normalized):
            hits.append(pid)
    return hits


class Launcher:
    """Owns the game processes and the playtime accounting."""

    POLL_INTERVAL = 2.0
    HEARTBEAT_INTERVAL = 15.0

    def __init__(self, library: Library, settings) -> None:
        self.library = library
        self.settings = settings
        self._running: dict[int, RunningGame] = {}
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.on_started: list[Callable[[Game, RunningGame], None]] = []
        self.on_finished: list[Callable[[int, int, int | None], None]] = []
        self.on_error: list[Callable[[int, str], None]] = []

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def wine_binary(self, game: Game | None = None) -> str:
        if game and game.wine_binary.strip():
            return game.wine_binary.strip()
        return (self.settings.get("wine_binary") or "wine").strip() or "wine"

    def wine_prefix(self, game: Game | None = None) -> str:
        if game and game.wine_prefix.strip():
            return os.path.expanduser(game.wine_prefix.strip())
        return os.path.expanduser((self.settings.get("default_prefix") or "").strip())

    def resolved_wine(self, game: Game | None = None) -> str | None:
        binary = self.wine_binary(game)
        if os.path.isabs(binary):
            return binary if os.access(binary, os.X_OK) else None
        return shutil.which(binary)

    def build_command(self, game: Game) -> list[str]:
        wine = self.wine_binary(game)
        exe = os.path.expanduser(game.exe_path)
        if game.launch_mode == "start":
            cmd = [wine, "start", "/unix", exe]
        else:
            cmd = [wine, exe]
        if game.args.strip():
            try:
                cmd.extend(shlex.split(game.args))
            except ValueError:
                cmd.append(game.args.strip())
        return cmd

    def build_env(self, game: Game) -> dict[str, str]:
        env = os.environ.copy()
        debug = (self.settings.get("wine_debug") or "").strip()
        if debug:
            env.setdefault("WINEDEBUG", debug)
        prefix = self.wine_prefix(game)
        if prefix:
            env["WINEPREFIX"] = prefix
        locale = game.locale.strip()
        if locale and _locale_supported(locale):
            env["LANG"] = locale
            env["LC_ALL"] = locale
        for key, value in game.env.items():
            if isinstance(value, (str, int, float)):
                env[str(key)] = str(value)
        return env

    def preflight(self, game: Game) -> list[str]:
        """Non-fatal warnings shown before launching."""
        warnings: list[str] = []
        if not os.path.isfile(os.path.expanduser(game.exe_path)):
            warnings.append("找不到游戏可执行文件")
        if self.resolved_wine(game) is None:
            warnings.append(f"找不到 Wine 可执行文件：{self.wine_binary(game)}")
        locale = game.locale.strip()
        if locale and not _locale_supported(locale):
            warnings.append(
                f"系统未生成 {locale} 语言环境，将改用系统默认语言环境"
            )
        return warnings

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def start_watcher(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._watch_loop, name="game-watcher", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        # Persist whatever time was accumulated so a reboot never loses it.
        with self._lock:
            running = list(self._running.values())
        for run in running:
            self.library.heartbeat(run.session_id)

    # ------------------------------------------------------------------
    # launch / stop
    # ------------------------------------------------------------------
    def is_running(self, game_id: int) -> bool:
        with self._lock:
            return game_id in self._running

    def running_ids(self) -> set[int]:
        with self._lock:
            return set(self._running)

    def elapsed(self, game_id: int) -> float:
        with self._lock:
            run = self._running.get(game_id)
        return run.elapsed if run else 0.0

    def launch(self, game: Game) -> RunningGame:
        with self._lock:
            if game.id in self._running:
                raise LaunchError("游戏已经在运行了")

        exe = os.path.expanduser(game.exe_path)
        if not os.path.isfile(exe):
            raise LaunchError(f"找不到可执行文件：{exe}")

        wine_path = self.resolved_wine(game)
        if wine_path is None:
            raise LaunchError(
                f"找不到 Wine（{self.wine_binary(game)}）。请确认已安装 wine 或在设置中修改路径。"
            )

        command = self.build_command(game)
        command[0] = wine_path

        env = self.build_env(game)
        work_dir = os.path.expanduser(game.work_dir or os.path.dirname(exe) or ".")
        if not os.path.isdir(work_dir):
            work_dir = os.path.dirname(exe)

        session_id = self.library.start_session(game.id)
        try:
            popen = subprocess.Popen(
                command,
                cwd=work_dir,
                env=env,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            self.library.end_session(session_id, -1)
            raise LaunchError(f"启动失败：{exc}") from exc

        marker = os.path.basename(exe)
        run = RunningGame(
            game_id=game.id,
            session_id=session_id,
            pid=popen.pid,
            pgid=popen.pid,
            started_at=time.time(),
            marker=marker,
            launch_mode=game.launch_mode or "exec",
            popen=popen,
        )
        with self._lock:
            self._running[game.id] = run
        self.library.touch_played(game.id)
        self.start_watcher()
        for callback in self.on_started:
            _safe_call(callback, game, run)
        return run

    def stop(self, game_id: int) -> None:
        with self._lock:
            run = self._running.get(game_id)
        if not run:
            return
        run.stopping = True

        def _kill() -> None:
            pids = set(_wine_pids(run.marker))
            if pid_alive(run.pid):
                pids.add(run.pid)
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            try:
                os.killpg(run.pgid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.time() + 6
            while time.time() < deadline:
                if not _wine_pids(run.marker) and not pid_alive(run.pid):
                    break
                time.sleep(0.4)
            for pid in set(_wine_pids(run.marker)) | ({run.pid} if pid_alive(run.pid) else set()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            try:
                os.killpg(run.pgid, signal.SIGKILL)
            except OSError:
                pass

        threading.Thread(target=_kill, name="game-stopper", daemon=True).start()

    # ------------------------------------------------------------------
    # monitoring
    # ------------------------------------------------------------------
    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                runs = list(self._running.values())
            for run in runs:
                try:
                    self._tick(run)
                except Exception:  # pragma: no cover - keep the watcher alive
                    pass
            self._stop_event.wait(self.POLL_INTERVAL)

    def _tick(self, run: RunningGame) -> None:
        now = time.time()
        if now - run.last_heartbeat >= self.HEARTBEAT_INTERVAL:
            run.last_heartbeat = now
            self.library.heartbeat(run.session_id)

        direct_alive = False
        if run.popen is not None:
            code = run.popen.poll()
            if code is None:
                direct_alive = True
            elif run.exit_code is None or run.launch_mode != "start":
                run.exit_code = code
        # "wine start /unix" detaches: the real game process is a Windows
        # program under Wine whose command line still names our exe.
        detached_alive = bool(_wine_pids(run.marker))
        if direct_alive or detached_alive:
            return

        # Finished.
        with self._lock:
            self._running.pop(run.game_id, None)
        exit_code = None if run.launch_mode == "start" else run.exit_code
        duration = self.library.end_session(run.session_id, exit_code)
        for callback in self.on_finished:
            _safe_call(callback, run.game_id, duration, exit_code)


def _safe_call(callback, *args) -> None:
    try:
        callback(*args)
    except Exception:  # pragma: no cover
        pass
