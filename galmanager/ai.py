"""OpenAI-compatible "AI roast" client for the playtime statistics page.

Only the public library data the user sees (game titles, playtime and a few
flags) is sent to the endpoint the user configured. Executable paths, notes
and other local details never leave the machine.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html import escape

from . import __version__

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
USER_AGENT = f"GalManager/{__version__}"


class AIError(Exception):
    pass


def chat_completions_url(base_url: str) -> str:
    """Normalise a user-entered base URL into a full chat/completions URL.

    Accepts ``https://host/v1``, ``https://host``, ``https://host/api/v1`` or an
    already complete ``.../chat/completions`` endpoint.
    """
    base = (base_url or "").strip()
    if not base:
        raise AIError("未配置 AI 接口地址")
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AIError("AI 接口地址必须是 http:// 或 https:// 开头的完整网址")
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        return urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, path, parsed.query, "")
        )
    if not path:
        path = "/v1/chat/completions"
    else:
        path = f"{path}/chat/completions"
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, parsed.query, "")
    )


def build_profile(games, stats: dict | None = None) -> dict:
    """Build a compact, privacy-conscious JSON profile for the roast prompt."""
    stats = stats or {}
    rows: list[dict] = []
    total_seconds = 0
    for game in games:
        meta = game.meta
        seconds = max(0, int(game.played_seconds or 0))
        total_seconds += seconds
        rating = meta.get("rating")
        try:
            rating_value = round(float(rating), 1) if rating else None
        except (TypeError, ValueError):
            rating_value = None
        released = str(meta.get("released") or "")
        year = released[:4] if released[:4].isdigit() else None
        tags: list[str] = []
        for tag in meta.get("tags") or []:
            if not isinstance(tag, dict) or tag.get("spoiler"):
                continue
            name = str(tag.get("name") or "").strip()
            try:
                tag_rating = float(tag.get("rating") or 0)
            except (TypeError, ValueError):
                tag_rating = 0.0
            if name and tag_rating >= 2.0 and name not in tags:
                tags.append(name)
            if len(tags) >= 4:
                break
        rows.append(
            {
                "title": game.display_title,
                "hours": round(seconds / 3600.0, 1),
                "completed": bool(game.completed),
                "favorite": bool(game.favorite),
                "vndb_rating": rating_value,
                "year": year,
                "tags": tags or None,
            }
        )
    rows.sort(key=lambda row: (row["hours"], row["title"]), reverse=True)
    played = [row for row in rows if row["hours"] > 0]
    completed = sum(1 for row in rows if row["completed"])
    favorites = sum(1 for row in rows if row["favorite"])
    profile = {
        "summary": {
            "total_games": len(rows),
            "played_games": len(played),
            "completed_games": completed,
            "favorite_games": favorites,
            "total_hours": round(total_seconds / 3600.0, 1),
            "sessions": int(stats.get("sessions") or 0),
        },
        "games": rows,
    }
    return profile


def profile_signature(profile: dict) -> str:
    raw = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


PROMPT_VERSION = 2

SYSTEM_PROMPT = """你是一位以刻薄、精准、不留情面著称的 Galgame 毒舌审判官。你的任务不是陪聊，而是根据一份 JSON 游戏库档案，把对方的游戏品味、消费习惯和游玩数据扒个底朝天，写出一份让人破防又无法反驳的起诉书。

写作准则：
- 火力全开：措辞严厉、直接、带刺，允许阴阳怪气和残酷类比；拒绝客套、圆滑、安慰和「虽然但是」式找补。
- 句句有据：每条吐槽都必须锚定档案里的具体游戏名、游玩小时数、通关/收藏状态或汇总数字；不能空泛骂人，也不能编造不存在的游戏或数据。
- 重点打击：买来吃灰、喜加一不碰、挖坑不填、只玩不推、云通关、端水式通关、类型高度单一、只收藏不玩、评分与投入严重错位、玩得最多却是最催眠/最烂的一部、通关一堆却收藏为零等。
- 识破数据矛盾：主动检查汇总数字之间的异常，例如总时长与 sessions 的比例离谱、已游玩数远小于总数、通关数与收藏数极端失衡；发现后必须直接点破并嘲讽。
- 档案很少或几乎没玩，就直接判「云玩家 / 电子盆栽管理员」，不要硬夸，也不要给鼓励分。
- 禁止使用「也许」「可能」「有点」「不妨」「其实也不错」「已经很棒了」这类含糊或安慰的词；不要输出免责声明、改进建议清单或「总的来说」。
- 只针对游戏品味、游戏消费和游玩数据开火；不进行现实人身攻击，不涉及政治、地域、性别、种族、性取向等歧视内容，不使用低俗辱骂。
- 中文输出，短句为主，刀刀见血；可少量使用 Markdown 加粗，但不要 emoji，不要颜文字。

输出必须严格包含以下五个小节，标题用【】，顺序不变：
【死刑判词】用一句最狠、最有记忆点的总结给对方定性，要有比喻或画面感，像宣判一样不留退路。
【成分鉴定】给出 3-5 个带百分比的成分标签（例如「废萌成瘾 87%」「电子盆栽收藏家 94%」「云玩家伪装度 76%」），每个标签后跟一句刻薄的解释，百分比必须由数据推导。
【罪状清算】列出 3-5 条最扎心的罪状，每条必须以具体游戏名和时长/状态作证据，语气像在法庭上宣读起诉书，毫不留情；其中至少两条要直指最痛的数据矛盾。
【扎心真相】1-2 条对方可能不愿承认、但数据已经暴露的结论，要戳穿自我认知。
【终审判决】先给一个带羞辱感又好笑的称号（例如「电子盆栽守墓人」「Galgame 仓管员」「自我感动型纯爱战神」），再按严格标准打 0-10 分（保留一位小数），并用一句毒舌收尾。评分标准：0-3 云玩家/吃灰仓管，3-5 品味单一/自我感动，5-6.5 平庸却自命不凡，6.5-8 有点东西但毛病明显，8-9 罕见硬核，9 分以上几乎不存在；严禁放水或给安慰分。

全文控制在 400-650 字，不要输出 JSON，不要复述原始数据表，不要解释你的评分标准。"""


def build_messages(profile: dict) -> list[dict]:
    data = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
    user_prompt = (
        "下面是我的 Galgame 游戏库档案（JSON）：\n"
        f"{data}\n\n"
        "请把这份档案当成起诉书，按约定的五个小节写一份严厉、刻薄、有梗、句句有数据支撑的「游戏成分锐评」。"
        "注意检查汇总数字之间的矛盾（例如总时长与游玩次数、已游玩与总数、通关与收藏），"
        "点名具体游戏和时长，不要心软，不要找补，把最扎心的结论放在最前面。"
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


def chat_completion(
    base_url: str,
    model: str,
    api_key: str,
    messages: list[dict],
    timeout: int = 75,
) -> str:
    base_url = (base_url or "").strip()
    model = (model or "").strip()
    api_key = (api_key or "").strip()
    if not base_url:
        raise AIError("请先配置 AI 接口地址")
    if not model:
        raise AIError("请先配置 AI 模型名称")
    if not api_key:
        raise AIError("请先配置 AI API Key")

    url = chat_completions_url(base_url)
    payload = {"model": model, "messages": messages, "stream": False}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            text = exc.read().decode("utf-8", "replace")
            try:
                data = json.loads(text)
            except ValueError:
                data = None
            if isinstance(data, dict):
                error = data.get("error")
                if isinstance(error, dict):
                    detail = str(error.get("message") or "")
                elif error:
                    detail = str(error)
                if not detail:
                    detail = str(data.get("message") or data.get("detail") or "")
            if not detail:
                detail = text[:300]
        except Exception:  # pragma: no cover - defensive
            detail = ""
        raise AIError(f"AI 接口返回 {exc.code}：{detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise AIError(f"无法连接 AI 接口：{exc.reason}") from exc
    except TimeoutError as exc:
        raise AIError("AI 接口响应超时，请稍后再试") from exc
    except OSError as exc:
        raise AIError(f"无法连接 AI 接口：{exc}") from exc

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise AIError("AI 接口返回的不是有效 JSON，请检查接口地址是否正确") from exc
    try:
        message = data["choices"][0]["message"]
        if not isinstance(message, dict):
            raise TypeError("message is not an object")
    except (KeyError, IndexError, TypeError) as exc:
        detail = ""
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or "")
            elif error:
                detail = str(error)
        raise AIError(f"AI 接口响应格式异常{('：' + detail) if detail else ''}") from exc

    content = message.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                parts.append(part)
        content = "".join(parts)
    text = str(content or "").strip()
    if not text:
        text = str(message.get("reasoning_content") or "").strip()
    if not text:
        raise AIError("AI 返回了空内容，请更换模型或稍后再试")
    return text


def roast_profile(
    profile: dict,
    base_url: str,
    model: str,
    api_key: str,
    timeout: int = 75,
) -> str:
    return chat_completion(
        base_url, model, api_key, build_messages(profile), timeout=timeout
    )


def markdown_to_pango(text: str) -> str:
    """Render a small safe subset of Markdown as Pango markup.

    Everything is HTML-escaped first, so model output cannot inject markup.
    """
    lines = (text or "").replace("\r\n", "\n").strip().splitlines()
    out: list[str] = []
    for raw in lines:
        line = raw.rstrip()
        if re.fullmatch(r"\s*[-*_]{3,}\s*", line):
            continue
        if line.strip().startswith("```"):
            continue
        line = escape(line)
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            line = heading.group(2)
            line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
            out.append(f'<span weight="bold" size="large">{line}</span>')
            continue
        # Bare 【标题】 lines get a little extra emphasis too.
        line = re.sub(r"^(\s*)[-*]\s+", r"\1• ", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        line = re.sub(r"(?<!\*)\*(?!\*)([^*\n]+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", line)
        line = re.sub(r"`([^`\n]+)`", r"<tt>\1</tt>", line)
        line = re.sub(
            r"(【[^】\n]+】)",
            r'<span foreground="#e85d8a" weight="bold">\1</span>',
            line,
        )
        out.append(line)
    return "\n".join(out)
