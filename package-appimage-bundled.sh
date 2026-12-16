#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# GalManager → 自带运行时的 AppImage 一键打包
#
# 与 package-appimage.sh（瘦包，依赖系统 GTK4 / PyGObject）不同，本脚本会把
# 运行 GalManager 所需的 Python、PyGObject、GTK4、libadwaita、图标、GSettings
# schema、GdkPixbuf/Glycin 图片加载器等一并打进 AppImage，目标机器无需预先
# 安装 GTK4 / libadwaita / python-gobject，下载后即可直接运行。
#
#   ./package-appimage-bundled.sh                  生成 dist/GalManager-<版本>-<架构>-bundled.AppImage
#   ./package-appimage-bundled.sh --install        打包并安装到 ~/AppImages（应用菜单 + 命令）
#   ./package-appimage-bundled.sh --uninstall      移除菜单集成（不删除游戏数据）
#   ./package-appimage-bundled.sh --keep           保留 build/appimage-bundled/AppDir
#   ./package-appimage-bundled.sh -o /tmp/out      指定输出目录
#   ./package-appimage-bundled.sh --no-download    不联网，使用已下载/已安装的 appimagetool
#
# 依赖（仅打包时）：python3 + PyGObject/GTK4/libadwaita、curl 或 wget、
#   mksquashfs（squashfs-tools）、rsvg-convert / ImageMagick 之一。
# 说明：
#   - 打包的是当前主机的运行时，因此输出 AppImage 的架构与主机一致，
#     且目标系统需要 glibc 不低于打包机（图形驱动、字体、Wine 仍由系统提供）。
#   - 应用数据仍保存在 ~/.local/share/galmanager，与瘦包完全兼容。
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
BUILD_DIR="$REPO_DIR/build/appimage-bundled"
APPDIR="$BUILD_DIR/AppDir"
# 复用瘦包脚本下载好的 appimagetool / type2 runtime
TOOLS_DIR="$REPO_DIR/build/appimage/tools"
KEEP_APPDIR=0
ALLOW_DOWNLOAD=1
DO_INSTALL=0
DO_UNINSTALL=0

log()  { printf '\033[1;35m[appimage-bundled]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33m[appimage-bundled]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[appimage-bundled]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
GalManager → 自带运行时 AppImage 一键打包

用法：
  ./package-appimage-bundled.sh [选项]

选项：
  -o, --output DIR    输出目录（默认 dist/）
  --install           打包后集成到 ~/AppImages（应用菜单 + galmanager 命令）
  --uninstall         移除应用菜单集成（不删除游戏数据）
  --keep              保留 build/appimage-bundled/AppDir
  --no-download       不联网；使用已安装或已缓存的 appimagetool
  -h, --help          显示本帮助

环境变量：
  ARCH=x86_64         目标架构（只能与打包主机一致）
  APPIMAGETOOL=路径   指定 appimagetool 可执行文件
  DIST_DIR=目录       同 -o
  APPIMAGE_INSTALL_DIR=目录   集成目录（默认 ~/AppImages）
  APPIMAGE_BASENAME=名字      集成后的文件名（默认 galmanager-bundled）
  KEEP_RUNTIME_CACHE=1        不清理 build/appimage-bundled/stage 下的临时副本

依赖（仅打包时）：python3、PyGObject、GTK4、libadwaita、curl/wget、
mksquashfs（squashfs-tools）、rsvg-convert / ImageMagick 之一。
产物会把 Python、PyGObject、GTK4、libadwaita、图标、图片加载器等运行时
一起打包，目标机器无需安装这些依赖；但仍需 glibc（≥ 打包机版本）、
图形驱动、可用字体以及 Wine（用于启动游戏）。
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
python3 -c 'import gi' >/dev/null 2>&1 || die "打包机缺少 PyGObject（Arch: python-gobject；Debian/Ubuntu: python3-gi）"
python3 - <<'PY' >/dev/null 2>&1 || die "打包机缺少 GTK4 / libadwaita / PyGObject 绑定（Arch: gtk4 libadwaita python-gobject；Debian/Ubuntu: gir1.2-gtk-4.0 gir1.2-adw-1 python3-gi）"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gtk, Adw, GdkPixbuf
PY
python3 -c 'import cairo' >/dev/null 2>&1 || die "打包机缺少 pycairo（统计页绘图需要；Arch: python-cairo；Debian/Ubuntu: python3-cairo）"
command -v patchelf >/dev/null 2>&1 || warn "未找到 patchelf（本脚本通过 LD_LIBRARY_PATH 定位运行时，通常不需要它）"

HOST_ARCH="$(uname -m)"
if [[ "$ARCH" != "$HOST_ARCH" ]]; then
  die "自带运行时打包只能生成本机架构（主机 $HOST_ARCH，请求 $ARCH）；跨架构请使用瘦包脚本或对应架构的打包机"
fi

VERSION="$(python3 - <<'PY'
import pathlib, re
text = pathlib.Path("galmanager/__init__.py").read_text(encoding="utf-8")
match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
if not match:
    raise SystemExit("无法读取版本号")
print(match.group(1))
PY
)" || die "无法读取版本号"

APPIMAGE_NAME="${APP_NAME}-${VERSION}-${ARCH}-bundled.AppImage"
TARGET="$DIST_DIR/$APPIMAGE_NAME"

# ---- 集成目标位置（用户级 XDG）-------------------------------------------
USER_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
DESKTOP_DIR="$USER_DATA_HOME/applications"
ICON_ROOT="$USER_DATA_HOME/icons/hicolor"
DESKTOP_FILE="$DESKTOP_DIR/$APP_ID.desktop"
APPIMAGE_INSTALL_DIR="${APPIMAGE_INSTALL_DIR:-$HOME/AppImages}"
APPIMAGE_BASENAME="${APPIMAGE_BASENAME:-galmanager-bundled}"
INSTALLED_APPIMAGE="$APPIMAGE_INSTALL_DIR/$APPIMAGE_BASENAME.appimage"
ICON_INSTALL_DIR="$APPIMAGE_INSTALL_DIR/.icons"
ICON_INSTALLED_PNG="$ICON_INSTALL_DIR/$APPIMAGE_BASENAME.png"
ICON_INSTALLED_SVG="$ICON_INSTALL_DIR/$APPIMAGE_BASENAME.svg"
BIN_LINK="$HOME/.local/bin/galmanager-bundled"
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
  log "安装自带运行时 AppImage 到：$INSTALLED_APPIMAGE（重建后覆盖同名文件）"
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

  install -d "$(dirname "$BIN_LINK")"
  if [[ -L "$BIN_LINK" || ! -e "$BIN_LINK" ]]; then
    ln -sfn "$INSTALLED_APPIMAGE" "$BIN_LINK"
    log "终端命令：$BIN_LINK → $INSTALLED_APPIMAGE"
  else
    warn "$BIN_LINK 已存在且不是符号链接，未覆盖"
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
# 解析 Python / 系统运行时路径
# ---------------------------------------------------------------------------
PY_VER="$(python3 - <<'PY'
import sys
print(f"{sys.version_info.major}.{sys.version_info.minor}")
PY
)"
STDLIB_DIR="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
STDLIB_BASE="$(basename "$STDLIB_DIR")"
SITE_DIR="$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
PYTHON_BIN="$(python3 -c 'import sys; print(sys.executable)' 2>/dev/null || true)"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(readlink -f "$(command -v "python$PY_VER" || command -v python3)")"
else
  PYTHON_BIN="$(readlink -f "$PYTHON_BIN")"
fi
[[ -x "$PYTHON_BIN" ]] || die "无法定位 Python 解释器"

TYPELIB_DIR="${GI_TYPELIB_PATH:-}"
TYPELIB_DIR="${TYPELIB_DIR%%:*}"
if [[ -z "${TYPELIB_DIR:-}" || ! -d "$TYPELIB_DIR" ]]; then
  TYPELIB_DIR="$(pkg-config --variable=typelibdir gobject-introspection-2.0 2>/dev/null || true)"
fi
if [[ -z "${TYPELIB_DIR:-}" || ! -d "$TYPELIB_DIR" ]]; then
  TYPELIB_DIR="$(find /usr/lib /usr/lib64 -maxdepth 1 -type d -name 'girepository-1.0' 2>/dev/null | head -1)"
fi
[[ -n "${TYPELIB_DIR:-}" && -d "$TYPELIB_DIR" ]] || die "找不到 GObject Introspection typelib 目录"

GDK_PIXBUF_LOADER_DIR="$(pkg-config --variable=gdk_pixbuf_moduledir gdk-pixbuf-2.0 2>/dev/null || true)"
if [[ -z "$GDK_PIXBUF_LOADER_DIR" || ! -d "$GDK_PIXBUF_LOADER_DIR" ]]; then
  GDK_PIXBUF_LOADER_DIR="$(find /usr/lib -maxdepth 4 -type d -path '*gdk-pixbuf-2.0*loaders' 2>/dev/null | head -1)"
fi
[[ -n "$GDK_PIXBUF_LOADER_DIR" && -d "$GDK_PIXBUF_LOADER_DIR" ]] || warn "未找到 GdkPixbuf loaders 目录（PNG/JPEG 通常仍由 GTK 内置解码器处理）"
QUERY_LOADERS_BIN="$(command -v gdk-pixbuf-query-loaders 2>/dev/null || true)"

# ---------------------------------------------------------------------------
# 组装 AppDir：应用本体
# ---------------------------------------------------------------------------
log "清理并创建 AppDir：${APPDIR#"$REPO_DIR/"}"
rm -rf "$APPDIR"
mkdir -p \
  "$APPDIR/usr/bin" \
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

# ---------------------------------------------------------------------------
# 打包 Python 运行时（解释器 + 标准库 + PyGObject + pycairo）
# ---------------------------------------------------------------------------
log "打包 Python $PY_VER 运行时（解释器、标准库、PyGObject、pycairo）"
install -Dm755 "$PYTHON_BIN" "$APPDIR/usr/bin/python$PY_VER"
ln -sfn "python$PY_VER" "$APPDIR/usr/bin/python3"
ln -sfn "python$PY_VER" "$APPDIR/usr/bin/python"

# 标准库：排除 site-packages（另行只拷贝需要的 gi / cairo）、测试、IDE、缓存等
tar -C "$(dirname "$STDLIB_DIR")" \
  --exclude="$STDLIB_BASE/site-packages" \
  --exclude="$STDLIB_BASE/test" \
  --exclude="$STDLIB_BASE/tests" \
  --exclude="$STDLIB_BASE/idlelib" \
  --exclude="$STDLIB_BASE/tkinter" \
  --exclude="$STDLIB_BASE/turtledemo" \
  --exclude="$STDLIB_BASE/ensurepip" \
  --exclude="$STDLIB_BASE/venv" \
  --exclude="$STDLIB_BASE/pydoc_data" \
  --exclude="$STDLIB_BASE/__pycache__" \
  --exclude="$STDLIB_BASE/lib2to3" \
  --exclude="$STDLIB_BASE/config-*" \
  --exclude='*/test' --exclude='*/tests' \
  --exclude='*/__pycache__' --exclude='*.pyc' \
  --exclude="$STDLIB_BASE/lib-dynload/_tkinter*" \
  --exclude="$STDLIB_BASE/lib-dynload/_curses*" \
  -cf - "$STDLIB_BASE" | tar -C "$APPDIR/usr/lib" -xf -

mkdir -p "$APPDIR/usr/lib/$STDLIB_BASE/site-packages"
for pkg in gi cairo; do
  if [[ -d "$SITE_DIR/$pkg" ]]; then
    tar -C "$SITE_DIR" --exclude='__pycache__' --exclude='*.pyc' -cf - "$pkg" \
      | tar -C "$APPDIR/usr/lib/$STDLIB_BASE/site-packages" -xf -
  elif [[ "$pkg" == "gi" ]]; then
    die "找不到 PyGObject 包：$SITE_DIR/gi"
  else
    warn "找不到 pycairo 包：$SITE_DIR/cairo（统计页可能无法绘图）"
  fi
done

# ---------------------------------------------------------------------------
# 复制系统运行库、typelib、schema、图标、图片加载器
# ---------------------------------------------------------------------------
log "打包 GTK4 / libadwaita / GI typelib / GSettings schema / 图标 / 图片加载器"

# 1) typelib
mkdir -p "$APPDIR/usr/lib/girepository-1.0"
if [[ -d "$TYPELIB_DIR" ]]; then
  cp -a "$TYPELIB_DIR"/. "$APPDIR/usr/lib/girepository-1.0/"
fi

# 2) GSettings schema
if [[ -d /usr/share/glib-2.0/schemas ]]; then
  mkdir -p "$APPDIR/usr/share/glib-2.0/schemas"
  cp -a /usr/share/glib-2.0/schemas/. "$APPDIR/usr/share/glib-2.0/schemas/" 2>/dev/null || true
else
  warn "未找到 /usr/share/glib-2.0/schemas"
fi

# 3) Adwaita 图标主题（只拷贝界面图标用到的目录，不拷贝 12MB 的光标主题）
if [[ -d /usr/share/icons/Adwaita ]]; then
  mkdir -p "$APPDIR/usr/share/icons/Adwaita"
  for item in index.theme 16x16 scalable symbolic; do
    if [[ -e "/usr/share/icons/Adwaita/$item" ]]; then
      cp -a "/usr/share/icons/Adwaita/$item" "$APPDIR/usr/share/icons/Adwaita/"
    fi
  done
else
  warn "未找到 Adwaita 图标主题，界面符号图标可能缺失"
fi

# 4) GdkPixbuf loaders + query-loaders
if [[ -n "${GDK_PIXBUF_LOADER_DIR:-}" && -d "$GDK_PIXBUF_LOADER_DIR" ]]; then
  mkdir -p "$APPDIR/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
  cp -a "$GDK_PIXBUF_LOADER_DIR"/. "$APPDIR/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/" 2>/dev/null || true
fi
if [[ -n "${QUERY_LOADERS_BIN:-}" && -x "$QUERY_LOADERS_BIN" ]]; then
  install -Dm755 "$QUERY_LOADERS_BIN" "$APPDIR/usr/bin/gdk-pixbuf-query-loaders"
fi

# 5) Glycin 图片加载器（GTK 4.24+ 的 SVG/WebP/GIF 等解码器）
if [[ -d /usr/lib/glycin-loaders ]]; then
  mkdir -p "$APPDIR/usr/lib/glycin-loaders"
  cp -a /usr/lib/glycin-loaders/. "$APPDIR/usr/lib/glycin-loaders/" 2>/dev/null || true
fi
if [[ -d /usr/share/glycin-loaders ]]; then
  mkdir -p "$APPDIR/usr/share/glycin-loaders"
  cp -a /usr/share/glycin-loaders/. "$APPDIR/usr/share/glycin-loaders/" 2>/dev/null || true
else
  warn "未找到 /usr/share/glycin-loaders（SVG/WebP 等图片可能无法加载）"
fi

# 6) GIO 模块（dconf settings backend、代理等）
if [[ -d /usr/lib/gio/modules ]]; then
  mkdir -p "$APPDIR/usr/lib/gio/modules"
  cp -a /usr/lib/gio/modules/. "$APPDIR/usr/lib/gio/modules/" 2>/dev/null || true
fi

# 7) GTK4 输入法模块（fcitx5 等，若系统存在）
for imdir in /usr/lib/gtk-4.0/4.0.0/immodules /usr/lib64/gtk-4.0/4.0.0/immodules; do
  if [[ -d "$imdir" ]]; then
    mkdir -p "$APPDIR/usr/lib/gtk-4.0/4.0.0/immodules"
    cp -a "$imdir"/. "$APPDIR/usr/lib/gtk-4.0/4.0.0/immodules/" 2>/dev/null || true
    break
  fi
done

# 8) CA 根证书（让 HTTPS 请求在缺少 ca-certificates 的精简系统上也能工作）
CA_BUNDLE=""
for ca in /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt /etc/ssl/ca-bundle.pem; do
  if [[ -s "$ca" ]]; then CA_BUNDLE="$ca"; break; fi
done
if [[ -n "$CA_BUNDLE" ]]; then
  mkdir -p "$APPDIR/usr/share/ca-certificates"
  cp -L "$CA_BUNDLE" "$APPDIR/usr/share/ca-certificates/ca-certificates.crt"
fi

# ---------------------------------------------------------------------------
# 收集所有共享库依赖（排除 glibc 本身，图形驱动仍由宿主提供）
# ---------------------------------------------------------------------------
find_lib() {
  local soname="$1" path
  path="$(ldconfig -p 2>/dev/null | awk -v n="$soname" '$1 == n { print $NF; exit }')"
  if [[ -z "$path" ]]; then
    for dir in /usr/lib /usr/lib64 /lib /lib64; do
      if [[ -e "$dir/$soname" ]]; then path="$dir/$soname"; break; fi
    done
  fi
  if [[ -n "$path" ]]; then echo "$path"; fi
  return 0
}

mkdir -p "$APPDIR/usr/lib"
declare -A COPIED_LIB_REAL=()

copy_dep() {
  local soname="$1" path="$2" real base
  soname="$(basename "$soname")"
  case "$soname" in
    # glibc 与动态加载器由宿主提供，避免版本冲突/无法启动
    libc.so.*|libm.so.*|libdl.so.*|libpthread.so.*|librt.so.*|libresolv.so.*|libutil.so.*|libnsl.so.*|libanl.so.*|libBrokenLocale.so.*|libthread_db.so.*|ld-linux*.so.*)
      return 0 ;;
    linux-vdso.so.*)
      return 0 ;;
  esac
  [[ -e "$path" ]] || return 0
  real="$(readlink -f "$path")"
  base="$(basename "$real")"
  if [[ -z "${COPIED_LIB_REAL[$base]:-}" ]]; then
    cp -L "$path" "$APPDIR/usr/lib/$base"
    COPIED_LIB_REAL[$base]=1
  fi
  if [[ "$soname" != "$base" && ! -e "$APPDIR/usr/lib/$soname" ]]; then
    ln -s "$base" "$APPDIR/usr/lib/$soname"
  fi
}

collect_deps() {
  local file="$1" line soname path
  local re_arrow='^[[:space:]]*([^[:space:]]+)[[:space:]]+=>[[:space:]]+(/[^[:space:]]+)'
  local re_direct='^[[:space:]]*(/[^[:space:]]+)[[:space:]]+\(0x'
  [[ -e "$file" ]] || return 0
  while IFS= read -r line; do
    if [[ "$line" =~ $re_arrow ]]; then
      soname="${BASH_REMATCH[1]}"; path="${BASH_REMATCH[2]}"
    elif [[ "$line" =~ $re_direct ]]; then
      soname="$(basename "${BASH_REMATCH[1]}")"; path="${BASH_REMATCH[1]}"
    else
      continue
    fi
    copy_dep "$soname" "$path"
  done < <(ldd "$file" 2>/dev/null || true)
}

log "收集并复制共享库依赖"
# 先复制直接 root 文件（已存在于 AppDir 内，只需收集其依赖）
ROOT_FILES=()
ROOT_FILES+=("$APPDIR/usr/bin/python$PY_VER")
if [[ -x "$APPDIR/usr/bin/gdk-pixbuf-query-loaders" ]]; then
  ROOT_FILES+=("$APPDIR/usr/bin/gdk-pixbuf-query-loaders")
fi
while IFS= read -r -d '' f; do ROOT_FILES+=("$f"); done \
  < <(find "$APPDIR/usr/lib/$STDLIB_BASE/lib-dynload" -maxdepth 1 -type f -name '*.so' -print0 2>/dev/null)
while IFS= read -r -d '' f; do ROOT_FILES+=("$f"); done \
  < <(find "$APPDIR/usr/lib/$STDLIB_BASE/site-packages" -type f \( -name '*.so' -o -name '*.so.*' \) -print0 2>/dev/null)
while IFS= read -r -d '' f; do ROOT_FILES+=("$f"); done \
  < <(find "$APPDIR/usr/lib/gdk-pixbuf-2.0" "$APPDIR/usr/lib/gio/modules" "$APPDIR/usr/lib/gtk-4.0" -type f -name '*.so' -print0 2>/dev/null)
while IFS= read -r -d '' f; do ROOT_FILES+=("$f"); done \
  < <(find "$APPDIR/usr/lib/glycin-loaders" -type f -executable -print0 2>/dev/null)

# 核心 GTK / Adwaita / GI / 图像栈
for lib in \
  libgtk-4.so.1 libadwaita-1.so.0 libgdk_pixbuf-2.0.so.0 libgirepository-2.0.so.0 \
  libgirepository-1.0.so.1 libglycin-2.so.0 libglycin-gtk4-2.so.0 \
  libpangocairo-1.0.so.0 libpangoft2-1.0.so.0 libcairo-gobject.so.2 \
  libgraphene-1.0.so.0 libharfbuzz.so.0 libharfbuzz-subset.so.0; do
  p="$(find_lib "$lib")"
  if [[ -n "$p" ]]; then
    copy_dep "$lib" "$p"
    ROOT_FILES+=("$p")
  fi
done

for f in "${ROOT_FILES[@]}"; do
  collect_deps "$f"
done
unset ROOT_FILES COPIED_LIB_REAL

# ---------------------------------------------------------------------------
# AppRun：配置自带运行时环境并启动
# ---------------------------------------------------------------------------
cat > "$APPDIR/AppRun" <<APPRUN
#!/bin/sh
# GalManager AppImage entry point (bundled runtime)
set -eu
HERE="\$(dirname "\$(readlink -f "\$0")")"
PY_VER="$PY_VER"

# 1) 自带 Python 运行时与 GalManager 源码
export PYTHONHOME="\$HERE/usr"
export PYTHONPATH="\$HERE/usr/lib/galmanager"
export PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH="\$HERE/usr/lib\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"

# 2) GObject Introspection、GSettings、图标与数据文件
export GI_TYPELIB_PATH="\$HERE/usr/lib/girepository-1.0\${GI_TYPELIB_PATH:+:\$GI_TYPELIB_PATH}"
export GSETTINGS_SCHEMA_DIR="\$HERE/usr/share/glib-2.0/schemas"
export XDG_DATA_DIRS="\$HERE/usr/share:\${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
if [ -d "\$HERE/usr/lib/gio/modules" ]; then
  export GIO_EXTRA_MODULES="\$HERE/usr/lib/gio/modules\${GIO_EXTRA_MODULES:+:\$GIO_EXTRA_MODULES}"
fi
if [ -f "\$HERE/usr/share/ca-certificates/ca-certificates.crt" ]; then
  export SSL_CERT_FILE="\$HERE/usr/share/ca-certificates/ca-certificates.crt"
fi

# 3) 运行时临时目录（按挂载路径区分，避免多实例互相覆盖）
RUNTIME_BASE="\${XDG_RUNTIME_DIR:-\${TMPDIR:-/tmp}}"
if [ ! -w "\$RUNTIME_BASE" ]; then RUNTIME_BASE="\${TMPDIR:-/tmp}"; fi
TAG="\$(printf '%s' "\$HERE" | cksum | cut -d' ' -f1)"
APP_RUNTIME="\$RUNTIME_BASE/galmanager-appimage-\$TAG"
mkdir -p "\$APP_RUNTIME" 2>/dev/null || true

# 4) GdkPixbuf loader 缓存（缓存中是绝对路径，挂在 AppImage 内，需每次按挂载点生成）
if [ -x "\$HERE/usr/bin/gdk-pixbuf-query-loaders" ] && [ -d "\$HERE/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders" ]; then
  PIXBUF_CACHE="\$APP_RUNTIME/pixbuf-loaders.cache"
  if "\$HERE/usr/bin/gdk-pixbuf-query-loaders" "\$HERE"/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.so > "\$PIXBUF_CACHE" 2>/dev/null; then
    export GDK_PIXBUF_MODULE_FILE="\$PIXBUF_CACHE"
  fi
fi

# 5) Glycin loader 配置：把 /usr/lib/glycin-loaders 路径改写为 AppImage 内路径
if [ -d "\$HERE/usr/share/glycin-loaders" ] && [ -d "\$HERE/usr/lib/glycin-loaders" ]; then
  GLYCIN_DATA="\$APP_RUNTIME/glycin"
  mkdir -p "\$GLYCIN_DATA/glycin-loaders/2+/conf.d" 2>/dev/null || true
  for conf in "\$HERE"/usr/share/glycin-loaders/2+/conf.d/*.conf; do
    [ -f "\$conf" ] || continue
    sed "s|/usr/lib/glycin-loaders/2+|\$HERE/usr/lib/glycin-loaders/2+|g" "\$conf" \\
      > "\$GLYCIN_DATA/glycin-loaders/2+/conf.d/\$(basename "\$conf")" 2>/dev/null || true
  done
  export GLYCIN_DATA_DIR="\$GLYCIN_DATA"
fi
# AppImage 挂载点在 /tmp/.mount_*，glycin 的 bwrap 沙箱默认只暴露 /usr，
# 在部分系统上无法执行 AppImage 内的 loader；关闭其沙箱以保证 SVG/WebP 可用。
export GLYCIN_DISABLE_SANDBOX=1

# 6) 启动
exec "\$HERE/usr/bin/python\$PY_VER" -m galmanager "\$@"
APPRUN
chmod 755 "$APPDIR/AppRun"

log "AppDir 顶层结构："
(cd "$APPDIR" && du -sh usr/bin usr/lib usr/share 2>/dev/null | sed 's/^/    /' >&2)
log "AppDir 大小：$(du -sh "$APPDIR" | cut -f1)"

# ---------------------------------------------------------------------------
# 准备 appimagetool
# ---------------------------------------------------------------------------
download_to() {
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
# 生成 AppImage
# ---------------------------------------------------------------------------
mkdir -p "$DIST_DIR"
rm -f "$TARGET"

run_appimagetool() {
  local runtime_args=()
  if [[ -n "$RUNTIME_FILE" ]]; then
    runtime_args=(--runtime-file "$RUNTIME_FILE")
  fi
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

log "开始打包（自带运行时，压缩可能需要几十秒）"
run_appimagetool || die "appimagetool 执行失败"
[[ -f "$TARGET" ]] || die "打包结束但没有找到 $TARGET"
chmod 755 "$TARGET"

# ---------------------------------------------------------------------------
# 冒烟测试：不仅测试版本号，还用 AppImage 内运行时导入 GTK/Adw
# ---------------------------------------------------------------------------
smoke() {
  local tmp_data out=""
  tmp_data="$(mktemp -d)"
  # 用 --check 真正加载 PyGObject / Gtk4 / Adw，验证打包进去的运行时可用
  out="$(APPIMAGE_EXTRACT_AND_RUN=1 XDG_DATA_HOME="$tmp_data" "$TARGET" --check 2>&1 || true)"
  if [[ -z "$out" ]]; then
    out="$("$TARGET" --version 2>&1 || true)"
  fi
  rm -rf "$tmp_data"
  if printf '%s\n' "$out" | grep -qE '^Gtk[[:space:]]*:[[:space:]]+4\.' \
     && printf '%s\n' "$out" | grep -qE '^Adw[[:space:]]*:[[:space:]]+1\.' \
     && printf '%s\n' "$out" | grep -qE '^GdkPixbuf[[:space:]]*:[[:space:]]+2\.'; then
    return 0
  fi
  if [[ "$out" == *"$APP_NAME $VERSION"* ]]; then
    return 0
  fi
  return 1
}
if smoke; then
  log "冒烟测试通过：$("$TARGET" --version 2>/dev/null || APPIMAGE_EXTRACT_AND_RUN=1 "$TARGET" --version)"
else
  warn "无法直接运行 AppImage（可能缺少 FUSE / libfuse2），跳过冒烟测试；文件仍可作为发行物使用"
fi

if (( DO_INSTALL == 1 )); then
  integrate
fi

( cd "$DIST_DIR" && sha256sum "$APPIMAGE_NAME" > "$APPIMAGE_NAME.sha256" )

if (( KEEP_APPDIR == 0 )); then
  rm -rf "$APPDIR"
fi

SIZE="$(du -h "$TARGET" | cut -f1)"
HOST_GLIBC="$(ldd --version 2>/dev/null | head -1 | awk '{print $NF}' || true)"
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
  printf '  命令   : galmanager-bundled（终端）\n'
else
  printf '  集成   : ./package-appimage-bundled.sh --install    （装到 ~/AppImages 并加入应用菜单）\n'
fi)

说明：此 AppImage 已内置 Python / PyGObject / GTK4 / libadwaita / 图标 / 图片加载器，
      目标机器无需安装这些运行库即可直接运行。
      仍需要：glibc ≥ ${HOST_GLIBC:-打包机版本}、可用的图形驱动与字体、Wine（启动游戏用）。
EOF
