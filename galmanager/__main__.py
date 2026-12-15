"""Entry point: `python3 -m galmanager` (also used by the AppImage)."""

from __future__ import annotations

import os
import subprocess
import sys

from . import APP_NAME, __version__

USAGE = """\
{name} {version} — Linux 下的本地 galgame 管理器

用法：
  galmanager [选项] [游戏.exe]

选项：
  -h, --help       显示这份帮助
  -V, --version    显示版本号
      --check      检查运行环境（Python / PyGObject / GTK4 / libadwaita / Wine）
      --data-dir   显示数据目录

把 .exe 路径作为参数传入时，会直接打开「添加游戏」对话框，
因此也可以在文件管理器里把 GalManager 设为 exe 的打开方式。
""".format(name=APP_NAME, version=__version__)


def _gui_error(message: str) -> None:
    """Best-effort graphical error for menu-launched AppImages."""
    for command in (
        ["zenity", "--error", "--title", APP_NAME, "--text", message],
        ["kdialog", "--title", APP_NAME, "--error", message],
        ["notify-send", APP_NAME, message],
    ):
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except (OSError, FileNotFoundError):
            continue


def _report_missing_dependency(exc: BaseException) -> None:
    message = (
        "GalManager 无法启动：缺少 Python 的 GTK 绑定。\n\n"
        f"错误：{exc}\n\n"
        "请安装 GTK4 / libadwaita 的运行依赖：\n"
        "  Arch:          sudo pacman -S python-gobject gtk4 libadwaita\n"
        "  Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1\n"
        "  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita\n\n"
        "安装后可以直接运行：galmanager --check"
    )
    print(message, file=sys.stderr)
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        _gui_error(message)


def _check_environment() -> int:
    """Print a small runtime report; exit code 1 when something is missing."""
    ok = True
    print(f"{APP_NAME} {__version__}")
    print(f"Python           : {sys.version.split()[0]} ({sys.executable})")
    try:
        import gi

        print(f"PyGObject        : {gi.__version__}")
    except ImportError as exc:
        print(f"PyGObject        : 缺失（{exc}）")
        return 1

    namespace_versions = {
        "Gtk": "4.0",
        "Adw": "1",
        "Pango": "1.0",
        "GdkPixbuf": "2.0",
    }
    for namespace, wanted in namespace_versions.items():
        try:
            gi.require_version(namespace, wanted)
            module = __import__("gi.repository", fromlist=[namespace])
            obj = getattr(module, namespace)
            version = ".".join(
                str(part)
                for part in (
                    getattr(obj, "MAJOR_VERSION", ""),
                    getattr(obj, "MINOR_VERSION", ""),
                    getattr(obj, "MICRO_VERSION", ""),
                )
                if part != ""
            )
            print(f"{namespace:<16} : {version or '已安装'}")
        except (ImportError, ValueError) as exc:
            print(f"{namespace:<16} : 缺失（{exc}）")
            ok = False

    wine = None
    for candidate in ("wine", "wine-stable", "wine-staging"):
        try:
            result = subprocess.run(
                [candidate, "--version"], capture_output=True, text=True, timeout=8
            )
            if result.returncode == 0 and result.stdout.strip():
                wine = result.stdout.strip()
                break
        except (OSError, subprocess.SubprocessError):
            continue
    print(f"Wine             : {wine or '未找到（游戏将无法启动）'}")
    if wine is None:
        ok = False

    from .config import data_dir

    try:
        directory = data_dir()
        print(f"数据目录         : {directory}")
        probe = directory / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print("数据目录可写     : 是")
    except OSError as exc:
        print(f"数据目录可写     : 否（{exc}）")
        ok = False

    print("状态             : " + ("一切正常" if ok else "缺少依赖，请参考上面的提示"))
    return 0 if ok else 1


def _print_data_dir() -> int:
    from .config import data_dir

    print(data_dir())
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]

    if args and args[0] in ("-V", "--version"):
        print(f"{APP_NAME} {__version__}")
        return 0
    if args and args[0] in ("-h", "--help"):
        print(USAGE, end="")
        return 0
    if args and args[0] == "--check":
        return _check_environment()
    if args and args[0] == "--data-dir":
        return _print_data_dir()

    try:
        from .app import GalApp
    except ImportError as exc:  # missing PyGObject / GTK / libadwaita
        _report_missing_dependency(exc)
        return 1

    app = GalApp()
    return app.run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
