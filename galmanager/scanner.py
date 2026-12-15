"""Heuristics that guess a game's real title from its files.

Galgame folders are usually named things like

    千恋万花[汉化硬盘版][RJ123456]_v1.02
    [Yuzusoft] 千恋＊万花 (2016) [JP]
    Senren_Banka_Steam

so the raw file name is full of noise.  The functions below strip that noise,
look for a readme/ini inside the game folder, and try to identify the engine.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# noise removal
# ---------------------------------------------------------------------------

_BRACKETS = re.compile(r"[\[\(（【「『<＜][^\]\)）】」』>＞]{0,64}[\]\)）】」』>＞]")

# Bracket contents that are packaging notes, not titles.
_JUNK_BRACKET = re.compile(
    r"(汉化|漢化|中文|无码|無碼|有码|步兵|官中|破解|补丁|修正|更新|整合|硬盘|绿色|"
    r"免安装|特典|体验|体験|demo|trial|patch|crack|update|win|pc|windows|steam|"
    r"dl版|同人|字幕|组|組|全cg|存档|攻略|ost|bgm|原声|画集|4k|1080|高清|重置|重制|"
    r"リマスター|hd)",
    re.IGNORECASE,
)

_NOISE_WORDS = [
    # packaging / translations
    "汉化版", "汉化", "漢化", "中文化", "中文版", "中文", "简体中文", "繁体中文",
    "机翻版", "机翻", "云翻", "ai汉化", "AI汉化", "人工汉化", "生肉", "熟肉",
    "完整版", "完全版", "通常版", "初回限定版", "初回版", "限定版", "体验版", "体験版",
    "破解版", "免安装", "免安装版", "绿色版", "硬盘版", "整合版", "重制版", "重置版",
    "中文汉化", "整合", "特典", "补丁", "修正补丁", "更新补丁", "更新档",
    "高清版", "高清", "步兵", "无码", "無碼", "有码", "解码", "典藏版", "豪华版",
    "收藏版", "终极版", "年度版", "决定版", "最终版", "最終版", "合集", "全集",
    "hd版", "fhd", "4k", "1080p", "remastered", "remaster", "リマスター",
    "uncensored", "censored", "decensored",
    "trial", "demo", "patch", "update", "crack", "repack", "installer",
    "win版", "pc版", "windows", "full", "rip",
    "fandisc", "fan disc", "fd",  # only in trailing position; handled below
    "日文原版", "原版", "日版", "英文版", "日语", "英文",
    "汉化硬盘版", "官方中文版", "官中", "steam官中", "steam版",
]
_NOISE_RE = re.compile(
    "|".join(re.escape(word) for word in sorted(_NOISE_WORDS, key=len, reverse=True)),
    re.IGNORECASE,
)

_RJ = re.compile(r"\b(?:RJ|VJ|BJ)\d{4,}\b", re.IGNORECASE)
_DATE_CODE = re.compile(r"(?<!\d)(?:19|20)\d{6}(?!\d)")
_VERSION = re.compile(
    r"(?<![A-Za-z0-9])(?:ver|v|version)\.?\s*\d+(?:\.\d+)*(?:[a-z])?(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])\d+\.\d+(?:\.\d+)*(?:[a-z])?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)(?:19[89]\d|20[0-4]\d)(?!\d)")
_SEPARATORS = re.compile(r"[_~～・|/\\+,;:!?？、。＆&@#$%^*=☆★♥♡♪]+|(?<=\s)[-–—]+|[-–—]+(?=\s)")
_SPACES = re.compile(r"\s+")

_LATIN_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-.!'’]*")
_CJK_RUN = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\u3400-\u4dbf\uac00-\ud7af]+")

_GENERIC_EXE = {
    "game", "start", "launch", "play", "galgame", "game_start", "startup",
    "adv", "main", "run", "gameexe", "gs", "setup", "config", "unins000",
    "launcher", "boot", "exe", "アプリ", "起動",
    # engine executables that carry the engine name instead of the game name
    "siglusengine", "bgi", "krkr", "krkr2", "advhd", "artemis", "cmvs32",
    "cmvs64", "yuris", "systemnnn", "reallive", "malie", "majiro", "nscripter",
    "nscript", "whale", "kirikiri", "ethornell", "gameexe",
}

# Folders that hold backups/patches rather than the game itself.
ANCILLARY_DIRS = {
    "原版备份", "补丁", "补丁备份", "汉化补丁", "汉化补丁备份", "官方修正补丁备份",
    "修正补丁", "备份", "backup", "patch", "patches", "crack", "免dvd补丁备份",
    "原版", "original", "data", "savedata", "存档",
}

# Executables that are almost never the game itself; the add dialog warns
# when one of these is picked by mistake.
SUSPICIOUS_EXE = re.compile(
    r"(unins|uninst|setup|install|crashhandler|reipatcher|autotranslator|"
    r"delfile|filechecker|エンジン設定|セーブファイル|ファイル破損|checktool|"
    r"updater|vcredist|dxsetup|directx|dotnet)",
    re.IGNORECASE,
)
_GENERIC_DIRS = {
    "game", "games", "galgame", "galgame2", "pc", "win", "windows", "data",
    "bin", "app", "content", "build", "release", "eng", "jp", "japanese",
    "中文", "汉化", "游戏", "galgame合集", "新建文件夹", "downloads", "下载",
    "visual novels", "vn", "eroge", "18+", "18禁",
}

_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def strip_noise(raw: str) -> str:
    """Best-effort removal of tags/versions/translations from a dir or file name."""
    if not raw:
        return ""
    text = unicodedata.normalize("NFKC", raw)
    text = text.replace("＊", "*").replace("〜", "~").replace("～", "~")

    previous = None
    while previous != text:  # nested brackets like [[汉化][RJ123]]
        previous = text
        text = _BRACKETS.sub(" ", text)

    text = _RJ.sub(" ", text)
    text = _DATE_CODE.sub(" ", text)
    text = _NOISE_RE.sub(" ", text)
    text = _VERSION.sub(" ", text)
    text = _YEAR.sub(" ", text)
    text = _SEPARATORS.sub(" ", text)
    text = _SPACES.sub(" ", text).strip(" ._-")

    # A single leftover letter/symbol is noise.
    if len(text) < 2:
        return ""
    return text


def looks_japanese(text: str) -> bool:
    return bool(_KANA.search(text or ""))


def _is_generic_dir(name: str) -> bool:
    return name.strip().lower() in _GENERIC_DIRS or bool(re.fullmatch(r"[\W_]*", name))


def _is_generic_exe(stem: str) -> bool:
    low = stem.strip().lower()
    if low in _GENERIC_EXE:
        return True
    return bool(re.fullmatch(r"(game|start|launch|play|main|adv|run)\d*", low))


# ---------------------------------------------------------------------------
# readme / ini mining
# ---------------------------------------------------------------------------

_TITLE_KEYS = (
    "タイトル", "タイトル名", "ゲーム名", "作品名", "名称", "題名",
    "title", "titlename", "game title", "gametitle", "game name", "gamename",
    "name", "软件名称", "遊戲名稱", "游戏名称",
)
_TITLE_LINE = re.compile(
    r"^\s*(?:[#;>*\-]\s*)?(?P<key>"
    + "|".join(re.escape(k) for k in _TITLE_KEYS)
    + r")\s*[:：=]\s*(?P<value>.{1,120})$",
    re.IGNORECASE,
)

_CANDIDATE_FILE = re.compile(
    r"(readme|read_me|はじめに|お読み|必読|title|info|説明|说明|manual|ゲーム|"
    r"ver|バージョン|注意|注意書き|startup|config|設定|setting)",
    re.IGNORECASE,
)
_READABLE_EXT = {
    ".txt", ".ini", ".cfg", ".conf", ".nfo", ".md", ".html", ".htm", ".dat",
    ".lst", ".xml", ".json", "",
}

_ENCODINGS = ("utf-8-sig", "utf-8", "cp932", "shift_jis", "gb18030", "big5", "latin-1")


def _read_text(path: Path, limit: int = 96 * 1024) -> str:
    try:
        with path.open("rb") as fh:
            data = fh.read(limit)
    except OSError:
        return ""
    for encoding in _ENCODINGS:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return ""


_UNWANTED_TITLE = re.compile(
    r"(注意|版权|版權|申明|声明|聲明|免責|免责|禁止|转载|轉載|汉化组|漢化組|汉化说明|"
    r"攻略|削除|バックアップ|セーブ|起動|インストール|アンインストール|"
    r"警告|warning|staff|readme|copyright|license|ver\.?\s*\d|更新履歴|変更履歴|"
    r"お読み|はじめに|目次|謝辞|免責事項|利用規約|動作環境|作者|制作|製作|会社|ブランド|"
    r"発売|販売|官网|官方网站|同人サークル)",
    re.IGNORECASE,
)


def mine_titles(folder: Path, max_files: int = 24) -> list[str]:
    """Titles found inside readme/ini files of the game folder."""
    found: list[str] = []
    try:
        entries = sorted(
            (e for e in os.scandir(folder) if e.is_file()),
            key=lambda e: (not _CANDIDATE_FILE.search(e.name), e.name.lower()),
        )
    except OSError:
        return found

    scanned = 0
    for entry in entries:
        name = entry.name
        if scanned >= max_files:
            break
        ext = Path(name).suffix.lower()
        if ext not in _READABLE_EXT:
            continue
        if not _CANDIDATE_FILE.search(name) and ext not in {".ini", ".cfg", ".json"}:
            continue
        scanned += 1
        text = _read_text(Path(entry.path), 48 * 1024)
        if not text:
            continue
        first_lines: list[str] = []
        for line in text.splitlines()[:400]:
            line = line.strip()
            if not line or len(line) > 200:
                continue
            if len(first_lines) < 3:
                first_lines.append(line)
            match = _TITLE_LINE.match(line)
            if match:
                value = match.group("value").strip().strip("\"'`")
                value = re.sub(r"\s{2,}.*$", "", value).strip()
                if 3 <= len(value) <= 100 and not _UNWANTED_TITLE.search(value):
                    found.append(value)
        # Many Japanese readmes open with 【作品名】 as their very first line.
        for line in first_lines[:2]:
            if line.startswith("【") and line.endswith("】") and "】" not in line[1:-1]:
                inner = line[1:-1].strip()
                if 3 <= len(inner) <= 60 and not _UNWANTED_TITLE.search(inner):
                    found.append(inner)
    # de-duplicate, keep order
    seen: set[str] = set()
    unique = []
    for item in found:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


# ---------------------------------------------------------------------------
# engine detection
# ---------------------------------------------------------------------------

_ENGINE_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("KiriKiri", re.compile(r"\.xp3$", re.I), "吉里吉里 / KiriKiri"),
    ("KiriKiri", re.compile(r"^(startup\.tjs|data\.xp3|krkr\.(exe|dll))$", re.I), "吉里吉里 / KiriKiri"),
    ("Siglus", re.compile(r"^(siglusengine\.exe|scene\.pck|siglusengine\.exe)$", re.I), "SiglusEngine"),
    ("BGI", re.compile(r"^(bgi\.exe|.*\.pfs)$", re.I), "BGI / Ethornell"),
    ("NScripter", re.compile(r"^(nscript\.dat|.*\.ns[ac2])$", re.I), "NScripter"),
    ("RenPy", re.compile(r"^(.*\.rpa|renpy)$", re.I), "Ren'Py"),
    ("Unity", re.compile(r"^(unityplayer\.dll|.*_data)$", re.I), "Unity"),
    ("Majiro", re.compile(r"^(majiro\.exe|.*\.pac)$", re.I), "Majiro"),
    ("Artemis", re.compile(r"^(artemis\.exe|.*\.pfs|.*\.pck)$", re.I), "Artemis"),
    ("YURIS", re.compile(r"^.*\.(ypf|ybn)$", re.I), "YU-RIS"),
    ("CMVS", re.compile(r"^.*\.cpz$", re.I), "CMVS"),
    ("LiveMaker", re.compile(r"^(.*\.lac|.*\.lsb)$", re.I), "LiveMaker"),
    ("SystemNNN", re.compile(r"^(systemnnn\.exe|.*\.arc)$", re.I), "SystemNNN / ARC"),
    ("RPGMaker", re.compile(r"^(game\.ini|data\.rxdata|data\.rvdata2?)$", re.I), "RPG Maker"),
]


def detect_engine(folder: Path, max_entries: int = 2500, depth: int = 2) -> str:
    """Guess the game engine from file names in the folder (shallow scan)."""
    names: list[str] = []
    root_depth = len(folder.parts)
    try:
        for current, dirs, files in os.walk(folder):
            if len(Path(current).parts) - root_depth >= depth:
                dirs[:] = []
            names.extend(files)
            names.extend(dirs)
            if len(names) >= max_entries:
                break
    except OSError:
        return ""

    for _key, pattern, label in _ENGINE_RULES:
        for name in names:
            if pattern.match(name):
                return label
    return ""


@dataclass
class ScanResult:
    exe_path: str
    work_dir: str
    candidates: list[tuple[str, str]] = field(default_factory=list)  # (query, source)
    engine: str = ""
    japanese: bool = False
    readme_titles: list[str] = field(default_factory=list)

    @property
    def best_title(self) -> str:
        return self.candidates[0][0] if self.candidates else ""

    @property
    def query_list(self) -> list[str]:
        seen: set[str] = set()
        out = []
        for query, _source in self.candidates:
            key = query.casefold()
            if key and key not in seen:
                seen.add(key)
                out.append(query)
        return out

    def _source_of(self, query: str) -> str:
        key = query.casefold()
        for candidate, source in self.candidates:
            if candidate.casefold() == key:
                return source
        return ""

    def is_strong(self, query: str) -> bool:
        """Clue taken from the exe itself, its folder, or a readme."""
        return self._source_of(query) in {"说明文件", "括号内原标题", "文件夹名", "exe 文件名"}

    def is_weak(self, query: str) -> bool:
        """Clue that only comes from a parent folder name."""
        return self._source_of(query) in {"上级文件夹名", "原始文件夹名"}


def _candidate_dirs(folder: Path, levels: int = 2) -> list[Path]:
    """The exe folder, then its parents (backup/patch folders skipped)."""
    out: list[Path] = []
    current = folder
    for _ in range(levels + 1):
        name = current.name.strip().lower()
        if name and name not in ANCILLARY_DIRS:
            out.append(current)
        parent = current.parent
        if parent == current or parent == Path(parent.anchor):
            break
        current = parent
    return out


def _classify(token: str) -> str:
    if _KANA.search(token):
        return "ja"
    if _CJK.search(token):
        return "zh"
    return "latin"


def _split_scripts(text: str) -> list[str]:
    """Single-script spins of a mixed title.

    VNDB titles are Japanese/romanized, while folders often carry a Chinese
    translation next to the original name ("アマカノ3 甜蜜女友3").  Searching
    each script separately dramatically improves recall.
    """
    tokens = text.split()
    groups: dict[str, list[str]] = {}
    order: list[str] = []
    for token in tokens:
        kind = _classify(token)
        if kind not in groups:
            groups[kind] = []
            order.append(kind)
        groups[kind].append(token)

    out: list[str] = []
    if len(groups) > 1:
        for kind in order:
            value = _SPACES.sub(" ", " ".join(groups[kind])).strip(" .-_")
            if len(value) >= 2 and value.casefold() != text.casefold():
                out.append(value)
    else:
        # One mixed token such as "9-nine-九次九日九重色": split by script runs.
        latin = _SPACES.sub(" ", " ".join(_LATIN_RUN.findall(text))).strip(" .-_")
        cjk = _SPACES.sub(" ", " ".join(_CJK_RUN.findall(text))).strip()
        for value in (latin, cjk):
            if len(value) >= 3 and value.casefold() != text.casefold():
                out.append(value)
    return out


def _title_quality(text: str) -> float:
    """How much a cleaned string looks like a real title (used for ordering)."""
    score = 0.0
    length = len(text)
    if 3 <= length <= 28:
        score += 2.0
    elif length > 45:
        score -= 1.5
    if length <= 2:
        score -= 3.0
    tokens = text.split()
    score -= 0.6 * max(0, len(tokens) - 3)
    digits = sum(ch.isdigit() for ch in text)
    score -= 0.12 * digits
    if looks_japanese(text) or _CJK.search(text):
        score += 0.4
    if _UNWANTED_TITLE.search(text):
        score -= 3.0
    return score


def scan(exe_path: str) -> ScanResult:
    """Collect every naming clue we can find for the given executable."""
    path = Path(exe_path).expanduser()
    work_dir = path.parent
    result = ScanResult(exe_path=str(path), work_dir=str(work_dir))
    result.candidates = []

    # 1) readme / ini titles (most trustworthy textual clue)
    try:
        for directory in _candidate_dirs(work_dir, 1):
            titles = mine_titles(directory)
            if titles:
                result.readme_titles.extend(titles)
                for title in titles[:3]:
                    cleaned = strip_noise(title)
                    if cleaned:
                        result.candidates.append((cleaned, "说明文件"))
                        for spin in _split_scripts(cleaned):
                            result.candidates.append((spin, "说明文件"))
                break
    except OSError:
        pass

    # 1b) CJK text inside brackets is often the original title, e.g.
    #     "天使☆纷扰 RE-BOOT!（天使☆騒々 RE-BOOT！）"
    for directory in _candidate_dirs(work_dir, 1):
        for match in _BRACKETS.finditer(directory.name):
            inner = match.group(0)[1:-1].strip()
            if (
                2 <= len(inner) <= 60
                and not _JUNK_BRACKET.search(inner)
                and not _UNWANTED_TITLE.search(inner)
                and (looks_japanese(inner) or _CJK.search(inner))
            ):
                cleaned = strip_noise(inner)
                if len(cleaned) >= 2:
                    result.candidates.append((cleaned, "括号内原标题"))

    # 2) folder names, closest first
    for directory in _candidate_dirs(work_dir, 2):
        name = directory.name
        if _is_generic_dir(name):
            continue
        cleaned = strip_noise(name)
        if cleaned and len(cleaned) >= 2:
            label = "文件夹名" if directory == work_dir else "上级文件夹名"
            result.candidates.append((cleaned, label))
            for spin in _split_scripts(cleaned):
                result.candidates.append((spin, label))

    # 3) executable name (only when it is not generic)
    stem = path.stem
    if not _is_generic_exe(stem):
        cleaned = strip_noise(stem)
        if cleaned and len(cleaned) >= 2:
            result.candidates.append((cleaned, "exe 文件名"))

    # 4) always keep the raw folder name as a last resort
    raw_folder = strip_noise(work_dir.name)
    if raw_folder and all(q != raw_folder for q, _ in result.candidates):
        result.candidates.append((raw_folder, "原始文件夹名"))

    # De-duplicate, then order by title-likeness (stable: ties keep the
    # closest-folder-first priority established above).
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for query, source in result.candidates:
        key = query.casefold()
        if len(query) < 2 or key in seen:
            continue
        seen.add(key)
        unique.append((query, source))
    indexed = list(enumerate(unique))
    indexed.sort(
        key=lambda pair: (
            -(_title_quality(pair[1][0]) + max(0.0, 0.3 - 0.05 * pair[0])),
            pair[0],
        )
    )
    result.candidates = [item for _idx, item in indexed[:8]]

    try:
        result.engine = detect_engine(work_dir)
    except OSError:
        result.engine = ""

    probe = " ".join([*(q for q, _ in result.candidates), work_dir.name])
    result.japanese = looks_japanese(probe)
    return result


