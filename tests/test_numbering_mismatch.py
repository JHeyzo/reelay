"""文件集号与 TMDB 集号两套编号（分段集 vs 整集）时的集数口径。

实证：飞天小女警 (1998) TMDB 按 11 分钟分段编号（S01-S06 共 135），MAX 整集文件
按整集编号（13/13/12/11/15/15 共 79）。旧口径展示 S04 11/10、S05 15/33 缺 E16-E33，
tracker 还会把分段尾巴报成缺集。判定硬证据：某季已入库最大集号超过 TMDB 该季总数。
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from reelay.core import backfill, works
from reelay.core.service.catalog import CatalogMixin
from reelay.plugins.episode_tracker import missing_episodes

# 飞天小女警：TMDB 分段总数 vs MAX 整集文件数
TMDB_TOTALS = {1: 24, 2: 26, 3: 24, 4: 10, 5: 33, 6: 18}
OWNED = {s: list(range(1, n + 1)) for s, n in
         ((1, 13), (2, 13), (3, 12), (4, 11), (5, 15), (6, 15))}


class TestNumberingMismatch(unittest.TestCase):
    def test_overflow_season_proves_mismatch(self):
        self.assertTrue(works.numbering_mismatch(OWNED, TMDB_TOTALS))

    def test_half_owned_is_not_proof(self):
        # 只收了一半与编号不同长得一样，没有溢出季时不判定，缺集照常报
        owned = {1: list(range(1, 14)), 2: list(range(1, 14))}
        self.assertFalse(works.numbering_mismatch(owned, TMDB_TOTALS))
        self.assertFalse(works.numbering_mismatch({}, TMDB_TOTALS))
        self.assertFalse(works.numbering_mismatch(OWNED, {}))

    def test_tracker_only_reports_internal_gaps_when_mismatch(self):
        have = set(range(1, 16))
        self.assertEqual(
            missing_episodes(have, total=None, aired=33, from_first=True, mismatch=True), [])
        self.assertEqual(
            missing_episodes(have - {7}, total=None, aired=33, from_first=False, mismatch=True), [7])
        # 同一套编号时行为不变
        self.assertEqual(
            missing_episodes(have, total=None, aired=33, from_first=True),
            list(range(16, 34)))

    def _enrich(self, owned, totals):
        group = {
            "title": "飞天小女警", "media_type": "anime", "tmdb_kind": "tv", "tmdbid": 607,
            "seasons": {str(s): eps for s, eps in owned.items()},
            "season_totals": {str(s): v for s, v in totals.items()},
            "total_episodes": sum(totals.values()), "genre_ids": [16],
        }
        return CatalogMixin._enrich_group_display(
            object.__new__(CatalogMixin), group, tv_meta={}, movie_meta={}, sub_totals={})

    def test_library_display_uses_file_numbering_when_complete(self):
        out = self._enrich(OWNED, TMDB_TOTALS)
        self.assertTrue(out["season_totals_mismatch"])
        self.assertEqual(out["season_totals"],
                         {"1": 13, "2": 13, "3": 12, "4": 11, "5": 15, "6": 15})
        self.assertEqual(out["total_episodes"], 79)

    def test_library_display_drops_totals_when_not_all_seasons_owned(self):
        owned = {4: list(range(1, 12)), 5: list(range(1, 16))}
        out = self._enrich(owned, TMDB_TOTALS)
        self.assertTrue(out["season_totals_mismatch"])
        self.assertEqual(out["season_totals"], {})
        self.assertIsNone(out["total_episodes"])

    def test_library_display_unchanged_without_overflow(self):
        owned = {1: list(range(1, 14))}
        out = self._enrich(owned, {1: 24})
        self.assertFalse(out["season_totals_mismatch"])
        self.assertEqual(out["season_totals"], {"1": 24})
        self.assertEqual(out["total_episodes"], 24)


class TestBackfillMismatch(unittest.IsolatedAsyncioTestCase):
    async def test_subscription_missing_ignores_tmdb_segment_tail(self):
        stored = [
            {"work": works.identity("飞天小女警", tmdbid=607), "name": "飞天小女警",
             "season": season, "episodes": set(eps)}
            for season, eps in OWNED.items()
        ]
        service = SimpleNamespace(pipeline=SimpleNamespace(
            known_series=lambda: stored, cfg={}, query=lambda *_a, **_k: {}))
        sub = {"title": "飞天小女警", "season": 5, "tmdbid": 607, "total": 33,
               "media_type": "anime"}
        details = {"status": "Ended", "first_air_date": "1998-11-18",
                   "seasons": [{"season": s, "episodes": v} for s, v in TMDB_TOTALS.items()]}
        episodes = [{"episode": ep, "air_date": "2004-01-01"} for ep in range(1, 34)]
        with patch.object(backfill.tmdb, "api_key", return_value="x"), \
                patch.object(backfill.tmdb, "season_episodes", return_value=episodes), \
                patch.object(backfill.tmdb, "tv_details", return_value=details):
            info = await backfill.compute_subscription_missing(service, sub)
        self.assertTrue(info["numbering_mismatch"])
        self.assertEqual(info["missing"], [])
        self.assertEqual(info["total"], 15)
        self.assertIsNone(info["aired"])


if __name__ == "__main__":
    unittest.main()
