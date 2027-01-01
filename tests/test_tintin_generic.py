"""丁丁同类通用修复：季号错位校正、单文件多集、重复版本优选、年份误认防护。"""
from __future__ import annotations

import unittest

from reelay.core import inbox, tmdb
from reelay.core.contracts import NeedsManual, ParsedResource, PipelineContext, RawMessage
from reelay.core.media import seasons_of
from reelay.plugins.organizer import build_plan
from reelay.providers.storage.selection import _select_video_items

GB = 1_000_000_000


def _pack(season: int, episodes=range(1, 14)):
    return [{"id": f"s{season}e{ep}", "name": f"Tintin.S{season:02d}E{ep:02d}.1080p.mkv",
             "size": GB} for ep in episodes]


class SeasonCorrectionTests(unittest.TestCase):
    def test_mislabeled_season_pack_auto_corrected(self):
        parsed = ParsedResource(is_media=True, media_type="anime", title="丁丁历险记", season=1)
        sel = _select_video_items(_pack(3), parsed)
        self.assertEqual(sel["season"], 3)
        self.assertEqual(sel["season_corrected"], {"from": 1, "to": [3]})
        self.assertEqual(len(sel["pairs"]), 13)

    def test_wanted_missing_season_still_manual(self):
        parsed = ParsedResource(is_media=True, media_type="anime", title="丁丁历险记", season=1)
        with self.assertRaises(NeedsManual):
            _select_video_items(_pack(3), parsed,
                                hints={"wanted_pairs": [[1, 1]], "user_selected": True})

    def test_season_range_parse(self):
        self.assertEqual(seasons_of("Tintin S01-S03 1080p"), [1, 2, 3])
        self.assertEqual(seasons_of("Season 1-3"), [1, 2, 3])
        self.assertEqual(seasons_of("S02"), [2])


class MultiEpisodeFileTests(unittest.TestCase):
    def test_multi_episode_file_accepted_and_named(self):
        items = [
            {"id": "a", "name": "Tintin.S01E01-E02.1080p.mkv", "size": 2 * GB},
            {"id": "b", "name": "Tintin.S01E03-E04.1080p.mkv", "size": 2 * GB},
        ]
        parsed = ParsedResource(is_media=True, media_type="anime", title="丁丁历险记",
                                year=1991, season=1)
        sel = _select_video_items(items, parsed)
        self.assertEqual(sel["pairs"], [[1, 1], [1, 2], [1, 3], [1, 4]])
        self.assertEqual(sel["files"][0]["episodes"], [1, 2])
        mapping = {f["name"]: (f["season"], f["episode"], tuple(f.get("episodes") or [f["episode"]]))
                   for f in sel["files"]}
        plan = build_plan(parsed, items, mapping=mapping)
        self.assertIn("S01E01-E02", plan[0]["target_name"])

    def test_multi_partial_stored_manual(self):
        items = [{"id": "a", "name": "Tintin.S01E01-E02.1080p.mkv", "size": 2 * GB}]
        parsed = ParsedResource(is_media=True, media_type="anime", title="丁丁历险记", season=1)
        with self.assertRaises(NeedsManual):
            _select_video_items(items, parsed, stored=[[1, 1]])


class TmdbGuardTests(unittest.TestCase):
    def test_year_relax_requires_overlap(self):
        dirty = "丁丁历险记.The.Adventures.Of.Tintin.1991.S01-S03.1080p.BluRay.x264"
        cand = {"name": "大唐名相", "original_name": "大唐名相", "first_air_date": "1991-01-01"}
        # 相似度被字符巧合刷高时也不能靠年份放行；无重叠直接拒绝
        self.assertFalse(tmdb._title_overlap("完全无关的标题", cand))
        _, accepted = tmdb.score(dirty, 1991, cand)
        self.assertFalse(accepted)

    def test_year_relax_with_overlap_accepted(self):
        cand = {"name": "离巢的魔王城", "original_name": "すだちの魔王城",
                "first_air_date": "2027-01-01"}
        _, accepted = tmdb.score("启程的魔王城", 2027, cand)
        self.assertTrue(accepted)


def _ctx(task_id, season, size, seasons=None, text=""):
    parsed = ParsedResource(is_media=True, media_type="anime", title="丁丁历险记",
                            year=1991, season=season, resolution="1080p", size=size,
                            raw_fields={"tmdbid": 1570, "seasons": seasons or []})
    ctx = PipelineContext(task_id=task_id,
                          raw=RawMessage(source="mikan", msg_id=task_id, text=text))
    ctx.parsed = parsed
    return ctx


class DuplicateVersionTests(unittest.TestCase):
    def test_single_season_packs_beat_full_pack(self):
        contexts = [
            _ctx("s1", 1, "18.90 GB"),
            _ctx("s2", 2, "18.90 GB"),
            _ctx("s3", 3, "18.90 GB"),
            _ctx("full", 1, "23.80 GB", seasons=[1, 2, 3], text="Tintin S01-S03"),
        ]
        versions = inbox.pick_versions(contexts, {})
        self.assertTrue(versions["s1"]["best"])
        self.assertTrue(versions["s2"]["best"])
        self.assertTrue(versions["s3"]["best"])
        self.assertFalse(versions["full"]["best"])
        self.assertEqual(versions["full"]["count"], 4)


if __name__ == "__main__":
    unittest.main()
