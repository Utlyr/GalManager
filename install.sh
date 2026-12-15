#!/usr/bin/env bash
# Install GalManager for the current user (or $PREFIX).
#   ./install.sh              install to ~/.local
#   PREFIX=/usr ./install.sh  system-wide (needs root)
#   ./install.sh --uninstall  remove installed files (keeps your library data)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
APP_DIR="$PREFIX/share/galmanager"
BIN="$PREFIX/bin/galmanager"
DESKTOP_DIR="$PREFIX/share/applications"
DESKTOP="$DESKTOP_DIR/io.github.galmanager.GalManager.desktop"
ICON_DIR="$PREFIX/share/icons/hicolor/scalable/apps"
ICON="$ICON_DIR/io.github.galmanager.GalManager.svg"

if [[ "${1:-}" == "--uninstall" ]]; then
  rm -rf "$APP_DIR" "$BIN" "$DESKTOP" "$ICON"
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -qtf "$PREFIX/share/icons/hicolor" 2>/dev/null || true
  echo "已卸载 GalManager（游戏库数据仍保留在 ~/.local/share/galmanager）"
  exit 0
fi

missing=()
command -v python3 >/dev/null 2>&1 || missing+=("python3")
command -v wine >/dev/null 2>&1 || missing+=("wine")
python3 - <<'PY' 2>/dev/null || missing+=("python3-gobject + gtk4 + libadwaita")
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw
PY

if ((${#missing[@]})); then
  echo "缺少依赖：${missing[*]}" >&2
  echo "  Arch:          sudo pacman -S --needed python-gobject gtk4 libadwaita wine" >&2
  echo "  Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 wine" >&2
  echo "  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita wine" >&2
  exit 1
fi

install -d "$APP_DIR" "$(dirname "$BIN")" "$DESKTOP_DIR" "$ICON_DIR"
rm -rf "$APP_DIR/galmanager"
cp -a "$REPO/galmanager" "$APP_DIR/"
find "$APP_DIR" -type d -name "__pycache__" -prune -exec rm -rf {} + 2>/dev/null || true

cat > "$BIN" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$APP_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m galmanager "\$@"
EOF
chmod 755 "$BIN"

install -m 644 "$REPO/data/io.github.galmanager.GalManager.desktop" "$DESKTOP"
install -m 644 "$REPO/data/icons/hicolor/scalable/apps/io.github.galmanager.GalManager.svg" "$ICON"

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -qtf "$PREFIX/share/icons/hicolor" 2>/dev/null || true

echo "已安装到 $APP_DIR"
echo "启动命令：$BIN"
echo "也可以从应用菜单中打开「GalManager」。"
if ! command -v wine >/dev/null 2>&1; then
  echo "提醒：还没有安装 wine，游戏将无法启动。" >&2
fi
