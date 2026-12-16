"""YMGalgame (月幕Galgame, https://www.ymgal.games) open API client.

The public archive API is used to add character profiles (names, portraits,
introductions, CV and basic profile data) to games.  Requests are serialized,
rate limited and cached on disk, following the API usage guidelines.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__
from .config import ymgal_cache_dir
from .matcher import normalize, similarity

API_ROOT = "https://www.ymgal.games"
SITE_URL = "https://www.ymgal.games"
CLIENT_ID = "ymgal"
CLIENT_SECRET = "luna0327"
USER_AGENT = f"GalManager/{__version__} (+https://www.ymgal.games)"

#: How long cached character data stays fresh before a background refresh.
GAME_CHARACTERS_TTL = 7 * 24 * 3600
NOT_FOUND_TTL = 24 * 3600
ERROR_RETRY_TTL = 10 * 60
TOKEN_MARGIN = 60
MAX_CHARACTERS = 40
MIN_MATCH_SCORE = 0.82

_EXTRA_MARKER = re.compile(
    r"(mini[\s\-_]*after|fandisk|fan[\s\-_]*disc|append|sequel|after\s*story|"
    r"外伝|外传|番外|体験版|体验版|\btrial\b|\bfd\b)",
    re.IGNORECASE,
)


class YmgalError(Exception):
    """Raised when the YMGalgame API cannot fulfil a request."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------

class YmgalClient:
    def __init__(
        self,
        cache_ttl: int = GAME_CHARACTERS_TTL,
        min_interval: float = 0.35,
        cache_dir: Path | str | None = None,
    ) -> None:
        self.cache_ttl = cache_ttl
        self.min_interval = min_interval
        self.cache_dir = Path(cache_dir) if cache_dir is not None else ymgal_cache_dir()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._api_dir = self.cache_dir / "api"
        self._api_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._last_request = 0.0
        self._token = ""
        self._token_expires = 0.0
        self._load_token()

    # -- token ----------------------------------------------------------
    def _token_path(self) -> Path:
        return self.cache_dir / "token.json"

    def _load_token(self) -> None:
        try:
            data = json.loads(self._token_path().read_text("utf-8"))
            token = str(data.get("access_token") or "")
            expires = float(data.get("expires_at") or 0)
            if token and expires > time.time() + TOKEN_MARGIN:
                self._token = token
                self._token_expires = expires
        except (OSError, ValueError, TypeError):
            pass

    def _save_token(self, token: str, expires_at: float) -> None:
        self._token = token
        self._token_expires = expires_at
        try:
            tmp = self._token_path().with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"access_token": token, "expires_at": expires_at}),
                "utf-8",
            )
            os.replace(tmp, self._token_path())
        except OSError:
            pass

    def _invalidate_token(self) -> None:
        self._token = ""
        self._token_expires = 0.0
        try:
            self._token_path().unlink()
        except OSError:
            pass

    def _get_token(self, force: bool = False) -> str:
        with self._lock:
            if not force and self._token and self._token_expires > time.time() + TOKEN_MARGIN:
                return self._token
            params = urllib.parse.urlencode(
                {
                    "grant_type": "client_credentials",
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "scope": "public",
                }
            )
            request = urllib.request.Request(
                f"{API_ROOT}/oauth/token?{params}",
                headers={"Accept": "application/json;charset=utf-8", "User-Agent": USER_AGENT},
            )
            self._throttle_locked()
            try:
                with urllib.request.urlopen(request, timeout=25) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raise YmgalError(f"月幕认证失败（HTTP {exc.code}）") from exc
            except urllib.error.URLError as exc:
                raise YmgalError(f"无法连接月幕 Galgame：{exc.reason}") from exc
            except TimeoutError as exc:
                raise YmgalError("连接月幕 Galgame 超时") from exc
            except ValueError as exc:
                raise YmgalError("月幕认证返回了无法解析的数据") from exc
            token = str(payload.get("access_token") or "")
            if not token:
                detail = payload.get("error_description") or payload.get("error") or "未返回 access_token"
                raise YmgalError(f"月幕认证失败：{detail}")
            try:
                expires_in = int(payload.get("expires_in") or 3599)
            except (TypeError, ValueError):
                expires_in = 3599
            self._save_token(token, time.time() + max(60, expires_in))
            return token

    # -- transport ------------------------------------------------------
    def _throttle_locked(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _cache_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self._api_dir / f"{digest}.json"

    def _cache_read(self, key: str, ttl: int) -> dict | None:
        path = self._cache_path(key)
        try:
            if time.time() - path.stat().st_mtime > ttl:
                return None
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _cache_write(self, key: str, payload: dict) -> None:
        path = self._cache_path(key)
        try:
            tmp = path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass

    def _request(self, path: str, params: dict) -> dict:
        query = urllib.parse.urlencode(params)
        url = f"{API_ROOT}{path}?{query}" if query else f"{API_ROOT}{path}"
        last_error: Exception | None = None
        for attempt in range(3):
            token = self._get_token(force=attempt > 0 and isinstance(last_error, _Unauthorized))
            request = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json;charset=utf-8",
                    "Authorization": f"Bearer {token}",
                    "version": "1",
                    "User-Agent": USER_AGENT,
                },
            )
            with self._lock:
                self._throttle_locked()
                try:
                    with urllib.request.urlopen(request, timeout=25) as response:
                        raw = response.read().decode("utf-8")
                    return json.loads(raw)
                except urllib.error.HTTPError as exc:
                    detail = ""
                    try:
                        detail = exc.read().decode("utf-8", "replace")[:200]
                    except Exception:
                        pass
                    if exc.code == 401:
                        self._invalidate_token()
                        last_error = _Unauthorized()
                        continue
                    if exc.code == 429:
                        last_error = YmgalError("月幕 API 请求过于频繁，请稍后再试", 429)
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise YmgalError(
                        f"月幕 API 返回 {exc.code}: {detail or exc.reason}", exc.code
                    ) from exc
                except urllib.error.URLError as exc:
                    raise YmgalError(f"无法连接月幕 Galgame：{exc.reason}") from exc
                except TimeoutError as exc:
                    raise YmgalError("连接月幕 Galgame 超时") from exc
                except ValueError as exc:
                    raise YmgalError("月幕 API 返回了无法解析的数据") from exc
        if isinstance(last_error, _Unauthorized):
            raise YmgalError("月幕 API 认证失败", 401)
        if isinstance(last_error, YmgalError):
            raise last_error
        raise YmgalError("月幕 API 请求失败")

    def _get_data(self, path: str, params: dict, ttl: int, force: bool = False):
        key = path + "?" + urllib.parse.urlencode(sorted(params.items()))
        if not force:
            cached = self._cache_read(key, ttl)
            if cached is not None:
                return cached.get("data")
        payload = self._request(path, params)
        if not isinstance(payload, dict):
            raise YmgalError("月幕 API 返回了意外的数据格式")
        if not payload.get("success"):
            code = payload.get("code")
            message = payload.get("msg") or f"月幕 API 错误（{code}）"
            raise YmgalError(str(message), code if isinstance(code, int) else None)
        self._cache_write(key, payload)
        return payload.get("data")

    # -- API endpoints --------------------------------------------------
    def search(self, query: str, limit: int = 10, force: bool = False) -> list[dict]:
        query = " ".join((query or "").split())
        if not query:
            return []
        params = {
            "mode": "list",
            "keyword": query[:90],
            "pageNum": 1,
            "pageSize": max(1, min(20, int(limit))),
        }
        try:
            data = self._get_data(
                "/open/archive/search-game", params, self.cache_ttl, force
            )
        except YmgalError as exc:
            if exc.code == 614:
                return []
            raise
        result = (data or {}).get("result") if isinstance(data, dict) else []
        return [item for item in (result or []) if isinstance(item, dict)]

    def game_detail(self, gid: str | int, force: bool = False) -> dict:
        data = self._get_data(
            "/open/archive", {"gid": str(gid)}, self.cache_ttl * 2, force
        )
        return data if isinstance(data, dict) else {}

    def character_detail(self, cid: str | int, force: bool = False) -> dict:
        data = self._get_data(
            "/open/archive", {"cid": str(cid)}, self.cache_ttl * 4, force
        )
        if not isinstance(data, dict):
            return {}
        character = data.get("character")
        return character if isinstance(character, dict) else {}

    def organization_detail(self, org_id: str | int, force: bool = False) -> dict:
        data = self._get_data(
            "/open/archive", {"orgId": str(org_id)}, self.cache_ttl * 4, force
        )
        if not isinstance(data, dict):
            return {}
        organization = data.get("org")
        return organization if isinstance(organization, dict) else {}


class _Unauthorized(Exception):
    pass


# ---------------------------------------------------------------------------
# matching
# ---------------------------------------------------------------------------

def game_title_variants(game) -> list[str]:
    """Every title / alias we know for a local game, most useful first."""
    meta = game.meta if hasattr(game, "meta") else {}
    raw: list[str] = []
    title = getattr(game, "title", "") or ""
    if title:
        raw.append(title)
    if isinstance(meta, dict):
        for key in ("title", "alttitle"):
            value = meta.get(key)
            if isinstance(value, str):
                raw.append(value)
        for entry in meta.get("titles") or []:
            if isinstance(entry, dict):
                for key in ("title", "latin"):
                    value = entry.get(key)
                    if isinstance(value, str):
                        raw.append(value)
        for alias in meta.get("aliases") or []:
            if isinstance(alias, str):
                raw.append(alias)
    out: list[str] = []
    seen: set[str] = set()
    for value in raw:
        cleaned = " ".join(value.split())
        normalized = normalize(cleaned)
        if not cleaned or not normalized or normalized in seen:
            continue
        seen.add(normalized)
        out.append(cleaned)
    return out


def result_titles(result: dict) -> list[str]:
    titles: list[str] = []
    for key in ("chineseName", "name"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            titles.append(value.strip())
    return titles


def score_result(game_titles: list[str], result: dict, release_year: str = "") -> float:
    """Score a YMGAL search result against the local game's titles."""
    normalized_queries = [(title, normalize(title)) for title in game_titles]
    best = 0.0
    for variant in result_titles(result):
        norm_variant = normalize(variant)
        if not norm_variant:
            continue
        for raw_query, norm_query in normalized_queries:
            if not norm_query:
                continue
            score = similarity(norm_query, norm_variant)
            if _EXTRA_MARKER.search(variant) and not _EXTRA_MARKER.search(raw_query):
                score = max(0.0, score - 0.08)
            # A short numeric / edition tail means a sequel or variant, not the
            # same entry ("近月少女的礼仪" vs "近月少女的礼仪2").
            if norm_variant.startswith(norm_query):
                tail = norm_variant[len(norm_query):]
                if tail and len(tail) <= 3 and re.fullmatch(r"[0-9ivx+\-.]+", tail):
                    score = max(0.0, score - 0.06)
            elif norm_query.startswith(norm_variant):
                # The YMGal entry is a shorter base title while the local game
                # has a numeric/edition suffix ("白色相簿2" vs "白色相簿").
                tail = norm_query[len(norm_variant):]
                if tail and len(tail) <= 3 and re.fullmatch(r"[0-9ivx+\-.]+", tail):
                    score = max(0.0, score - 0.12)
            if score > best:
                best = score
    year = str(result.get("releaseDate") or "")[:4]
    if release_year and year.isdigit() and year == release_year:
        best = min(1.0, best + 0.03)
    return best


def rank_results(game, results: list[dict], release_year: str = "") -> list[dict]:
    """Attach a score to each result, sorted best-first; dedupes by gid."""
    titles = game_title_variants(game)
    if not release_year:
        meta = game.meta if hasattr(game, "meta") else {}
        released = meta.get("released") if isinstance(meta, dict) else ""
        release_year = str(released or "")[:4] if str(released or "")[:4].isdigit() else ""
    deduped: dict[str, dict] = {}
    for item in results:
        gid = str(item.get("id") or item.get("gid") or "").strip()
        if not gid or gid == "0":
            continue
        if gid not in deduped:
            deduped[gid] = item
    ranked: list[dict] = []
    for gid, item in deduped.items():
        ranked.append(
            {
                "gid": gid,
                "result": item,
                "score": score_result(titles, item, release_year),
            }
        )
    ranked.sort(
        key=lambda entry: (
            entry["score"],
            1
            if release_year
            and str(entry["result"].get("releaseDate") or "").startswith(release_year)
            else 0,
        ),
        reverse=True,
    )
    return ranked


def find_ymgal_gid(client: YmgalClient, game, max_queries: int = 5) -> tuple[str, list[dict]]:
    """Find the best matching YMGAL game id for a local game."""
    queries = game_title_variants(game)[:max_queries]
    results: list[dict] = []
    ranked: list[dict] = []
    for query in queries:
        fresh = client.search(query, limit=10)
        results.extend(fresh)
        ranked = rank_results(game, results)
        if ranked and ranked[0]["score"] >= 0.97:
            break
        if ranked and ranked[0]["score"] >= 0.90:
            # Good enough; avoid extra requests when the first title already
            # matched closely (API guidelines ask us to keep calls sparse).
            break
    if ranked and ranked[0]["score"] >= MIN_MATCH_SCORE:
        return ranked[0]["gid"], ranked
    return "", ranked


# ---------------------------------------------------------------------------
# fetching + payload building
# ---------------------------------------------------------------------------

def _as_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def clean_ymgal_text(text) -> str:
    if not isinstance(text, str):
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return text.strip()


def usable_image(url) -> str:
    if not isinstance(url, str):
        return ""
    value = url.strip()
    if not value or not value.lower().startswith(("http://", "https://")):
        return ""
    if "def_img" in value.lower() or "/default/" in value.lower():
        return ""
    return value


def _build_organization(org: dict) -> dict:
    if not isinstance(org, dict):
        return {}
    org_id = str(org.get("orgId") or "").strip()
    name = str(org.get("name") or "").strip()
    chinese_name = str(org.get("chineseName") or "").strip()
    image = usable_image(org.get("mainImg"))
    if not (org_id or name or chinese_name or image):
        return {}
    websites: list[dict] = []
    for entry in org.get("website") or []:
        if not isinstance(entry, dict):
            continue
        link = entry.get("link")
        if isinstance(link, str) and link.strip():
            websites.append(
                {
                    "title": str(entry.get("title") or "").strip(),
                    "link": link.strip(),
                }
            )
    return {
        "orgId": org_id,
        "name": name,
        "chineseName": chinese_name,
        "image": image,
        "introduction": clean_ymgal_text(org.get("introduction") or ""),
        "country": str(org.get("country") or ""),
        "website": websites[:6],
        "url": f"{SITE_URL}/oa{org_id}" if org_id else "",
    }


def _build_character(
    relation: dict, base: dict, detail: dict, pid_map: dict
) -> dict:
    cid = str(relation.get("cid") or base.get("cid") or detail.get("cid") or "")
    name = detail.get("name") or base.get("name") or ""
    chinese_name = detail.get("chineseName") or base.get("chineseName") or ""
    image = usable_image(detail.get("mainImg")) or usable_image(base.get("mainImg"))
    gender_map = {1: "男", 2: "女", 3: "扶她"}
    gender = gender_map.get(_as_int(detail.get("gender")), "")
    birthday = str(detail.get("birthday") or "")
    if len(birthday) >= 4 and birthday[:4].isdigit() and int(birthday[:4]) >= 3000:
        birthday = ""
    cv_id = relation.get("cvId")
    cv = pid_map.get(str(cv_id)) if cv_id is not None else None
    cv_name = ""
    if isinstance(cv, dict):
        cv_name = str(cv.get("chineseName") or cv.get("name") or "")
    aliases: list[str] = []
    for entry in detail.get("extensionName") or []:
        if isinstance(entry, dict):
            value = str(entry.get("name") or "").strip()
            if value:
                aliases.append(value)
        elif isinstance(entry, str) and entry.strip():
            aliases.append(entry.strip())
    return {
        "cid": cid,
        "name": name,
        "chineseName": chinese_name,
        "image": image,
        "introduction": clean_ymgal_text(detail.get("introduction") or ""),
        "gender": gender,
        "birthday": birthday,
        "cvName": cv_name,
        "position": _as_int(relation.get("characterPosition")),
        "aliases": aliases[:6],
        "url": f"{SITE_URL}/ca{cid}" if cid else "",
    }


def fetch_ymgal_details(
    client: YmgalClient,
    gid: str | int,
    title_hint: str = "",
    force: bool = False,
) -> dict:
    data = client.game_detail(gid, force=force)
    game_info = data.get("game") if isinstance(data, dict) else None
    if not isinstance(game_info, dict) or not game_info.get("gid"):
        raise YmgalError("月幕没有返回该游戏的资料")
    cid_map = data.get("cidMapping") if isinstance(data.get("cidMapping"), dict) else {}
    pid_map = data.get("pidMapping") if isinstance(data.get("pidMapping"), dict) else {}
    relations = [
        item
        for item in (game_info.get("characters") or [])
        if isinstance(item, dict) and item.get("cid") is not None
    ]
    seen: set[str] = set()
    unique: list[dict] = []
    for item in relations:
        cid = str(item.get("cid"))
        if cid in seen:
            continue
        seen.add(cid)
        unique.append(item)
    # Main characters first, preserving the archive's order inside each group.
    unique.sort(key=lambda item: 0 if _as_int(item.get("characterPosition")) == 1 else 1)
    unique = unique[:MAX_CHARACTERS]

    characters: list[dict] = []
    for relation in unique:
        cid = str(relation.get("cid"))
        base = cid_map.get(cid) or cid_map.get(str(_as_int(cid))) or {}
        if not isinstance(base, dict):
            base = {}
        try:
            detail = client.character_detail(cid, force=force)
        except YmgalError:
            detail = {}
        characters.append(_build_character(relation, base, detail, pid_map))

    real_gid = str(game_info.get("gid") or gid)
    organization: dict = {}
    developer_id = game_info.get("developerId")
    if developer_id not in (None, "", 0, "0"):
        try:
            organization = _build_organization(
                client.organization_detail(developer_id, force=force)
            )
        except YmgalError:
            organization = {}
    return {
        "status": "ok",
        "gid": real_gid,
        "name": str(game_info.get("name") or ""),
        "chineseName": str(game_info.get("chineseName") or ""),
        "releaseDate": str(game_info.get("releaseDate") or ""),
        "url": f"{SITE_URL}/GA{real_gid}",
        "matched_title": title_hint,
        "fetched_at": int(time.time()),
        "error": "",
        "characters": characters,
        "organization": organization,
    }


def fetch_ymgal_organization_for_gid(
    client: YmgalClient,
    gid: str | int,
    force: bool = False,
) -> dict:
    """Fetch only the brand/organization of an already matched YMGAL game."""
    data = client.game_detail(gid, force=force)
    game_info = data.get("game") if isinstance(data, dict) else None
    if not isinstance(game_info, dict):
        return {}
    developer_id = game_info.get("developerId")
    if developer_id in (None, "", 0, "0"):
        return {}
    try:
        organization = client.organization_detail(developer_id, force=force)
    except YmgalError:
        return {}
    return _build_organization(organization)


def fetch_ymgal_for_gid(
    client: YmgalClient,
    gid: str | int,
    title_hint: str = "",
    force: bool = False,
) -> dict:
    try:
        return fetch_ymgal_details(client, gid, title_hint=title_hint, force=force)
    except YmgalError as exc:
        return {
            "status": "error",
            "gid": str(gid),
            "url": f"{SITE_URL}/GA{gid}",
            "fetched_at": int(time.time()),
            "error": str(exc),
            "characters": [],
            "organization": {},
        }


def block_needs_fetch(block, now: int | None = None) -> bool:
    """Whether a cached ``meta['ymgal']`` block should be fetched again."""
    if not isinstance(block, dict):
        return True
    now = int(time.time()) if now is None else int(now)
    status = block.get("status")
    age = now - int(block.get("fetched_at") or 0)
    if status == "ok":
        if block.get("refresh_error"):
            error_age = now - int(block.get("error_at") or 0)
            if error_age < ERROR_RETRY_TTL:
                return False
        if not isinstance(block.get("characters"), list):
            return True
        # Older cached blocks predate brand/organization data.
        if "organization" not in block:
            return True
        return age >= GAME_CHARACTERS_TTL
    if status == "not_found":
        return age >= NOT_FOUND_TTL
    if status == "error":
        return age >= ERROR_RETRY_TTL
    return True


def fetch_ymgal_for_game(client: YmgalClient, game, force: bool = False) -> dict:
    """Fetch (or refresh) YMGAL game and character data for a local game."""
    meta = game.meta if hasattr(game, "meta") else {}
    existing = meta.get("ymgal") if isinstance(meta, dict) else None
    if not force and not block_needs_fetch(existing):
        return existing
    gid = ""
    if isinstance(existing, dict) and existing.get("gid") and not existing.get("force_search"):
        # Keep the previously matched archive unless a forced refresh or a
        # manual selection changes it, avoiding surprising re-matches.
        gid = str(existing.get("gid"))
    title_hint = getattr(game, "display_title", "") or getattr(game, "title", "") or ""
    try:
        if not gid:
            gid, _ranked = find_ymgal_gid(client, game)
            if not gid:
                return {
                    "status": "not_found",
                    "gid": "",
                    "url": SITE_URL,
                    "fetched_at": int(time.time()),
                    "error": "",
                    "characters": [],
                    "organization": {},
                }
        result = fetch_ymgal_details(client, gid, title_hint=title_hint, force=force)
        if (
            not result.get("organization")
            and isinstance(existing, dict)
            and isinstance(existing.get("organization"), dict)
            and existing.get("organization")
        ):
            result["organization"] = existing["organization"]
        result["status"] = "ok"
        return result
    except YmgalError as exc:
        if isinstance(existing, dict) and existing.get("status") == "ok":
            # Keep showing the last good data if a refresh fails; the UI can
            # surface the error without losing the characters.
            stale = dict(existing)
            stale["error"] = str(exc)
            stale["refresh_error"] = True
            stale["error_at"] = int(time.time())
            return stale
        return {
            "status": "error",
            "gid": gid,
            "url": f"{SITE_URL}/GA{gid}" if gid else SITE_URL,
            "fetched_at": int(time.time()),
            "error": str(exc),
            "characters": [],
            "organization": {},
        }


def merge_ymgal_into_meta(old_meta: dict | None, new_meta: dict | None) -> dict:
    """Preserve cached YMGAL characters when VNDB metadata is replaced."""
    merged = dict(new_meta or {})
    if isinstance(old_meta, dict) and isinstance(old_meta.get("ymgal"), dict):
        merged["ymgal"] = old_meta["ymgal"]
    return merged
