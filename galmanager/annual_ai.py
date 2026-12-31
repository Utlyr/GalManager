"""AI annual summary service (GTK-free).

Reuses the same OpenAI-compatible settings as the AI roast feature
(``ai_base_url`` / ``ai_model`` / ``ai_api_key``) and delegates the actual
HTTP request to :mod:`galmanager.ai` without modifying that module.

Privacy boundary: only the whitelisted annual profile produced by
:func:`build_annual_profile` ever reaches the prompt. Local paths, notes,
launch arguments, environment variables, tokens and API keys are stripped.
"""

from __future__ import annotations

import hashlib
import json
import math
import time

from . import ai
from .annual_report import build_ai_profile
from .config import Settings
from .errors import (
    ERR_ANNUAL_AI_CONFIG,
    ERR_ANNUAL_AI_DATA,
    ERR_ANNUAL_AI_REQUEST,
    GalManagerError,
)

AI_BASE_URL_KEY = "ai_base_url"
AI_MODEL_KEY = "ai_model"
AI_API_KEY_KEY = "ai_api_key"
CACHE_SETTINGS_KEY = "annual_ai_summaries"
ANNUAL_PROMPT_VERSION = 1

# Keys that must never survive profile sanitisation, even if a caller passes a
# hand-crafted or poisoned report.
FORBIDDEN_PROFILE_KEYS = frozenset(
    {
        "exe_path",
        "work_dir",
        "notes",
        "args",
        "env_json",
        "env",
        "meta_json",
        "cover_path",
        "ai_api_key",
        "api_key",
        "vndb_token",
        "token",
        "password",
    }
)

SYSTEM_PROMPT = """你是一位细腻、克制又富有文采的 Galgame 年度记录撰稿人。请根据用户提供的年度游玩数据档案（JSON），写一篇属于这一年的中文年度总结。

写作要求：
- 全文使用中文，语言有画面感和节奏感，可分小节或段落，结构清晰；不要输出 JSON，不要复述原始数据表。
- 句句有据：提到的每一个数字、游戏名、品牌、标签、月份、时长和日期都必须来自档案中的字段；禁止编造档案中不存在的游戏、数据、经历或剧情。
- 可以基于数据做适度联想和抒情，但不得夸大或虚构事实；数据为空或很少时，如实写成轻松、克制的小结，不要硬编内容。
- 如果档案包含 top_games、brands、tags、bests、completed_list、duration_distribution，可自然融入行文，但不要机械罗列全部数字。
- 不要编造用户未提供的现实信息，不要提及任何本地路径、程序参数、备注或密钥。
- 可使用少量 Markdown 加粗和【】小标题，不要 emoji、颜文字或虚构的引用。

建议按以下五个小节展开（标题用【】，顺序不变，可灵活调整篇幅）：
【年度剪影】用一段有画面感的文字概括这一年的游玩状态，点出最有代表性的数据。
【时光刻度】围绕总时长、游玩次数、活跃天数、最活跃的月份/星期/时段与月度分布展开。
【偏爱与足迹】结合 Top 游戏、品牌、标签与单次时长分布，写出这一年的口味画像。
【高光与遗憾】引用年度之最与通关列表中的具体游戏和日期，写出亮点或未竟之处。
【致新的一年】用温和而有文采的收束寄语结束，不虚构具体计划。

全文约 500-900 字，语气真诚、有文采、有数据依据。"""


def _error(
    code: str,
    message: str,
    *,
    stage: str,
    details: dict | None = None,
) -> GalManagerError:
    return GalManagerError(code, message, stage=stage, details=details or {})


def _redact(text: str, secret: str) -> str:
    result = str(text or "")
    if secret:
        result = result.replace(secret, "***")
    return result


def _timestamp(now=None) -> int:
    if now is None:
        return int(time.time())
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        if math.isfinite(float(now)) and now > 0:
            return int(now)
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"时间参数非法：{now!r}",
            stage="annual_ai.timestamp",
        )
    try:
        value = int(now.timestamp())
    except (AttributeError, OverflowError, OSError, ValueError) as exc:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"时间参数非法：{now!r}",
            stage="annual_ai.timestamp",
        ) from exc
    if value <= 0:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"时间参数非法：{now!r}",
            stage="annual_ai.timestamp",
        )
    return value


def _normalize_year_key(year) -> str:
    if isinstance(year, bool):
        value = None
    elif isinstance(year, int):
        value = year
    elif isinstance(year, str) and year.strip().isdigit():
        value = int(year.strip())
    else:
        value = None
    if value is None or not (1970 <= value <= 9998):
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"年度总结年份参数非法：{year!r}",
            stage="annual_ai.year",
            details={"year": str(year)},
        )
    return str(value)


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------


def read_ai_config(settings: Settings) -> tuple[str, str, str]:
    """Read the shared AI settings without validating or touching the network."""
    base_url = str(settings.get(AI_BASE_URL_KEY) or "").strip()
    model = str(settings.get(AI_MODEL_KEY) or "").strip()
    api_key = str(settings.get(AI_API_KEY_KEY) or "").strip()
    return base_url, model, api_key


def missing_ai_config_fields(settings: Settings) -> list[str]:
    base_url, model, api_key = read_ai_config(settings)
    missing: list[str] = []
    if not base_url:
        missing.append("接口地址")
    if not model:
        missing.append("模型名称")
    if not api_key:
        missing.append("API Key")
    return missing


def is_ai_configured(settings: Settings) -> bool:
    return not missing_ai_config_fields(settings)


def validate_ai_config(
    base_url,
    model,
    api_key,
    *,
    stage: str = "annual_ai.config",
) -> tuple[str, str, str]:
    base_url = str(base_url or "").strip()
    model = str(model or "").strip()
    api_key = str(api_key or "").strip()
    missing: list[str] = []
    if not base_url:
        missing.append("接口地址")
    if not model:
        missing.append("模型名称")
    if not api_key:
        missing.append("API Key")
    if missing:
        raise _error(
            ERR_ANNUAL_AI_CONFIG,
            f"AI 年度总结未配置：缺少 {'、'.join(missing)}，请先在设置中配置 AI 接口",
            stage=stage,
            details={"missing": missing},
        )
    return base_url, model, api_key


def require_ai_config(settings: Settings) -> tuple[str, str, str]:
    base_url, model, api_key = read_ai_config(settings)
    return validate_ai_config(base_url, model, api_key)


# ---------------------------------------------------------------------------
# Profile and prompt builders
# ---------------------------------------------------------------------------


def _strip_forbidden(value, *, secret: str = ""):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            name = str(key)
            if name.lower() in FORBIDDEN_PROFILE_KEYS:
                continue
            cleaned[name] = _strip_forbidden(item, secret=secret)
        return cleaned
    if isinstance(value, list):
        return [_strip_forbidden(item, secret=secret) for item in value]
    if isinstance(value, str):
        return _redact(value, secret) if secret else value
    return value


def build_annual_profile(report: dict) -> dict:
    """Return the minimal whitelisted annual profile allowed to leave the device."""
    if not isinstance(report, dict):
        report = {}
    try:
        profile = build_ai_profile(report)
    except Exception as exc:  # defensive: never leak a raw exception to callers
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"AI 年度总结输入数据构造失败：{exc}",
            stage="annual_ai.build_profile",
        ) from exc
    if not isinstance(profile, dict):
        raise _error(
            ERR_ANNUAL_AI_DATA,
            "AI 年度总结输入数据构造失败：档案格式异常",
            stage="annual_ai.build_profile",
        )
    return _strip_forbidden(profile)


def build_annual_messages(profile: dict, year) -> list[dict]:
    """Build Chinese prompts with a rendered, sanitised annual profile."""
    safe_profile = build_annual_profile(profile)
    year_text = str(safe_profile.get("year") or year or "")
    data = json.dumps(safe_profile, ensure_ascii=False, separators=(",", ":"))
    user_prompt = (
        f"下面是我 {year_text} 年的 Galgame 年度游玩数据档案（JSON）：\n"
        f"{data}\n\n"
        "请严格基于以上档案撰写中文年度总结，按约定小节展开；"
        "每个数字和游戏名都要能在档案中找到依据，档案没有的内容不要编造。"
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


def build_summary_signature(profile: dict) -> str:
    """Stable short signature of the sanitised profile for cache staleness."""
    try:
        safe_profile = build_annual_profile(profile)
        raw = json.dumps(
            safe_profile,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except GalManagerError:
        raise
    except Exception as exc:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"AI 年度总结数据签名计算失败：{exc}",
            stage="annual_ai.signature",
        ) from exc
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def generate_summary(
    report: dict,
    base_url: str,
    model: str,
    api_key: str,
    chat_fn=None,
    timeout: int = 75,
) -> str:
    """Generate the annual summary text via an injectable chat boundary."""
    base_url, model, api_key = validate_ai_config(
        base_url,
        model,
        api_key,
        stage="annual_ai.config",
    )
    if not isinstance(report, dict):
        raise _error(
            ERR_ANNUAL_AI_DATA,
            "AI 年度总结输入数据格式无效",
            stage="annual_ai.generate_summary",
        )
    profile = build_annual_profile(report)
    try:
        profile = _strip_forbidden(profile, secret=api_key)
    except Exception as exc:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"AI 年度总结输入数据构造失败：{_redact(str(exc), api_key)}",
            stage="annual_ai.generate_summary",
        ) from exc
    year = profile.get("year") or time.localtime().tm_year
    messages = build_annual_messages(profile, year)
    if api_key:
        messages = [
            {
                "role": str(item.get("role") or "user"),
                "content": _redact(str(item.get("content") or ""), api_key),
            }
            for item in messages
        ]

    caller = chat_fn if chat_fn is not None else ai.chat_completion
    try:
        response = caller(
            base_url,
            model,
            api_key,
            messages,
            timeout=timeout,
        )
    except GalManagerError:
        raise
    except ai.AIError as exc:
        detail = _redact(str(exc), api_key) or "AI 接口调用失败"
        raise _error(
            ERR_ANNUAL_AI_REQUEST,
            f"AI 年度总结生成失败：{detail}",
            stage="annual_ai.generate_summary",
            details={"year": year},
        ) from exc
    except TimeoutError as exc:
        raise _error(
            ERR_ANNUAL_AI_REQUEST,
            "AI 年度总结生成失败：AI 接口响应超时，请稍后再试",
            stage="annual_ai.generate_summary",
            details={"year": year},
        ) from exc
    except OSError as exc:
        raise _error(
            ERR_ANNUAL_AI_REQUEST,
            f"AI 年度总结生成失败：无法连接 AI 接口（{_redact(str(exc), api_key)}）",
            stage="annual_ai.generate_summary",
            details={"year": year},
        ) from exc
    except Exception as exc:
        detail = _redact(str(exc), api_key)
        raise _error(
            ERR_ANNUAL_AI_REQUEST,
            f"AI 年度总结生成失败：{detail or type(exc).__name__}",
            stage="annual_ai.generate_summary",
            details={"year": year},
        ) from exc

    if not isinstance(response, str):
        raise _error(
            ERR_ANNUAL_AI_REQUEST,
            "AI 年度总结生成失败：AI 接口响应格式异常（内容不是文本）",
            stage="annual_ai.generate_summary",
            details={"year": year},
        )
    text = response.strip()
    if not text:
        raise _error(
            ERR_ANNUAL_AI_REQUEST,
            "AI 年度总结生成失败：AI 返回了空内容，请更换模型或稍后再试",
            stage="annual_ai.generate_summary",
            details={"year": year},
        )
    return text


# ---------------------------------------------------------------------------
# Cache helpers (persisted in settings["annual_ai_summaries"])
# ---------------------------------------------------------------------------


def _cache_map(settings: Settings) -> dict:
    try:
        raw = settings.get(CACHE_SETTINGS_KEY)
    except Exception as exc:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"AI 年度总结缓存读取失败：{exc}",
            stage="annual_ai.cache.read",
        ) from exc
    if not isinstance(raw, dict):
        return {}
    return dict(raw)


def _normalize_cache_entry(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    text = entry.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    model = entry.get("model")
    signature = entry.get("signature")
    try:
        ts = int(entry.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    try:
        prompt_version = int(entry.get("prompt_version") or 0)
    except (TypeError, ValueError):
        prompt_version = 0
    return {
        "text": text.strip(),
        "model": str(model or ""),
        "ts": max(0, ts),
        "signature": str(signature or ""),
        "prompt_version": max(0, prompt_version),
    }


def read_cached_summary(settings: Settings, year) -> dict | None:
    """Read a cached summary for ``year``; corrupted entries return ``None``."""
    key = _normalize_year_key(year)
    data = _cache_map(settings)
    entry = data.get(key)
    if entry is None:
        return None
    return _normalize_cache_entry(entry)


def save_cached_summary(
    settings: Settings,
    year,
    text: str,
    model: str,
    signature: str,
    *,
    ts=None,
    prompt_version: int | None = None,
) -> dict:
    """Persist (or overwrite) the cache entry for ``year`` without other keys."""
    key = _normalize_year_key(year)
    clean_text = str(text or "").strip()
    if not clean_text:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            "AI 年度总结内容为空，无法写入缓存",
            stage="annual_ai.cache.write",
            details={"year": key},
        )
    entry = {
        "text": clean_text,
        "model": str(model or "").strip(),
        "ts": _timestamp(ts),
        "signature": str(signature or ""),
        "prompt_version": (
            ANNUAL_PROMPT_VERSION
            if prompt_version is None
            else max(0, int(prompt_version))
        ),
    }
    data = _cache_map(settings)
    data[key] = entry
    try:
        settings.set(CACHE_SETTINGS_KEY, data)
    except Exception as exc:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"AI 年度总结缓存保存失败：{exc}",
            stage="annual_ai.cache.write",
            details={"year": key},
        ) from exc
    return dict(entry)


def clear_cached_summary(settings: Settings, year) -> bool:
    """Remove one year's cached summary, keeping other years intact."""
    key = _normalize_year_key(year)
    data = _cache_map(settings)
    if key not in data:
        return False
    del data[key]
    try:
        settings.set(CACHE_SETTINGS_KEY, data)
    except Exception as exc:
        raise _error(
            ERR_ANNUAL_AI_DATA,
            f"AI 年度总结缓存清除失败：{exc}",
            stage="annual_ai.cache.clear",
            details={"year": key},
        ) from exc
    return True


def is_cached_summary_stale(entry: dict | None, profile: dict) -> bool:
    if not isinstance(entry, dict):
        return True
    signature = str(entry.get("signature") or "")
    if not signature:
        return True
    return signature != build_summary_signature(profile)


def generate_summary_for_settings(
    settings: Settings,
    report: dict,
    *,
    chat_fn=None,
    timeout: int = 75,
    regenerate: bool = True,
    now=None,
) -> dict:
    """High-level helper: read AI settings, generate and persist the summary.

    With ``regenerate=False`` an existing cache entry for the report year is
    returned unchanged without calling the AI endpoint.
    """
    base_url, model, api_key = require_ai_config(settings)
    profile = build_annual_profile(report)
    year = profile.get("year") or time.localtime().tm_year
    if not regenerate:
        cached = read_cached_summary(settings, year)
        if cached is not None:
            return cached
    text = generate_summary(
        report,
        base_url,
        model,
        api_key,
        chat_fn=chat_fn,
        timeout=timeout,
    )
    signature = build_summary_signature(profile)
    return save_cached_summary(
        settings,
        year,
        text,
        model,
        signature,
        ts=_timestamp(now),
        prompt_version=ANNUAL_PROMPT_VERSION,
    )
