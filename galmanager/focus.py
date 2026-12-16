"""Detect which window currently has keyboard focus (X11 / Wayland).

The launcher can optionally count playtime only while the game window is
focused.  This module isolates the desktop-specific querying behind a small
interface and keeps parsing helpers pure so they can be unit tested.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass


class FocusError(Exception):
    """The focus backend could not be queried."""


@dataclass
class ActiveWindow:
    pid: int = 0
    title: str = ""
    wm_class: str = ""
    address: str = ""
    backend: str = ""


# ---------------------------------------------------------------------------
# pure parsers (unit-testable)
# ---------------------------------------------------------------------------

def parse_hyprland_active(raw: str) -> ActiveWindow | None:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return None
    if not isinstance(data, dict) or not data:
        return None
    if data.get("mapped") is False or data.get("hidden") is True:
        return None
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    title = str(data.get("title") or "")
    wm_class = str(data.get("class") or data.get("initialClass") or "")
    address = str(data.get("address") or "")
    if not (pid or title or wm_class):
        return None
    return ActiveWindow(
        pid=pid,
        title=title,
        wm_class=wm_class,
        address=address,
        backend="hyprland",
    )


def _find_focused_sway(node) -> dict | None:
    if not isinstance(node, dict):
        return None
    if node.get("focused") and node.get("type") in ("con", "floating_con"):
        return node
    for child in node.get("nodes") or []:
        found = _find_focused_sway(child)
        if found is not None:
            return found
    for child in node.get("floating_nodes") or []:
        found = _find_focused_sway(child)
        if found is not None:
            return found
    return None


def parse_sway_active(raw: str) -> ActiveWindow | None:
    try:
        tree = json.loads(raw or "{}")
    except ValueError:
        return None
    node = _find_focused_sway(tree)
    if node is None:
        return None
    props = node.get("window_properties") or {}
    try:
        pid = int(node.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    title = str(node.get("name") or props.get("title") or "")
    wm_class = str(
        node.get("app_id")
        or props.get("class")
        or props.get("instance")
        or ""
    )
    if not (pid or title or wm_class):
        return None
    return ActiveWindow(
        pid=pid,
        title=title,
        wm_class=wm_class,
        address=str(node.get("id") or ""),
        backend="sway",
    )


_XPROP_ID = re.compile(r"(0x[0-9a-fA-F]+)")


def parse_xprop_active_id(raw: str) -> str:
    if not raw or "not found" in raw.lower():
        return ""
    match = _XPROP_ID.search(raw)
    if not match:
        return ""
    value = match.group(1).lower()
    return "" if value in ("0x0", "0x00") else value


def parse_xprop_window(raw: str) -> ActiveWindow | None:
    text = raw or ""
    pid = 0
    match = re.search(r"_NET_WM_PID(?:\([^)]*\))?\s*=\s*(\d+)", text)
    if match:
        try:
            pid = int(match.group(1))
        except ValueError:
            pid = 0
    wm_class = ""
    match = re.search(r"WM_CLASS(?:\([^)]*\))?\s*=\s*(.+)", text)
    if match:
        values = re.findall(r'"([^"]*)"', match.group(1))
        wm_class = " ".join(v for v in values if v) or match.group(1).strip()
    title = ""
    for name in ("_NET_WM_NAME", "WM_NAME"):
        match = re.search(rf"{name}(?:\([^)]*\))?\s*=\s*(.+)", text)
        if match:
            line = match.group(1).strip()
            quoted = re.findall(r'"([^"]*)"', line)
            title = quoted[0] if quoted else line
            if title:
                break
    if not (pid or title or wm_class):
        return None
    return ActiveWindow(pid=pid, title=title, wm_class=wm_class, backend="x11")


# ---------------------------------------------------------------------------
# monitor
# ---------------------------------------------------------------------------

def detect_backend(env: dict[str, str] | None = None, which=shutil.which) -> str | None:
    env = os.environ if env is None else env
    if env.get("HYPRLAND_INSTANCE_SIGNATURE") and which("hyprctl"):
        return "hyprland"
    if env.get("SWAYSOCK") and which("swaymsg"):
        return "sway"
    if env.get("KDE_FULL_SESSION") and which("kdotool"):
        return "kdotool"
    if env.get("DISPLAY"):
        if which("xprop"):
            return "x11-xprop"
        if which("xdotool"):
            return "x11-xdotool"
    return None


BACKEND_LABELS = {
    "hyprland": "Hyprland",
    "sway": "Sway",
    "kdotool": "KDE Wayland (kdotool)",
    "x11-xprop": "X11 (xprop)",
    "x11-xdotool": "X11 (xdotool)",
}


class FocusMonitor:
    """Query the currently focused window through the active desktop backend."""

    def __init__(self, backend: str | None = None, timeout: float = 1.5) -> None:
        self.backend = backend if backend is not None else (detect_backend() or "")
        self.timeout = timeout

    def available(self) -> bool:
        return self.backend in BACKEND_LABELS

    def label(self) -> str:
        return BACKEND_LABELS.get(self.backend, "") or "不可用"

    def _run(self, args: list[str]) -> str:
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise FocusError(str(exc)) from exc
        if result.returncode != 0:
            raise FocusError(result.stderr.strip() or f"{args[0]} 返回 {result.returncode}")
        return result.stdout

    def _active_hyprland(self) -> ActiveWindow | None:
        out = self._run(["hyprctl", "activewindow", "-j"])
        window = parse_hyprland_active(out)
        if window is None and out.strip().startswith("{"):
            # Empty object means no active window.
            try:
                data = json.loads(out)
            except ValueError as exc:
                raise FocusError("无法解析 hyprctl 输出") from exc
            if isinstance(data, dict) and not data:
                return None
        return window

    def _active_sway(self) -> ActiveWindow | None:
        return parse_sway_active(self._run(["swaymsg", "-t", "get_tree", "-r"]))

    def _active_xprop(self) -> ActiveWindow | None:
        root = self._run(["xprop", "-root", "_NET_ACTIVE_WINDOW"])
        window_id = parse_xprop_active_id(root)
        if not window_id:
            return None
        props = self._run(
            [
                "xprop",
                "-id",
                window_id,
                "-notype",
                "_NET_WM_PID",
                "WM_CLASS",
                "_NET_WM_NAME",
                "WM_NAME",
            ]
        )
        window = parse_xprop_window(props)
        if window is not None:
            window.address = window_id
        return window

    def _active_xdotool(self) -> ActiveWindow | None:
        window_id = self._run(["xdotool", "getactivewindow"]).strip()
        if not window_id:
            return None
        try:
            pid_text = self._run(["xdotool", "getwindowpid", window_id]).strip()
            pid = int(pid_text) if pid_text.isdigit() else 0
        except FocusError:
            pid = 0
        try:
            title = self._run(["xdotool", "getwindowname", window_id]).strip()
        except FocusError:
            title = ""
        try:
            wm_class = self._run(
                ["xdotool", "getwindowclassname", window_id]
            ).strip()
        except FocusError:
            wm_class = ""
        if not (pid or title or wm_class):
            return None
        return ActiveWindow(
            pid=pid,
            title=title,
            wm_class=wm_class,
            address=window_id,
            backend="x11-xdotool",
        )

    def _active_kdotool(self) -> ActiveWindow | None:
        window_id = self._run(["kdotool", "getactivewindow"]).strip()
        if not window_id:
            return None
        try:
            pid_text = self._run(["kdotool", "getwindowpid", window_id]).strip()
            pid = int(pid_text) if pid_text.isdigit() else 0
        except FocusError:
            pid = 0
        try:
            title = self._run(["kdotool", "getwindowname", window_id]).strip()
        except FocusError:
            title = ""
        try:
            wm_class = self._run(
                ["kdotool", "getwindowclassname", window_id]
            ).strip()
        except FocusError:
            wm_class = ""
        if not (pid or title or wm_class):
            return None
        return ActiveWindow(
            pid=pid,
            title=title,
            wm_class=wm_class,
            address=window_id,
            backend="kdotool",
        )

    def active_window(self) -> ActiveWindow | None:
        if self.backend == "hyprland":
            return self._active_hyprland()
        if self.backend == "sway":
            return self._active_sway()
        if self.backend == "x11-xprop":
            return self._active_xprop()
        if self.backend == "x11-xdotool":
            return self._active_xdotool()
        if self.backend == "kdotool":
            return self._active_kdotool()
        raise FocusError("没有可用的窗口焦点检测后端")


def window_matches(
    window: ActiveWindow | None,
    *,
    pids: set[int],
    marker: str,
    window_hint_title: str = "",
) -> bool:
    """Whether `window` belongs to the game identified by `pids` and names.

    Matching by PID is authoritative.  If the window reports a PID that is not
    part of the game, do not fall back to fuzzy title matching: another
    application (including GalManager itself) may be displaying the same title.
    Name matching is only used when the window has no PID at all; Wine windows
    whose PID is a Wine process are additionally allowed by the launcher.
    """
    if window is None:
        return False
    if window.pid and window.pid in pids:
        return True
    if window.pid and window.pid not in pids:
        return False
    haystack = f"{window.wm_class} {window.title}".casefold()
    if not haystack.strip():
        return False
    marker = (marker or "").strip().casefold()
    if marker and marker in haystack:
        return True
    stem = marker.rsplit(".", 1)[0] if "." in marker else marker
    if len(stem) >= 3 and stem in haystack:
        return True
    title = (window_hint_title or "").strip().casefold()
    if len(title) >= 3 and title in haystack:
        return True
    return False
