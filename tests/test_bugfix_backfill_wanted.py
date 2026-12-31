"""Bug3 回归：缺集补集时多集包识别勾选单集（wanted_pairs 全链路持久化）。

实证场景：心诉缺 E24/E29，源里没有单集条目、只有多集包/全集包时，
一键补齐应能选中包并只转存缺集，而不是报「暂未收录所缺集数」或整包重复入库。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelay.core import backfill, tmdb
from reelay.core.bootstrap import open_service
from reelay.core.contracts import TaskState


def _item(item_id: str, name: str, episodes: list[int] | None = None, **kw) -> dict:
    item = {
        "item_id": item_id,
        "name": name,
        "resolution": kw.pop("resolution", "1080p"),
        "season": kw.pop("season", 1),
        "has_magnet": True,
        "has_ed2k": False,
    }
    if episodes is not None:
        item["episodes"] = episodes
    item.update(kw)
    return item


def _resources(items: list[dict]) -> list[dict]:
    return [{"source": "btbtla", "id": "r1", "items": items}]


class SelectBackfillWantedTests(unittest.TestCase):
    def test_missing_one_episode_only_multi_pack_is_selected(self) -> None:
        picks = backfill.select_backfill_candidates(
            [24],
            _resources([
                _item("pack2124", "心诉.S01E21-E24.1080p.WEB-DL", [21, 22, 23, 24]),
            ]),
            season=1,
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["item_id"], "pack2124")
        self.assertEqual(picks[0]["episodes"], [24])
        self.assertEqual(picks[0]["wanted_pairs"], [[1, 24]])
        self.assertTrue(picks[0]["is_pack"])
        self.assertFalse(picks[0]["presumed_coverage"])

    def test_missing_one_episode_only_complete_pack_without_episode_numbers(self) -> None:
        picks = backfill.select_backfill_candidates(
            [24],
            _resources([
                _item("complete", "心诉 第一季 全集 1080p.WEB-DL"),
            ]),
            season=1,
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["item_id"], "complete")
        self.assertEqual(picks[0]["episodes"], [24])
        self.assertEqual(picks[0]["wanted_pairs"], [[1, 24]])
        self.assertTrue(picks[0]["is_pack"])
        self.assertTrue(picks[0]["presumed_coverage"])

    def test_missing_two_episodes_pack_sorted_by_extra_episodes(self) -> None:
        # 缺 E24/E29、无单集包：多余集更少的包优先，即使另一包画质更高
        picks = backfill.select_backfill_candidates(
            [24, 29],
            _resources([
                _item("wide2160", "心诉.S01E21-E30.2160p.WEB-DL", list(range(21, 31)),
                      resolution="2160p"),
                _item("tight1080", "心诉.S01E23-E29.1080p.WEB-DL", list(range(23, 30))),
            ]),
            season=1,
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["item_id"], "tight1080")
        self.assertEqual(picks[0]["episodes"], [24, 29])
        self.assertEqual(picks[0]["wanted_pairs"], [[1, 24], [1, 29]])

        # 缺 1 集时同理：E21-E24（多余 3 集）优于 E01-E24（多余 23 集）
        picks_one = backfill.select_backfill_candidates(
            [24],
            _resources([
                _item("full2160", "心诉.S01E01-E24.2160p.WEB-DL", list(range(1, 25)),
                      resolution="2160p"),
                _item("part1080", "心诉.S01E21-E24.1080p.WEB-DL", [21, 22, 23, 24]),
            ]),
            season=1,
        )
        self.assertEqual([p["item_id"] for p in picks_one], ["part1080"])

    def test_single_episode_still_preferred_and_dead_single_yields_to_pack(self) -> None:
        resources = _resources([
            _item("pack2124", "心诉.S01E21-E24.1080p.WEB-DL", [21, 22, 23, 24]),
            _item("ep24", "心诉.S01E24.1080p.WEB-DL", [24]),
        ])
        picks = backfill.select_backfill_candidates([24], resources, season=1)
        self.assertEqual([p["item_id"] for p in picks], ["ep24"])
        self.assertFalse(picks[0]["is_pack"])

        probes = {("btbtla", "r1"): {"ep24": {"seeders": 0, "status": "dead"}}}
        picks_dead = backfill.select_backfill_candidates([24], resources, season=1, probes=probes)
        self.assertEqual([p["item_id"] for p in picks_dead], ["pack2124"])


class _PackMediaPlugin:
    """模拟外部资源渠道：只有一个 E21-E24 多集包条目。"""

    name = "ext_pack"
    label = "外部资源站"
    ui_category = "media_source"
    provides = {
        "list_media_sources": "list_sources",
        "search_media_source": "search_source",
        "fetch_media_resource": "fetch_resource",
        "resolve_media_items": "resolve_items",
    }

    def list_sources(self) -> list[dict]:
        return [{"id": "ext_pack", "label": "外部资源站", "enabled": True}]

    def search_source(self, source_id: str, query: str) -> list[dict]:
        return [{"source": "ext_pack", "id": "r1", "title": "心诉", "year": 2026}]

    def fetch_resource(self, source_id: str, rid: str) -> dict:
        return {
            "source": "ext_pack",
            "id": rid,
            "title": "心诉",
            "media_type": "tv",
            "seasons": [1],
            "resolutions": ["1080p"],
            "items": [_item("pack2124", "心诉.S01E21-E24.1080p.WEB-DL", [21, 22, 23, 24])],
        }

    def resolve_items(self, source_id: str, rid: str, item_ids: list[str],
                      *, season: int | None = None) -> dict:
        url = "magnet:?xt=urn:btih:" + "cd" * 20
        return {
            "source": "ext_pack",
            "text": "《心诉》 [剧集] 第1季\n" + url,
            "urls": [url],
            "extra": {
                "structured_source": True,
                "structured_media": {
                    "title": "心诉",
                    "media_type": "tv",
                    "year": 2026,
                    "season": 1,
                    "episodes": [21, 22, 23, 24],
                    "resolution": "1080p",
                    "source_label": "外部资源站",
                },
            },
        }


class WantedPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_media_submit_persists_wanted_pairs_to_task_selection_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                svc.pipeline.cfg["save_dirs"] = {"默认": "100", "剧集": "200"}
                svc.pipeline.save_dirs = {"默认": "100", "剧集": "200"}
                svc.pipeline.reg.listeners.setdefault("ext_pack", []).append(_PackMediaPlugin())

                with mock.patch.object(tmdb, "api_key", return_value=None):
                    task = await svc.media_submit(
                        "ext_pack", "r1", ["pack2124"],
                        season=1, wanted_episodes=[24],
                    )
                self.assertEqual(task["state"], TaskState.QUEUED.value)

                ctx = svc.store.get_task(task["task_id"])
                self.assertIsNotNone(ctx)
                hints = ctx.ns("storage").get("selection_hints")
                self.assertEqual(hints, {
                    "wanted_pairs": [[1, 24]],
                    "wanted_episodes": [24],
                    "user_selected": True,
                })
                # extra 双写：原始消息里也留一份兜底
                self.assertEqual(ctx.raw.extra.get("selection_hints"), hints)
                self.assertEqual(
                    ctx.raw.extra["structured_media"]["wanted_episodes"], [24],
                )
            finally:
                svc.store.close()

    async def test_run_backfill_submits_pack_with_wanted_pairs(self) -> None:
        submitted: list[dict] = []

        class _FakePipeline:
            cfg: dict = {}

        class _FakeService:
            pipeline = _FakePipeline()

            async def media_sources(self):
                return [{"id": "btbtla", "label": "BT影视", "enabled": True}]

            async def media_search(self, query, *, source="all"):
                return {
                    "items": [{
                        "source": "btbtla", "id": "r1", "title": "心诉",
                        "original_title": "", "year": 2026, "media_type": "tv",
                    }],
                    "sources": {"btbtla": {"ok": True, "count": 1, "note": ""}},
                }

            async def media_resource(self, source, rid):
                return {
                    "source": source, "id": rid, "title": "心诉",
                    "items": [_item("pack2124", "心诉.S01E21-E24.1080p.WEB-DL",
                                    [21, 22, 23, 24])],
                }

            async def media_submit(self, source, rid, item_ids, **kwargs):
                submitted.append({"source": source, "id": rid,
                                  "item_ids": list(item_ids), **kwargs})
                return {"task_id": "t-1"}

        info = {
            "have": list(range(1, 24)),
            "aired": 24,
            "total": 30,
            "missing": [24],
            "original_title": "",
            "year": 2026,
            "tmdb_checked": True,
        }
        sub = {"id": 1, "title": "心诉", "season": 1, "media_type": "tv", "tmdbid": 1}
        with mock.patch.object(
            backfill, "compute_subscription_missing",
            new=mock.AsyncMock(return_value=info),
        ):
            res = await backfill.run_backfill(
                _FakeService(), sub, probe_trackers=False,
            )

        self.assertEqual(res["submitted_episodes"], [24])
        self.assertEqual(res["unmatched_episodes"], [])
        self.assertEqual(len(submitted), 1)
        self.assertEqual(submitted[0]["item_ids"], ["pack2124"])
        self.assertEqual(submitted[0]["wanted_episodes"], [24])
        self.assertEqual(submitted[0]["wanted_pairs"], [[1, 24]])
        self.assertEqual(res["tasks"][0]["names"], ["心诉.S01E21-E24.1080p.WEB-DL"])
        self.assertTrue(res["tasks"][0]["is_pack"])


if __name__ == "__main__":
    unittest.main()
