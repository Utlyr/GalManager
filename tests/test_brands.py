"""Tests for grouping games by brand / company."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager.brands import Brand, collect_brands, normalize_brand_name  # noqa: E402
from galmanager.models import Game  # noqa: E402


def game(game_id: int, title: str, meta: dict | None = None) -> Game:
    return Game(
        id=game_id,
        title=title,
        exe_path=f"/tmp/{game_id}.exe",
        meta_json=json.dumps(meta or {}, ensure_ascii=False),
    )


class BrandTests(unittest.TestCase):
    def test_normalize_brand_name(self):
        self.assertEqual(normalize_brand_name("Type-Moon"), "typemoon")
        self.assertEqual(normalize_brand_name(" TYPE MOON "), "typemoon")
        self.assertEqual(normalize_brand_name("型月"), "型月")

    def test_groups_by_ymgal_organization_with_logo_and_chinese_name(self):
        org = {
            "orgId": "10034",
            "name": "Type-Moon",
            "chineseName": "型月",
            "image": "https://cdn.example/typemoon.webp",
            "url": "https://www.ymgal.games/oa10034",
            "website": [{"title": "homepage", "link": "http://www.typemoon.com/"}],
        }
        games = [
            game(2, "月姬", {"ymgal": {"organization": org}}),
            game(1, "魔法使之夜", {"ymgal": {"organization": org}}),
        ]
        brands = collect_brands(games)
        self.assertEqual(len(brands), 1)
        brand = brands[0]
        self.assertIsInstance(brand, Brand)
        self.assertEqual(brand.key, "org:10034")
        self.assertEqual(brand.name, "型月")
        self.assertEqual(brand.subtitle, "Type-Moon")
        self.assertEqual(brand.image, "https://cdn.example/typemoon.webp")
        self.assertEqual(brand.url, "https://www.ymgal.games/oa10034")
        self.assertEqual(brand.website, "http://www.typemoon.com/")
        self.assertEqual([g.id for g in brand.games], [2, 1])

    def test_vndb_developers_group_and_align_with_ymgal_aliases(self):
        org = {
            "orgId": "10034",
            "name": "Type-Moon",
            "chineseName": "型月",
            "image": "https://cdn.example/typemoon.webp",
        }
        games = [
            game(1, "魔法使之夜", {"ymgal": {"organization": org}}),
            game(
                2,
                "空之境界",
                {"developers": [{"name": "Type-Moon", "original": "TYPE-MOON"}]},
            ),
            game(
                3,
                "某协作作品",
                {
                    "developers": [
                        {"name": "Nukuri", "original": "ぬくり"},
                        {"name": "Other", "original": ""},
                    ]
                },
            ),
        ]
        brands = collect_brands(games)
        by_key = {brand.key: brand for brand in brands}
        org_brand = by_key["org:10034"]
        self.assertEqual(len(org_brand.games), 2)
        self.assertEqual([g.id for g in org_brand.games], [2, 1])
        self.assertIn("name:ぬくり", by_key)
        self.assertEqual(len(by_key["name:ぬくり"].games), 1)
        self.assertEqual(by_key["name:ぬくり"].name, "ぬくり")
        self.assertEqual(by_key["name:ぬくり"].subtitle, "Nukuri")
        self.assertIn("name:other", by_key)

    def test_unknown_brand_fallback_and_sorting_by_count(self):
        games = [
            game(1, "无资料游戏"),
            game(2, "无资料游戏 2"),
            game(
                3,
                "单作",
                {"developers": [{"name": "Solo", "original": "Solo"}]},
            ),
        ]
        brands = collect_brands(games)
        self.assertEqual(brands[0].key, "unknown")
        self.assertEqual(brands[0].name, "未知品牌")
        self.assertEqual(len(brands[0].games), 2)
        self.assertEqual(brands[1].key, "name:solo")

    def test_same_developer_not_duplicated_for_one_game(self):
        games = [
            game(
                1,
                "重复开发商",
                {
                    "developers": [
                        {"name": "Brand", "original": "Brand"},
                        {"name": "brand", "original": "BRAND"},
                    ]
                },
            )
        ]
        brands = collect_brands(games)
        self.assertEqual(len(brands), 1)
        self.assertEqual(len(brands[0].games), 1)


if __name__ == "__main__":
    unittest.main()
