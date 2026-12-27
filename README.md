<div align="center">

# GalManager

**Linux 本地 Galgame 管理器 · Wine 启动 · 时长追踪 · VNDB 资料匹配 · 月幕角色资料 · 二次元粉彩界面**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![GTK](https://img.shields.io/badge/GTK-4-3584E4?logo=gtk&logoColor=white)](https://www.gtk.org/)
[![libadwaita](https://img.shields.io/badge/libadwaita-1-9141AC)](https://gnome.pages.gitlab.gnome.org/libadwaita/)
[![Platform](https://img.shields.io/badge/Platform-Linux-FCC624?logo=linux&logoColor=black)](#依赖)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)

一个用 GTK4 / libadwaita 编写的本地 Galgame 管理工具：管理通过 Wine 运行的本地游戏，记录每一局游玩时长，自动匹配 VNDB 资料，从月幕 Galgame 获取角色立绘与介绍，支持自定义合集、Markdown 备注、对局备注、AI 毒舌锐评与 PotatoVN 数据导入。

[界面预览](#-界面预览) · [功能特性](#-功能特性) · [安装运行](#-安装与运行) · [使用说明](#-使用说明) · [存档管理](#-存档管理与自动备份) · [月幕角色资料](#-月幕-galgame-角色资料) · [PotatoVN 导入](#-potatovn-导入) · [AI 锐评](#-ai-锐评)

</div>

![GalManager 游戏库](docs/screenshot-library.png)

## ✨ 功能特性

### 游戏库管理
- 选择 `.exe` 添加游戏，也支持把 exe 直接拖进窗口。
- 自动从文件名、文件夹名、括号内原标题、readme / ini 中提取标题线索，并识别常见游戏引擎。
- 通过 VNDB API 搜索、规范化打分并自动匹配合适的条目，支持手动搜索或自定义游戏名。
- 二次元粉彩风界面：左侧可拖动宽度的导航栏、顶部概览卡片、胶囊式搜索与排序栏、大封面渐变卡片。
- 支持分类（全部 / 收藏 / 未通关 / 已通关）、搜索、排序，以及固定列数网格（2–10 列）。
- 自定义合集：可以创建多个合集（例如「2026 通关」「剧情神作」「待补 CG」），一个游戏可以同时属于多个合集；合集显示在侧边栏用于筛选，支持重命名与删除。
- 长文本备注：支持 Markdown（标题、列表、任务清单、加粗 / 斜体、引用、代码块、链接），详情页渲染显示，可用于写感想、避雷点与补丁版本。
- 支持浅色、深色、跟随系统三种主题；封面异步缩略图预加载，滚动流畅。
- 动态效果可在「设置 → 界面」选择 关闭 / 柔和 / 丰富：游戏与会社卡片悬停浮起、播放按钮弹性弹出、页面切换过渡、卡片错峰淡入、窗口背景渐变缓慢流动、详情页模糊背景轻微漂移；关闭后停用全部过渡与动画定时器，系统开启「减少动态效果」时自动暂停。
- 右键菜单：开始 / 停止、重新定位可执行文件、编辑信息、编辑备注、管理合集、编辑游玩时长、通关标记、重新匹配、打开游戏文件夹、查看封面大图、移除。
- 失效路径检测：自动检查每个游戏的 `exe_path` 是否存在且为文件；失效游戏卡片会显示醒目的「路径失效」badge 与描边，详情页显示警告和「重新定位」按钮，启动时会阻止并引导重新定位；主菜单「检查失效路径」可手动复查，应用启动与刷新游戏库时会自动检测并汇总提示。

### 启动与记录
- 通过 Wine 启动游戏，支持每个游戏独立的 `WINEPREFIX`、语言环境、启动参数、环境变量与 `wine start` 模式。
- 每次启动自动记录一局：开始时间、结束时间、时长、退出码；也可以手动添加、编辑或删除单条游玩记录（开始时间、时长、备注），累计时长与最近游玩时间自动同步。
- 可选「仅游戏窗口获得焦点时计时」：在设置中开启后，只有游戏窗口在 X11 / Wayland 获得焦点时才计入时长，后台播放、切窗口或弹窗时暂停计时；支持 Hyprland、Sway 与 X11（xprop / xdotool）。
- 保留「原始进程计时」作为默认方式与兜底：当前桌面环境无法检测窗口焦点时，自动回退为原始进程计时。
- 进程守护 + 15 秒心跳：管理器退出或异常关闭时尽量按最后心跳结算；焦点计时模式下按已累计的聚焦时长结算。
- 可随时停止游戏进程并记录本局时长。
- 手动编辑累计游玩时长（小时 / 分钟 / 秒）：保留真实游玩记录，之后的游玩继续累加。
- 通关标记：详情页、编辑窗口或右键菜单均可标记；支持「未通关 / 已通关」筛选。

### 存档管理
- 详情页「存档」面板：每个游戏可独立配置多个存档路径，支持 Linux 绝对路径（目录或单个文件）、Wine 路径（如 `C:\Users\user\Saved Games\Game`，按游戏或默认 Wine 前缀解析）与相对游戏目录路径（如 `savedata`）；支持文件夹 / 文件选择器与手动输入，路径不存在时显示状态提示、备份时跳过并记录原因，重复解析路径会被拒绝。
- 自动检测候选目录：扫描游戏目录下 `savedata` / `save` / `saves` / `userdata` / `存档` 等子目录，以及 Wine 前缀 `drive_c/users/*/Saved Games`、`Documents` 下与游戏名或目录名相似 / 非空的具体子目录；以勾选列表展示，只有勾选并点击「添加所选」才会写入配置，不会静默添加，也不会推荐整个 `Documents` 根目录或巨大目录。
- 存档快照：支持「立即备份」，并可在每个游戏上单独开关「自动备份」（默认开启）；启动游戏前与游戏结束后在后台自动创建快照（内容未变化时跳过重复快照），失败或跳过不影响游戏启动与计时。快照为包含 manifest 与存档文件的 zip，保存在 `~/.local/share/galmanager/save_backups/<game_id>/`，每个游戏保留最近 20 份，超出自动清理最旧快照。
- 恢复与删除：快照时间线显示时间、类型（手动 / 自动 / 恢复前）、大小与文件数；恢复前会确认并自动生成当前状态的 `pre_restore` 快照，目录恢复会覆盖 / 合并快照内文件且保留快照外无关文件；删除快照需确认，会同时移除 zip 文件与记录。
- 已知限制：目前仅提供候选目录扫描，**尚未实现游玩期间的存档文件变更检测**（不会在游戏运行期间自动识别新增 / 修改的存档位置并提示）。

### 详情与统计
- 详情页：封面、评分、发售日、平均时长、品牌、VNDB 标签、简介、Markdown 备注、截图预览大图、月幕 Galgame 品牌图片与角色立绘介绍、所属合集、逐局游玩记录与对局备注、启动设置、存档面板。
- 角色资料：自动按游戏名 / 别名匹配月幕 Galgame 条目，展示角色立绘（可点击放大）、中文名 / 原名、主角 / 配角、CV、性别、生日与角色介绍；支持手动搜索匹配和刷新缓存。
- 会社分类：侧边栏「会社」页面按品牌 / 开发会社聚合游戏库，展示会社图标、名称与游戏数量；点击会社查看该社下的全部游戏，支持搜索会社与自动从月幕补全会社图标。
- 统计页：累计时长、通关率、平均每次、最长单次、最活跃星期等概览信息。
- 近 14 天活动柱状图、游玩时长排行、最近游玩、开玩习惯、时长分布、口味标签 Top。
- AI 锐评：支持任意 OpenAI 兼容接口，根据游戏名与游玩时长生成犀利的游戏成分锐评。
- PotatoVN 导入：在设置中配置 `pvn_data.db` 路径，导入游玩时长、每日游玩记录与最后游玩时间。

## 📸 界面预览

| 游戏库 | 游戏详情 |
| --- | --- |
| ![游戏库](docs/screenshot-library.png) | ![详情页](docs/screenshot-detail.png) |

| 游玩统计 | AI 锐评 |
| --- | --- |
| ![游玩统计](docs/screenshot-stats.png) | ![AI 锐评](docs/screenshot-ai-roast.png) |

### 会社分类

![会社分类](docs/screenshot-brands.png)

### 角色资料（月幕 Galgame）

![角色资料](docs/screenshot-characters.png)

### 设置 · PotatoVN 导入

![设置界面](docs/screenshot-settings-potatovn.png)

## 🚀 安装与运行

### 依赖

- Linux（X11 / Wayland）
- Python ≥ 3.10（PyGObject）
- GTK ≥ 4.10、libadwaita ≥ 1.4
- Wine（`wine`、`wine-staging` 均可）

```bash
# Arch / Manjaro
sudo pacman -S --needed python-gobject gtk4 libadwaita wine

# Debian / Ubuntu
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 wine

# Fedora
sudo dnf install python3-gobject gtk4 libadwaita wine
```

检查运行环境：

```bash
python3 -m galmanager --check
```

> **日文游戏提示**：建议先生成日文 locale（`sudo locale-gen ja_JP.UTF-8`，或编辑 `/etc/locale.gen` 后执行 `locale-gen`）。如果系统没有对应 locale，GalManager 会回退到系统默认 locale 并给出提示。

### 直接运行

```bash
./run.sh
# 或者
python3 -m galmanager
```

也可以把 `.exe` 路径作为参数传入，直接打开该游戏的添加对话框：

```bash
python3 -m galmanager /path/to/game.exe
```

### 安装到系统 / 应用菜单

```bash
# 安装到 ~/.local（生成 galmanager 命令与桌面菜单项）
./install.sh

# 卸载（保留游戏库数据）
./install.sh --uninstall
```

### AppImage 打包

```bash
# 生成 dist/GalManager-0.1.0-x86_64.AppImage（附 .sha256）
./package-appimage.sh

# 打包并集成到 ~/AppImages（应用菜单 + galmanager 命令）
./package-appimage.sh --install
```

AppImage 为瘦打包：包含 GalManager 自身源码、图标与 desktop 文件，GTK4 / libadwaita / PyGObject 由系统提供。

如果需要**下载后直接运行**（目标机器没有安装 GTK4 / libadwaita / PyGObject），使用自带运行时打包脚本：

```bash
# 生成 dist/GalManager-0.1.0-x86_64-bundled.AppImage（约 76 MB，附 .sha256）
./package-appimage-bundled.sh

# 可选：一并安装到 ~/AppImages（galmanager-bundled 命令与应用菜单）
./package-appimage-bundled.sh --install
```

自带运行时版本会打包 Python、PyGObject、pycairo、GTK4、libadwaita、GI typelib、GSettings schema、Adwaita 图标与 Glycin/GdkPixbuf 图片加载器；目标机器只需 glibc（不低于打包机版本）、图形驱动、字体和 Wine。它只能为打包机当前架构生成产物。

瘦包详细参数：

| 参数 | 说明 |
| --- | --- |
| `--install` | 打包后集成到 `~/AppImages`（应用菜单 + `galmanager` 命令） |
| `--uninstall` | 移除菜单集成（保留游戏数据） |
| `-o DIR` | 指定输出目录（默认 `dist/`） |
| `--keep` | 保留 `build/appimage/AppDir` 便于检查 |
| `--no-download` | 不联网，使用已缓存或已安装的 appimagetool |
| `ARCH=aarch64` | 交叉打包（需要对应架构的 appimagetool） |
| `APPIMAGETOOL=/path` | 手动指定 appimagetool |

集成后文件位置：

```text
~/AppImages/galmanager.appimage
~/AppImages/.icons/galmanager.png|.svg
~/.local/share/applications/io.github.galmanager.GalManager.desktop
~/.local/bin/galmanager -> ~/AppImages/galmanager.appimage
```

没有 FUSE 时可使用 `--appimage-extract-and-run` 运行 AppImage。启动器里搜不到应用时，可清理 rofi 缓存（`rm -f ~/.cache/rofi3.druncache`）或执行：

```bash
update-desktop-database ~/.local/share/applications
gtk-launch io.github.galmanager.GalManager
```

### 命令行选项

```bash
galmanager --version     # 版本
galmanager --check       # 检查 Python / GTK4 / libadwaita / Wine / 数据目录
galmanager --data-dir    # 打印数据目录
galmanager <game.exe>    # 直接打开添加游戏对话框
```

## 📖 使用说明

### 1. 添加游戏

点击右上角「+」或把 `.exe` 拖进窗口。请选择游戏本体可执行文件，避免选择 `unins000.exe`、`オプション設定.exe` 等辅助程序。

添加时会显示识别到的标题线索和 VNDB 候选列表；匹配度高时自动选中，弱线索（只有上级文件夹名）不会自动选中，避免挂错资料。顶部「游戏名称」可以随时改成自定义名称；找不到资料时可手动搜索或直接使用填写的名称入库。

### 2. 启动与时长记录

- 在详情页点击「开始游戏」，通过 Wine 启动，工作目录为 exe 所在文件夹。
- 运行中显示计时，可点击「停止」结束进程并结算本局。
- 结束后提示本次游玩时长并写入游玩记录。
- 退出管理器时若游戏仍在运行，会按最后心跳结算（最多约 15 秒误差）。
- **计时方式**：在「设置 → 游玩计时」中可以在「原始进程计时（默认）」和「仅游戏窗口获得焦点时计时」之间切换。焦点计时适合后台播放、弹窗或切窗口时不想计入时长的场景；如果当前桌面环境不支持焦点检测，会自动回退为进程计时。

### 3. 失效路径检测与重新定位

游戏文件夹移动、改名或所在磁盘未挂载后，GalManager 会自动识别失效的可执行文件：

- **失效标记**：游戏库卡片显示红色「路径失效」badge 与红色描边（可同时显示已通关等状态）；详情页显示「可执行文件不存在」警告区域、路径和「重新定位」按钮，并保留原有标题、封面、备注、合集、游玩记录与存档配置。
- **重新定位入口**：游戏卡片右键菜单「重新定位可执行文件」、详情页「重新定位」按钮 / 更多菜单 / 文件信息行按钮均可打开文件选择器，默认过滤 `.exe` / `.bat` / `.lnk`，初始目录优先使用原 exe 所在文件夹，其次工作目录或上次添加目录。
- **校验与更新**：选择新路径后会校验文件存在、是普通文件且扩展名合理，并拒绝与其它游戏已使用的 `exe_path` 冲突；冲突或无效路径会弹出明确中文错误（含错误码）且不修改任何数据，取消选择不做改动。成功后更新 `exe_path`，必要时同步更新 `work_dir`，刷新卡片、详情页、会社与库状态并 toast 提示。
- **启动保护**：启动失效游戏时不会静默失败或崩溃，而是弹出「游戏可执行文件不存在」提示并可直接点击「重新定位…」；取消后不启动也不记录游玩。
- **全局检查**：主菜单「检查失效路径」会刷新状态并列出所有失效游戏；应用启动和刷新库时会自动检测，有失效游戏时给出汇总 toast，无失效时不打扰。同一批失效不会在每次刷新时重复弹提示。

### 4. 自定义合集、备注与游玩记录

- **合集**：点击侧边栏「合集」右侧的 `+` 新建合集；在游戏详情页的「合集」面板或右键菜单「管理合集」中，可以同时把游戏加入多个合集。侧边栏点击某个合集即可筛选，右键合集可以重命名或删除（不会删除游戏本身）。
- **游戏备注**：详情页「备注」面板、右键菜单「编辑备注」或编辑窗口可写长文本备注，支持 Markdown 语法；详情页会渲染成排版后的内容。
- **游玩记录管理**：详情页「游玩记录」面板右上角的 `+` 可以手动添加一条记录（本地时间、时长、备注，默认标记为「手动添加」）；每条记录旁的编辑按钮可以修改开始时间、时长与备注（例如「打到共通线」），垃圾桶按钮在二次确认后删除该记录。修改或删除后累计时长、最近游玩时间与统计会自动重新计算；PotatoVN 导入的日汇总记录也可以编辑，但重新导入时会被覆盖。
- **编辑时长**：详情页累计时长旁的编辑按钮、详情页菜单、游戏卡片右键菜单、编辑窗口均可设置小时 / 分钟 / 秒；已有真实游玩记录会保留，差额记为手动补录，之后继续累加。
- **通关标记**：详情页右上角勾选按钮、详情页菜单、编辑窗口开关、卡片右键菜单均可切换；之后可按「未通关 / 已通关」筛选，详情页会记录通关日期。

### 5. 存档管理与自动备份

详情页主栏的「存档」面板用于保护单个游戏的存档，配置和快照都按游戏独立保存：

- **自动备份开关**：默认开启，每个游戏可以单独切换并持久化保存。开启且配置了至少一条启用的存档路径时，点击「开始游戏」前与游戏结束后会在后台线程自动备份；备份失败、路径不存在或内容未变化都不会阻塞启动、不影响计时与游玩记录，结果会通过 toast 与日志提示。自动备份会对内容哈希去重，与上一份快照内容相同时不会生成重复快照。
- **配置存档路径**：点击「添加路径」可填写标签并选择路径类型（Linux 绝对路径、Wine `C:\...` 路径、相对游戏目录路径），既可以直接输入，也可以用按钮选择本地文件夹或文件（选择器会设为 Linux 绝对路径）。同一游戏内解析后相同的路径不能重复添加（提示 `GM-SAVE-0002`）；路径不存在也可以保存，列表会显示解析后的路径与状态，备份时跳过并记录原因。每条路径可用开关启用 / 停用，也可编辑或删除配置（删除配置不会删除实际存档文件或已有快照）。
- **自动检测候选目录**：点击「自动检测」会在后台扫描常见存档位置并在对话框中列出候选目录，默认不勾选；请勾选需要的目录后点击「添加所选」，已配置的路径会被禁用。当前**仅提供候选目录扫描，尚未实现游玩期间的文件变更检测**。
- **立即备份与时间线**：点击「立即备份」在后台打包所有启用路径的当前内容；快照时间线按时间倒序显示时间、类型（手动 / 自动 / 恢复前）、大小、文件数与备注，文件缺失时会标注。
- **恢复 / 删除快照**：每条快照有「恢复」与「删除」按钮，两个操作都会弹出 `Adw.AlertDialog` 确认。恢复前若当前存档有内容，会自动生成一份 `pre_restore` 快照；恢复按快照记录的原路径写回（目录恢复合并 / 覆盖快照内文件，不删除快照外无关文件；单文件恢复原文件）。删除会同时移除快照 zip 与数据库记录。恢复 / 删除后会刷新详情页存档面板与游戏库等页面数据，不会改动游戏记录与游玩记录。
- **存储与保留**：快照保存在 `~/.local/share/galmanager/save_backups/<game_id>/`，每个游戏最多保留最近 20 份，超出后自动清理最旧的快照文件与记录；移除游戏时其存档路径配置与快照会一并清理。

### 6. 设置

- 每行游戏列数（2–10）、外观主题（跟随系统 / 浅色 / 深色）。
- 动态效果（关闭 / 柔和 / 丰富）：控制卡片悬停浮起、页面过渡、错峰淡入、背景渐变流动与详情背景漂移；关闭后不创建动画定时器。
- Wine 可执行文件、默认 `WINEPREFIX`、`WINEDEBUG`、默认语言环境。
- 游玩计时方式：原始进程计时 / 仅游戏窗口聚焦时计时（显示当前检测到的焦点后端）。
- 是否显示 VNDB 截图、是否允许可能含敏感内容的截图、VNDB API Token（可选）。
- AI 锐评：OpenAI 兼容接口地址、模型、API Key。
- PotatoVN 导入：配置 `pvn_data.db` 路径并导入。
- 关于页列出 VNDB 与 月幕 Galgame 数据来源及链接。
- 数据目录快捷打开。

### 7. 快捷键

`Ctrl+N` 添加游戏 · `Esc` 返回上一页 · `Ctrl+R` 刷新封面 · `F1` 关于

## 🎭 月幕 Galgame 角色资料

详情页的「角色」区域会自动从 [月幕 Galgame](https://www.ymgal.games) 开放 API 获取当前游戏的出场角色资料：

- 自动匹配：使用游戏标题、中文名、日文原名、罗马音与别名搜索月幕档案，按名称相似度和发售年份打分，并复用已匹配的月幕游戏 ID。
- 品牌图片：根据月幕游戏档案的开发商机构 ID 获取品牌 Logo 与名称，显示在详情页「品牌」面板（可点击放大、跳转月幕机构页）；没有月幕机构资料时回退到 VNDB 的品牌名称。
- 角色内容：立绘图片（点击可放大）、中文名 / 原名 / 别名、主角 / 配角标签、CV、性别、生日与角色介绍；长介绍可展开 / 收起。
- 手动匹配：详情页菜单或「角色」标题栏的搜索按钮可以手动搜索并更换月幕条目；标题栏的刷新按钮可重新拉取资料。
- 缓存与限速：角色资料按游戏缓存在本地数据库中（默认 7 天后台刷新），API 请求串行限速并缓存响应，避免频繁调用。
- 匹配失败时会在角色区域提示，不会影响游戏库其他功能；可随时手动搜索对应条目。

> 品牌与角色资料及图片来自月幕 Galgame 开放 API，仅作非商业用途，版权归原作者及月幕 Galgame 贡献者所有。

## 🥔 PotatoVN 导入

在 **设置 → PotatoVN 导入** 中自行填写或选择 PotatoVN 的数据库文件 `pvn_data.db`（通常位于 Windows 的 `AppData/Local/Packages/*PotatoVN*/LocalState/pvn_data.db`，Linux 下可选择挂载路径）。

导入内容与规则：

- 导入已存在游戏的**游玩时长**、**每日游玩记录**与**最后游玩时间**。
- 只会更新 GalManager 现有游戏，**不会自动导入库中不存在的游戏**，跳过的游戏会在设置页列出。
- 匹配依据：VNDB ID、游戏标题 / 别名 / 多语言标题、可执行文件所在目录名。
- 重复导入会替换旧的 PotatoVN 记录，不会重复累加；如果 PotatoVN 数据库中有新增时长，按差值更新总时长。
- 导入前自动备份数据库到 `~/.local/share/galmanager/backups/`。
- 导入的每日记录在详情页标注为「PotatoVN 日汇总」。由于 PotatoVN 只保存每天玩了多少分钟，不保存每局精确起止时间，因此按天导入，不虚构具体启动时刻。

## 🤖 AI 锐评

在统计页右侧的「AI 锐评」卡片或 **设置 → AI 锐评** 中配置：

| 配置项 | 说明 |
| --- | --- |
| 接口地址（Base URL） | 任意 OpenAI 兼容接口，例如 `https://api.openai.com/v1`、`https://api.deepseek.com/v1`、`http://localhost:11434/v1`；也可以填写完整 `/chat/completions` 地址 |
| 模型 | 例如 `gpt-4o-mini`、`deepseek-chat`、`qwen-plus` 等 |
| API Key | 仅保存在本地 `settings.json` |

点击「开始锐评」后会异步请求 AI，基于你的游戏名、游玩时长、通关 / 收藏状态、VNDB 评分与标签生成一份严厉毒舌的「游戏成分锐评」，包含死刑判词、成分鉴定、罪状清算、扎心真相和终审判决。结果会缓存，可复制或重新生成。

**隐私说明**：只上传游戏名称、游玩时长、通关 / 收藏状态、评分与标签；不会上传 exe 路径、个人备注或本地文件。AI 生成内容仅供娱乐。

## 🍷 Wine 小贴士

- **语言环境**：日文原版游戏通常使用 `ja_JP.UTF-8`，汉化补丁通常为 `zh_CN.UTF-8`；每个游戏可在编辑窗口单独设置。
- **独立前缀**：老游戏建议每作一个 `WINEPREFIX`，避免字体 / 注册表互相污染。
- **额外环境变量**：编辑对话框支持 `KEY=VALUE` 形式，例如 `WINEDLLOVERRIDES=d3d9=n,b`、`WINEFSYNC=1`。
- **字体**：可将日文字体放入 `~/.local/share/fonts` 后执行 `fc-cache -fv`。
- **启动器型游戏**：如果主 exe 只是引导程序且很快退出，请直接选择真正的游戏主程序（通常是与游戏同名的 exe），否则本次计时会提前结束。

## 💾 数据与备份

| 内容 | 位置 |
| --- | --- |
| 游戏库、游玩记录 | `~/.local/share/galmanager/library.db`（SQLite，WAL 模式） |
| 设置 | `~/.local/share/galmanager/settings.json` |
| 自动备份（数据库） | `~/.local/share/galmanager/backups/` |
| 存档快照 | `~/.local/share/galmanager/save_backups/<game_id>/`（每游戏保留最近 20 份） |
| 封面 | `~/.local/share/galmanager/covers/` |
| 截图 / 封面缩略图 / VNDB 与月幕 API 缓存 | `~/.cache/galmanager/` |

移除游戏只会删除 GalManager 库中的记录，不会删除游戏文件；备份时复制 `~/.local/share/galmanager/` 目录即可。

## 🗂 项目结构

```text
galmanager/
├── app.py              # Adw.Application：窗口、主题、图片缓存
├── config.py           # 路径与持久化设置
├── db.py               # SQLite：游戏、会话、合集、统计、备份
├── models.py           # Game / Session / Collection 数据类与格式化
├── focus.py            # X11 / Wayland 窗口焦点检测（Hyprland / Sway / xprop / xdotool）
├── markdown.py         # 游戏备注用 Markdown 解析与安全 Pango 渲染
├── scanner.py          # 文件名清理、readme 挖掘、引擎识别
├── matcher.py          # 标题规范化与相似度打分
├── service.py          # VNDB 匹配编排与封面处理
├── vndb.py             # VNDB Kana API 客户端（限速 + 缓存）
├── ymgal.py            # 月幕 Galgame 开放 API 客户端、匹配与角色抓取
├── launcher.py         # Wine 启动、进程守护、心跳结算
├── errors.py           # 统一领域错误与错误码
├── save_paths.py       # 存档路径解析、CRUD 与候选目录发现
├── save_backups.py     # 存档快照 zip 创建、去重、恢复、删除与保留策略
├── save_auto.py        # 启动前 / 游戏结束后自动备份后台调度
├── exe_relocate.py     # 失效可执行文件检测与安全重新定位
├── ai.py               # OpenAI 兼容 AI 锐评客户端与提示词
├── potatovn.py         # PotatoVN LiteDB 解析与导入
└── ui/
    ├── window.py       # 导航、动作、启动 / 匹配流程
    ├── library.py      # 侧边栏、概览、筛选栏与游戏网格
    ├── card.py         # 游戏卡片
    ├── detail.py       # 详情页
    ├── save_panel.py   # 详情页存档面板、路径/候选对话框与快照时间线
    ├── stats.py        # 游玩统计与 AI 锐评
    ├── prefs.py        # 设置（含 PotatoVN 导入）
    ├── ai_dialog.py    # AI 接口配置对话框
    ├── ymgal_dialog.py # 手动搜索月幕 Galgame 条目
    ├── collections.py  # 合集创建 / 重命名 / 游戏所属合集管理
    ├── markdown_view.py # Markdown 备注渲染组件
    ├── add_dialog.py   # 添加游戏与自动匹配
    ├── rematch_dialog.py / edit_dialog.py / match_picker.py
    ├── widgets.py      # 圆角封面绘制、异步工具
    ├── motion.py       # 动态效果等级、错峰淡入与流动渐变背景
    └── style.css       # 粉彩主题样式

data/                   # desktop 文件与应用图标
docs/                   # README 效果图
tests/                  # unittest 测试
package-appimage.sh     # AppImage 一键打包（瘦包）
package-appimage-bundled.sh  # AppImage 一键打包（内置 Python/GTK4 运行时）
install.sh / run.sh
```

## 🧪 测试

不需要额外第三方依赖，使用标准库 `unittest`：

```bash
python3 -m unittest discover -s tests -v
```

测试覆盖：文件名清理、括号原标题识别、readme 挖掘、引擎识别、标题规范化与匹配打分、
VNDB 数据整理、月幕 Galgame 标题匹配 / 角色抓取 / 缓存与错误回退、数据库迁移、
会话统计与心跳恢复、窗口焦点检测解析与焦点计时 / 进程回退、自定义合集与多合集归属、
Markdown 备注与对局备注、Wine 启动与 locale 回退、OpenAI 兼容客户端与档案数据脱敏、
PotatoVN 解析 / 匹配 / 重复导入与备份、存档路径解析 / 候选发现、存档快照创建 / 去重 / 恢复 / 删除 / 保留策略与后台自动备份调度、失效可执行文件检测 / 重新定位校验（冲突 / 无效路径）与失效 UI 提示辅助逻辑等。

## ⚠️ 已知限制

- 仅支持 Linux + Wine，不处理 Windows 原生运行。
- 时长统计以管理器在运行为前提；管理器被强杀时最多丢失约 15 秒（焦点计时按已持久化的聚焦时长结算）。
- 焦点计时支持 Hyprland、Sway、KDE Wayland（需要 `kdotool`）与 X11（`xprop` / `xdotool`）；GNOME Wayland 无法直接查询焦点时会自动回退为进程计时。
- 个别纯启动器型 exe 需要手动选择真正的游戏主程序。
- VNDB 未收录的同人 / 个人作品需要手动填写名称。
- 月幕 Galgame 的角色资料取决于其开放 API 收录情况；同一作品分卷 / 多版本可能对应不同档案，可在详情页手动搜索更换。
- 首次加载某游戏的角色介绍需要逐个请求角色详情（受 API 限速影响可能需要十几秒），之后会使用本地缓存。
- PotatoVN 数据库只提供按天汇总的游玩时长，无法还原每局精确启动时间。
- 存档管理目前仅提供候选目录扫描，尚未实现游玩期间的文件变更自动识别（不会在游戏运行期间自动检测新增 / 修改的存档位置）；存档路径与快照需在详情页「存档」面板中配置和确认。
- 失效路径检测只在应用启动、刷新游戏库、打开右键/详情页或手动点击「检查失效路径」时按当前文件系统状态判断，不会后台实时监视文件夹变化；游戏运行中移动 exe 后需刷新库或重新检查。
- 重新定位仅支持选择存在的普通文件且扩展名为 `.exe` / `.bat` / `.lnk`，不会自动搜索新位置；`work_dir` 仅在原工作目录为空、失效或正好等于旧 exe 所在目录时自动切换到新 exe 目录，自定义且仍有效的工作目录会保留。
- 暂无云同步与成就系统。

## 📄 许可与致谢

- 本项目基于 [MIT License](LICENSE) 开源。
- 游戏资料来自 [VNDB](https://vndb.org)，遵循其使用条款，仅作非商业用途；游戏资料与图片版权归原作者及 VNDB 贡献者所有。
- 角色资料来自 **月幕 Galgame**（[https://www.ymgal.games](https://www.ymgal.games)）开放 API，仅作非商业用途；角色资料与图片版权归原作者及月幕 Galgame 贡献者所有。本项目与月幕 Galgame 官方无合作关系。
- 感谢 GTK、libadwaita、PyGObject 与 Wine 等开源项目。
