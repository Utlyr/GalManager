# GalManager

Linux 下的本地 galgame 管理器。用 GTK4 / libadwaita 写成，零 Python 第三方依赖，
用 Wine 启动游戏、记录每一局的游玩时长，并从 [VNDB](https://vndb.org) 自动匹配游戏资料。

```
本地 .exe  ──►  名称线索识别  ──►  VNDB 搜索 + 打分  ──►  确认入库
                                        │
                 Wine 启动 ──► 进程守护 ─┴─► 时长统计 / 截图 / 标签 / 简介
```

## 功能

| 需求 | 实现 |
| --- | --- |
| 添加游戏 | 选择 `.exe`（也支持把 exe 拖进窗口）。自动读取文件名、文件夹名、括号内的原标题、readme/ini 里的标题，识别游戏引擎 |
| 启动游戏 | 通过 Wine 启动，支持每游戏独立的 `WINEPREFIX`、语言环境、启动参数、`wine start /unix` 模式；可一键停止 |
| 管理时长 | 每次启动记录一局（开始/结束/时长/退出码），累计总时长、次数、上次游玩；进程守护 + 15 秒心跳，管理器崩溃或退出也不会丢失进度 |
| 远程数据库 | VNDB 官方 API（Kana），按标题多候选搜索、模糊打分、置信度提示；找不到或匹配错误时可以手动搜索或直接自己填游戏名 |

另外还有：

- 封面墙 / 搜索 / 按游玩时长、添加时间、名称、评分排序 / 只看收藏 / 固定列数（2–10 列，可在设置里调节）
- 编辑游玩时长：可以手动补录以前玩过的累计时长（小时/分钟/秒），之后的实际游玩仍会继续累加
- 通关标记：在详情页、编辑窗口或右键菜单里把游戏标记为「已通关」；卡片显示绿色「✓ 已通关」角标，详情页显示通关日期
- 通关筛选：游戏库可按「全部游戏 / 未通关 / 已通关」显示，支持只看已通关的作品
- 支持亮色、暗色和跟随系统三种外观主题，鼠标滚轮滚动带平滑缓动
- 详情页：封面、评分、发售日、平均时长、开发商、引擎、简介、标签、VNDB 截图、逐局游玩记录；封面与截图点击可放大查看
- 统计页：总览卡片、近 14 天活动图表、时长排行榜、最近游玩、开玩习惯、时长分布、口味标签
- AI 锐评：支持 OpenAI 协议接口（自定义 Base URL / 模型 / API Key），把游戏名称与游玩时长交给 AI 做毒舌成分鉴定；只上传游戏名、时长、通关/收藏状态、评分与标签，不含路径和备注
- 右键菜单：开始/停止、编辑信息、编辑游玩时长、标记/取消已通关、重新匹配、打开文件夹、查看封面大图、移除
- 匹配结果里能看到每条线索的来源，弱线索（只有上级文件夹名）不会自动选中，避免挂错资料

快捷键：`Ctrl+N` 添加游戏 · `Esc` 返回上一页 · `Ctrl+R` 刷新封面 · `F1` 关于

## 界面

| 游戏库 | 详情页 |
| --- | --- |
| ![游戏库](docs/screenshot-library.png) | ![详情](docs/screenshot-detail.png) |

| 添加游戏（自动匹配） | 游玩统计 |
| --- | --- |
| ![添加](docs/screenshot-add.png) | ![统计](docs/screenshot-stats.png) |

## 依赖

- Linux + X11 或 Wayland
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

> 日文游戏建议先生成日文 locale（否则部分游戏会乱码）：
> `sudo locale-gen ja_JP.UTF-8`（Debian/Ubuntu）或在 `/etc/locale.gen` 取消对应行后执行 `locale-gen`。

## 运行 / 安装

```bash
# 直接运行（开发）
./run.sh

# 安装到 ~/.local（生成应用菜单项和 galmanager 命令）
./install.sh

# 卸载（保留游戏库数据）
./install.sh --uninstall
```

### 打包成 AppImage

```bash
./package-appimage.sh
# → dist/GalManager-0.1.0-x86_64.AppImage（附 .sha256）
```

脚本会：把 `galmanager/` 源码、图标、desktop 文件组装成 AppDir，生成 256×256 图标，
自动下载 [appimagetool](https://github.com/AppImage/appimagetool)（已安装则优先使用），
打包并做一次 `--version` 冒烟测试。

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--install` | 打包后集成到 `~/AppImages`（应用菜单 + `galmanager` 命令） |
| `--uninstall` | 移除菜单集成（保留游戏数据） |
| `-o DIR` | 输出目录（默认 `dist/`） |
| `--keep` | 保留 `build/appimage/AppDir` 以便检查内容 |
| `--no-download` | 不联网，使用已缓存或已安装的 appimagetool |
| `ARCH=aarch64 …` | 指定目标架构（需对应架构的 appimagetool） |
| `APPIMAGETOOL=/path` | 手动指定 appimagetool |

#### 集成到应用菜单

```bash
./package-appimage.sh --install
```

会在你的个人目录下生成：

```
~/AppImages/galmanager.appimage                # AppImage 本体（重建后覆盖）
~/AppImages/.icons/galmanager.png|.svg         # 图标（与目录里其他 AppImage 的组织方式一致）
~/.local/share/applications/io.github.galmanager.GalManager.desktop
~/.local/bin/galmanager -> ~/AppImages/galmanager.appimage   # 终端命令
```

desktop 条目里的 `Exec`/`Icon` 都是绝对路径，所以之后重建（`--install` 会覆盖同名
`galmanager.appimage`）不需要再改菜单项。集成目录可以用 `APPIMAGE_INSTALL_DIR`
环境变量改，文件名可以用 `APPIMAGE_BASENAME` 改。

**启动器里还是搜不到？** 按顺序排查：

1. rofi 会缓存应用列表：删掉缓存后重新打开一次
   ```bash
   rm -f ~/.cache/rofi3.druncache
   rofi -show drun
   ```
2. 确认 desktop 条目本身没问题：
   ```bash
   desktop-file-validate ~/.local/share/applications/io.github.galmanager.GalManager.desktop
   update-desktop-database ~/.local/share/applications
   ```
3. 直接验证条目能启动（不经过启动器）：
   ```bash
   gtk-launch io.github.galmanager.GalManager
   ```
4. 其他启动器同理：wofi 重启一次（`wofi --show drun`），GNOME/KDE 菜单会自动刷新。

AppImage 是「瘦」打包：内含 GalManager 自身，GTK4 / libadwaita / PyGObject 仍由系统提供
（与 `install.sh` 的依赖相同）。`appimagetool` 和 type2 runtime 会缓存在
`build/appimage/tools/`，之后用 `--no-download` 也能离线打包。换机器前先跑一次自检：

```bash
./dist/GalManager-0.1.0-x86_64.AppImage --check
```

没有 FUSE 的系统可以用 `--appimage-extract-and-run` 运行 AppImage。
不想用 AppImage 的话，`./install.sh` 也能把应用装进菜单（直接跑系统 Python）。

### 命令行选项

```bash
galmanager --version     # 版本
galmanager --check       # 检查 Python / GTK4 / libadwaita / Wine / 数据目录
galmanager --data-dir    # 打印数据目录
galmanager /path/to/game.exe   # 直接打开「添加游戏」对话框
```

## 使用

### 1. 添加游戏

点击右上角「+」或把 `.exe` 拖进窗口。选择游戏本体的 exe（不要选 `unins000.exe`、
`オプション設定.exe` 之类的辅助程序，程序会给出提示）。

添加对话框会立刻显示：

- 识别到的线索，例如
  `说明文件：アマツツミ ・ 文件夹名：天津罪 ・ 引擎：CMVS`
- VNDB 候选列表（封面、原名、年份、评分、匹配度）
- 匹配状态

顶部「游戏名称」可以随时改成自己想要的名字。保存时会记录是取自 VNDB 还是手动填写。

### 2. 名称识别与匹配

线索按可信度排序：

1. readme / `*.ini` 中 `タイトル:`、`Title:`、`名称:` 之类字段
2. 文件夹名里括号内的中日文原标题，例如
   `天使☆纷扰 RE-BOOT!（天使☆騒々 RE-BOOT！）`
3. exe 所在文件夹名、exe 文件名
4. 上级文件夹名（弱线索）

清理规则会去掉 `[汉化硬盘版]`、`[RJ123456]`、`v1.02`、`1080p`、`无码`、`[月ノ森汉化组]`
等噪音，并把中英日混排的标题切成单语言查询（`アマカノ3 甜蜜女友3` → `アマカノ3`），
因为 VNDB 的检索对单语言标题更友好。

打分使用标题规范化后的相似度（含全角/半角、长短音、别名、多语言标题），
外加上"番外/ fandisk 降权"和"结果排序"兜底。匹配度高会显示「高度匹配」并自动选中；
如果只靠上级文件夹名找到结果，只列出候选、不自动选中，避免把 `AliceInCradle` 挂到 1984 年的 `ALICE` 上。

都找不到时：点击「都不是？直接使用上面填写的名称」，或者用搜索框手动搜索 VNDB。
入库后也可以在详情页点「匹配 VNDB 资料」重新匹配。

### 3. 启动与时长

- 详情页「开始游戏」→ `wine <exe>`，工作目录为 exe 所在文件夹
- 运行中会显示 `● 游玩中 0:12:34`，可点「停止」结束进程并结算本局
- 结束后弹出「本次游玩 1 小时 20 分」，并写入游玩记录
- 离开管理器：打开中的对局会按最后心跳（≤15 秒误差）结算，下次启动继续累计

### 4. 编辑游玩时长

- 补录以前玩过的作品：在详情页点击「累计游玩时长」旁的编辑按钮、详情页菜单「编辑游玩时长」、游戏卡片右键菜单「编辑游玩时长」，或编辑信息窗口里的「累计游玩时长」分组
- 按小时 / 分钟 / 秒设置总时长；管理器会保留已有的真实游玩记录，并把差额作为手动补录时长，之后启动游戏会继续累加
- 游戏库排序「游玩时长」、详情页累计时长、统计页总时长和排行榜都会包含补录的时长

### 5. 通关标记

- 标记方式：详情页右上角的勾选按钮、详情页菜单「切换通关状态」、编辑窗口里的「已通关」开关，或游戏卡片右键菜单「标记为已通关」
- 游戏库筛选栏的「全部游戏 / 未通关 / 已通关」下拉框可以只显示未通关或已通关的游戏
- 标记后会记录通关时间，详情页以「✓ 已通关 YYYY-MM-DD」显示；取消标记会清除通关时间

### 6. 设置

- 游戏库每行游戏列数（固定列数 2–10，不再随游戏数量变化）
- 外观主题：跟随系统 / 浅色 / 深色（切换后立即预览，关闭设置时保存）
- 默认 Wine 可执行文件 / 默认 `WINEPREFIX` / `WINEDEBUG`
- 默认语言环境（添加游戏时按 kana / 汉字自动建议 `ja_JP.UTF-8` 或 `zh_CN.UTF-8`）
- 是否显示 VNDB 截图、是否允许可能含敏感内容的截图
- VNDB API Token（可选，只读查询不需要）
- AI 锐评接口：Base URL / 模型 / API Key（支持 OpenAI、DeepSeek、Moonshot、本地 Ollama 等兼容接口）
- PotatoVN 导入：自行填写或选择 `pvn_data.db` 路径，导入已有游戏的游玩时长与按天游玩记录（不导入库中不存在的游戏，重复导入不会重复累加）
- 数据目录快捷打开

## Wine 小贴士

- **语言环境**：日文原版游戏用 `ja_JP.UTF-8`，汉化补丁通常是 `zh_CN.UTF-8`。
  每个游戏都能单独设置（编辑 → 语言环境）。
- **独立前缀**：老游戏建议每作一个前缀，避免字体/注册表互相污染。
  在「设置 → 默认 WINEPREFIX」或单个游戏的高级选项里填写即可，管理器会设置 `WINEPREFIX`。
- **额外环境变量**：编辑对话框支持 `KEY=VALUE` 形式，例如
  `WINEDLLOVERRIDES=d3d9=n,b`、`WINEFSYNC=1`、`MESA_GL_VERSION_OVERRIDE=4.6`。
- **字体**：把日文字体放进 `~/.local/share/fonts` 后执行 `fc-cache -fv`，
  或 `winetricks corefonts`（部分游戏需要）。
- **启动器型游戏**：个别游戏的主 exe 只是 `BootStrap.exe` 之类的引导程序，
  启动后自身会很快退出、真正的游戏另起进程，这会导致本次计时提前结束。
  遇到这种情况请在添加时直接选择真正的游戏主程序（通常是与游戏同名的 exe）。

## 数据与备份

| 内容 | 位置 |
| --- | --- |
| 游戏库、游玩记录 | `~/.local/share/galmanager/library.db`（SQLite，WAL 模式） |
| 设置 | `~/.local/share/galmanager/settings.json` |
| 封面 | `~/.local/share/galmanager/covers/` |
| 截图缓存 / VNDB 查询缓存 | `~/.cache/galmanager/` |

备份只需要复制 `~/.local/share/galmanager/` 目录。移除游戏只删除库中的记录，不会碰游戏文件。

## 匹配算法与 VNDB

- 只使用 VNDB 的只读接口 `POST https://api.vndb.org/kana/vn`，无需登录
- 查询结果磁盘缓存 7 天，封面长期缓存，减少请求
- 客户端自带 1.5 秒最小请求间隔，远低于 VNDB 的 200 次 / 5 分钟限制
- 数据遵循 VNDB 使用条款，仅作非商业用途；游戏资料版权归 VNDB 及其贡献者

## 项目结构

```
galmanager/
├── app.py            # Adw.Application：数据库、缓存、图标主题
├── config.py         # 路径与设置
├── db.py             # SQLite：游戏、对局、统计
├── models.py         # Game / Session 数据类与格式化
├── scanner.py        # 文件名清理、readme 挖掘、引擎识别
├── matcher.py        # 标题规范化 + 相似度打分
├── service.py        # 搜索编排（逐条线索尝试、弱线索判定）
├── vndb.py           # VNDB Kana API 客户端（限速 + 缓存）
├── launcher.py       # Wine 启动、进程守护、心跳结算
└── ui/               # GTK4 + libadwaita 界面
    ├── window.py     # 导航、动作、启动/匹配流程
    ├── library.py    # 封面墙、搜索、排序
    ├── card.py       # 游戏卡片
    ├── detail.py     # 详情页
    ├── add_dialog.py # 添加 + 自动匹配
    ├── rematch_dialog.py / edit_dialog.py / prefs.py / stats.py
    ├── match_picker.py
    ├── widgets.py    # 圆角封面绘制、异步工具
    └── style.css

data/                 # desktop 文件、应用图标
tests/                # unittest
package-appimage.sh   # AppImage 一键打包
install.sh / run.sh
```

开发时直接 `./run.sh`，没有构建步骤。

## 测试

不需要额外依赖（`unittest`）：

```bash
python3 -m unittest discover -s tests -v
```

覆盖：文件名清理、括号原标题识别、readme 挖掘、引擎识别、标题规范化与打分、
中/日文标题匹配、续作/fandisk 降权、数据库对局统计与心跳恢复、Wine 启动与停止结算。

## 已知限制

- 仅支持 Linux + Wine，不处理 Windows 原生运行
- 时长统计以管理器在运行为前提；管理器被强杀时最多丢失 15 秒
- 极少数纯 Windows 服务型启动器（见上）需要手动选择真正的游戏 exe
- VNDB 没有收录的同人/个人作品只能手动命名
- 没有云同步、成就、存档管理（后续可加）

## 许可

MIT License。
