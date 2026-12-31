"""Annual report data aggregation service (GTK-free, read-only).

Attribution rules (shared by all annual report features):
- Only finished sessions (``ended_at IS NOT NULL``) count.
- A session belongs to the local-time year of its ``started_at``; sessions
  crossing New Year's Eve stay with the year they started in.
- ``games.playtime_offset`` has no date and is never added to annual totals.
- All session sources (local, manual, PotatoVN, ...) count equally.
- Monthly/daily/weekday/time-of-day buckets use local time.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from datetime import date, datetime, timedelta

from .brands import collect_brands
from .db import Library
from .errors import ERR_ANNUAL_REPORT, ERR_ANNUAL_YEAR, GalManagerError
from .models import Game

MIN_YEAR = 1970
MAX_YEAR = 9998
WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
PERIOD_NAMES = ("凌晨", "上午", "下午", "晚上")
TOP_GAMES_LIMIT = 10
TOP_DISTRIBUTION_LIMIT = 10

OVERVIEW_KEYS = (
    "total_seconds",
    "session_count",
    "games_played",
    "active_days",
    "completed_games",
    "added_games",
    "favorite_games",
)

DURATION_BINS: tuple[tuple[str, int, int | None], ...] = (
    ("<30 分钟", 0, 1800),
    ("30-60 分钟", 1800, 3600),
    ("1-2 小时", 3600, 7200),
    ("2-4 小时", 7200, 14400),
    ("≥4 小时", 14400, None),
)

# Kept in sync with galmanager/ui/stats.py TAG_LABELS. Duplicated here so the
# service layer never imports GTK-dependent UI modules.
TAG_LABELS: dict[str, str] = {
    "ADV": "文字冒险 ADV",
    "NVL": "小说式 NVL",
    "Visual Novel": "视觉小说",
    "Kinetic Novel": "动态小说",
    "Romance": "恋爱",
    "Pure Love Story": "纯爱",
    "Comedy": "搞笑",
    "Drama": "剧情",
    "Tragedy": "悲剧",
    "Mystery": "悬疑",
    "Horror": "恐怖",
    "Psychological": "心理",
    "Supernatural": "超自然",
    "Fantasy": "奇幻",
    "Sci-Fi": "科幻",
    "Historical": "历史",
    "School": "校园",
    "High School": "校园生活",
    "Slice of Life": "日常",
    "Male Protagonist": "男性主角",
    "Female Protagonist": "女性主角",
    "Adult Protagonist": "成年主角",
    "High School Student Protagonist": "学生主角",
    "Multiple Endings": "多结局",
    "Branching Plot": "分支剧情",
    "Linear Plot": "线性剧情",
    "Episodic Story": "单元剧",
    "Protagonist's Childhood Friend as a Heroine": "青梅竹马",
    "Under the Same Roof": "同居",
    "Flashback": "回忆",
    "Music": "音乐",
    "Nakige": "泣系",
    "Utsuge": "郁系",
    "Moé": "萌系",
    "Moe": "萌系",
    "Tsundere": "傲娇",
    "Yandere": "病娇",
    "Kuudere": "三无",
    "Deredere": "甜妹",
    "White Haired Heroine": "白毛女主",
    "Twin Tail Heroine": "双马尾",
    "Sister Heroine": "妹妹",
    "Teacher Heroine": "老师",
    "Older Heroine": "年上",
    "Younger Heroine": "年下",
    "Non-human Heroine": "非人类女主",
    "Magical Girl": "魔法少女",
    "Time Travel": "时空旅行",
    "Revenge": "复仇",
    "War": "战争",
    "Idol": "偶像",
    "Chuunibyou": "中二",
    "Short": "短篇",
    "Long": "长篇",
    "Voiced Protagonist": "主角配音",
    "Unlockable Gallery": "回想画廊",
    "Insert Songs": "插入曲",
    "Changeable Font": "可换字体",
}


def _year_error(message: str, *, stage: str, details: dict) -> GalManagerError:
    return GalManagerError(
        ERR_ANNUAL_YEAR,
        message,
        stage=stage,
        details=details,
    )


def _now_timestamp(now=None) -> int:
    """Convert an injected clock value to a Unix timestamp."""
    if now is None:
        return int(time.time())
    if isinstance(now, datetime):
        try:
            return int(now.timestamp())
        except (OverflowError, OSError, ValueError) as exc:
            raise _year_error(
                f"时间参数非法：{now!r}",
                stage="annual_report.now",
                details={"now": str(now)},
            ) from exc
    if isinstance(now, time.struct_time):
        try:
            return int(time.mktime(now))
        except (OverflowError, OSError, ValueError) as exc:
            raise _year_error(
                "时间参数非法",
                stage="annual_report.now",
                details={"now": str(now)},
            ) from exc
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise _year_error(
            f"时间参数非法：{now!r}",
            stage="annual_report.now",
            details={"now": repr(now)},
        )
    try:
        timestamp = int(now)
        if not math.isfinite(float(now)) or timestamp <= 0:
            raise ValueError("timestamp out of range")
        time.localtime(timestamp)
    except (OverflowError, OSError, ValueError) as exc:
        raise _year_error(
            f"时间参数非法：{now!r}",
            stage="annual_report.now",
            details={"now": str(now)},
        ) from exc
    return timestamp


def normalize_year(year, now=None) -> int:
    """Validate and normalise a report year; ``None`` means the local year."""
    if year is None:
        return time.localtime(_now_timestamp(now)).tm_year
    if isinstance(year, bool):
        value: int | None = None
    elif isinstance(year, int):
        value = year
    elif isinstance(year, str):
        text = year.strip()
        value = int(text) if text.isdigit() else None
    else:
        value = None
    if value is None or not (MIN_YEAR <= value <= MAX_YEAR):
        raise _year_error(
            f"年份参数非法：{year!r}（需为 {MIN_YEAR}-{MAX_YEAR} 之间的整数）",
            stage="annual_report.validate_year",
            details={"year": str(year)},
        )
    return value


def _year_bounds(year: int) -> tuple[int, int]:
    try:
        start = int(time.mktime((year, 1, 1, 0, 0, 0, 0, 0, -1)))
        end = int(time.mktime((year + 1, 1, 1, 0, 0, 0, 0, 0, -1)))
        if end <= start:
            raise ValueError("invalid year bounds")
    except (OverflowError, OSError, ValueError) as exc:
        raise _year_error(
            f"年份参数非法：{year}",
            stage="annual_report.validate_year",
            details={"year": year},
        ) from exc
    return start, end


def _load_meta(meta_json) -> dict:
    if isinstance(meta_json, dict):
        return meta_json
    try:
        data = json.loads(meta_json or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _game_title(raw_title, meta: dict) -> str:
    title = str(raw_title or "").strip()
    if not title:
        title = str(meta.get("title") or "").strip()
    return title or "未命名"


def _parse_rating(meta: dict) -> float | None:
    raw = meta.get("rating")
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return round(value, 1)


def _sanitize_meta_tags(meta: dict) -> list[str]:
    """Extract usable tag names: skip spoilers, low ratings and duplicates."""
    names: list[str] = []
    seen: set[str] = set()
    tags = meta.get("tags")
    if not isinstance(tags, list):
        return names
    for tag in tags:
        if not isinstance(tag, dict) or tag.get("spoiler"):
            continue
        name = str(tag.get("name") or "").strip()
        if not name or name in seen:
            continue
        try:
            rating = float(tag.get("rating") or 0)
        except (TypeError, ValueError):
            rating = 0.0
        if rating < 2.0:
            continue
        seen.add(name)
        names.append(name)
    return names


def _date_string(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(int(ts)))


def _local_year(ts: int) -> int | None:
    if ts <= 0:
        return None
    try:
        return int(time.localtime(int(ts)).tm_year)
    except (OverflowError, OSError, ValueError):
        return None


def _collect_available_years(library: Library, now_ts: int) -> list[int]:
    sources = library.annual_year_sources() or {}
    years = {time.localtime(now_ts).tm_year}
    for key in ("session_starts", "completed_ats", "added_ats"):
        for raw in sources.get(key) or []:
            try:
                timestamp = int(raw)
            except (TypeError, ValueError):
                continue
            year = _local_year(timestamp)
            if year is not None:
                years.add(year)
    return sorted(years, reverse=True)


def available_years(library: Library, now=None) -> list[int]:
    """Available report years (newest first), always including the current year."""
    now_ts = _now_timestamp(now)
    try:
        return _collect_available_years(library, now_ts)
    except sqlite3.Error as exc:
        raise GalManagerError(
            ERR_ANNUAL_REPORT,
            f"年度报告可用年份读取失败：{exc}",
            stage="annual_report.available_years",
            details={},
        ) from exc


def _duration_bin_label(index: int) -> dict:
    label, min_seconds, max_seconds = DURATION_BINS[index]
    return {
        "label": label,
        "min_seconds": min_seconds,
        "max_seconds": max_seconds,
        "count": 0,
        "seconds": 0,
    }


def _empty_bests() -> dict:
    return {
        "longest_session": None,
        "longest_game": None,
        "most_sessions_game": None,
        "highest_rated_game": None,
        "earliest_session": None,
        "latest_session": None,
    }


def _session_entry(game_id: int, title: str, seconds: int, started_at: int) -> dict:
    return {
        "game_id": int(game_id),
        "title": title,
        "seconds": int(seconds),
        "started_at": int(started_at),
        "date": _date_string(started_at),
    }


def build_annual_report(library: Library, year=None, now=None) -> dict:
    """Build the full multi-dimensional annual report for ``year``."""
    now_ts = _now_timestamp(now)
    chosen = normalize_year(year, now_ts)
    start_ts, end_ts = _year_bounds(chosen)
    try:
        sessions = library.annual_sessions(start_ts, end_ts)
        raw_games = library.annual_games()
        available = _collect_available_years(library, now_ts)
    except sqlite3.Error as exc:
        raise GalManagerError(
            ERR_ANNUAL_REPORT,
            f"年度报告数据查询失败：{exc}",
            stage="annual_report.build",
            details={"year": chosen},
        ) from exc

    try:
        first_day = date(chosen, 1, 1)
    except ValueError as exc:
        raise _year_error(
            f"年份参数非法：{chosen}",
            stage="annual_report.validate_year",
            details={"year": chosen},
        ) from exc
    daily: dict[str, int] = {}
    cursor = first_day
    while cursor.year == chosen:
        daily[cursor.isoformat()] = 0
        cursor += timedelta(days=1)

    monthly = [
        {"month": month, "seconds": 0, "sessions": 0} for month in range(1, 13)
    ]
    weekday_seconds = [0] * 7
    period_seconds = {name: 0 for name in PERIOD_NAMES}
    distribution = [_duration_bin_label(index) for index in range(len(DURATION_BINS))]

    per_game: dict[int, dict[str, int]] = {}
    session_count = 0
    total_seconds = 0
    best_session: dict | None = None
    earliest: dict | None = None
    latest: dict | None = None

    for row in sessions:
        started_at = int(row.get("started_at") or 0)
        if started_at <= 0:
            continue
        try:
            local = time.localtime(started_at)
        except (OverflowError, OSError, ValueError):
            continue
        if local.tm_year != chosen:
            continue
        duration = max(0, int(row.get("duration") or 0))
        game_id = int(row.get("game_id") or 0)
        session_count += 1
        total_seconds += duration
        month_item = monthly[local.tm_mon - 1]
        month_item["seconds"] += duration
        month_item["sessions"] += 1
        day_key = time.strftime("%Y-%m-%d", local)
        if day_key in daily:
            daily[day_key] += duration
        weekday_seconds[local.tm_wday] += duration
        hour = local.tm_hour
        if hour < 6:
            period = "凌晨"
        elif hour < 12:
            period = "上午"
        elif hour < 18:
            period = "下午"
        else:
            period = "晚上"
        period_seconds[period] += duration
        aggregate = per_game.setdefault(game_id, {"seconds": 0, "sessions": 0})
        aggregate["seconds"] += duration
        aggregate["sessions"] += 1
        for index, (_, min_seconds, max_seconds) in enumerate(DURATION_BINS):
            if duration >= min_seconds and (
                max_seconds is None or duration < max_seconds
            ):
                distribution[index]["count"] += 1
                distribution[index]["seconds"] += duration
                break
        if (
            best_session is None
            or duration > best_session["seconds"]
            or (
                duration == best_session["seconds"]
                and started_at < best_session["started_at"]
            )
        ):
            best_session = {
                "game_id": game_id,
                "seconds": duration,
                "started_at": started_at,
            }
        if earliest is None or started_at < earliest["started_at"]:
            earliest = {
                "game_id": game_id,
                "seconds": duration,
                "started_at": started_at,
            }
        if latest is None or started_at > latest["started_at"]:
            latest = {
                "game_id": game_id,
                "seconds": duration,
                "started_at": started_at,
            }

    active_days = sum(1 for seconds in daily.values() if seconds > 0)

    records: dict[int, dict] = {}
    for row in raw_games:
        game_id = int(row.get("id") or 0)
        meta = _load_meta(row.get("meta_json"))
        records[game_id] = {
            "id": game_id,
            "title": _game_title(row.get("title"), meta),
            "cover_path": str(row.get("cover_path") or ""),
            "meta_json": str(row.get("meta_json") or "{}"),
            "meta": meta,
            "favorite": bool(row.get("favorite")),
            "completed": bool(row.get("completed")),
            "completed_at": int(row.get("completed_at") or 0),
            "added_at": int(row.get("added_at") or 0),
            "rating": _parse_rating(meta),
            "tags": _sanitize_meta_tags(meta),
        }

    def record_for(game_id: int) -> dict:
        record = records.get(game_id)
        if record is not None:
            return record
        return {
            "id": game_id,
            "title": "未命名",
            "cover_path": "",
            "meta_json": "{}",
            "meta": {},
            "favorite": False,
            "completed": False,
            "completed_at": 0,
            "added_at": 0,
            "rating": None,
            "tags": [],
        }

    played_games = [
        Game(
            id=game_id,
            title=record_for(game_id)["title"],
            exe_path="",
            cover_path=record_for(game_id)["cover_path"],
            meta_json=record_for(game_id)["meta_json"],
        )
        for game_id in per_game
    ]
    brand_groups = collect_brands(played_games)
    brand_name_by_game: dict[int, str] = {}
    brands: list[dict] = []
    for brand in brand_groups:
        for game in brand.games:
            brand_name_by_game.setdefault(game.id, brand.name)
        brand_seconds = sum(
            per_game.get(game.id, {}).get("seconds", 0) for game in brand.games
        )
        brands.append(
            {
                "name": brand.name,
                "seconds": int(brand_seconds),
                "games": len(brand.games),
            }
        )
    brands.sort(
        key=lambda item: (
            -item["seconds"],
            -item["games"],
            item["name"].casefold(),
        )
    )
    brands = brands[:TOP_DISTRIBUTION_LIMIT]

    tag_weights: dict[str, int] = {}
    tag_counts: dict[str, int] = {}
    for game_id, aggregate in per_game.items():
        record = record_for(game_id)
        for name in record["tags"]:
            tag_weights[name] = (
                tag_weights.get(name, 0) + aggregate["seconds"] + 1800
            )
            tag_counts[name] = tag_counts.get(name, 0) + 1
    tags = [
        {
            "name": name,
            "label": TAG_LABELS.get(name, name),
            "seconds": int(weight),
            "games": int(tag_counts.get(name, 0)),
        }
        for name, weight in tag_weights.items()
    ]
    tags.sort(
        key=lambda item: (
            -item["seconds"],
            -item["games"],
            item["label"].casefold(),
            item["name"].casefold(),
        )
    )
    tags = tags[:TOP_DISTRIBUTION_LIMIT]

    top_items: list[dict] = []
    for game_id, aggregate in per_game.items():
        record = record_for(game_id)
        brand_name = brand_name_by_game.get(game_id) or "未知品牌"
        top_items.append(
            {
                "game_id": int(game_id),
                "title": record["title"],
                "seconds": int(aggregate["seconds"]),
                "sessions": int(aggregate["sessions"]),
                "cover_path": record["cover_path"],
                "rating": record["rating"],
                "brand": brand_name,
            }
        )
    top_items.sort(
        key=lambda item: (
            -item["seconds"],
            item["title"].casefold(),
            item["game_id"],
        )
    )
    top_games = top_items[:TOP_GAMES_LIMIT]

    completed_list: list[dict] = []
    completed_games = 0
    added_games = 0
    for record in records.values():
        if record["added_at"] > 0 and _local_year(record["added_at"]) == chosen:
            added_games += 1
        if (
            record["completed"]
            and record["completed_at"] > 0
            and _local_year(record["completed_at"]) == chosen
        ):
            completed_games += 1
            completed_list.append(
                {
                    "game_id": record["id"],
                    "title": record["title"],
                    "completed_at": record["completed_at"],
                    "date": _date_string(record["completed_at"]),
                }
            )
    completed_list.sort(
        key=lambda item: (
            -item["completed_at"],
            item["title"].casefold(),
            item["game_id"],
        )
    )

    favorite_games = sum(
        1 for game_id in per_game if record_for(game_id)["favorite"]
    )

    bests = _empty_bests()
    if best_session is not None:
        record = record_for(best_session["game_id"])
        bests["longest_session"] = _session_entry(
            best_session["game_id"],
            record["title"],
            best_session["seconds"],
            best_session["started_at"],
        )
    if top_items:
        longest = top_items[0]
        bests["longest_game"] = {
            "game_id": longest["game_id"],
            "title": longest["title"],
            "seconds": longest["seconds"],
            "sessions": longest["sessions"],
        }
        by_sessions = sorted(
            top_items,
            key=lambda item: (
                -item["sessions"],
                -item["seconds"],
                item["title"].casefold(),
                item["game_id"],
            ),
        )
        most = by_sessions[0]
        bests["most_sessions_game"] = {
            "game_id": most["game_id"],
            "title": most["title"],
            "sessions": most["sessions"],
            "seconds": most["seconds"],
        }
        rated = [item for item in top_items if item["rating"] is not None]
        if rated:
            rated.sort(
                key=lambda item: (
                    -item["rating"],
                    -item["seconds"],
                    item["title"].casefold(),
                    item["game_id"],
                )
            )
            best_rated = rated[0]
            bests["highest_rated_game"] = {
                "game_id": best_rated["game_id"],
                "title": best_rated["title"],
                "rating": best_rated["rating"],
                "seconds": best_rated["seconds"],
            }
    if earliest is not None:
        record = record_for(earliest["game_id"])
        bests["earliest_session"] = _session_entry(
            earliest["game_id"],
            record["title"],
            earliest["seconds"],
            earliest["started_at"],
        )
    if latest is not None:
        record = record_for(latest["game_id"])
        bests["latest_session"] = _session_entry(
            latest["game_id"],
            record["title"],
            latest["seconds"],
            latest["started_at"],
        )

    if session_count:
        top_weekday = WEEKDAY_NAMES[
            max(range(7), key=lambda index: weekday_seconds[index])
        ]
        top_month = (
            max(
                range(12),
                key=lambda index: (
                    monthly[index]["seconds"],
                    monthly[index]["sessions"],
                ),
            )
            + 1
        )
    else:
        top_weekday = "—"
        top_month = 0
    top_period = "—"
    if session_count and any(period_seconds.values()):
        top_period = max(PERIOD_NAMES, key=lambda name: period_seconds[name])

    report = {
        "year": chosen,
        "available_years": available,
        "generated_at": now_ts,
        "overview": {
            "total_seconds": total_seconds,
            "session_count": session_count,
            "games_played": len(per_game),
            "active_days": active_days,
            "completed_games": completed_games,
            "added_games": added_games,
            "favorite_games": favorite_games,
        },
        "monthly": monthly,
        "daily": daily,
        "weekday_seconds": weekday_seconds,
        "weekday_names": list(WEEKDAY_NAMES),
        "top_weekday": top_weekday,
        "period_seconds": period_seconds,
        "top_period": top_period,
        "top_month": top_month,
        "top_games": top_games,
        "completed_list": completed_list,
        "bests": bests,
        "brands": brands,
        "tags": tags,
        "duration_distribution": distribution,
    }
    report["ai_profile"] = build_ai_profile(report)
    return report


def _int_value(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _rating_value(value):
    if value is None:
        return None
    try:
        rating = float(value)
    except (TypeError, ValueError):
        return None
    return rating if math.isfinite(rating) else None


def _pick_fields(item, keys: tuple[str, ...]) -> dict | None:
    if not isinstance(item, dict):
        return None
    return {key: item[key] for key in keys if key in item}


def build_ai_profile(report: dict) -> dict:
    """Build the minimal whitelisted profile allowed to leave the device.

    Only aggregated stats and public game metadata are kept. Local paths
    (including cover_path), notes, launch arguments, env, and secrets are
    never copied even if present in ``report``.
    """
    report = report if isinstance(report, dict) else {}
    overview_in = report.get("overview")
    overview_in = overview_in if isinstance(overview_in, dict) else {}
    overview = {
        key: _int_value(overview_in.get(key), 0) for key in OVERVIEW_KEYS
    }

    monthly: list[dict] = []
    for item in report.get("monthly") or []:
        if not isinstance(item, dict):
            continue
        monthly.append(
            {
                "month": _int_value(item.get("month")),
                "seconds": _int_value(item.get("seconds")),
                "sessions": _int_value(item.get("sessions")),
            }
        )
    weekday_seconds = [
        _int_value(value) for value in (report.get("weekday_seconds") or [])
    ]
    weekday_names = [
        str(name) for name in (report.get("weekday_names") or [])
    ]
    period_in = report.get("period_seconds")
    period_in = period_in if isinstance(period_in, dict) else {}
    period_seconds = {
        name: _int_value(period_in.get(name)) for name in PERIOD_NAMES
    }

    top_games: list[dict] = []
    for item in report.get("top_games") or []:
        picked = _pick_fields(
            item,
            (
                "game_id",
                "title",
                "seconds",
                "sessions",
                "rating",
                "brand",
            ),
        )
        if picked is None:
            continue
        picked["rating"] = _rating_value(picked.get("rating"))
        top_games.append(picked)

    completed_list: list[dict] = []
    for item in report.get("completed_list") or []:
        picked = _pick_fields(
            item, ("game_id", "title", "completed_at", "date")
        )
        if picked is not None:
            completed_list.append(picked)

    bests_in = report.get("bests")
    bests_in = bests_in if isinstance(bests_in, dict) else {}
    best_keys = {
        "longest_session": ("game_id", "title", "seconds", "started_at", "date"),
        "longest_game": ("game_id", "title", "seconds", "sessions"),
        "most_sessions_game": ("game_id", "title", "sessions", "seconds"),
        "highest_rated_game": ("game_id", "title", "rating", "seconds"),
        "earliest_session": (
            "game_id",
            "title",
            "seconds",
            "started_at",
            "date",
        ),
        "latest_session": (
            "game_id",
            "title",
            "seconds",
            "started_at",
            "date",
        ),
    }
    bests: dict[str, dict | None] = {}
    for key, allowed in best_keys.items():
        picked = _pick_fields(bests_in.get(key), allowed)
        if picked is not None and "rating" in picked:
            picked["rating"] = _rating_value(picked.get("rating"))
        bests[key] = picked

    brands: list[dict] = []
    for item in report.get("brands") or []:
        picked = _pick_fields(item, ("name", "seconds", "games"))
        if picked is not None:
            brands.append(picked)
    tags: list[dict] = []
    for item in report.get("tags") or []:
        picked = _pick_fields(item, ("name", "label", "seconds", "games"))
        if picked is not None:
            tags.append(picked)
    distribution: list[dict] = []
    for item in report.get("duration_distribution") or []:
        picked = _pick_fields(
            item,
            ("label", "min_seconds", "max_seconds", "count", "seconds"),
        )
        if picked is not None:
            distribution.append(picked)

    return {
        "year": _int_value(report.get("year")),
        "overview": overview,
        "monthly": monthly,
        "weekday_seconds": weekday_seconds,
        "weekday_names": weekday_names,
        "top_weekday": str(report.get("top_weekday") or ""),
        "period_seconds": period_seconds,
        "top_period": str(report.get("top_period") or ""),
        "top_month": _int_value(report.get("top_month")),
        "top_games": top_games,
        "completed_list": completed_list,
        "bests": bests,
        "brands": brands,
        "tags": tags,
        "duration_distribution": distribution,
    }
