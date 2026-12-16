"""Group library games by brand / company (YMGAL organization or VNDB)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .models import Game


def normalize_brand_name(value: str) -> str:
    """Normalize a brand name for matching across YMGAL and VNDB."""
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


@dataclass
class Brand:
    key: str
    name: str
    original: str = ""
    org_id: str = ""
    image: str = ""
    url: str = ""
    introduction: str = ""
    website: str = ""
    country: str = ""
    games: list[Game] = field(default_factory=list)

    @property
    def subtitle(self) -> str:
        return self.original if self.original and self.original != self.name else ""

    @property
    def initial(self) -> str:
        for value in (self.name, self.original):
            text = (value or "").strip()
            if text:
                return text[0].upper()
        return "?"


def _organization(game: Game) -> dict:
    meta = game.meta if isinstance(game.meta, dict) else {}
    ymgal = meta.get("ymgal")
    if not isinstance(ymgal, dict):
        return {}
    organization = ymgal.get("organization")
    return organization if isinstance(organization, dict) else {}


def _organization_key(org: dict) -> tuple[str, list[str]]:
    org_id = str(org.get("orgId") or "").strip()
    names = [
        str(org.get("name") or "").strip(),
        str(org.get("chineseName") or "").strip(),
    ]
    norm_names = [normalize_brand_name(name) for name in names if normalize_brand_name(name)]
    if org_id:
        return f"org:{org_id}", norm_names
    if norm_names:
        return f"name:{norm_names[0]}", norm_names
    return "", []


def _organization_website(org: dict) -> str:
    websites = org.get("website")
    if not isinstance(websites, list):
        return ""
    for entry in websites:
        if not isinstance(entry, dict):
            continue
        link = str(entry.get("link") or "").strip()
        if link.startswith(("http://", "https://")):
            return link
    return ""


def collect_brands(games: Iterable[Game]) -> list[Brand]:
    """Build brand groups from the games' YMGAL org / VNDB developers.

    Brands are merged by YMGAL organization id when available; VNDB
    developer names are matched against YMGAL organization names/aliases so
    the same company does not appear twice.  Games without any brand
    metadata are grouped under 「未知品牌」 so they remain reachable.
    """
    game_list = list(games)
    brands: dict[str, Brand] = {}
    aliases: dict[str, str] = {}

    # Pass 1: collect YMGAL organizations (they carry the logo and url).
    for game in game_list:
        org = _organization(game)
        if not org:
            continue
        key, norm_names = _organization_key(org)
        if not key:
            continue
        original = str(org.get("name") or "").strip()
        chinese = str(org.get("chineseName") or "").strip()
        display = chinese or original or "未知品牌"
        secondary = original if original and original != display else ""
        org_id = str(org.get("orgId") or "").strip()
        image = str(org.get("image") or "").strip()
        url = str(org.get("url") or "").strip()
        introduction = str(org.get("introduction") or "").strip()
        website = _organization_website(org)
        country = str(org.get("country") or "").strip()

        brand = brands.get(key)
        if brand is None:
            brand = Brand(
                key=key,
                name=display,
                original=secondary,
                org_id=org_id,
                image=image,
                url=url,
                introduction=introduction,
                website=website,
                country=country,
            )
            brands[key] = brand
        else:
            if chinese and brand.name == original and chinese != brand.name:
                brand.name = chinese
                brand.original = original
            if not brand.original and secondary:
                brand.original = secondary
            if not brand.org_id and org_id:
                brand.org_id = org_id
            if not brand.image and image:
                brand.image = image
            if not brand.url and url:
                brand.url = url
            if not brand.introduction and introduction:
                brand.introduction = introduction
            if not brand.website and website:
                brand.website = website
            if not brand.country and country:
                brand.country = country
        for norm in norm_names:
            aliases.setdefault(norm, key)

    # Pass 2: assign games to brands.
    for game in game_list:
        entries: list[Brand] = []
        org = _organization(game)
        if org:
            key, _ = _organization_key(org)
            brand = brands.get(key)
            if brand is not None:
                entries.append(brand)
        else:
            meta = game.meta if isinstance(game.meta, dict) else {}
            for developer in meta.get("developers") or []:
                if not isinstance(developer, dict):
                    continue
                raw_original = str(developer.get("original") or "").strip()
                raw_name = str(developer.get("name") or "").strip()
                display = raw_original or raw_name
                if not display:
                    continue
                secondary = raw_name if raw_name and raw_name != display else ""
                norms = [
                    normalize_brand_name(raw_original),
                    normalize_brand_name(raw_name),
                ]
                key = ""
                for norm in norms:
                    if norm and norm in aliases:
                        key = aliases[norm]
                        break
                if not key:
                    norm = next((value for value in norms if value), "")
                    if not norm:
                        continue
                    key = f"name:{norm}"
                brand = brands.get(key)
                if brand is None:
                    brand = Brand(key=key, name=display, original=secondary)
                    brands[key] = brand
                entries.append(brand)

        if not entries:
            brand = brands.get("unknown")
            if brand is None:
                brand = Brand(key="unknown", name="未知品牌")
                brands["unknown"] = brand
            entries.append(brand)

        seen: set[str] = set()
        for brand in entries:
            if brand.key in seen:
                continue
            seen.add(brand.key)
            brand.games.append(game)

    result = list(brands.values())
    for brand in result:
        brand.games.sort(key=lambda game: (game.display_title.casefold(), game.id))
    result.sort(key=lambda brand: (-len(brand.games), brand.name.casefold(), brand.key))
    return result
