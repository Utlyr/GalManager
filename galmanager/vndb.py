"""Minimal VNDB (https://vndb.org) Kana API client.

Only the read-only visual-novel endpoints are used.  Responses are cached on
disk and requests are rate limited to stay inside VNDB's usage terms
(200 requests / 5 minutes).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .config import vndb_cache_dir

API_ROOT = "https://api.vndb.org/kana"
USER_AGENT = f"GalManager/{__version__} (+https://vndb.org)"

# Kept deliberately small: VNDB rejects queries that select too much data.
SEARCH_FIELDS = ",".join(
    [
        "title",
        "alttitle",
        "titles.lang",
        "titles.title",
        "titles.latin",
        "aliases",
        "image.url",
        "image.sexual",
        "released",
        "rating",
        "votecount",
        "length_minutes",
        "developers.name",
        "developers.original",
    ]
)

DETAIL_FIELDS = ",".join(
    [
        SEARCH_FIELDS,
        "description",
        "tags.name",
        "tags.rating",
        "tags.spoiler",
        "screenshots.url",
        "screenshots.sexual",
        "screenshots.thumbnail",
        "screenshots.thumbnail_dims",
        "olang",
        "languages",
        "platforms",
    ]
)


class VNDBError(Exception):
    pass


class VNDBClient:
    def __init__(self, token: str = "", cache_ttl: int = 7 * 24 * 3600) -> None:
        self.token = token.strip()
        self.cache_ttl = cache_ttl
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.cache_dir = vndb_cache_dir()

    # ------------------------------------------------------------------
    # transport
    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        # >=1.5s spacing keeps us far below 200 requests / 5 min.
        with self._lock:
            wait = 1.5 - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def _cache_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.cache_dir / f"{digest}.json"

    def _cache_read(self, key: str, ttl: int) -> dict | None:
        path = self._cache_path(key)
        try:
            if time.time() - path.stat().st_mtime > ttl:
                return None
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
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

    def _post(self, endpoint: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if self.token:
            headers["Authorization"] = f"Token {self.token}"
        request = urllib.request.Request(
            f"{API_ROOT}/{endpoint}", data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # pragma: no cover
                pass
            raise VNDBError(f"VNDB 返回 {exc.code}: {detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise VNDBError(f"无法连接 VNDB: {exc.reason}") from exc
        except TimeoutError as exc:
            raise VNDBError("连接 VNDB 超时") from exc

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def search(self, query: str, limit: int = 10, force: bool = False) -> list[dict]:
        query = " ".join(query.split())
        if not query:
            return []
        key = f"search:{limit}:{query}"
        if not force:
            cached = self._cache_read(key, self.cache_ttl)
            if cached is not None:
                return cached.get("results", [])
        self._throttle()
        payload = {
            "filters": ["search", "=", query],
            "fields": SEARCH_FIELDS,
            "results": max(1, min(limit, 25)),
            "sort": "searchrank",
        }
        data = self._post("vn", payload)
        self._cache_write(key, data)
        return data.get("results", [])

    def get(self, vn_id: str, force: bool = False) -> dict | None:
        vn_id = vn_id.strip()
        if not vn_id:
            return None
        key = f"vn:{vn_id}"
        if not force:
            cached = self._cache_read(key, self.cache_ttl * 4)
            if cached is not None:
                return cached.get("results", [None])[0] if cached.get("results") else None
        self._throttle()
        payload = {
            "filters": ["id", "=", vn_id],
            "fields": DETAIL_FIELDS,
            "results": 1,
        }
        data = self._post("vn", payload)
        self._cache_write(key, data)
        results = data.get("results") or []
        return results[0] if results else None


def download_image(url: str, dest: Path, timeout: int = 30) -> bool:
    """Fetch a cover/screenshot into `dest`. Returns True on success."""
    if not url:
        return False
    if dest.exists() and dest.stat().st_size > 0:
        return True
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
        if not data:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        return True
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def image_dims(meta: dict) -> tuple[int, int]:
    image = meta.get("image") or {}
    try:
        dims = image.get("dims") or [0, 0]
        return int(dims[0]), int(dims[1])
    except (TypeError, ValueError, IndexError):
        return 0, 0
