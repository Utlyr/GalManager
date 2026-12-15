"""Match messy file names against VNDB search results."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

_TRANSLATIONS = {
    "★": "", "☆": "", "♥": "", "♡": "", "♪": "", "・": "", "／": "", "/": "",
    "＊": "*", "〜": "~", "～": "~", "—": "-", "–": "-", "―": "-",
}
_NOISE_CHARS = re.compile(r"[\s\u3000\W_]+", re.UNICODE)

# Extra entries (fan discs, sequels) should not outrank the base game when
# the folder name does not mention them.
_EXTRA_MARKER = re.compile(
    r"(fandisk|fan disc|fan-disc|fandisc|append|sequel|外伝|外传|番外|fd\.?$|\bfd\b)",
    re.IGNORECASE,
)


def normalize(text: str) -> str:
    """Aggressively normalize a title for comparison."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).casefold()
    # Strip diacritics so "Café Stella" matches "CafeStella".
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn"
    )
    text = unicodedata.normalize("NFC", text)
    # Fold katakana onto hiragana so "サクラ" and "さくら" compare equal.
    text = "".join(
        chr(ord(ch) - 0x60) if "\u30a1" <= ch <= "\u30f6" else ch for ch in text
    )
    for src, dst in _TRANSLATIONS.items():
        text = text.replace(src, dst)
    text = _NOISE_CHARS.sub("", text)
    # Punctuation-only leftovers collapse to nothing; keep letters/digits/CJK.
    return text


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        shorter, longer = sorted((len(a), len(b)))
        ratio = shorter / longer
        # "Nagaruboshi" is inside "Nagaruboshi Fandisk", but an exact match
        # elsewhere must still be able to beat this partial hit.
        return 0.78 + 0.19 * ratio
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def similarity(a: str, b: str) -> float:
    """Public alias for title similarity used by other metadata sources."""
    return _similarity(a, b)


def title_variants(vn: dict) -> list[tuple[str, str]]:
    """(variant, field label) for every title VNDB knows about."""
    out: list[tuple[str, str]] = []

    def add(value: str | None, label: str) -> None:
        if value and value.strip():
            out.append((value.strip(), label))

    add(vn.get("title"), "主标题")
    add(vn.get("alttitle"), "原标题")
    for entry in vn.get("titles") or []:
        if not isinstance(entry, dict):
            continue
        add(entry.get("title"), "标题")
        add(entry.get("latin"), "罗马音")
    for alias in vn.get("aliases") or []:
        if isinstance(alias, str):
            add(alias, "别名")
    return out


@dataclass
class Candidate:
    vn: dict
    score: float
    matched_field: str = ""
    matched_title: str = ""
    query: str = ""

    @property
    def title(self) -> str:
        return (self.vn.get("title") or "").strip()

    @property
    def alttitle(self) -> str:
        return (self.vn.get("alttitle") or "").strip()

    @property
    def year(self) -> str:
        released = self.vn.get("released") or ""
        return released[:4] if released[:4].isdigit() else ""

    @property
    def rating(self) -> str:
        value = self.vn.get("rating")
        return f"{value:.1f}" if isinstance(value, (int, float)) else ""

    @property
    def confidence(self) -> str:
        if self.score >= 0.93:
            return "high"
        if self.score >= 0.78:
            return "medium"
        return "low"


def rank(
    queries: list[str],
    results: list[dict],
    query_of: dict[str, str] | None = None,
) -> list[Candidate]:
    """Score VNDB results against the candidate queries.

    `query_of` optionally maps a result id to the query that produced it, so
    that the UI can show where a match came from.
    """
    query_of = query_of or {}
    norm_queries = [(q, normalize(q)) for q in queries if q and q.strip()]
    candidates: list[Candidate] = []

    for position, vn in enumerate(results):
        best = Candidate(vn=vn, score=0.0)
        for variant, label in title_variants(vn):
            norm_variant = normalize(variant)
            for raw_query, norm_query in norm_queries:
                score = _similarity(norm_query, norm_variant)
                if _EXTRA_MARKER.search(variant) and not _EXTRA_MARKER.search(raw_query):
                    score = max(0.0, score - 0.05)
                # "NUKITASHI" vs "NUKITASHI 2": a short numeric tail means a
                # sequel, not the same game.
                if norm_variant.startswith(norm_query):
                    tail = norm_variant[len(norm_query):]
                    if tail and len(tail) <= 3 and re.fullmatch(r"[0-9ivx+.\-]+", tail):
                        score = max(0.0, score - 0.06)
                if score > best.score:
                    best.score = score
                    best.matched_field = label
                    best.matched_title = variant
                    best.query = raw_query
        # Search-rank fallback: VNDB's own relevance ordering is usually great,
        # so keep results in that order even when the strings differ a lot
        # (e.g. a fully romanized title searched with Japanese text).
        rank_bonus = max(0.0, 0.54 - 0.035 * position)
        best.score = max(best.score, rank_bonus)
        # Popular, well-voted entries are less likely to be obscure dupes.
        votes = vn.get("votecount") or 0
        if isinstance(votes, int) and votes > 0:
            best.score = min(1.0, best.score + min(0.02, math.log10(votes + 1) * 0.006))
        if vn.get("title"):
            candidates.append(best)

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def is_confident(candidates: list[Candidate]) -> bool:
    if not candidates:
        return False
    top = candidates[0]
    if top.score < 0.93:
        return False
    if len(candidates) > 1 and candidates[1].score >= 0.93:
        # Two equally good hits: let the user choose.
        if abs(top.score - candidates[1].score) < 0.02:
            return False
    return True
