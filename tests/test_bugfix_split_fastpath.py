"""拆包子任务快速通道、拆分幂等、失败不写整包候选与字幕严格匹配回归测试。

背景：大包拆分后每个子任务 prepare() 全量递归列整个分享只选 1 个文件（243 子任务列 243 遍
触发 115 风控）；子任务失败时把整包候选写回 manual_candidates，详情页退化成父包拆分 UI；
拆分无幂等，重复拆分产生重复子任务；单部任务拖全包字幕（实证 49 个）。
"""
from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import yaml

from reelay.core.bootstrap import open_service
from reelay.core.contracts import NeedsManual, ParsedResource, PipelineContext, RawMessage, ShareUnavailable, TaskState, TransferUncertain
from reelay.providers.storage import p115 as p115_module
from reelay.providers.storage.p115 import P115Storage, _await_landing, _split_fastpath_record, _strict_subtitles

CHOSEN = {"id": "801", "name": "Kung.Fu.Hustle.2004.1080p.mkv", "size": 3_000_000_000, "sha1": "SHA801"}


def _ctx(storage: dict, *, title: str = "功夫") -> PipelineContext:
    ctx = PipelineContext(
        raw=RawMessage(source="test", msg_id="m1", text="合集"),
        task_id="child-1",
        save_dir_alias="电影",
        save_dir_cid="100",
    )
    ctx.parsed = ParsedResource(
        is_media=True, media_type="movie", title=title, year=2004,
        share_code="swpack", receive_code="abcd",
    )
    ctx.meta = {"storage": dict(storage)}
    return ctx


def _storage() -> P115Storage:
    return P115Storage(auth=types.SimpleNamespace(cookie_client=lambda: object()))


class SplitFastpathPrepareTests(unittest.IsolatedAsyncioTestCase):
    async def test_split_file_fastpath_skips_listing(self):
        storage = _storage()
        storage._list_share_media_sync = mock.Mock(side_effect=AssertionError("快速通道不应全量列包"))
        staged: dict = {}

        def fake_stage(ctx, selection):
            staged.update(selection)
            return {"to_cid": 100, "staging_cid": 300, **selection}

        storage._stage_sync = fake_stage
        ctx = _ctx({
            "split_file": dict(CHOSEN),
            "split_file_id": "801",
            "selection_hints": {"movie_file": CHOSEN["name"], "user_selected": True},
            "manual_candidates": [{"id": "999", "name": "Other.mkv", "size": 1}],
            "manual_selection_needed": True,
        })
        manifest = await storage.prepare(ctx)
        storage._list_share_media_sync.assert_not_called()
        self.assertEqual([f["id"] for f in manifest["files"]], ["801"])
        self.assertEqual(manifest["files"][0]["size"], CHOSEN["size"])
        self.assertNotIn("subtitles", manifest)
        self.assertNotIn("manual_candidates", ctx.meta["storage"])
        self.assertNotIn("manual_selection_needed", ctx.meta["storage"])

    async def test_legacy_split_child_recovers_size_from_manual_candidates(self):
        """存量任务只有 split_file_id+hint：从失败时写回的候选补 size 后走快速通道并回填 split_file。"""
        storage = _storage()
        storage._list_share_media_sync = mock.Mock(side_effect=AssertionError("补齐 size 后不应列包"))
        storage._stage_sync = lambda ctx, selection: {"to_cid": 100, "staging_cid": 300, **selection}
        ctx = _ctx({
            "split_file_id": "801",
            "selection_hints": {"movie_file": CHOSEN["name"], "user_selected": True},
            "manual_candidates": [
                {"id": "802", "name": "Huge.Remux.2020.mkv", "size": 40_000_000_000},
                {"id": "801", "name": CHOSEN["name"], "size": CHOSEN["size"]},
            ],
            "manual_selection_needed": True,
        })
        manifest = await storage.prepare(ctx)
        storage._list_share_media_sync.assert_not_called()
        self.assertEqual([f["id"] for f in manifest["files"]], ["801"])
        self.assertEqual(ctx.meta["storage"]["split_file"]["size"], CHOSEN["size"])
        self.assertNotIn("manual_candidates", ctx.meta["storage"])

    def test_fastpath_record_requires_size_and_consistent_hints(self):
        # 无 size：落地核验要按 size 对账，不能走快速通道
        self.assertIsNone(_split_fastpath_record({
            "split_file_id": "801",
            "selection_hints": {"movie_file": CHOSEN["name"], "user_selected": True},
        }))
        # 用户改选了别的文件（hint 与 split_file 不一致）：交回列包筛选
        self.assertIsNone(_split_fastpath_record({
            "split_file": dict(CHOSEN),
            "selection_hints": {"movie_file": "Another.Movie.2010.mkv", "user_selected": True},
        }))
        # 多选 keep_files 不是单文件快速通道
        self.assertIsNone(_split_fastpath_record({
            "split_file": dict(CHOSEN),
            "selection_hints": {"keep_files": [CHOSEN["name"]], "user_selected": True},
        }))

    async def test_split_child_failure_writes_no_manual_candidates(self):
        storage = _storage()
        listing = [
            {"id": "802", "name": "Huge.Remux.2020.2160p.mkv", "size": 40_000_000_000, "sha1": None, "is_dir": False},
            {"id": "803", "name": "Another.Movie.2010.1080p.mkv", "size": 5_000_000_000, "sha1": None, "is_dir": False},
        ]
        storage._list_share_media_sync = mock.Mock(return_value=(listing, []))
        ctx = _ctx({
            "split_file_id": "801",
            "selection_hints": {"movie_file": CHOSEN["name"], "user_selected": True},
            "manual_candidates": [{"id": "802", "name": listing[0]["name"], "size": listing[0]["size"]}],
            "manual_selection_needed": True,
        })
        with self.assertRaises(NeedsManual) as caught:
            await storage.prepare(ctx)
        self.assertIn(CHOSEN["name"], str(caught.exception))
        self.assertNotIn("manual_candidates", ctx.meta["storage"])
        self.assertNotIn("manual_selection_needed", ctx.meta["storage"])

    async def test_ordinary_task_failure_still_writes_manual_candidates(self):
        storage = _storage()
        listing = [
            {"id": "802", "name": "Movie.A.2020.1080p.mkv", "size": 5_000_000_000, "sha1": None, "is_dir": False},
            {"id": "803", "name": "Movie.B.2010.1080p.mkv", "size": 5_000_000_000, "sha1": None, "is_dir": False},
        ]
        storage._list_share_media_sync = mock.Mock(return_value=(listing, []))
        ctx = _ctx({})
        with self.assertRaises(NeedsManual):
            await storage.prepare(ctx)
        self.assertEqual(len(ctx.meta["storage"]["manual_candidates"]), 2)
        self.assertTrue(ctx.meta["storage"]["manual_selection_needed"])

    async def test_split_child_only_carries_matching_subtitles(self):
        """存量子任务回退列包时也只搬本片字幕，不拖全包字幕。"""
        storage = _storage()
        chosen = {**CHOSEN, "size": 40_000_000_000, "is_dir": False}
        listing = [
            chosen,
            {"id": "802", "name": "Other.Movie.2010.1080p.mkv", "size": 5_000_000_000, "sha1": None, "is_dir": False},
        ]
        subs = [
            {"id": "s1", "name": "Kung.Fu.Hustle.2004.1080p.zh.srt", "size": 100, "sha1": None, "is_dir": False},
            {"id": "s2", "name": "Other.Movie.2010.1080p.zh.srt", "size": 100, "sha1": None, "is_dir": False},
            {"id": "s3", "name": "Chinese.srt", "size": 100, "sha1": None, "is_dir": False},
            {"id": "s4", "name": "功夫.chs.ass", "size": 100, "sha1": None, "is_dir": False},
        ]
        storage._list_share_media_sync = mock.Mock(return_value=(listing, subs))
        storage._stage_sync = lambda ctx, selection: {"to_cid": 100, "staging_cid": 300, **selection}
        ctx = _ctx({
            "split_file_id": "801",
            "selection_hints": {"movie_file": CHOSEN["name"], "user_selected": True},
        })
        manifest = await storage.prepare(ctx)
        self.assertEqual(
            sorted(s["name"] for s in manifest["subtitles"]),
            ["Kung.Fu.Hustle.2004.1080p.zh.srt", "功夫.chs.ass"],
        )

    def test_strict_subtitles_rejects_whole_pack(self):
        subs = [{"id": str(i), "name": f"Movie.{i}.zh.srt"} for i in range(49)]
        subs.append({"id": "hit", "name": "Kung.Fu.Hustle.2004.1080p.srt"})
        matched = _strict_subtitles([dict(CHOSEN)], subs, "功夫")
        self.assertEqual([s["id"] for s in matched], ["hit"])

    def test_await_landing_backoff_5s_double_cap_30s(self):
        delays: list[float] = []
        calls = {"n": 0}

        def verify():
            calls["n"] += 1
            if calls["n"] <= 4:
                raise TransferUncertain("还没落地")
            return "ok"

        with (
            mock.patch.object(p115_module, "wait_cancel", side_effect=lambda d: delays.append(d) or False),
            mock.patch.object(p115_module, "cancelled", return_value=False),
        ):
            self.assertEqual(_await_landing(verify, 180.0), "ok")
        self.assertEqual(delays, [5.0, 10.0, 20.0, 30.0])


class ShareListingCacheTests(unittest.IsolatedAsyncioTestCase):
    """存量拆包子任务回退列包：同一分享只真列一次，其余命中缓存并回填 split_file。"""

    LISTING = [
        {"id": "801", "name": "Kung.Fu.Hustle.2004.1080p.mkv", "size": 3_000_000_000, "sha1": "SHA801", "is_dir": False},
        {"id": "802", "name": "Curry.Pepper.1990.1080p.mkv", "size": 2_000_000_000, "sha1": "SHA802", "is_dir": False},
        {"id": "803", "name": "Fight.Back.To.School.1991.1080p.mkv", "size": 2_500_000_000, "sha1": "SHA803", "is_dir": False},
    ]

    def _cached_storage(self, listings):
        storage = _storage()
        storage._stage_sync = lambda ctx, selection: {"to_cid": 100, "staging_cid": 300, **selection}
        collect = mock.Mock(side_effect=[([dict(v) for v in x], []) for x in listings])
        storage._collect_share_media = collect
        return storage, collect

    def _legacy_ctx(self, file_id, name, title):
        return _ctx({
            "split_file_id": file_id,
            "selection_hints": {"movie_file": name, "user_selected": True},
        }, title=title)

    async def test_same_share_children_list_once_and_backfill_split_file(self):
        storage, collect = self._cached_storage([self.LISTING])
        with mock.patch.object(p115_module, "share_problem", return_value=None) as problem:
            for file_id, name, title, size in [
                ("801", self.LISTING[0]["name"], "功夫", 3_000_000_000),
                ("802", self.LISTING[1]["name"], "咖喱辣椒", 2_000_000_000),
                ("803", self.LISTING[2]["name"], "逃学威龙", 2_500_000_000),
            ]:
                ctx = self._legacy_ctx(file_id, name, title)
                manifest = await storage.prepare(ctx)
                self.assertEqual([f["id"] for f in manifest["files"]], [file_id])
                # 命中/列包后回填完整 split_file，后续重试走快速通道不再列包
                self.assertEqual(ctx.meta["storage"]["split_file"]["size"], size)
                self.assertEqual(ctx.meta["storage"]["split_file_id"], file_id)
        collect.assert_called_once()
        problem.assert_called_once()  # 缓存命中连 share_problem 都不再打 115

    def test_cache_ttl_expiry_and_lenient_isolation(self):
        storage, collect = self._cached_storage([self.LISTING, self.LISTING, self.LISTING, self.LISTING])
        ctx = self._legacy_ctx("801", self.LISTING[0]["name"], "功夫")
        with mock.patch.object(p115_module, "share_problem", return_value=None):
            first = storage._list_share_media_sync(ctx)
            self.assertFalse(first.cache_hit)
            first[0][0]["name"] = "mutated.mkv"  # 返回的是副本，污染不了缓存
            hit = storage._list_share_media_sync(ctx)
            self.assertTrue(hit.cache_hit)
            self.assertEqual(hit[0][0]["name"], self.LISTING[0]["name"])
            # lenient 清单与完整清单分开缓存，不能互相冒充
            self.assertFalse(storage._list_share_media_sync(ctx, lenient=True).cache_hit)
            # TTL 过期后真列
            key = storage._share_listing_cache_key("swpack", "abcd", False)
            expires, videos, subs = storage._share_listing_cache[key]
            storage._share_listing_cache[key] = (0.0, videos, subs)
            self.assertFalse(storage._list_share_media_sync(ctx).cache_hit)
            # 普通任务永远真列（同分享可能更新了新集），但列完刷新缓存供子任务命中
            self.assertFalse(storage._list_share_media_sync(_ctx({})).cache_hit)
            self.assertTrue(storage._list_share_media_sync(ctx).cache_hit)
        self.assertEqual(collect.call_count, 4)


    def test_dedupe_queued_split_children_keeps_one_and_skips_done_overlap(self):
        """存量重复拆包子任务启动去重：同文件多条 queued 只留字段最全的一条，已入库的直接 skip。"""
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.yaml").write_text(
                yaml.safe_dump({"save_dirs": {"默认": "100", "电影": "100"},
                                "defaults": {"storage": "p115", "save_to": "默认", "parser": "regex"}},
                               allow_unicode=True), encoding="utf-8")
            svc = open_service(data)
            try:
                def child(task_id, file_id, name, *, state=TaskState.QUEUED, complete=False):
                    ctx = _ctx({"split_file_id": file_id,
                                "selection_hints": {"movie_file": name, "user_selected": True}})
                    ctx.task_id = task_id
                    ctx.state = state
                    ctx.meta["task"] = {"split_from": "parent-pack"}
                    if complete:
                        ctx.meta["storage"]["split_file"] = {
                            "id": file_id, "name": name, "size": 1000, "sha1": "SHA"}
                    svc.store.save_task(ctx)
                    return ctx

                child("dup-legacy", "801", self.LISTING[0]["name"])
                child("dup-complete", "801", self.LISTING[0]["name"], complete=True)
                child("single", "802", self.LISTING[1]["name"])
                child("done-one", "803", self.LISTING[2]["name"], state=TaskState.DONE)
                child("queued-done-overlap", "803", self.LISTING[2]["name"])
                ordinary = _ctx({})
                ordinary.task_id = "ordinary"
                ordinary.state = TaskState.QUEUED
                svc.store.save_task(ordinary)

                result = svc.store.dedupe_queued_split_children()
                self.assertEqual(result, {"queued": 5, "unique": 3, "skipped": 2, "done_overlap": 1})
                states = {tid: svc.store.get_task(tid).state for tid in
                          ["dup-legacy", "dup-complete", "single", "queued-done-overlap", "ordinary"]}
                self.assertEqual(states["dup-complete"], TaskState.QUEUED)  # 字段最全的保留
                self.assertEqual(states["dup-legacy"], TaskState.SKIPPED)
                self.assertEqual(states["single"], TaskState.QUEUED)
                self.assertEqual(states["queued-done-overlap"], TaskState.SKIPPED)
                self.assertEqual(states["ordinary"], TaskState.QUEUED)
                self.assertIn("保留 dup-complete", svc.store.get_task_record("dup-legacy")["error"])
                # 幂等：再跑一次不再跳过
                self.assertEqual(svc.store.dedupe_queued_split_children()["skipped"], 0)
            finally:
                svc.store.close()

    async def test_stale_cache_missing_identity_relists_once(self):
        """分享内容变化后缓存里没有已选文件：失效重列一次，不能误判校验失败。"""
        storage, collect = self._cached_storage([self.LISTING[:1], self.LISTING])
        with mock.patch.object(p115_module, "share_problem", return_value=None):
            await storage.prepare(self._legacy_ctx("801", self.LISTING[0]["name"], "功夫"))
            ctx = self._legacy_ctx("802", self.LISTING[1]["name"], "咖喱辣椒")
            manifest = await storage.prepare(ctx)
        self.assertEqual([f["id"] for f in manifest["files"]], ["802"])
        self.assertEqual(ctx.meta["storage"]["split_file"]["size"], 2_000_000_000)
        self.assertEqual(collect.call_count, 2)

    def test_listing_failure_not_cached(self):
        storage, collect = self._cached_storage([self.LISTING])
        ctx = self._legacy_ctx("801", self.LISTING[0]["name"], "功夫")
        with mock.patch.object(p115_module, "share_problem", side_effect=["分享已取消", None]):
            with self.assertRaises(ShareUnavailable):
                storage._list_share_media_sync(ctx)
            self.assertFalse(storage._list_share_media_sync(ctx).cache_hit)
            self.assertTrue(storage._list_share_media_sync(ctx).cache_hit)
        collect.assert_called_once()


class SplitIdempotencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_split_twice_creates_no_duplicate_children_and_persists_split_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "config.yaml").write_text(
                yaml.safe_dump(
                    {
                        "save_dirs": {"默认": "100", "电影": "100"},
                        "defaults": {"storage": "p115", "save_to": "默认", "parser": "regex"},
                        "tmdb": {"language": "zh-CN"},
                        "plugins": {"organizer": {"enabled": True, "layout": "category"}},
                    },
                    allow_unicode=True,
                ),
                encoding="utf-8",
            )
            svc = open_service(data)
            try:
                share_videos = [
                    {"id": "801", "name": "Kung.Fu.Hustle.2004.1080p.mkv", "size": 3_000_000_000, "sha1": "SHA801"},
                    {"id": "802", "name": "Curry.Pepper.1990.1080p.mkv", "size": 2_000_000_000, "sha1": "SHA802"},
                ]

                class _FakeShareStorage:
                    name = "p115"

                    async def list_share_videos(self, _ctx):
                        return list(share_videos)

                fake_storage = _FakeShareStorage()
                svc.pipeline.services.storage_for = lambda _ctx: fake_storage
                svc.pipeline.reg.get_provider = lambda kind, name: fake_storage if kind == "storage" else None

                parent = PipelineContext(
                    raw=RawMessage(source="test", msg_id="pack-1", text="老港片合集"),
                    task_id="parent-pack",
                    save_dir_alias="电影",
                    save_dir_cid="100",
                )
                parent.state = TaskState.FAILED
                parent.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="老港片合集",
                    share_code="swpack", receive_code="abcd",
                )
                svc.store.save_task(parent, error="电影分享包含 2 个正片候选")

                items = [
                    {"file_id": "801", "file_name": share_videos[0]["name"], "title": "功夫", "year": 2004},
                    {"file_id": "802", "file_name": share_videos[1]["name"], "title": "咖喱辣椒", "year": 1990},
                ]
                first = await svc.split_collection_files("parent-pack", items)
                self.assertEqual(first["created_count"], 2)
                self.assertEqual(first["existing_count"], 0)
                first_ids = [c["task_id"] for c in first["children"]]
                # 子任务 id 格式与普通任务一致（12 位 hex），且选择上下文完整持久化
                for child_id in first_ids:
                    self.assertEqual(len(child_id), 12)
                    int(child_id, 16)
                child = svc.store.get_task(first_ids[0])
                assert child is not None
                self.assertEqual(child.meta["storage"]["split_file"], {
                    "id": "801", "name": share_videos[0]["name"],
                    "size": 3_000_000_000, "sha1": "SHA801",
                })
                self.assertEqual(child.meta["storage"]["split_file_id"], "801")
                self.assertEqual(
                    child.meta["storage"]["selection_hints"],
                    {"movie_file": share_videos[0]["name"], "user_selected": True},
                )
                total_after_first = sum(svc.store.counts_by_state().values())

                # 模拟拆分中途崩溃：子任务已落库、父任务还没收尾，重启后重试同一拆分
                crashed_parent = svc.store.get_task("parent-pack")
                assert crashed_parent is not None
                crashed_parent.state = TaskState.FAILED
                crashed_parent.meta["storage"].pop("phase", None)
                crashed_parent.meta["storage"].pop("split_children", None)
                svc.store.save_task(crashed_parent, error="电影分享包含 2 个正片候选")

                second = await svc.split_collection_files("parent-pack", items)
                self.assertEqual(second["created_count"], 2)
                self.assertEqual(second["existing_count"], 2)
                self.assertEqual([c["task_id"] for c in second["children"]], first_ids)
                self.assertTrue(all(c["existing"] for c in second["children"]))
                self.assertEqual(sum(svc.store.counts_by_state().values()), total_after_first)

                # 详情接口：拆包子任务输出 split 上下文且不输出整包候选
                detail = svc.get_task(first_ids[0])
                self.assertEqual(detail["manual_candidates"], [])
                self.assertEqual(detail["split_context"]["split_file"]["id"], "801")
                self.assertEqual(detail["split_context"]["split_from"], "parent-pack")
                self.assertEqual(
                    detail["split_context"]["selection_hints"]["movie_file"], share_videos[0]["name"])
            finally:
                svc.store.close()


if __name__ == "__main__":
    unittest.main()
