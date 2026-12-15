"""High-level matching workflow shared by the UI and CLI tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import matcher
from .config import covers_dir
from .matcher import Candidate
from .scanner import ScanResult
from .vndb import VNDBClient, VNDBError, download_image


@dataclass
class MatchOutcome:
    scan: ScanResult
    candidates: list[Candidate] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    error: str = ""
    from_weak_query: bool = False

    @property
    def confident(self) -> bool:
        return matcher.is_confident(self.candidates) and not self.from_weak_query

    @property
    def top(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None


def _dedupe(candidates: list[Candidate]) -> list[Candidate]:
    seen: set[str] = set()
    out: list[Candidate] = []
    for candidate in candidates:
        vn_id = candidate.vn.get("id") or ""
        if vn_id in seen:
            continue
        seen.add(vn_id)
        out.append(candidate)
    return out


def preferred_title(meta: dict) -> str:
    """Best display title for a VNDB record.

    Chinese users get the Chinese title when VNDB knows one, otherwise the
    original-script title, and finally the romanized main title.
    """
    titles = [t for t in (meta.get("titles") or []) if isinstance(t, dict) and t.get("title")]
    for wanted in ("zh-hans", "zh-hant", "zh"):
        for entry in titles:
            lang = (entry.get("lang") or "").lower()
            if lang == wanted or lang.startswith(wanted + "-"):
                return entry["title"].strip()
    for value in (meta.get("alttitle"), meta.get("title")):
        if value and value.strip():
            return value.strip()
    for entry in titles:
        return entry["title"].strip()
    return ""


def secondary_title(meta: dict) -> str:
    """A second line for display: the romanized title when it differs."""
    primary = preferred_title(meta)
    candidates = [meta.get("title"), meta.get("alttitle")]
    for entry in meta.get("titles") or []:
        if isinstance(entry, dict):
            candidates.append(entry.get("latin"))
    for value in candidates:
        if value and value.strip() and value.strip() != primary:
            return value.strip()
    return ""


class MatchService:
    """Turns file-name clues into VNDB candidates and stores metadata."""
    GOOD_ENOUGH = 0.86

    def __init__(self, client: VNDBClient) -> None:
        self.client = client

    # ------------------------------------------------------------------
    def search(self, query: str, limit: int = 10) -> list[Candidate]:
        """Manual search: rank results against the query itself."""
        query = " ".join((query or "").split())
        if not query:
            return []
        results = self.client.search(query, limit=limit)
        return _dedupe(matcher.rank([query], results))

    def auto_match(self, scan: ScanResult, max_queries: int = 3) -> MatchOutcome:
        """Try the most title-like clues one by one, stopping once confident."""
        outcome = MatchOutcome(scan=scan)
        results: list[dict] = []
        query_of: dict[str, str] = {}
        used: list[str] = []

        for query in scan.query_list[:max_queries]:
            used.append(query)
            try:
                fresh = self.client.search(query, limit=8)
                if not fresh and len(query.split()) >= 2:
                    # Long folder names often carry extra words VNDB doesn't
                    # know ("... Project CN"); retry with fewer tokens.
                    tokens = query.split()
                    for drop in (1, 2):
                        if len(tokens) - drop < 2:
                            break
                        narrowed = " ".join(tokens[:-drop])
                        fresh = self.client.search(narrowed, limit=8)
                        if fresh:
                            break
            except VNDBError as exc:
                outcome.error = str(exc)
                break

            for item in fresh:
                query_of.setdefault(item.get("id") or "", query)
            results.extend(fresh)
            outcome.candidates = _dedupe(matcher.rank(used, results, query_of))

            if outcome.candidates and outcome.candidates[0].query == query:
                if outcome.candidates[0].score >= self.GOOD_ENOUGH:
                    break

        outcome.queries = used
        if outcome.candidates:
            top_query = outcome.candidates[0].query
            outcome.from_weak_query = scan.is_weak(top_query) and any(scan.is_strong(q) for q in used)
        return outcome

    # ------------------------------------------------------------------
    def detail(self, vn_id: str, force: bool = False) -> dict | None:
        return self.client.get(vn_id, force=force)

    def cover_path(self, vn_id: str) -> Path:
        return covers_dir() / f"{vn_id}.jpg"

    def ensure_cover(self, meta: dict) -> str:
        """Download the cover for a VNDB record; returns local path or ''."""
        vn_id = (meta.get("id") or "").strip()
        image = meta.get("image") or {}
        url = (image.get("url") or "").strip()
        if not vn_id or not url:
            return ""
        dest = self.cover_path(vn_id)
        if download_image(url, dest):
            return str(dest)
        return ""
