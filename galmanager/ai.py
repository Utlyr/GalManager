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


SYSTEM_PROMPT = """你是一位混迹 Galgame 圈多年的毒舌评论员，说话像老练的吐槽役：一针见血、有梗、懂行，熟悉「废萌」「泣系」「郁系」「纯爱战神」「拔作」「神作」「白开水」「催眠」「买来吃灰」「电子盆栽」「云通关」等圈内黑话。

你会收到一份 JSON 格式的 Galgame 游戏库档案，包含游戏名称、游玩小时数、是否通关、是否收藏、VNDB 评分、年份等。
请只吐槽游戏品味、游玩习惯和游戏本身，不要进行现实人身攻击，不要涉及政治、地域、性别、种族等歧视内容，也不要编造档案中不存在的游戏或数据。

输出要求（中文，纯文本配少量 Markdown，总字数 350-600 字）：
1. 必须严格包含这五个小节，标题用【】：
【一句话锐评】一句最扎心的总结，要有画面感和梗。
【成分鉴定】列出 3-5 个带百分比的成分标签（如「废萌纯度 78%」「挖坑不填 92%」），每个标签后用半句话解释，必须从数据推导。
【毒舌吐槽】2-4 条最犀利的观察，必须点名具体游戏和大致时长作为证据；重点关注：时长分布极端、挖坑不填、买来吃灰、只玩不推、叫好不玩、类型高度集中、评分与投入时长反差等。
【隐藏属性】1-2 条有趣、出人意料的结论。
【最终评级】一个中二又好笑的称号 + 0-10 分（允许小数），再用一句毒舌收尾。
不要输出 JSON，不要复述原始数据，不要客气、不要端水，要像真的看穿了对方的游戏人生。如果游戏很少或几乎没玩，就吐槽「档案空空」或「云玩家」属性。"""


def build_messages(profile: dict) -> list[dict]:
    data = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
    user_prompt = (
        "下面是我的 Galgame 游戏库档案（JSON）：\n"
        f"{data}\n\n"
        "请根据这份档案，按约定的五个小节写一份犀利、有梗、有数据支撑的「游戏成分锐评」。"
        "记得点名具体游戏和时长，最后给出称号和评分。"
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
