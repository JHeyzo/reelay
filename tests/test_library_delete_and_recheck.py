"""磁力自动蹲守、影库安全删除（移入回收站+清去重）与网盘文件浏览/删改回归测试。"""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from reelay.core.bootstrap import open_service
from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage, TaskState
from reelay.core.service import ConflictError
from reelay.core.worker import RECHECK_MAGNET_FIRST_SEC, Worker
from reelay.providers.storage.drive import _browse_listing
from reelay.providers.storage.p115 import P115Storage


def _make_done_ctx(
    task_id: str,
    *,
    title: str,
    tmdbid: int | None,
    media_type: str = "movie",
    year: int = 2024,
    season: int | None = None,
    episodes: list[int] | None = None,
    landed: list[dict] | None = None,
    manifest_files: list[dict] | None = None,
    pairs: list[list[int]] | None = None,
    share_code: str = "abc123",
    cid: str = "100",
    provider: str = "p115",
) -> PipelineContext:
    raw = RawMessage(source="@chan", msg_id=f"msg-{task_id}", text=f"《{title}》")
    ctx = PipelineContext(raw=raw, task_id=task_id)
    ctx.state = TaskState.DONE
    ctx.parsed = ParsedResource(
        is_media=True,
        confidence=0.95,
        media_type=media_type,
        title=title,
        year=year,
        season=season,
        episodes=list(episodes or []),
        share_code=share_code,
        raw_fields={"tmdbid": tmdbid} if tmdbid is not None else {},
    )
    ctx.save_dir_alias = "电影" if media_type == "movie" else "剧集"
    ctx.save_dir_cid = cid
    ctx.result = {"storage_verified": True}
    ctx.meta = {
        "tmdb": {"matched": tmdbid is not None, "kind": "tv" if media_type != "movie" else "movie"},
        "storage": {
            "provider": provider,
            "phase": "done",
            "landed": landed or [],
            "manifest": {
                "pairs": pairs or [],
                "files": manifest_files or [],
            },
            "identity": {
                "provider": provider,
                "cid": cid,
                "share_code": share_code,
                "title": title,
                "season": season if season is not None else 1,
                "episodes": list(episodes or []),
                "pairs": pairs or [],
            },
        },
        "organize": {
            "applied": True,
            "plan": [
                {"src_id": f["id"], "target_dir": title, "target_name": f["name"]}
                for f in (landed or [])
            ],
        },
    }
    return ctx


class MagnetRecheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_magnet_recheck_uses_faster_first_interval_and_higher_stable_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            svc = open_service(base)
            try:
                now = time.time()
                # 磁力任务停在 need_manual + receiving
                magnet_ctx = PipelineContext(
                    raw=RawMessage(source="btbtla", msg_id="m1", text="甜豌豆 S01E01"),
                    task_id="task-magnet-1",
                )
                magnet_ctx.state = TaskState.NEED_MANUAL
                magnet_ctx.parsed = ParsedResource(
                    is_media=True,
                    title="甜豌豆",
                    media_type="tv",
                    season=1,
                    episodes=[1],
                    magnet=[{"name": "Sweetpea.S01E01.mkv", "size": None, "hash": "aa" * 20, "url": "magnet:?xt=urn:btih:" + "aa" * 20}],
                )
                magnet_ctx.meta = {
                    "storage": {
                        "phase": "receiving",
                        "manifest": {"cloud_kind": "magnet", "staging_cid": 999, "to_cid": 100, "files": []},
                    }
                }
                svc.store.save_task(magnet_ctx, error="暂存目录有 0 项，115 云下载尚未落盘")

                # 150 秒后：磁力任务到期（>120s），普通 300s 还没到
                due_at_150 = svc.store.transfers_to_recheck(
                    now + 150, 300, 100, magnet_first_after=RECHECK_MAGNET_FIRST_SEC
                )
                self.assertEqual([c.task_id for _, c in due_at_150], ["task-magnet-1"])

                # inbox 和 get_task 正确透出 cloud_recheck
                inbox_items = svc.inbox(TaskState.NEED_MANUAL.value)["items"]
                self.assertEqual(len(inbox_items), 1)
                self.assertTrue(inbox_items[0]["cloud_recheck"]["active"])
                self.assertTrue(inbox_items[0]["cloud_recheck"]["is_magnet"])

                detail = svc.get_task("task-magnet-1")
                self.assertTrue(detail["cloud_recheck"]["active"])
                self.assertTrue(detail["cloud_recheck"]["is_magnet"])

                # Worker 执行首次复查：进入 QUEUED，next_at 约为 now+150 + 120
                worker = Worker(svc.pipeline, svc.store, concurrency=1)
                queued = await worker.recheck_transfers(now=now + 150)
                self.assertEqual(queued, 1)
                after = svc.store.get_task("task-magnet-1")
                self.assertEqual(after.state, TaskState.QUEUED)
                rec = after.meta["storage"]["auto_recheck"]
                self.assertEqual(rec["count"], 1)
                self.assertAlmostEqual(rec["next_at"], now + 150 + RECHECK_MAGNET_FIRST_SEC, delta=2.0)
            finally:
                svc.store.close()


class _FakeStorage:
    name = "p115"

    def __init__(self, *, result: dict | None = None, exc: Exception | None = None) -> None:
        self.calls: list[list[str]] = []
        self._result = result or {"trashed": [], "missing": []}
        self._exc = exc

    def trash_files(self, file_ids: list[str]) -> dict:
        self.calls.append(list(file_ids))
        if self._exc is not None:
            raise self._exc
        return self._result


class LibraryDeleteTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_library_work_trashes_exact_files_and_clears_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            svc = open_service(base)
            try:
                bad_ctx = _make_done_ctx(
                    "t-bad",
                    title="误入库电影",
                    tmdbid=55501,
                    media_type="movie",
                    year=2024,
                    landed=[{"id": "9001", "name": "Bad.Movie.2024.mkv", "size": 2 * 1024 ** 3}],
                    share_code="badshare1",
                )
                other_ctx = _make_done_ctx(
                    "t-other",
                    title="保留电影",
                    tmdbid=55502,
                    media_type="movie",
                    year=2024,
                    landed=[{"id": "9002", "name": "Keep.Movie.2024.mkv", "size": 3 * 1024 ** 3}],
                    share_code="keepshare2",
                )
                svc.store.accept_task(bad_ctx)
                svc.store.finish_transfer(bad_ctx)
                svc.store.accept_task(other_ctx)
                svc.store.finish_transfer(other_ctx)

                self.assertEqual(svc.library()["total_groups"], 2)
                self.assertTrue(svc.store.saved_share("badshare1", "100", "p115"))

                fake_storage = _FakeStorage(result={"trashed": ["9001"], "missing": []})
                svc.pipeline.reg.providers["storage"]["p115"] = fake_storage

                res = await svc.delete_library_work(
                    title="误入库电影", year=2024, tmdbid=55501, media_type="movie", tmdb_kind="movie",
                    delete_cloud_files=True,
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["deleted_tasks"], 1)
                self.assertEqual(res["trashed_files"], 1)
                self.assertEqual(fake_storage.calls, [["9001"]])

                # 影库只剩保留电影，误入库电影的分享去重也已清除
                lib = svc.library()
                self.assertEqual(lib["total_groups"], 1)
                self.assertEqual(lib["groups"][0]["title"], "保留电影")
                self.assertFalse(svc.store.saved_share("badshare1", "100", "p115"))
                self.assertEqual(svc.store.get_task("t-bad").state, TaskState.SKIPPED)
            finally:
                svc.store.close()

    async def test_delete_library_work_rolls_back_nothing_when_cloud_trash_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            svc = open_service(base)
            try:
                ctx = _make_done_ctx(
                    "t-fail",
                    title="测试片",
                    tmdbid=77701,
                    media_type="movie",
                    landed=[{"id": "8801", "name": "Test.2024.mkv", "size": 1024 ** 3}],
                    share_code="failshare",
                )
                svc.store.accept_task(ctx)
                svc.store.finish_transfer(ctx)

                fake_storage = _FakeStorage(exc=RuntimeError("115 凭证失效"))
                svc.pipeline.reg.providers["storage"]["p115"] = fake_storage

                with self.assertRaises(ConflictError):
                    await svc.delete_library_work(title="测试片", tmdbid=77701, media_type="movie", delete_cloud_files=True)

                # 数据库未动，防止账实不符
                self.assertEqual(svc.library()["total_groups"], 1)
                self.assertEqual(svc.store.get_task("t-fail").state, TaskState.DONE)
            finally:
                svc.store.close()

    async def test_delete_single_season_from_multi_season_pack_keeps_other_season(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            svc = open_service(base)
            try:
                pack = _make_done_ctx(
                    "t-pack",
                    title="多季合集剧",
                    tmdbid=88801,
                    media_type="tv",
                    season=1,
                    episodes=[1, 2],
                    landed=[
                        {"id": "7101", "name": "Show.S01E01.mkv", "size": 1024 ** 3},
                        {"id": "7201", "name": "Show.S02E01.mkv", "size": 1024 ** 3},
                    ],
                    manifest_files=[
                        {"id": "7101", "name": "Show.S01E01.mkv", "season": 1, "episode": 1},
                        {"id": "7201", "name": "Show.S02E01.mkv", "season": 2, "episode": 1},
                    ],
                    pairs=[[1, 1], [2, 1]],
                    share_code="packshare",
                )
                svc.store.accept_task(pack)
                svc.store.finish_transfer(pack)

                fake_storage = _FakeStorage(result={"trashed": ["7101"], "missing": []})
                svc.pipeline.reg.providers["storage"]["p115"] = fake_storage

                res = await svc.delete_library_work(
                    title="多季合集剧", tmdbid=88801, media_type="tv", tmdb_kind="tv", season=1, delete_cloud_files=True,
                )
                self.assertEqual(res["deleted_tasks"], 0)
                self.assertEqual(res["updated_tasks"], 1)
                self.assertEqual(fake_storage.calls, [["7101"]])

                # S02 仍保留在影库中
                lib = svc.library()
                self.assertEqual(lib["total_groups"], 1)
                self.assertEqual(lib["groups"][0]["episodes"], [1])
            finally:
                svc.store.close()


class StorageBrowseAndSafetyTests(unittest.TestCase):
    def test_browse_listing_includes_files_only_when_requested(self):
        raw = {
            "cid": "100",
            "path": [{"cid": "0", "name": "根目录"}, {"cid": "100", "name": "剧集"}],
            "count": 2,
            "data": [
                {"cid": "201", "n": "Sweetpea", "pid": "100"},
                {"fid": "301", "cid": "100", "n": "Sweetpea.S01E01.mkv", "s": 1234567890, "te": 1700000000},
            ],
        }
        dirs_only = _browse_listing(raw, "100", 0, 100, "cookie")
        self.assertEqual([d["id"] for d in dirs_only["items"]], ["201"])
        self.assertNotIn("files", dirs_only)

        with_files = _browse_listing(raw, "100", 0, 100, "cookie", include_files=True)
        self.assertEqual([d["id"] for d in with_files["items"]], ["201"])
        self.assertEqual(len(with_files["files"]), 1)
        self.assertEqual(with_files["files"][0]["id"], "301")
        self.assertEqual(with_files["files"][0]["size"], 1234567890)

    def test_p115_storage_blocks_root_trash_and_invalid_rename(self):
        storage = P115Storage()
        storage._auth = mock.MagicMock(has_oauth=True, has_cookie=True)

        # 根目录 0 与非法 ID 被静默过滤，不会发给 delete
        res = storage.trash_files(["0", "", "abc"])
        self.assertEqual(res, {"trashed": [], "missing": []})
        storage._auth.delete.assert_not_called()

        with self.assertRaises(ValueError):
            storage.rename_item("0", "bad")
        with self.assertRaises(ValueError):
            storage.rename_item("12345", "a/b.mkv")
        with self.assertRaises(ValueError):
            storage.rename_item("12345", "   ")


class BroadcastSafetyAndExternalProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_broadcast_web_sources_default_to_manual_even_when_global_auto(self):
        from reelay.core import paths
        from reelay.plugins.web_sources.adapters import reload_yaml_adapters

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sdir = tmp_path / "sites"
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "demo_site.yaml").write_text(
                "id: demo_site\nlabel: 示例站\nbase_url: https://demo.example\nmode: rss\nlisting:\n  path: /rss.xml\n",
                encoding="utf-8",
            )
            prev = paths.configured_data_dir()
            paths.use_data_dir(tmp_path)
            reload_yaml_adapters()
            try:
                svc = open_service(tmp_path)
                try:
                    class _ExtBroadcastPlugin:
                        name = "ext_chan"
                        provides = {"broadcast_sources": "broadcast_ids"}

                        def broadcast_ids(self) -> list[str]:
                            return ["ext_chan"]

                    svc.pipeline.reg.listeners.setdefault("ext_test", []).append(_ExtBroadcastPlugin())
                    svc.pipeline.cfg["defaults"]["approval_mode"] = "auto"
                    svc.pipeline.cfg["sources"] = []

                    # 普通 TG 频道仍继承全局 auto
                    self.assertEqual(svc.pipeline.rule_for("@my_tg_channel")["approval_mode"], "auto")
                    # 动态注册的网页站 / 外部广播插件未显式配置时默认强制 manual，防误灌 115
                    self.assertEqual(svc.pipeline.rule_for("demo_site")["approval_mode"], "manual")
                    self.assertEqual(svc.pipeline.rule_for("ext_chan")["approval_mode"], "manual")

                    # 显式单独配置 approval_mode: auto 时尊重用户显式配置
                    svc.pipeline.cfg["sources"] = [{"bot": "demo_site", "approval_mode": "auto"}]
                    self.assertEqual(svc.pipeline.rule_for("demo_site")["approval_mode"], "auto")
                finally:
                    svc.store.close()
            finally:
                paths.use_data_dir(prev)
                reload_yaml_adapters()

    async def test_external_media_search_runs_inside_pipeline_scope_for_proxy(self):
        from reelay.core import runtime

        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                svc.pipeline.cfg["proxy"] = {"url": "http://127.0.0.1:7890"}
                captured_proxy: list[str | None] = []

                class _ProxyProbePlugin:
                    name = "ext_chan"
                    provides = {
                        "list_media_sources": "list_sources",
                        "search_media_source": "search",
                    }

                    def list_sources(self) -> list[dict]:
                        return [{"id": "ext_chan", "label": "外部站", "enabled": True}]

                    def search(self, source_id: str, keyword: str) -> list[dict]:
                        captured_proxy.append((runtime.get("proxy") or {}).get("url"))
                        return []

                svc.pipeline.reg.listeners.setdefault("ext_test", []).append(_ProxyProbePlugin())
                res = await svc.media_search("测试片名", source="ext_chan")
                self.assertEqual(res["items"], [])
                self.assertEqual(captured_proxy, ["http://127.0.0.1:7890"])
            finally:
                svc.store.close()

    async def test_bulk_accepts_abandon_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                # 空或不存在的 task_id 不会触发不支持 action 的 ValueError，而是返回 stale 失败条目
                results = await svc.bulk("abandon", ["nonexistent-task"])
                self.assertEqual(len(results), 1)
                self.assertFalse(results[0]["ok"])
                self.assertTrue(results[0]["stale"])
            finally:
                svc.store.close()

    async def test_need_manual_and_rechecking_tasks_support_ignore_work_and_abandon(self):
        from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage, TaskState

        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                # 1) 构造一条处于 NEED_MANUAL 且有磁力 manifest 的任务
                manual = PipelineContext(
                    task_id="manual-2026",
                    raw=RawMessage(source="btbtla", msg_id="m-manual", text="2026 S01E01-E03"),
                    parsed=ParsedResource(
                        is_media=True, media_type="tv", title="2026", year=2026,
                        season=1, episodes=[1, 2, 3],
                        magnet=[{"url": "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "name": "2026"}],
                        raw_fields={"tmdbid": 202601},
                    ),
                    state=TaskState.NEED_MANUAL,
                )
                manual.ns("storage").update(
                    phase="receiving",
                    manifest={"staging_cid": 11, "to_cid": 22, "cloud_kind": "magnet", "files": [{"id": "aa"}]},
                )
                svc.store.accept_task(manual)
                svc.store.save_task(manual)

                # 2) 构造一条正在后台自动复查（QUEUED + auto_recheck_run）的同作品任务
                recheck = PipelineContext(
                    task_id="recheck-2026",
                    raw=RawMessage(source="btbtla", msg_id="m-recheck", text="2026 S01E04"),
                    parsed=ParsedResource(
                        is_media=True, media_type="tv", title="2026", year=2026,
                        season=1, episodes=[4],
                        magnet=[{"url": "magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "name": "2026.e04"}],
                        raw_fields={"tmdbid": 202601},
                    ),
                    state=TaskState.QUEUED,
                )
                recheck.ns("storage").update(
                    phase="receiving",
                    auto_recheck_run=True,
                    manifest={"staging_cid": 33, "to_cid": 22, "cloud_kind": "magnet", "files": [{"id": "bb"}]},
                )
                svc.store.accept_task(recheck)
                svc.store.save_task(recheck)

                # 待人工列表必须同时包含正在自动复查的任务，且都开放 ignore_work 与 abandon
                inbox_res = svc.inbox("need_manual")
                by_id = {item["task_id"]: item for item in inbox_res["items"]}
                self.assertIn("manual-2026", by_id)
                self.assertIn("recheck-2026", by_id)
                self.assertIn("ignore_work", by_id["manual-2026"]["actions"])
                self.assertIn("ignore_work", by_id["recheck-2026"]["actions"])
                self.assertIn("abandon", by_id["recheck-2026"]["actions"])

                # 点「不再接收」会拉黑作品，并一并取消待人工与正在复查的同作品任务
                res = await svc.ignore_work("manual-2026")
                self.assertEqual(res["work"]["title"], "2026")
                self.assertIn("manual-2026", res["abandoned"])
                self.assertIn("recheck-2026", res["abandoned"])
                after_manual = svc.store.get_task("manual-2026")
                after_recheck = svc.store.get_task("recheck-2026")
                self.assertTrue(after_manual.meta["storage"].get("abandon"))
                self.assertTrue(after_recheck.meta["storage"].get("abandon"))
                # 标记 abandon 后，不再出现在待人工列表里
                self.assertEqual(svc.inbox("need_manual")["items"], [])
            finally:
                svc.store.close()

    async def test_library_genres_totals_and_movie_collection_subscription(self):
        from reelay.core.contracts import Decision, ParsedResource, PipelineContext, RawMessage, TaskState
        from reelay.providers.decision import SubscriptionDecision

        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                # 1) 入库一部剧集（1/20 集）与一部电影（沙丘 1）
                tv_ctx = PipelineContext(
                    task_id="done-tv-1",
                    raw=RawMessage(source="@bot", msg_id="tv-1", text="悠长假期 S01E08"),
                    parsed=ParsedResource(
                        is_media=True, media_type="tv", title="悠长假期", year=2026,
                        season=1, episodes=[8], genre_ids=[18, 35],
                        raw_fields={"tmdbid": 5001, "season_totals": {"1": 20}, "total_episodes": 20},
                    ),
                    state=TaskState.DONE,
                )
                tv_ctx.ns("storage").update(
                    phase="stored",
                    landed=[{"id": "f1", "name": "S01E08.mkv", "size": 700_000_000}],
                    manifest={"pairs": [[1, 8]], "files": [{"id": "f1", "name": "S01E08.mkv", "season": 1, "episode": 8}]},
                )
                svc.store.accept_task(tv_ctx)
                svc.store.save_task(tv_ctx)

                mv_ctx = PipelineContext(
                    task_id="done-mv-1",
                    raw=RawMessage(source="@bot", msg_id="mv-1", text="沙丘 2021"),
                    parsed=ParsedResource(
                        is_media=True, media_type="movie", title="沙丘", year=2021, genre_ids=[878, 12],
                        raw_fields={"tmdbid": 438631},
                    ),
                    state=TaskState.DONE,
                )
                mv_ctx.ns("storage").update(phase="stored", landed=[{"id": "f2", "name": "Dune.mkv", "size": 5_000_000_000}])
                svc.store.accept_task(mv_ctx)
                svc.store.save_task(mv_ctx)

                lib = svc.library()
                by_title = {g["title"]: g for g in lib["groups"]}
                self.assertEqual(by_title["悠长假期"]["total_episodes"], 20)
                self.assertEqual(by_title["悠长假期"]["season_totals"], {"1": 20})
                self.assertIn("剧情", by_title["悠长假期"]["genres"])
                self.assertIn("喜剧", by_title["悠长假期"]["genres"])
                self.assertIn("科幻", by_title["沙丘"]["genres"])

                # 2) 追更续集电影《沙丘3》
                sub_res = await svc.add_subscription({"title": "沙丘3", "tmdbid": 999003, "media_type": "movie"})
                self.assertEqual(sub_res["subscription"]["media_type"], "movie")
                self.assertEqual(sub_res["subscription"]["season"], 0)

                # 3) 模拟 TMDB 返回沙丘系列合集（含已入库的沙丘1、未入库的沙丘2、待上映且已追更的沙丘3）
                fake_col = {
                    "genre_ids": [878, 12],
                    "collection": {
                        "id": 726871,
                        "name": "沙丘（系列）",
                        "parts": [
                            {"tmdbid": 438631, "title": "沙丘", "original_title": "Dune", "release_date": "2021-09-15", "year": 2021, "poster_path": None, "rating": 7.8, "overview": ""},
                            {"tmdbid": 693134, "title": "沙丘2", "original_title": "Dune: Part Two", "release_date": "2024-02-27", "year": 2024, "poster_path": None, "rating": 8.2, "overview": ""},
                            {"tmdbid": 999003, "title": "沙丘3", "original_title": "Dune: Messiah", "release_date": "2099-12-18", "year": 2099, "poster_path": None, "rating": None, "overview": ""},
                        ],
                    },
                }
                with mock.patch("reelay.core.tmdb.api_key", return_value="fake-key"), \
                        mock.patch("reelay.core.tmdb.movie_collection", return_value=fake_col):
                    meta = await svc.library_work_meta(tmdbid=438631, media_type="movie")
                col = meta["collection"]
                self.assertEqual(col["owned_count"], 1)
                self.assertEqual(col["total_count"], 3)
                parts = {p["tmdbid"]: p for p in col["parts"]}
                self.assertTrue(parts[438631]["in_library"])
                self.assertFalse(parts[693134]["in_library"])
                self.assertFalse(parts[693134]["upcoming"])
                self.assertTrue(parts[999003]["subscribed"])
                self.assertTrue(parts[999003]["upcoming"])

                # 4) 未来收到《沙丘3》资源时，SubscriptionDecision 自动放行入库
                incoming = PipelineContext(
                    task_id="incoming-dune3",
                    raw=RawMessage(source="btbtla", msg_id="m-dune3", text="沙丘3 2160p"),
                    parsed=ParsedResource(
                        is_media=True, media_type="movie", title="沙丘3", year=2099, confidence=1.0,
                        magnet=[{"url": "magnet:?xt=urn:btih:cccccccccccccccccccccccccccccccccccccccc", "name": "Dune3"}],
                        raw_fields={"tmdbid": 999003},
                    ),
                    source_rule={"approval_mode": "manual"},
                )
                incoming.ns("tmdb").update(matched=True, tmdbid=999003)
                with svc.pipeline.scope():
                    verdict = await SubscriptionDecision().decide(incoming)
                self.assertEqual(verdict, Decision.SAVE)
            finally:
                svc.store.close()


if __name__ == "__main__":
    unittest.main()
