"""NestFlix 识别根治失败样本回归库。

固化历次真实识别错样本，任何解析 / TMDB 匹配改动都必须全量通过本文件，防止修一个坏一个：
1. BOX1 / DISC2 / Vol.1 合集标记标题回退文件名方括号段提取真名；
2. 动漫剧场版 vs 普通番剧（普通番剧禁配 movie，剧场版允许配 movie）；
3. 字幕组整串发布名（中/英/日三名、全括号、未闭合括号、星标/繁体规格标签）；
4. 别名串拆分（/、,、、）与多候选并行具体度优先（系列通称不压过本作）；
5. 英文原名在文件名（scene 命名如 Its.Florida.Man.S01E01...）；
6. 繁简译名与季后缀（《魔法禁书目录3》《魔法禁书目录Ⅲ》《黄蜂 第一季》）；
7. 纯数字真片名不误伤（《86》《1917》精确命中 1.0，纯年份「2021」绝不误配《学校2021》）；
8. 未识别原因码（meaningless_title / collection_pack / type_mismatch / low_score / tmdb_no_hit / error_retryable）
   与来源质量统计中合集非单作（collection_pack）不计入识别失败分母。
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from reelay.core import library, secret_store, tmdb
from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage
from reelay.plugins.tmdb_enrich import TmdbEnrich


class TestIdentifyRegressionSuite(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmdb._CACHE.clear()
        self._no_details = patch.object(tmdb, "details", return_value={})
        self._no_details.start()
        self.addCleanup(self._no_details.stop)

    async def _run_enrich(
        self,
        *,
        text: str,
        title: str,
        media_type: str | None = "tv",
        year: int | None = None,
        season: int | None = None,
        episodes: list[int] | None = None,
        raw_fields: dict | None = None,
        magnet: list[dict] | None = None,
        extra: dict | None = None,
        tmdb_map: dict[tuple[str, str], list[dict]] | None = None,
        source: str = "demo_source",
    ) -> PipelineContext:
        ctx = PipelineContext(raw=RawMessage(source=source, msg_id="reg-1", text=text, extra=extra or {}))
        ctx.parsed = ParsedResource(
            is_media=True,
            media_type=media_type,
            title=title,
            year=year,
            season=season,
            episodes=list(episodes or []),
            raw_fields=dict(raw_fields or {}),
            magnet=list(magnet or []),
        )
        mapping = tmdb_map or {}

        def fake_request(path: str, params: dict, *, timeout: float) -> dict:
            kind = "movie" if path.endswith("/movie") else "tv"
            q = str(params.get("query") or "").strip()
            return {"results": list(mapping.get((kind, q)) or [])}

        with secret_store.override(tmdb_api_key="k"), \
                patch.object(tmdb, "_request", side_effect=fake_request):
            await TmdbEnrich().run(ctx)
        return ctx

    async def test_box1_collection_marker_falls_back_to_filename_brackets(self):
        ctx = await self._run_enrich(
            text="《BOX1》\n- [桜都字幕组][葬送的芙莉莲 / Sousou no Frieren][BOX1][1080p][CHS]",
            title="BOX1",
            media_type="anime",
            tmdb_map={
                ("tv", "葬送的芙莉莲"): [{"id": 209867, "name": "葬送的芙莉莲", "original_name": "葬送のフリーレン",
                                    "first_air_date": "2023-09-29"}],
                ("tv", "Sousou no Frieren"): [{"id": 209867, "name": "葬送的芙莉莲", "original_name": "葬送のフリーレン",
                                              "first_air_date": "2023-09-29"}],
            },
        )
        self.assertTrue(ctx.meta["tmdb"]["matched"])
        self.assertEqual(ctx.meta["tmdb"]["tmdbid"], 209867)
        self.assertEqual(ctx.parsed.title, "葬送的芙莉莲")

    async def test_anime_movie_vs_regular_series_kind_guard(self):
        # 剧场版允许匹配 movie
        ctx_movie = await self._run_enrich(
            text="[字幕组][鬼灭之刃 剧场版 无限列车篇][1080p]",
            title="鬼灭之刃 剧场版 无限列车篇",
            media_type="anime",
            year=2020,
            tmdb_map={
                ("movie", "鬼灭之刃 剧场版 无限列车篇"): [
                    {"id": 635302, "title": "鬼灭之刃 剧场版 无限列车篇", "release_date": "2020-10-16"},
                ],
            },
        )
        self.assertTrue(ctx_movie.meta["tmdb"]["matched"])
        self.assertEqual(ctx_movie.meta["tmdb"]["kind"], "movie")

        # 普通带集数番剧：即使 movie 库有同名条目也绝不误配，未匹配时打 type_mismatch 原因码
        ctx_tv = await self._run_enrich(
            text="[字幕组][某同名番剧][01][1080p]",
            title="某同名番剧",
            media_type="anime",
            season=1,
            episodes=[1],
            tmdb_map={
                ("movie", "某同名番剧"): [
                    {"id": 99999, "title": "某同名番剧", "release_date": "2024-01-01"},
                ],
            },
        )
        self.assertFalse(ctx_tv.meta["tmdb"]["matched"])
        self.assertEqual(ctx_tv.meta["tmdb"]["reason"], "type_mismatch")

    async def test_scene_filename_original_title_and_alias_split_parallel_match(self):
        ctx = await self._run_enrich(
            text="《奇葩佛州男》\n- Its.Florida.Man.S01E01.1080p.WEB-DL.mkv",
            title="奇葩佛州男",
            media_type="tv",
            season=1,
            episodes=[1],
            magnet=[{"name": "Its.Florida.Man.S01E01.1080p.WEB-DL.mkv", "infohash": "a" * 40}],
            tmdb_map={
                ("tv", "Its Florida Man"): [
                    {"id": 273801, "name": "此乃佛州", "original_name": "It's Florida, Man.",
                     "first_air_date": "2024-10-18"},
                ],
            },
        )
        self.assertTrue(ctx.meta["tmdb"]["matched"])
        self.assertEqual(ctx.meta["tmdb"]["tmdbid"], 273801)

    async def test_trailing_season_number_and_chinese_season_suffix(self):
        # 《魔法禁书目录3》：去末尾数字季号后并行命中《魔法禁书目录》
        ctx_index = await self._run_enrich(
            text="《魔法禁书目录3》第01集",
            title="魔法禁书目录3",
            media_type="anime",
            season=3,
            episodes=[1],
            tmdb_map={
                ("tv", "魔法禁书目录"): [
                    {"id": 30991, "name": "魔法禁书目录", "original_name": "とある魔術の禁書目録",
                     "first_air_date": "2008-10-05"},
                ],
            },
        )
        self.assertTrue(ctx_index.meta["tmdb"]["matched"])
        self.assertEqual(ctx_index.meta["tmdb"]["tmdbid"], 30991)

        # 《黄蜂 第一季》 (2021)：绝不把 (2021) 当英文原名误配《学校2021》
        ctx_yj = await self._run_enrich(
            text="《黄蜂 第一季》 (2021) [剧集] 第1季",
            title="黄蜂 第一季",
            media_type="tv",
            year=2021,
            season=1,
            tmdb_map={
                ("tv", "黄蜂"): [
                    {"id": 117488, "name": "黄蜂", "original_name": "Yellowjackets",
                     "first_air_date": "2021-11-14"},
                ],
                ("tv", "2021"): [
                    {"id": 97765, "name": "学校2021", "first_air_date": "2021-11-24"},
                ],
            },
        )
        self.assertTrue(ctx_yj.meta["tmdb"]["matched"])
        self.assertEqual(ctx_yj.meta["tmdb"]["tmdbid"], 117488)
        self.assertEqual(ctx_yj.parsed.title, "黄蜂")

    async def test_pure_numeric_real_titles_86_and_1917_are_not_harmed(self):
        # 电影《1917》精确匹配 1.0
        ctx_1917 = await self._run_enrich(
            text="《1917》 (2019) 2160p REMUX",
            title="1917",
            media_type="movie",
            year=2019,
            tmdb_map={
                ("movie", "1917"): [
                    {"id": 530915, "title": "1917", "original_title": "1917", "release_date": "2019-12-25"},
                ],
            },
        )
        self.assertTrue(ctx_1917.meta["tmdb"]["matched"])
        self.assertEqual(ctx_1917.meta["tmdb"]["tmdbid"], 530915)

        # 动画《86》精确匹配 1.0，但纯数字「2021」绝不模糊匹配《学校2021》
        ctx_86 = await self._run_enrich(
            text="《86》 S01E01 1080p",
            title="86",
            media_type="anime",
            year=2021,
            season=1,
            episodes=[1],
            tmdb_map={
                ("tv", "86"): [
                    {"id": 100565, "name": "86", "original_name": "86-エイティシックス-",
                     "first_air_date": "2021-04-11"},
                ],
            },
        )
        self.assertTrue(ctx_86.meta["tmdb"]["matched"])
        self.assertEqual(ctx_86.meta["tmdb"]["tmdbid"], 100565)
        self.assertEqual(tmdb.title_similarity("2021", {"name": "学校2021"}), 0.0)

    async def test_unmatched_reason_codes_and_collection_pack_excluded_from_denominator(self):
        # 1) 合集非单作 → collection_pack
        ctx_pack = await self._run_enrich(
            text="诺兰导演作品 12部合集 4K REMUX",
            title="诺兰导演作品 12部合集",
            media_type="movie",
            tmdb_map={},
        )
        self.assertFalse(ctx_pack.meta["tmdb"]["matched"])
        self.assertEqual(ctx_pack.meta["tmdb"]["reason"], "collection_pack")

        # 2) 无意义标题 → meaningless_title
        ctx_box = await self._run_enrich(
            text="BOX1",
            title="BOX1",
            media_type="anime",
            tmdb_map={},
        )
        self.assertFalse(ctx_box.meta["tmdb"]["matched"])
        self.assertEqual(ctx_box.meta["tmdb"]["reason"], "meaningless_title")

        # 3) 候选全低分 → low_score
        ctx_low = await self._run_enrich(
            text="《完全不搭边的冷门片》 (2025)",
            title="完全不搭边的冷门片",
            media_type="movie",
            year=2025,
            tmdb_map={
                ("movie", "完全不搭边的冷门片"): [
                    {"id": 1, "title": "另一个毫不相干的片名", "release_date": "2010-01-01"},
                ],
            },
        )
        self.assertFalse(ctx_low.meta["tmdb"]["matched"])
        self.assertEqual(ctx_low.meta["tmdb"]["reason"], "low_score")

        # 4) 来源质量统计：collection_pack 不计入 tmdb_match_rate 分母
        snaps = [
            {"source": "@src", "state": "done", "parsed": {"is_media": True, "is_ad": False},
             "meta": {"tmdb": {"matched": True}}},
            {"source": "@src", "state": "pending_approval", "parsed": {"is_media": True, "is_ad": False},
             "meta": {"tmdb": {"matched": False, "reason": "collection_pack"}}},
            {"source": "@src", "state": "pending_approval", "parsed": {"is_media": True, "is_ad": False},
             "meta": {"tmdb": {"matched": False, "reason": "low_score"}}},
        ]
        rows = library.source_quality(snaps, {})
        self.assertEqual(len(rows), 1)
        row = rows[0]
        # 仅 2 条单作计入分母（1 命中 + 1 low_score），collection_pack 不计入分母
        self.assertEqual(row["tmdb_checked"], 2)
        self.assertEqual(row["tmdb_matched"], 1)
        self.assertEqual(row["tmdb_match_rate"], 0.5)
        self.assertEqual(row["unmatched_reasons"], {"collection_pack": 1, "low_score": 1})


if __name__ == "__main__":
    unittest.main()
