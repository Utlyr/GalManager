#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# GalManager → AppImage 一键打包
#
#   ./package-appimage.sh                 生成 dist/GalManager-<版本>-<架构>.AppImage
#   ./package-appimage.sh --install       打包并集成到 ~/AppImages（应用菜单 + 命令）
#   ./package-appimage.sh --uninstall     移除菜单集成（不删除游戏数据）
#   ./package-appimage.sh --keep          保留 build/appimage/AppDir 便于检查
#   ./package-appimage.sh -o /tmp/out     指定输出目录
#   ./package-appimage.sh --no-download   不联网，使用已下载/已安装的 appimagetool
#   ARCH=aarch64 ./package-appimage.sh     交叉打包（需对应架构的 appimagetool）
#
# 依赖：python3、curl 或 wget、mksquashfs（squashfs-tools）、
#       rsvg-convert / ImageMagick 之一（把 SVG 图标转成 PNG）。
# 说明：应用本身与运行时依赖见 README；本 AppImage 打包的是 GalManager 自身，
#       运行所需的 GTK4 / libadwaita / PyGObject 由系统提供（--check 可自检）。
# ---------------------------------------------------------------------------
set -euo pipefail

APP_ID="io.github.galmanager.GalManager"
APP_NAME="GalManager"
APPIMAGE_TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous"
RUNTIME_URL="${RUNTIME_URL:-https://github.com/AppImage/type2-runtime/releases/download/continuous}"

REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
cd "$REPO_DIR"

ARCH="${ARCH:-$(uname -m)}"
DIST_DIR="${DIST_DIR:-$REPO_DIR/dist}"
BUILD_DIR="$REPO_DIR/build/appimage"
APPDIR="$BUILD_DIR/AppDir"
TOOLS_DIR="$BUILD_DIR/tools"
KEEP_APPDIR=0
ALLOW_DOWNLOAD=1
DO_INSTALL=0
DO_UNINSTALL=0

log()  { printf '\033[1;35m[appimage]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33m[appimage]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[appimage]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
GalManager → AppImage 一键打包

用法：
  ./package-appimage.sh [选项]

选项：
  -o, --output DIR    输出目录（默认 dist/）
  --install           打包后集成到 ~/AppImages（应用菜单 + galmanager 命令）
  --uninstall         移除应用菜单集成（不删除游戏数据）
  --keep              保留 build/appimage/AppDir 以便检查
  --no-download       不联网；使用已安装或已缓存的 appimagetool
  -h, --help          显示本帮助

环境变量：
  ARCH=aarch64        目标架构（默认 uname -m）
  APPIMAGETOOL=路径   指定 appimagetool 可执行文件
  DIST_DIR=目录       同 -o
  APPIMAGE_INSTALL_DIR=目录   集成目录（默认 ~/AppImages）
  APPIMAGE_BASENAME=名字      集成后的文件名（默认 galmanager，即 galmanager.appimage）

依赖：python3、curl 或 wget、mksquashfs（squashfs-tools）、
      rsvg-convert / ImageMagick 之一（SVG → PNG）。
AppImage 内含 GalManager 自身；GTK4 / libadwaita / PyGObject 由系统提供。
EOF
  exit 0
}

# ---------------------------------------------------------------------------
# 参数
# ---------------------------------------------------------------------------
while (($#)); do
  case "$1" in
    --keep)        KEEP_APPDIR=1 ;;
    --no-download) ALLOW_DOWNLOAD=0 ;;
    --install)     DO_INSTALL=1 ;;
    --uninstall)   DO_UNINSTALL=1 ;;
    -o|--output)   [[ ${2:-} ]] || die "$1 需要一个目录参数"; DIST_DIR="$(readlink -m "$2")"; shift ;;
    -h|--help)     usage ;;
    *)             die "未知参数：$1（用 --help 查看用法）" ;;
  esac
  shift
done

# ---------------------------------------------------------------------------
# 环境检查
# ---------------------------------------------------------------------------
command -v python3 >/dev/null 2>&1 || die "需要 python3"
python3 -c 'import gi' >/dev/null 2>&1 || warn "当前 Python 缺少 PyGObject，仍可打包，但请确保目标机器装有 GTK4/PyGObject"

VERSION="$(python3 - <<'PY'
import pathlib, re
text = pathlib.Path("galmanager/__init__.py").read_text(encoding="utf-8")
match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
if not match:
    raise SystemExit("无法读取版本号")
print(match.group(1))
PY
)" || die "无法读取版本号"

APPIMAGE_NAME="${APP_NAME}-${VERSION}-${ARCH}.AppImage"
TARGET="$DIST_DIR/$APPIMAGE_NAME"

# ---- 集成目标位置（用户级 XDG）-------------------------------------------
USER_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
DESKTOP_DIR="$USER_DATA_HOME/applications"
ICON_ROOT="$USER_DATA_HOME/icons/hicolor"
DESKTOP_FILE="$DESKTOP_DIR/$APP_ID.desktop"
APPIMAGE_INSTALL_DIR="${APPIMAGE_INSTALL_DIR:-$HOME/AppImages}"
APPIMAGE_BASENAME="${APPIMAGE_BASENAME:-galmanager}"
INSTALLED_APPIMAGE="$APPIMAGE_INSTALL_DIR/$APPIMAGE_BASENAME.appimage"
ICON_INSTALL_DIR="$APPIMAGE_INSTALL_DIR/.icons"
ICON_INSTALLED_PNG="$ICON_INSTALL_DIR/$APPIMAGE_BASENAME.png"
ICON_INSTALLED_SVG="$ICON_INSTALL_DIR/$APPIMAGE_BASENAME.svg"
BIN_LINK="$HOME/.local/bin/galmanager"
# 早期版本装到 hicolor 主题里的图标（卸载时一并清理）
LEGACY_ICON_256="$ICON_ROOT/256x256/apps/$APP_ID.png"
LEGACY_ICON_SVG="$ICON_ROOT/scalable/apps/$APP_ID.svg"

refresh_desktop_caches() {
  if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
  fi
  if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -qtf "$ICON_ROOT" >/dev/null 2>&1 || true
  fi
}

uninstall_integration() {
  local removed=0
  for path in "$DESKTOP_FILE" "$ICON_INSTALLED_PNG" "$ICON_INSTALLED_SVG" \
              "$LEGACY_ICON_256" "$LEGACY_ICON_SVG"; do
    if [[ -e "$path" || -L "$path" ]]; then
      rm -f "$path"
      removed=1
    fi
  done
  if [[ -e "$INSTALLED_APPIMAGE" ]]; then
    rm -f "$INSTALLED_APPIMAGE"
    removed=1
  fi
  # 只删除指向本 AppImage 的符号链接，绝不覆盖真实的 galmanager 命令
  if [[ -L "$BIN_LINK" ]]; then
    local link_target
    link_target="$(readlink "$BIN_LINK" || true)"
    if [[ "$link_target" == "$INSTALLED_APPIMAGE" || "$link_target" == *"/$APPIMAGE_BASENAME.appimage" ]]; then
      rm -f "$BIN_LINK"
      removed=1
    fi
  fi
  refresh_desktop_caches
  if (( removed == 1 )); then
    log "已移除应用菜单集成（游戏库数据保留在 ${XDG_DATA_HOME:-$HOME/.local/share}/galmanager）"
  else
    warn "没有发现已安装的菜单集成"
  fi
}

integrate() {
  log "安装 AppImage 到：$INSTALLED_APPIMAGE（重建后覆盖同名文件）"
  install -d "$APPIMAGE_INSTALL_DIR" "$DESKTOP_DIR" "$ICON_INSTALL_DIR"
  install -m 755 "$TARGET" "$INSTALLED_APPIMAGE"
  install -m 644 "$PNG_DIR/$APP_ID.png" "$ICON_INSTALLED_PNG"
  install -m 644 "$REPO_DIR/data/icons/hicolor/scalable/apps/$APP_ID.svg" "$ICON_INSTALLED_SVG"

  local exec_line
  if [[ "$INSTALLED_APPIMAGE" == *" "* ]]; then
    exec_line="\"$INSTALLED_APPIMAGE\" %f"
  else
    exec_line="$INSTALLED_APPIMAGE %f"
  fi
  # 与 ~/AppImages 里其他 AppImage 一致：图标用 .icons/ 下的绝对路径
  sed -e "s|^Exec=.*|Exec=$exec_line|" \
      -e "s|^Icon=.*|Icon=$ICON_INSTALLED_PNG|" \
      -e "/^TryExec=/d" \
      "$REPO_DIR/data/$APP_ID.desktop" > "$DESKTOP_FILE"
  chmod 644 "$DESKTOP_FILE"

  if command -v desktop-file-validate >/dev/null 2>&1; then
    if ! desktop-file-validate "$DESKTOP_FILE"; then
      warn "desktop 文件校验有提示（一般不影响使用）"
    fi
  fi
  refresh_desktop_caches

  # 顺便提供终端命令（不覆盖已有的真实文件）
  install -d "$(dirname "$BIN_LINK")"
  if [[ -L "$BIN_LINK" || ! -e "$BIN_LINK" ]]; then
    ln -sfn "$INSTALLED_APPIMAGE" "$BIN_LINK"
    log "终端命令：$BIN_LINK → $INSTALLED_APPIMAGE"
  else
    warn "$BIN_LINK 已存在且不是符号链接，未覆盖（可能是 install.sh 安装的版本）"
  fi

  log "菜单项：$DESKTOP_FILE"
}

if (( DO_UNINSTALL == 1 )); then
  uninstall_integration
  exit 0
fi

if command -v mksquashfs >/dev/null 2>&1; then
  :
else
  warn "未找到 mksquashfs（squashfs-tools），部分 appimagetool 版本需要它"
fi

# ---------------------------------------------------------------------------
# 1) 组装 AppDir
# ---------------------------------------------------------------------------
log "清理并创建 AppDir：${APPDIR#"$REPO_DIR/"}"
rm -rf "$APPDIR"
mkdir -p \
  "$APPDIR/usr/lib/galmanager" \
  "$APPDIR/usr/share/applications" \
  "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
  "$APPDIR/usr/share/icons/hicolor/256x256/apps" \
  "$APPDIR/usr/share/pixmaps" \
  "$APPDIR/usr/share/licenses/galmanager"

log "复制 GalManager 源码（版本 $VERSION，架构 $ARCH）"
tar -C "$REPO_DIR" \
    --exclude='__pycache__' --exclude='*.pyc' --exclude='.git' \
    -cf - galmanager | tar -C "$APPDIR/usr/lib/galmanager" -xf -

install -m 644 "$REPO_DIR/data/$APP_ID.desktop" \
  "$APPDIR/usr/share/applications/$APP_ID.desktop"
install -m 644 "$REPO_DIR/data/$APP_ID.desktop" "$APPDIR/$APP_ID.desktop"
install -m 644 "$REPO_DIR/data/icons/hicolor/scalable/apps/$APP_ID.svg" \
  "$APPDIR/usr/share/icons/hicolor/scalable/apps/$APP_ID.svg"
install -m 644 "$REPO_DIR/LICENSE" "$APPDIR/usr/share/licenses/galmanager/LICENSE"

# --- 图标：SVG → 256x256 PNG（AppImage 要求根目录有同名 PNG）-------------
SVG="$REPO_DIR/data/icons/hicolor/scalable/apps/$APP_ID.svg"
PNG_DIR="$APPDIR/usr/share/icons/hicolor/256x256/apps"
PNG="$PNG_DIR/$APP_ID.png"
make_png() {
  if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w 256 -h 256 "$SVG" -o "$PNG" && return 0
  fi
  if command -v magick >/dev/null 2>&1; then
    magick -background none "$SVG" -resize 256x256 "$PNG" && return 0
  fi
  if command -v convert >/dev/null 2>&1; then
    convert -background none "$SVG" -resize 256x256 "$PNG" && return 0
  fi
  python3 - "$SVG" "$PNG" <<'PY' && return 0
import sys
import gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf
pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(sys.argv[1], 256, 256, True)
pixbuf.savev(sys.argv[2], "png", [], [])
PY
  return 1
}
log "生成 256x256 图标"
make_png || die "无法把图标转换成 PNG（请安装 librsvg 或 ImageMagick）"
install -m 644 "$PNG_DIR/$APP_ID.png" "$APPDIR/$APP_ID.png"
install -m 644 "$PNG_DIR/$APP_ID.png" "$APPDIR/.DirIcon"
install -m 644 "$PNG_DIR/$APP_ID.png" "$APPDIR/usr/share/pixmaps/$APP_ID.png"

# --- AppRun ---------------------------------------------------------------
cat > "$APPDIR/AppRun" <<'APPRUN'
#!/bin/sh
# GalManager AppImage entry point
set -eu
HERE="$(dirname "$(readlink -f "$0")")"

# 1) 让 AppImage 内的 GalManager 优先于系统里可能存在的同名包
export PYTHONPATH="$HERE/usr/lib/galmanager${PYTHONPATH:+:$PYTHONPATH}"

# 2) 让 GTK 能找到 AppImage 自带的图标/desktop 资源，同时保留系统主题
case ":${XDG_DATA_DIRS:-}:" in
  *":$HERE/usr/share:"*) ;;
  *) export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}" ;;
esac

# 3) 允许用 GALMANAGER_PYTHON 指定解释器（例如某个 venv 里的 python）
exec "${GALMANAGER_PYTHON:-python3}" -m galmanager "$@"
APPRUN
chmod 755 "$APPDIR/AppRun"

log "AppDir 内容："
(cd "$APPDIR" && find . -maxdepth 6 -type f | sort | sed 's/^/    /' >&2)

# ---------------------------------------------------------------------------
# 2) 准备 appimagetool
# ---------------------------------------------------------------------------
download_to() {
  # download_to <url> <dest>：下载到 .part，校验是 ELF 后再原子替换
  local url="$1" dest="$2" tmp="${2}.part"
  rm -f "$tmp"
  if command -v curl >/dev/null 2>&1; then
    curl -fL --retry 3 --connect-timeout 20 -o "$tmp" "$url" || { rm -f "$tmp"; return 1; }
  elif command -v wget >/dev/null 2>&1; then
    wget -q -O "$tmp" "$url" || { rm -f "$tmp"; return 1; }
  else
    warn "需要 curl 或 wget 才能下载文件"
    return 1
  fi
  if [[ ! -s "$tmp" ]] || ! head -c 4 "$tmp" | grep -q "ELF"; then
    rm -f "$tmp"
    return 1
  fi
  chmod 755 "$tmp"
  mv -f "$tmp" "$dest"
}

find_appimagetool() {
  if [[ -n "${APPIMAGETOOL:-}" && -x "${APPIMAGETOOL}" ]]; then
    echo "${APPIMAGETOOL}"; return 0
  fi
  if command -v appimagetool >/dev/null 2>&1; then
    command -v appimagetool; return 0
  fi
  local cached="$TOOLS_DIR/appimagetool-${ARCH}.AppImage"
  if [[ -x "$cached" ]]; then echo "$cached"; return 0; fi
  (( ALLOW_DOWNLOAD == 1 )) || return 1
  mkdir -p "$TOOLS_DIR"
  log "下载 appimagetool：${APPIMAGE_TOOL_URL}/appimagetool-${ARCH}.AppImage"
  download_to "${APPIMAGE_TOOL_URL}/appimagetool-${ARCH}.AppImage" "$cached" || return 1
  echo "$cached"
}

APPIMAGETOOL_BIN="$(find_appimagetool || true)"
if [[ -z "$APPIMAGETOOL_BIN" ]]; then
  die "找不到 appimagetool。
  - 联网后重新运行（默认会自动下载到 ${TOOLS_DIR}）
  - 或安装 appimagetool（Arch: yay -S appimagetool-bin）
  - 或用 APPIMAGETOOL=/path/to/appimagetool 指定"
fi
log "使用 appimagetool：$APPIMAGETOOL_BIN"

# appimagetool 自带的运行时下载在部分网络环境下会失败，
# 因此自己缓存一份 type2 runtime 并通过 --runtime-file 传入。
find_runtime() {
  if [[ -n "${APPIMAGE_RUNTIME:-}" && -f "${APPIMAGE_RUNTIME}" ]]; then
    echo "${APPIMAGE_RUNTIME}"; return 0
  fi
  local cached="$TOOLS_DIR/runtime-${ARCH}"
  if [[ -s "$cached" ]]; then
    echo "$cached"; return 0
  fi
  (( ALLOW_DOWNLOAD == 1 )) || return 1
  mkdir -p "$TOOLS_DIR"
  log "下载 AppImage 运行时（type2 runtime，约 1 MB）"
  download_to "${RUNTIME_URL}/runtime-${ARCH}" "$cached" || return 1
  echo "$cached"
}

RUNTIME_FILE="$(find_runtime || true)"
if [[ -n "$RUNTIME_FILE" ]]; then
  log "使用运行时：$RUNTIME_FILE"
else
  warn "未能获取 type2 runtime，将让 appimagetool 自行处理"
fi

# ---------------------------------------------------------------------------
# 3) 生成 AppImage
# ---------------------------------------------------------------------------
mkdir -p "$DIST_DIR"
rm -f "$TARGET"

run_appimagetool() {
  local runtime_args=()
  if [[ -n "$RUNTIME_FILE" ]]; then
    runtime_args=(--runtime-file "$RUNTIME_FILE")
  fi
  # 先直接运行；没有 FUSE 时退回到运行时解包模式
  if ARCH="$ARCH" "$APPIMAGETOOL_BIN" --no-appstream \
      "${runtime_args[@]}" "$APPDIR" "$TARGET"; then
    return 0
  fi
  warn "直接运行 appimagetool 失败，尝试 --appimage-extract-and-run 模式"
  if APPIMAGE_EXTRACT_AND_RUN=1 ARCH="$ARCH" "$APPIMAGETOOL_BIN" \
      --no-appstream "${runtime_args[@]}" "$APPDIR" "$TARGET"; then
    return 0
  fi
  warn "再尝试不带 --no-appstream 参数"
  APPIMAGE_EXTRACT_AND_RUN=1 ARCH="$ARCH" "$APPIMAGETOOL_BIN" \
    "${runtime_args[@]}" "$APPDIR" "$TARGET"
}

log "开始打包（这可能需要几十秒）"
run_appimagetool || die "appimagetool 执行失败"
[[ -f "$TARGET" ]] || die "打包结束但没有找到 $TARGET"
chmod 755 "$TARGET"

# ---------------------------------------------------------------------------
# 4) 冒烟测试 + 校验和
# ---------------------------------------------------------------------------
smoke() {
  if "$TARGET" --version >/dev/null 2>&1; then
    return 0
  fi
  APPIMAGE_EXTRACT_AND_RUN=1 "$TARGET" --version >/dev/null 2>&1
}
if smoke; then
  log "冒烟测试通过：$("$TARGET" --version 2>/dev/null || APPIMAGE_EXTRACT_AND_RUN=1 "$TARGET" --version)"
else
  warn "无法直接运行 AppImage（可能缺少 FUSE / libfuse2），跳过冒烟测试；文件仍可作为发行物使用"
fi

# 先集成再清理 AppDir（集成需要里面的图标）
if (( DO_INSTALL == 1 )); then
  integrate
fi

( cd "$DIST_DIR" && sha256sum "$APPIMAGE_NAME" > "$APPIMAGE_NAME.sha256" )

if (( KEEP_APPDIR == 0 )); then
  rm -rf "$APPDIR"
fi

SIZE="$(du -h "$TARGET" | cut -f1)"
cat <<EOF

$(printf '\033[1;32m打包完成\033[0m')
  文件   : $TARGET
  大小   : $SIZE
  校验和 : $DIST_DIR/$APPIMAGE_NAME.sha256

  运行   : "$TARGET"
  自检   : "$TARGET" --check     （检查 Python/GTK4/libadwaita/Wine）
$(if (( DO_INSTALL == 1 )); then
  printf '  安装为 : %s\n' "$INSTALLED_APPIMAGE"
  printf '  菜单   : 已集成 —— 在 rofi / wofi / 应用菜单里搜索 "GalManager"\n'
  printf '  命令   : galmanager（终端）\n'
else
  printf '  集成   : ./package-appimage.sh --install    （装到 ~/AppImages 并加入应用菜单）\n'
fi)

注意：AppImage 内含 GalManager 自身；GTK4 / libadwaita / PyGObject 仍需系统提供
      （Arch: python-gobject gtk4 libadwaita；Debian: python3-gi gir1.2-gtk-4.0 gir1.2-adw-1）。
EOF
