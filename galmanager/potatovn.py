"""Read PotatoVN's LiteDB data file and import its play history.

PotatoVN stores every game as a LiteDB document containing a ``PlayedTime``
map of ``YYYY/M/D -> minutes`` plus ``LastPlayTime`` (ms timestamp). We use
that daily breakdown as imported sessions (source ``potatovn``) while leaving
the rest of GalManager's playtime accounting untouched.
"""

from __future__ import annotations

import collections
import re
import struct
import time
from pathlib import Path

from . import matcher
from .models import Game

PAGE_SIZE = 8192
_DATE_RE = re.compile(r"^\s*(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})\s*$")


class PotatoVNError(Exception):
    pass


# ---------------------------------------------------------------------------
# LiteDB / BSON subset reader
# ---------------------------------------------------------------------------
def _read_cstring(data: bytes, pos: int) -> tuple[str, int]:
    end = data.index(0, pos)
    return data[pos:end].decode("utf-8", "replace"), end + 1


def _parse_doc(data: bytes, pos: int, depth: int = 0):
    if depth > 24:
        raise ValueError("document nesting too deep")
    total = struct.unpack_from("<i", data, pos)[0]
    if total <= 0 or pos + total > len(data):
        raise ValueError("invalid document length")
    end = pos + total
    pos += 4
    out: collections.OrderedDict = collections.OrderedDict()
    while pos < end - 1:
        typ = data[pos]
        pos += 1
        name, pos = _read_cstring(data, pos)
        value, pos = _parse_value(data, pos, typ, depth + 1)
        out[name] = value
    return out, end


def _parse_value(data: bytes, pos: int, typ: int, depth: int = 0):
    if typ == 0x01:
        return struct.unpack_from("<d", data, pos)[0], pos + 8
    if typ == 0x02:
        length = struct.unpack_from("<i", data, pos)[0]
        pos += 4
        return data[pos : pos + length - 1].decode("utf-8", "replace"), pos + length
    if typ == 0x03:
        return _parse_doc(data, pos, depth)
    if typ == 0x04:
        doc, nxt = _parse_doc(data, pos, depth)
        return [doc[key] for key in sorted(doc, key=lambda item: int(item))], nxt
    if typ == 0x05:
        length = struct.unpack_from("<i", data, pos)[0]
        return ("bin", data[pos + 4], data[pos + 5 : pos + 5 + length].hex()), pos + 5 + length
    if typ == 0x06:
        return None, pos
    if typ == 0x07:
        return data[pos : pos + 12].hex(), pos + 12
    if typ == 0x08:
        return bool(data[pos]), pos + 1
    if typ == 0x09:
        return struct.unpack_from("<q", data, pos)[0], pos + 8
    if typ == 0x0A:
        return None, pos
    if typ == 0x0B:
        _, pos = _read_cstring(data, pos)
        _, pos = _read_cstring(data, pos)
        return "regex", pos
    if typ == 0x0C:
        length = struct.unpack_from("<i", data, pos)[0]
        return ("dbptr", data[pos + 4 : pos + 4 + length].hex()), pos + 4 + length
    if typ in (0x0D, 0x0E):
        length = struct.unpack_from("<i", data, pos)[0]
        return data[pos + 4 : pos + 4 + length - 1].decode("utf-8", "replace"), pos + 4 + length
    if typ == 0x0F:
        total = struct.unpack_from("<i", data, pos)[0]
        return ("code_w_s", data[pos : pos + total].hex()), pos + total
    if typ == 0x10:
        return struct.unpack_from("<i", data, pos)[0], pos + 4
    if typ == 0x11:
        return struct.unpack_from("<Q", data, pos)[0], pos + 8
    if typ == 0x12:
        return struct.unpack_from("<q", data, pos)[0], pos + 8
    if typ == 0x13:
        return ("dec128", data[pos : pos + 16].hex()), pos + 16
    if typ in (0xFF, 0x7F):
        return None, pos
    raise ValueError(f"unknown BSON type {typ:#x} at {pos}")


def _iter_documents(data: bytes):
    page_count = len(data) // PAGE_SIZE
    pages: dict[int, dict] = {}
    for page_index in range(page_count):
        off = page_index * PAGE_SIZE
        if data[off + 4] != 4:
            continue
        highest = data[off + 30]
        slots: dict[int, tuple] = {}
        for idx in range(highest + 1):
            len_addr = PAGE_SIZE - (idx + 1) * 4
            length = struct.unpack_from("<H", data, off + len_addr)[0]
            posv = struct.unpack_from("<H", data, off + len_addr + 2)[0]
            if posv and length:
                seg = data[off + posv : off + posv + length]
                if len(seg) < 6:
                    continue
                ext = seg[0]
                next_page, next_idx = struct.unpack_from("<IB", seg, 1)
                slots[idx] = (ext, next_page, next_idx, seg[6:])
        pages[page_index] = slots

    for slots in pages.values():
        for idx, (ext, next_page, next_idx, buf) in list(slots.items()):
            if ext != 0:
                continue
            chunks = [buf]
            cp, ci = next_page, next_idx
            seen = set()
            while cp != 0xFFFFFFFF and cp in pages and (cp, ci) not in seen:
                seen.add((cp, ci))
                slot = pages[cp].get(ci)
                if not slot:
                    break
                _, np2, ni2, buf2 = slot
                chunks.append(buf2)
                cp, ci = np2, ni2
            try:
                doc, _ = _parse_doc(b"".join(chunks), 0)
            except Exception:
                continue
            yield doc


def _unwrap(field):
    if isinstance(field, dict):
        return field.get("Value")
    return field


def _parse_ids(ids) -> dict[str, str]:
    out = {"vndb": "", "bgm": "", "ymgal": "", "steam": "", "hikarinagi": ""}
    if not isinstance(ids, list):
        return out
    if len(ids) > 0 and ids[0]:
        out["vndb"] = str(ids[0])
    if len(ids) > 1 and ids[1]:
        out["bgm"] = str(ids[1])
    if len(ids) > 5 and ids[5]:
        out["ymgal"] = str(ids[5])
    for entry in ids:
        if isinstance(entry, str) and ":" in entry:
            for part in entry.split(","):
                if ":" not in part:
                    continue
                key, value = part.split(":", 1)
                if key in out and value and value != "null":
                    out[key] = value
    return out


def parse_pvn_database(path: str | Path) -> list[dict]:
    """Parse a PotatoVN ``pvn_data.db`` file into game records."""
    file_path = Path(path).expanduser()
    try:
        data = file_path.read_bytes()
    except OSError as exc:
        raise PotatoVNError(f"无法读取数据库文件：{exc}") from exc
    if len(data) < PAGE_SIZE or b"This is a LiteDB file" not in data[:256]:
        raise PotatoVNError("这不是有效的 PotatoVN 数据库（pvn_data.db / LiteDB）")

    records: list[dict] = []
    for doc in _iter_documents(data):
        if "PlayedTime" not in doc:
            continue
        played_raw = doc.get("PlayedTime") or {}
        if not isinstance(played_raw, dict):
            played_raw = {}
        played_time: dict[str, int] = {}
        for key, value in played_raw.items():
            try:
                minutes = int(round(float(value)))
            except (TypeError, ValueError):
                continue
            if isinstance(key, str) and minutes > 0:
                played_time[key] = played_time.get(key, 0) + minutes
        names = []
        for field_name in ("Name", "CnName", "OriginalName", "ChineseName"):
            value = _unwrap(doc.get(field_name))
            if isinstance(value, str) and value.strip() and value.strip() not in names:
                names.append(value.strip())
        name = names[0] if names else ""
        if not name:
            continue
        last_play_ms = doc.get("LastPlayTime") or 0
        add_time_ms = doc.get("AddTime") or 0
        try:
            last_play_ms = int(last_play_ms)
        except (TypeError, ValueError):
            last_play_ms = 0
        try:
            add_time_ms = int(add_time_ms)
        except (TypeError, ValueError):
            add_time_ms = 0
        try:
            play_count = int(doc.get("PlayCount") or 0)
        except (TypeError, ValueError):
            play_count = 0
        records.append(
            {
                "name": name,
                "names": names,
                "developer": _unwrap(doc.get("Developer")) or "",
                "ids": _parse_ids(doc.get("Ids")),
                "played_time": played_time,
                "played_minutes": sum(played_time.values()),
                "play_count": play_count,
                "last_play_ms": last_play_ms if last_play_ms > 0 else 0,
                "add_time_ms": add_time_ms if add_time_ms > 0 else 0,
            }
        )
    return records


# ---------------------------------------------------------------------------
# matching + importing
# ---------------------------------------------------------------------------
def _normalize_vn_id(value) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("v"):
        text = text[1:]
    return text if text.isdigit() else ""


def _game_variants(game: Game) -> set[str]:
    meta = game.meta
    raw: list[str] = []
    for value in (
        game.title,
        game.display_title,
        game.alt_title,
        meta.get("title"),
        meta.get("alttitle"),
    ):
        if isinstance(value, str) and value.strip():
            raw.append(value)
    for entry in meta.get("titles") or []:
        if isinstance(entry, dict):
            for key in ("title", "latin"):
                value = entry.get(key)
                if isinstance(value, str) and value.strip():
                    raw.append(value)
    for alias in meta.get("aliases") or []:
        if isinstance(alias, str) and alias.strip():
            raw.append(alias)
    exe = (game.exe_path or "").replace("\\", "/")
    if exe:
        path = Path(exe)
        if path.stem:
            raw.append(path.stem)
        if path.parent and path.parent.name:
            raw.append(path.parent.name)
    variants: set[str] = set()
    for value in raw:
        norm = matcher.normalize(value)
        if norm:
            variants.add(norm)
    return variants


def match_records_to_games(
    games: list[Game], records: list[dict]
) -> tuple[dict[int, list[dict]], list[dict]]:
    """Map PVN records onto existing GalManager games.

    Returns ``(matches, skipped)`` where matches maps ``game.id`` to a list of
    PVN records (multiple PVN entries can belong to one local game, e.g.
    different editions of Summer Pockets). Records without an existing game
    are never imported; they are returned in ``skipped``.
    """
    game_map = {game.id: game for game in games}
    variants = {game.id: _game_variants(game) for game in games}
    by_vndb: dict[str, list[int]] = {}
    for game in games:
        vn_id = _normalize_vn_id(game.vndb_id)
        if vn_id:
            by_vndb.setdefault(vn_id, []).append(game.id)

    matches: dict[int, list[dict]] = collections.defaultdict(list)
    skipped: list[dict] = []

    for record in records:
        if int(record.get("played_minutes") or 0) <= 0:
            continue
        record_norm_names = []
        for name in record.get("names") or [record.get("name") or ""]:
            norm = matcher.normalize(str(name))
            if norm and norm not in record_norm_names:
                record_norm_names.append(norm)
        scores: dict[int, float] = {}
        reasons: dict[int, str] = {}

        vn_id = _normalize_vn_id((record.get("ids") or {}).get("vndb"))
        if vn_id and vn_id in by_vndb:
            for gid in by_vndb[vn_id]:
                scores[gid] = 100.0
                reasons[gid] = "vndb"

        for gid, game_variants in variants.items():
            best = scores.get(gid, 0.0)
            reason = reasons.get(gid, "")
            for norm_name in record_norm_names:
                if norm_name in game_variants and best < 90.0:
                    best = 90.0
                    reason = "title"
                if len(norm_name) < 4:
                    continue
                for variant in game_variants:
                    if len(variant) < 4:
                        continue
                    if norm_name in variant or variant in norm_name:
                        ratio = min(len(norm_name), len(variant)) / max(
                            len(norm_name), len(variant)
                        )
                        if ratio >= 0.5:
                            score = 60.0 + 30.0 * ratio
                            if score > best:
                                best = score
                                reason = "title-contains"
            if best > 0:
                scores[gid] = best
                reasons[gid] = reason

        if not scores:
            skipped.append(record)
            continue
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        top_score = ranked[0][1]
        tied = [gid for gid, score in ranked if abs(score - top_score) < 1e-6]
        if len(tied) > 1:
            # Ambiguous title match: do not guess.
            skipped.append(record)
            continue
        chosen = tied[0]
        if chosen not in game_map:
            skipped.append(record)
            continue
        record = dict(record)
        record["matched_reason"] = reasons.get(chosen, "")
        matches[chosen].append(record)
    return dict(matches), skipped


def _parse_day(date_text: str) -> int | None:
    match = _DATE_RE.match(date_text or "")
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return int(time.mktime((year, month, day, 12, 0, 0, 0, 0, -1)))
    except (OverflowError, ValueError):
        return None


def daily_sessions_for(records: list[dict]) -> tuple[list[tuple[int, int]], int, int]:
    """Combine PVN daily totals into ``(sessions, last_played_ts, play_count)``."""
    days: dict[int, int] = {}
    last_played = 0
    play_count = 0
    for record in records:
        for date_text, minutes in (record.get("played_time") or {}).items():
            timestamp = _parse_day(str(date_text))
            if timestamp is None:
                continue
            try:
                value = int(round(float(minutes)))
            except (TypeError, ValueError):
                continue
            if value > 0:
                days[timestamp] = days.get(timestamp, 0) + value * 60
        ms = int(record.get("last_play_ms") or 0)
        if ms > 100_000_000_000:  # milliseconds since epoch
            seconds = ms // 1000
        elif ms > 946_684_800:  # already seconds
            seconds = ms
        else:
            seconds = 0
        if seconds > 946_684_800:
            last_played = max(last_played, seconds)
        try:
            play_count += max(0, int(record.get("play_count") or 0))
        except (TypeError, ValueError):
            pass
    sessions = sorted(days.items())
    return sessions, last_played, play_count


def import_pvn_records(library, records: list[dict]) -> dict:
    """Import parsed PotatoVN records into an existing GalManager library."""
    games = library.list_games()
    matches, skipped = match_records_to_games(games, records)
    matched_with_data = {
        gid: recs
        for gid, recs in matches.items()
        if any(int(rec.get("played_minutes") or 0) > 0 for rec in recs)
    }
    summary = {
        "updated_games": 0,
        "imported_sessions": 0,
        "imported_seconds": 0,
        "delta_seconds": 0,
        "skipped": [
            {
                "name": rec.get("name") or "",
                "minutes": int(rec.get("played_minutes") or 0),
            }
            for rec in skipped
        ],
        "games": [],
        "backup": "",
    }
    if not matched_with_data:
        return summary
    backup_path = library.backup("library-before-potatovn")
    summary["backup"] = str(backup_path)
    game_by_id = {game.id: game for game in games}
    for game_id, recs in matched_with_data.items():
        sessions, last_played, _play_count = daily_sessions_for(recs)
        if not sessions:
            continue
        result = library.replace_external_sessions(
            game_id, sessions, source="potatovn", last_played=last_played
        )
        if not result:
            continue
        summary["updated_games"] += 1
        summary["imported_sessions"] += int(result.get("inserted") or 0)
        summary["imported_seconds"] += int(result.get("imported_seconds") or 0)
        summary["delta_seconds"] += int(result.get("delta_seconds") or 0)
        game = game_by_id.get(game_id)
        summary["games"].append(
            {
                "id": game_id,
                "title": game.display_title if game else str(game_id),
                "sessions": int(result.get("inserted") or 0),
                "seconds": int(result.get("imported_seconds") or 0),
                "delta_seconds": int(result.get("delta_seconds") or 0),
            }
        )
    return summary


def import_from_potatovn(library, db_path: str | Path) -> dict:
    records = parse_pvn_database(db_path)
    if not records:
        raise PotatoVNError("数据库里没有找到 PotatoVN 游戏记录")
    return import_pvn_records(library, records)
