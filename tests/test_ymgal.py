"""Tests for the YMGalgame (月幕Galgame) client and character fetching."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from galmanager import ymgal  # noqa: E402
from galmanager.models import Game  # noqa: E402


def game(title: str, meta: dict | None = None) -> Game:
    return Game(
        id=1,
        title=title,
        exe_path="/tmp/game.exe",
        meta_json=json.dumps(meta or {}, ensure_ascii=False),
    )


class FakeClient:
    def __init__(self) -> None:
        self.search_results: dict[str, list[dict]] = {}
        self.game = {}
        self.characters: dict[str, dict] = {}
        self.organizations: dict[str, dict] = {}
        self.organization_error: Exception | None = None
        self.calls: list[tuple] = []
        self.error: Exception | None = None

    def search(self, query: str, limit: int = 10, force: bool = False):
        self.calls.append(("search", query))
        if self.error:
            raise self.error
        return list(self.search_results.get(query, []))

    def game_detail(self, gid, force: bool = False):
        self.calls.append(("game", str(gid)))
        if self.error:
            raise self.error
        return self.game

    def character_detail(self, cid, force: bool = False):
        self.calls.append(("character", str(cid)))
        if self.error:
            raise self.error
        return self.characters.get(str(cid), {})

    def organization_detail(self, org_id, force: bool = False):
        self.calls.append(("organization", str(org_id)))
        if self.error:
            raise self.error
        if self.organization_error:
            raise self.organization_error
        return self.organizations.get(str(org_id), {})


class YmgalTests(unittest.TestCase):
    def test_title_variants_include_vndb_titles_and_aliases(self):
        g = game(
            "白色相簿2",
            {
                "title": "WHITE ALBUM2",
                "alttitle": "WHITE ALBUM 2",
                "titles": [
                    {"lang": "zh-Hans", "title": "白色相簿2"},
                    {"lang": "ja", "title": "WHITE ALBUM2"},
                ],
                "aliases": ["WA2"],
            },
        )
        variants = ymgal.game_title_variants(g)
        self.assertEqual(variants[0], "白色相簿2")
        self.assertIn("WHITE ALBUM2", variants)
        self.assertIn("WA2", variants)
        # Normalized duplicates are dropped.
        self.assertEqual(len(variants), len(set(variants)))

    def test_score_prefers_exact_and_penalizes_base_or_sequel(self):
        titles = ["白色相簿2"]
        base = {"id": 10886, "name": "White Album", "chineseName": "白色相簿"}
        chapter = {
            "id": 12666,
            "name": "White Album 2 ~Introductory Chapter~",
            "chineseName": "白色相簿2～序章～",
        }
        self.assertGreater(
            ymgal.score_result(titles, chapter),
            ymgal.score_result(titles, base),
        )
        self.assertGreaterEqual(ymgal.score_result(titles, chapter), 0.9)

        titles = ["近月少女的礼仪"]
        original = {"id": 31147, "name": "月に寄りそう乙女の作法", "chineseName": "近月少女的礼仪"}
        sequel = {"id": 22952, "name": "月に寄りそう乙女の作法２", "chineseName": "近月少女的礼仪2"}
        self.assertEqual(ymgal.score_result(titles, original), 1.0)
        self.assertLess(
            ymgal.score_result(titles, sequel),
            ymgal.score_result(titles, original),
        )

    def test_year_match_breaks_close_tie(self):
        titles = ["Test Game"]
        first = {"id": 1, "name": "Test Game", "releaseDate": "2005-01-01"}
        second = {"id": 2, "name": "Test Game", "releaseDate": "2020-01-01"}
        ranked = ymgal.rank_results(game("Test Game", {"released": "2020-06-01"}), [first, second])
        self.assertEqual(ranked[0]["gid"], "2")

    def test_find_gid_skips_low_score_and_picks_match(self):
        client = FakeClient()
        client.search_results["近月少女的礼仪"] = [
            {"id": 999, "name": "Unrelated", "chineseName": "完全无关"},
            {"id": 31147, "name": "月に寄りそう乙女の作法", "chineseName": "近月少女的礼仪"},
            {"id": 22952, "name": "月に寄りそう乙女の作法２", "chineseName": "近月少女的礼仪2"},
        ]
        gid, ranked = ymgal.find_ymgal_gid(client, game("近月少女的礼仪"))
        self.assertEqual(gid, "31147")
        self.assertEqual(ranked[0]["score"], 1.0)

        client2 = FakeClient()
        client2.search_results["Unknown"] = [
            {"id": 1, "name": "Something Else", "chineseName": "别的游戏"}
        ]
        gid2, ranked2 = ymgal.find_ymgal_gid(client2, game("Unknown"))
        self.assertEqual(gid2, "")
        self.assertTrue(ranked2)

    def test_fetch_details_builds_characters_with_intro_images_and_order(self):
        client = FakeClient()
        client.game = {
            "game": {
                "gid": 11043,
                "name": "魔法使いの夜",
                "chineseName": "魔法使之夜",
                "releaseDate": "2012-04-12",
                "characters": [
                    {"cid": 13871, "cvId": 10384, "characterPosition": 2},
                    {"cid": 13874, "cvId": 22973, "characterPosition": 1},
                    {"cid": 13872, "cvId": None, "characterPosition": 2},
                ],
            },
            "cidMapping": {
                "13871": {
                    "cid": 13871,
                    "name": "蒼崎 青子",
                    "chineseName": "苍崎青子",
                    "mainImg": "https://cdn.example/ao.webp",
                },
                "13874": {
                    "cid": 13874,
                    "name": "久遠寺 有珠",
                    "chineseName": "久远寺有珠",
                    "mainImg": "https://cdn.ymgal.games/archive/def_img.webp",
                },
                "13872": {"cid": 13872, "name": "静希 草十郎", "chineseName": "静希草十郎"},
            },
            "pidMapping": {
                "10384": {"pid": 10384, "name": "花澤香菜", "chineseName": "花泽香菜"},
                "22973": {"pid": 22973, "name": "声優B", "chineseName": ""},
            },
        }
        client.characters = {
            "13871": {
                "name": "蒼崎 青子",
                "chineseName": "苍崎青子",
                "introduction": "迷失在有珠宅邸的少女。\r\n性格直率。",
                "mainImg": "https://cdn.example/ao.webp",
                "gender": 2,
                "birthday": "3000-01-01",
                "extensionName": [{"name": "青子"}],
            },
            "13874": {
                "name": "久遠寺 有珠",
                "chineseName": "久远寺有珠",
                "introduction": "<b>魔女</b>。",
                "mainImg": "https://cdn.ymgal.games/archive/def_img.webp",
                "gender": 2,
                "birthday": "1990-05-01",
            },
            "13872": {
                "name": "静希 草十郎",
                "introduction": "没有介绍的普通少年。",
                "gender": 1,
            },
        }
        result = ymgal.fetch_ymgal_details(client, 11043)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["gid"], "11043")
        self.assertEqual(result["url"], "https://www.ymgal.games/GA11043")
        chars = result["characters"]
        self.assertEqual(len(chars), 3)
        # Main character comes first.
        self.assertEqual(chars[0]["cid"], "13874")
        self.assertEqual(chars[0]["position"], 1)
        self.assertEqual(chars[0]["introduction"], "魔女。")
        # Default placeholder image is filtered out.
        self.assertEqual(chars[0]["image"], "")
        self.assertEqual(chars[1]["cid"], "13871")
        self.assertEqual(chars[1]["image"], "https://cdn.example/ao.webp")
        self.assertEqual(chars[1]["introduction"], "迷失在有珠宅邸的少女。\n性格直率。")
        self.assertEqual(chars[1]["cvName"], "花泽香菜")
        self.assertEqual(chars[1]["gender"], "女")
        self.assertEqual(chars[1]["birthday"], "")
        self.assertEqual(chars[1]["aliases"], ["青子"])
        self.assertEqual(chars[0]["birthday"], "1990-05-01")
        self.assertEqual(chars[2]["cvName"], "")
        self.assertEqual(chars[2]["gender"], "男")
        self.assertEqual(chars[2]["birthday"], "")

    def test_fetch_details_includes_organization_brand_logo(self):
        client = FakeClient()
        client.game = {
            "game": {
                "gid": 11043,
                "name": "魔法使いの夜",
                "chineseName": "魔法使之夜",
                "developerId": 10034,
                "characters": [],
            },
            "cidMapping": {},
            "pidMapping": {},
        }
        client.organizations["10034"] = {
            "orgId": 10034,
            "name": "Type-Moon",
            "chineseName": "型月",
            "mainImg": "https://cdn.example/typemoon.webp",
            "introduction": "制作公司。",
            "country": "ja",
            "website": [{"title": "homepage", "link": "http://www.typemoon.com/"}],
        }
        result = ymgal.fetch_ymgal_details(client, 11043)
        org = result["organization"]
        self.assertIn(("organization", "10034"), client.calls)
        self.assertEqual(org["orgId"], "10034")
        self.assertEqual(org["name"], "Type-Moon")
        self.assertEqual(org["chineseName"], "型月")
        self.assertEqual(org["image"], "https://cdn.example/typemoon.webp")
        self.assertEqual(org["url"], "https://www.ymgal.games/oa10034")
        self.assertEqual(org["website"][0]["link"], "http://www.typemoon.com/")
        self.assertEqual(org["introduction"], "制作公司。")

    def test_organization_default_image_filtered_and_failure_is_tolerated(self):
        client = FakeClient()
        client.game = {
            "game": {"gid": 1, "developerId": 5, "characters": []},
            "cidMapping": {},
            "pidMapping": {},
        }
        client.organizations["5"] = {
            "orgId": 5,
            "name": "Brand",
            "mainImg": "https://cdn.ymgal.games/archive/def_img.webp",
        }
        result = ymgal.fetch_ymgal_details(client, 1)
        self.assertEqual(result["organization"]["image"], "")
        self.assertEqual(result["organization"]["url"], "https://www.ymgal.games/oa5")

        client2 = FakeClient()
        client2.game = client.game
        client2.organization_error = ymgal.YmgalError("机构接口失败")
        result2 = ymgal.fetch_ymgal_details(client2, 1)
        self.assertEqual(result2["status"], "ok")
        self.assertEqual(result2["organization"], {})

    def test_fetch_organization_for_gid_only_queries_game_and_org(self):
        client = FakeClient()
        client.game = {"game": {"gid": 11043, "developerId": 10034}}
        client.organizations["10034"] = {
            "orgId": 10034,
            "name": "Type-Moon",
            "mainImg": "https://cdn.example/typemoon.webp",
        }
        org = ymgal.fetch_ymgal_organization_for_gid(client, 11043)
        self.assertEqual(org["name"], "Type-Moon")
        self.assertEqual(org["image"], "https://cdn.example/typemoon.webp")
        self.assertFalse(any(call[0] == "character" for call in client.calls))

    def test_block_needs_fetch_for_blocks_without_organization(self):
        old_block = {
            "status": "ok",
            "gid": "11043",
            "fetched_at": int(time.time()),
            "characters": [],
        }
        self.assertTrue(ymgal.block_needs_fetch(old_block))
        new_block = dict(old_block, organization={})
        self.assertFalse(ymgal.block_needs_fetch(new_block))

    def test_fetch_for_game_caches_not_found_and_preserves_stale_on_error(self):
        client = FakeClient()
        g = game("Unknown Game")
        result = ymgal.fetch_ymgal_for_game(client, g)
        self.assertEqual(result["status"], "not_found")
        self.assertFalse(ymgal.block_needs_fetch(result, now=result["fetched_at"] + 60))
        cached_game = game("Unknown Game", {"ymgal": result})
        calls_before = len(client.calls)
        again = ymgal.fetch_ymgal_for_game(client, cached_game)
        self.assertEqual(again["status"], "not_found")
        self.assertEqual(len(client.calls), calls_before)

        good = {
            "status": "ok",
            "gid": "11043",
            "url": "https://www.ymgal.games/GA11043",
            "fetched_at": int(time.time()) - ymgal.GAME_CHARACTERS_TTL - 10,
            "characters": [{"cid": "1", "name": "A", "introduction": "x", "image": ""}],
        }
        stale_game = game("Stale", {"ymgal": good})
        client.error = ymgal.YmgalError("网络错误")
        stale_result = ymgal.fetch_ymgal_for_game(client, stale_game)
        self.assertEqual(stale_result["status"], "ok")
        self.assertTrue(stale_result["refresh_error"])
        self.assertEqual(len(stale_result["characters"]), 1)
        self.assertFalse(ymgal.block_needs_fetch(stale_result, now=stale_result["error_at"] + 5))

    def test_fetch_for_game_reuses_cached_gid(self):
        client = FakeClient()
        good = {
            "status": "ok",
            "gid": "11043",
            "url": "https://www.ymgal.games/GA11043",
            "fetched_at": int(time.time()) - ymgal.GAME_CHARACTERS_TTL - 10,
            "characters": [],
        }
        client.game = {
            "game": {
                "gid": 11043,
                "name": "魔法使いの夜",
                "chineseName": "魔法使之夜",
                "characters": [],
            },
            "cidMapping": {},
            "pidMapping": {},
        }
        result = ymgal.fetch_ymgal_for_game(client, game("Any title", {"ymgal": good}))
        self.assertEqual(result["status"], "ok")
        self.assertIn(("game", "11043"), client.calls)
        self.assertFalse(any(call[0] == "search" for call in client.calls))

    def test_merge_preserves_ymgal_block(self):
        block = {"status": "ok", "gid": "1", "characters": []}
        merged = ymgal.merge_ymgal_into_meta(
            {"title": "old", "ymgal": block}, {"title": "new", "id": "v1"}
        )
        self.assertEqual(merged["title"], "new")
        self.assertEqual(merged["ymgal"], block)

    def test_clean_text_and_usable_image(self):
        self.assertEqual(ymgal.clean_ymgal_text("a<br>b\n<b>c</b>"), "a\nb\nc")
        self.assertEqual(ymgal.usable_image("https://cdn.example/a.webp"), "https://cdn.example/a.webp")
        self.assertEqual(ymgal.usable_image("https://cdn.ymgal.games/archive/def_img.webp"), "")
        self.assertEqual(ymgal.usable_image(""), "")

    def test_http_data_success_and_cached(self):
        client = ymgal.YmgalClient(
            cache_dir=tempfile.mkdtemp(prefix="ymgal-cache-"),
            min_interval=0.0,
        )
        calls = {"n": 0}

        def fake_request(path, params):
            calls["n"] += 1
            return {
                "success": True,
                "code": 0,
                "data": {"result": [{"id": 1, "name": "测试"}]},
            }

        with mock.patch.object(client, "_request", side_effect=fake_request):
            first = client.search("测试")
            second = client.search("测试")
        self.assertEqual(first, [{"id": 1, "name": "测试"}])
        self.assertEqual(second, first)
        self.assertEqual(calls["n"], 1)

        with mock.patch.object(
            client,
            "_request",
            side_effect=lambda *_: {"success": False, "code": 614, "msg": "找不到"},
        ):
            self.assertEqual(client.search("不存在", force=True), [])


if __name__ == "__main__":
    unittest.main()
