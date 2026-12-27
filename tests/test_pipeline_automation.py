"""全链路自动化与护栏测试：外挂字幕随视频搬运、下游防抖同步、Jellyfin 精准落地核验、磁力僵死顶替护栏与追剧一键补齐。"""
from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from reelay.core import (
    backfill,
    config,
    downstream,
    media,
    media_server,
    secret_store,
    supersede,
)
from reelay.core.bootstrap import open_service
from reelay.core.contracts import Decision, ParsedResource, PipelineContext, RawMessage, TaskState
from reelay.plugins.organizer import Organizer
from reelay.providers.decision import DefaultDecision
from reelay.providers.storage.p115 import P115Storage


class SubtitleTransferTests(unittest.TestCase):
    def test_subtitle_suffix_preserves_language_tags(self) -> None:
        self.assertEqual(
            media.subtitle_suffix("Show.S01E05.1080p.zh-hans.ass", "Show.S01E05.1080p.mkv"),
            ".zh-hans.ass",
        )
        self.assertEqual(
            media.subtitle_suffix("Show.S01E05.srt", "Show.S01E05.mkv"),
            ".srt",
        )
        self.assertEqual(
            media.subtitle_suffix("2_Chinese.srt", "Movie.2025.mkv"),
            ".zh.srt",
        )

    def test_match_subtitles_by_stem_episode_and_single_video(self) -> None:
        videos = [
            {"id": 101, "name": "Severance.S01E01.1080p.mkv", "season": 1, "episode": 1},
            {"id": 102, "name": "Severance.S01E02.1080p.mkv", "season": 1, "episode": 2},
        ]
        subs = [
            {"id": 201, "name": "Severance.S01E01.1080p.zh.ass"},
            {"id": 202, "name": "S01E02.chs.srt"},
            {"id": 203, "name": "readme.txt"},
        ]
        matched = media.match_subtitles_to_videos(videos, subs)
        self.assertEqual(len(matched), 2)
        by_id = {m["id"]: m["video_name"] for m in matched}
        self.assertEqual(by_id[201], "Severance.S01E01.1080p.mkv")
        self.assertEqual(by_id[202], "Severance.S01E02.1080p.mkv")

    def test_organizer_moves_and_renames_subtitles_alongside_video(self) -> None:
        class _FakeDrive:
            def __init__(self) -> None:
                self.dirs: dict[int, list[dict]] = {0: [], 99: [
                    {"id": 10, "name": "Show.S01E05.1080p.mkv", "is_dir": False, "size": 5000, "parent_id": 99},
                    {"id": 11, "name": "Show.S01E05.1080p.zh.ass", "is_dir": False, "size": 200, "parent_id": 99},
                    {"id": 12, "name": "Show.S01E05.1080p.srt", "is_dir": False, "size": 180, "parent_id": 99},
                ]}
                self.files: dict[int, dict] = {f["id"]: dict(f) for f in self.dirs[99]}
                self.next_id = 100

            def iterdir(self, cid: int) -> list[dict]:
                return list(self.dirs.get(int(cid), []))

            def mkdir(self, parent: int, name: str) -> int:
                nid = self.next_id
                self.next_id += 1
                self.dirs.setdefault(int(parent), []).append({"id": nid, "name": name, "is_dir": True})
                self.dirs[nid] = []
                return nid

            def get_attr(self, fid: int) -> dict:
                return dict(self.files[int(fid)])

            def rename(self, fid: int, new_name: str) -> None:
                f = self.files[int(fid)]
                f["name"] = new_name
                for entry in self.dirs.get(int(f["parent_id"]), []):
                    if entry["id"] == int(fid):
                        entry["name"] = new_name

            def move(self, fid: int, target_cid: int) -> None:
                f = self.files[int(fid)]
                old_pid = int(f["parent_id"])
                self.dirs[old_pid] = [e for e in self.dirs.get(old_pid, []) if e["id"] != int(fid)]
                f["parent_id"] = int(target_cid)
                self.dirs.setdefault(int(target_cid), []).append(dict(f))

            def delete(self, fids: list[int]) -> None:
                for fid in fids:
                    self.dirs.pop(int(fid), None)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                drive = _FakeDrive()
                ctx = PipelineContext(raw=RawMessage(source="tg", msg_id="sub-1", text="t"))
                ctx.save_dir_cid = "0"
                ctx.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="人生切割术", year=2022,
                    season=1, episodes=[5], resolution="1080p",
                )
                ctx.ns("storage")["landed"] = [
                    {"id": 10, "name": "Show.S01E05.1080p.mkv", "size": 5000, "is_dir": False},
                ]
                ctx.ns("storage")["subtitles"] = [
                    {"id": 11, "name": "Show.S01E05.1080p.zh.ass", "video_name": "Show.S01E05.1080p.mkv"},
                    {"id": 12, "name": "Show.S01E05.1080p.srt", "video_name": "Show.S01E05.1080p.mkv"},
                ]
                org = Organizer()
                with svc.pipeline.scope(ctx):
                    asyncio.run(org.prepare(ctx))
                    org._apply_sync(ctx, ctx.parsed, ctx.ns("organize")["plan"], drive)
                vid_final = drive.get_attr(10)
                sub1_final = drive.get_attr(11)
                sub2_final = drive.get_attr(12)
                self.assertEqual(sub1_final["parent_id"], vid_final["parent_id"])
                self.assertEqual(sub2_final["parent_id"], vid_final["parent_id"])
                vid_stem = media.strip_ext(vid_final["name"])
                self.assertEqual(sub1_final["name"], f"{vid_stem}.zh.ass")
                self.assertEqual(sub2_final["name"], f"{vid_stem}.srt")
            finally:
                svc.store.close()

    def test_p115_reconcile_separates_expected_subtitles(self) -> None:
        storage = P115Storage()
        manifest = {
            "to_cid": 0,
            "staging_cid": 99,
            "files": [{"id": 1, "name": "Ep01.mkv", "size": 1000, "is_dir": False}],
            "subtitles": [{"id": 2, "name": "Ep01.zh.srt", "video_name": "Ep01.mkv"}],
        }
        staged = [
            {"id": 10, "name": "Ep01.mkv", "size": 1000, "is_dir": False},
            {"id": 20, "name": "Ep01.zh.srt", "size": 120, "is_dir": False},
        ]
        with mock.patch.object(storage, "_staged", return_value=staged):
            receipt = storage._reconcile_sync(manifest)
        self.assertTrue(receipt["storage_verified"])
        self.assertEqual(len(receipt["landed"]), 1)
        self.assertEqual(len(receipt.get("subtitles") or []), 1)
        self.assertEqual(receipt["subtitles"][0]["name"], "Ep01.zh.srt")
        self.assertEqual(receipt["subtitles"][0]["video_name"], "Ep01.mkv")


class DownstreamAndLandingTests(unittest.TestCase):
    def test_downstream_config_validation_and_debounce_merge(self) -> None:
        cfg = config.normalize_config({
            "media_server": {
                "enabled": True,
                "type": "jellyfin",
                "base_url": "http://192.168.1.10:8096/",
            },
            "downstream": {
                "moviepilot_enabled": True,
                "moviepilot_base_url": "http://192.168.1.10:3000/",
                "moviepilot_sync_path": "/api/v1/plugin/P115StrmHelper/full_sync",
                "debounce_sec": 30,
                "jellyfin_refresh_after_save": True,
                "jellyfin_refresh_delay_sec": 60,
                "verify_landing_enabled": True,
                "verify_grace_min": 30,
            },
        })
        self.assertEqual(cfg["downstream"]["moviepilot_base_url"], "http://192.168.1.10:3000")
        self.assertEqual(cfg["downstream"]["debounce_sec"], 30)
        self.assertEqual(cfg["downstream"]["jellyfin_refresh_delay_sec"], 60)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                sec_vals = {
                    "moviepilot_api_token": "mp-secret-token",
                    "media_server_api_key": "jf-secret-key",
                }
                with mock.patch.object(secret_store, "get", side_effect=lambda k: sec_vals.get(k)):
                    ctx1 = PipelineContext(raw=RawMessage(source="tg", msg_id="m1", text="t"))
                    ctx1.parsed = ParsedResource(is_media=True, media_type="tv", title="人生切割术", season=2, episodes=[5])
                    ctx2 = PipelineContext(raw=RawMessage(source="tg", msg_id="m2", text="t"))
                    ctx2.parsed = ParsedResource(is_media=True, media_type="tv", title="人生切割术", season=2, episodes=[6])

                    self.assertTrue(downstream.enqueue_saved(svc.store, cfg, ctx1, now=1000.0))
                    self.assertTrue(downstream.enqueue_saved(svc.store, cfg, ctx2, now=1010.0))

                    # 防抖窗口内不触发
                    r0 = asyncio.run(downstream.tick(svc.store, cfg, now=1035.0))
                    self.assertFalse(r0["ran"])

                    mp_calls: list[str] = []
                    jf_calls: list[str] = []

                    async def fake_mp(*args, **kwargs):
                        mp_calls.append("mp")
                        return {"ok": True, "status_code": 200, "elapsed_ms": 12}

                    async def fake_jf(*args, **kwargs):
                        jf_calls.append("jf")
                        return {"ok": True, "status_code": 204, "elapsed_ms": 8}

                    with (
                        mock.patch.object(downstream, "trigger_moviepilot_sync", side_effect=fake_mp),
                        mock.patch.object(media_server, "trigger_library_refresh", side_effect=fake_jf),
                    ):
                        # 1041s 到期：合并触发一次 MP，Jellyfin 安排在 60s 后（1101s）
                        r1 = asyncio.run(downstream.tick(svc.store, cfg, now=1041.0))
                        self.assertTrue(r1["moviepilot"])
                        self.assertFalse(r1["jellyfin"])
                        self.assertEqual(len(mp_calls), 1)
                        self.assertEqual(len(jf_calls), 0)

                        # 1102s 到期：触发一次 Jellyfin /Library/Refresh
                        r2 = asyncio.run(downstream.tick(svc.store, cfg, now=1102.0))
                        self.assertFalse(r2["moviepilot"])
                        self.assertTrue(r2["jellyfin"])
                        self.assertEqual(len(jf_calls), 1)
            finally:
                svc.store.close()

    def test_verify_landing_matches_strictly_by_tmdbid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                now = time.time()
                old_ts = now - 3600  # 1 小时前入库（超过 30 分钟阈值）
                ctx_tv = PipelineContext(raw=RawMessage(source="tg", msg_id="tv-1", text="t"))
                ctx_tv.state = TaskState.DONE
                ctx_tv.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="人生切割术", season=2, episodes=[5, 6],
                    raw_fields={"tmdbid": 95396},
                )
                ctx_tv.meta["tmdb"] = {"matched": True, "tmdbid": 95396}
                svc.store.save_task(ctx_tv)
                with svc.store._lock, svc.store._conn:
                    svc.store._conn.execute("UPDATE tasks SET updated_at=? WHERE task_id=?", (old_ts, ctx_tv.task_id))

                cfg = config.normalize_config({
                    "media_server": {"enabled": True, "type": "jellyfin", "base_url": "http://192.168.1.10:8096", "user_id": "u1"},
                    "downstream": {"verify_landing_enabled": True, "verify_grace_min": 30},
                })

                async def fake_get_json(url: str, **kwargs):
                    if url.endswith("/Items"):
                        # 只有 TMDB 95396 命中；同名但不同 tmdbid 绝不误匹配
                        return {"Items": [
                            {"Id": "wrong-series", "Name": "人生切割术", "ProviderIds": {"Tmdb": "11111"}},
                            {"Id": "real-series", "Name": "Severance", "ProviderIds": {"Tmdb": "95396"}},
                        ]}
                    if "/Shows/real-series/Episodes" in url:
                        # 只有 E05，缺少 E06
                        return {"Items": [{"ParentIndexNumber": 2, "IndexNumber": 5}]}
                    return {"Items": []}

                with mock.patch.object(media_server, "_get_json", side_effect=fake_get_json):
                    res = asyncio.run(media_server.verify_landing_with_store(cfg, svc.store, api_key="k1", now=now))
                self.assertEqual(res["checked"], 1)
                self.assertEqual(res["verified"], 0)
                self.assertEqual(len(res["missing"]), 1)
                self.assertEqual(res["missing"][0]["missing_episodes"], [6])
            finally:
                svc.store.close()


class MagnetSupersedeGuardrailTests(unittest.TestCase):
    def _make_stalled_magnet(self, svc, *, resolution: str = "1080p", episodes: list[int] | None = None) -> PipelineContext:
        ctx = PipelineContext(raw=RawMessage(source="yysub", msg_id=f"mag-{time.time_ns()}", text="magnet"))
        ctx.state = TaskState.NEED_MANUAL
        ctx.save_dir_cid = "0"
        ctx.parsed = ParsedResource(
            is_media=True, media_type="tv", title="人生切割术", year=2022,
            season=2, episodes=episodes or [5], resolution=resolution,
            magnet=[{"name": f"Severance.S02E05.{resolution}.mkv", "hash": "a" * 40, "url": "magnet:?xt=urn:btih:" + "a" * 40}],
            raw_fields={"tmdbid": 95396},
        )
        ctx.meta["tmdb"] = {"matched": True, "tmdbid": 95396}
        ctx.ns("storage").update({
            "phase": "receiving",
            "manifest": {"cloud_kind": "magnet", "staging_cid": 999, "to_cid": 0, "files": []},
            "auto_recheck": {"notified": True, "since": time.time() - 3600},
        })
        svc.store.save_task(ctx)
        return ctx

    def test_share_link_supersedes_stalled_magnet_only_when_quality_meets_guardrail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                old_ctx = self._make_stalled_magnet(svc, resolution="1080p", episodes=[5])

                # 1. 画质更低（720p < 1080p）-> 护栏拒绝，不得自动顶替
                low_ctx = PipelineContext(raw=RawMessage(source="tg", msg_id="s-low", text="share 720p"))
                low_ctx.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="人生切割术", year=2022,
                    season=2, episodes=[5], resolution="720p", share_code="abc111", confidence=0.95,
                    raw_fields={"tmdbid": 95396},
                )
                low_ctx.meta["tmdb"] = {"matched": True, "tmdbid": 95396}
                self.assertIsNone(supersede.find_stalled_magnet_match(svc.store, low_ctx))

                # 2. 另一条磁力（无 share_code）-> 护栏拒绝
                mag_ctx = PipelineContext(raw=RawMessage(source="tg", msg_id="m-2", text="mag 2160p"))
                mag_ctx.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="人生切割术", year=2022,
                    season=2, episodes=[5], resolution="2160p", confidence=0.95,
                    magnet=[{"name": "Severance.S02E05.2160p.mkv", "hash": "b" * 40, "url": "magnet:?xt=urn:btih:" + "b" * 40}],
                    raw_fields={"tmdbid": 95396},
                )
                mag_ctx.meta["tmdb"] = {"matched": True, "tmdbid": 95396}
                self.assertIsNone(supersede.find_stalled_magnet_match(svc.store, mag_ctx))

                # 3. 2160p 115 分享链接，同剧同集 -> 命中护栏并自动放行 SAVE，且原任务尚未被删
                good_ctx = PipelineContext(raw=RawMessage(source="tg", msg_id="s-good", text="share 2160p"))
                good_ctx.source_rule = {"approval_mode": "manual", "filters": {}}
                good_ctx.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="人生切割术", year=2022,
                    season=2, episodes=[5], resolution="2160p", share_code="abc222", confidence=0.95,
                    raw_fields={"tmdbid": 95396},
                )
                good_ctx.meta["tmdb"] = {"matched": True, "tmdbid": 95396}
                with svc.pipeline.scope(good_ctx):
                    decision = asyncio.run(DefaultDecision().decide(good_ctx))
                self.assertEqual(decision, Decision.SAVE)
                self.assertEqual(good_ctx.meta["supersede"]["target_task_id"], old_ctx.task_id)
                # 旧僵死任务仍保持 NEED_MANUAL，等新任务核验入库后才清理
                self.assertEqual(svc.store.get_task(old_ctx.task_id).state, TaskState.NEED_MANUAL)

                # 4. claim_resource 允许新任务安全绕过旧任务的集占位，同时保留旧占位
                svc.store.save_task(good_ctx)
                ep_key = "p115:0:episode:tmdb:95396|S02|E05"
                self.assertTrue(svc.store.claim_resource(old_ctx, "p115:0:mag-old", content_keys=[ep_key]))
                self.assertFalse(svc.store.claim_resource(good_ctx, "p115:0:abc222", content_keys=[ep_key]))
                self.assertTrue(svc.store.claim_resource(
                    good_ctx, "p115:0:abc222", content_keys=[ep_key], allow_task_ids={old_ctx.task_id},
                ))
            finally:
                svc.store.close()


class SubscriptionBackfillTests(unittest.TestCase):
    def test_select_backfill_prefers_season_pack_for_many_missing_and_alive_singles(self) -> None:
        resources = [
            {
                "source": "btbtla",
                "id": "r1",
                "items": [
                    {
                        "item_id": "pack1",
                        "name": "Severance.S01E01-E05.2160p.WEB-DL.CHS",
                        "resolution": "2160p",
                        "season": 1,
                        "episodes": [1, 2, 3, 4, 5],
                        "has_magnet": True,
                        "has_ed2k": False,
                    },
                    {
                        "item_id": "ep1_dead",
                        "name": "Severance.S01E01.2160p.WEB-DL",
                        "resolution": "2160p",
                        "season": 1,
                        "episodes": [1],
                        "has_magnet": True,
                        "has_ed2k": False,
                    },
                    {
                        "item_id": "ep1_alive",
                        "name": "Severance.S01E01.1080p.WEB-DL",
                        "resolution": "1080p",
                        "season": 1,
                        "episodes": [1],
                        "has_magnet": True,
                        "has_ed2k": False,
                    },
                ],
            }
        ]
        # 缺 5 集 -> 优先选整季合集包
        picks_pack = backfill.select_backfill_candidates([1, 2, 3, 4, 5], resources, season=1)
        self.assertEqual(len(picks_pack), 1)
        self.assertEqual(picks_pack[0]["item_id"], "pack1")
        self.assertTrue(picks_pack[0]["is_pack"])

        # 只缺 1 集且 2160p 明确死种 -> 自动挑活种 1080p
        probes = {
            ("btbtla", "r1"): {
                "ep1_dead": {"seeders": 0, "status": "dead"},
                "ep1_alive": {"seeders": 18, "status": "alive"},
            }
        }
        picks_single = backfill.select_backfill_candidates([1], resources, season=1, probes=probes)
        self.assertEqual(len(picks_single), 1)
        self.assertEqual(picks_single[0]["item_id"], "ep1_alive")

        # 辅助解析与匹配打分分支
        self.assertEqual(backfill._parse_size_bytes("2.5 GB"), int(2.5 * 1024 ** 3))
        self.assertEqual(backfill._parse_size_bytes(1024), 1024)
        self.assertIsNone(backfill._parse_size_bytes("unknown"))
        self.assertTrue(backfill._is_pack_name("Severance.S01.2160p.WEB-DL", 1))
        self.assertTrue(backfill._is_pack_name("人生切割术 第一季 全集", 1))
        self.assertFalse(backfill._is_pack_name("Severance.S01E01.1080p", 1))
        self.assertGreater(backfill._match_score({"title": "人生切割术", "year": 2022, "media_type": "tv"}, "人生切割术", "Severance", 2022), 100)
        self.assertGreater(backfill._match_score({"title": "Severance", "year": 2023, "media_type": "tv"}, "人生切割术", "Severance", 2022), 90)
        self.assertEqual(backfill._match_score({"title": "完全无关", "year": 2020, "media_type": "tv"}, "人生切割术", "Severance", 2022), 0.0)
        self.assertEqual(backfill._item_episodes({"name": "Show.S02E03-E04.1080p.mkv"}, 2), [3, 4])
        self.assertEqual(backfill._item_episodes({"name": "Show.S01E03.1080p.mkv"}, 2), [])

    def test_preview_run_and_daily_auto_backfill_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                added = asyncio.run(svc.add_subscription({"title": "人生切割术", "season": 2, "tmdbid": 95396, "total": 6}))
                sub = added["subscription"]

                fake_eps = [
                    {"episode": 1, "air_date": "2025-01-17"},
                    {"episode": 2, "air_date": "2025-01-24"},
                    {"episode": 3, "air_date": "2025-01-31"},
                    {"episode": 4, "air_date": "2099-01-01"},  # 未播出，不应进入缺集
                ]
                fake_details = {"original_name": "Severance", "first_air_date": "2022-02-18"}

                async def fake_sources():
                    return [{"id": "btbtla", "label": "BT影视", "enabled": True}]

                async def fake_search(q: str, *, source: str = "all"):
                    return {
                        "items": [{
                            "source": "btbtla", "id": "res-1", "title": "人生切割术",
                            "original_title": "Severance", "year": 2022, "media_type": "tv",
                        }],
                        "sources": {"btbtla": {"ok": True, "count": 1, "note": ""}},
                    }

                async def fake_resource(src: str, rid: str):
                    return {
                        "source": src, "id": rid, "title": "人生切割术",
                        "items": [
                            {"item_id": "i1", "name": "Severance.S02E01.1080p.WEB-DL", "resolution": "1080p",
                             "season": 2, "episodes": [1], "size": "2.1 GB", "has_magnet": True, "has_ed2k": False},
                            {"item_id": "i2", "name": "Severance.S02E02.1080p.WEB-DL", "resolution": "1080p",
                             "season": 2, "episodes": [2], "size": "2.2 GB", "has_magnet": True, "has_ed2k": False},
                        ],
                    }

                async def fake_probe(src: str, rid: str, ids: list[str]):
                    return {"results": {i: {"seeders": 12, "status": "alive"} for i in ids}, "trackers_ok": 2}

                submitted_calls: list[tuple[str, str, list[str]]] = []

                async def fake_submit(src: str, rid: str, item_ids: list[str], **kwargs):
                    submitted_calls.append((src, rid, list(item_ids)))
                    return {"task_id": f"t-{len(submitted_calls)}"}

                with (
                    mock.patch("reelay.core.tmdb.api_key", return_value="k"),
                    mock.patch("reelay.core.tmdb.season_episodes", return_value=fake_eps),
                    mock.patch("reelay.core.tmdb.tv_details", return_value=fake_details),
                    mock.patch.object(svc, "media_sources", side_effect=fake_sources),
                    mock.patch.object(svc, "media_search", side_effect=fake_search),
                    mock.patch.object(svc, "media_resource", side_effect=fake_resource),
                    mock.patch.object(svc, "media_probe", side_effect=fake_probe),
                    mock.patch.object(svc, "media_submit", side_effect=fake_submit),
                ):
                    preview = asyncio.run(svc.preview_subscription_backfill(sub["id"]))
                    self.assertEqual(preview["missing"], [1, 2, 3])
                    self.assertEqual(preview["aired"], 3)

                    res = asyncio.run(svc.backfill_subscription(sub["id"]))
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["submitted_episodes"], [1, 2])
                    self.assertEqual(res["unmatched_episodes"], [3])
                    self.assertEqual(len(submitted_calls), 1)

                    # 开启单剧自动补缺后跑一轮每日兜底，并验证 24h 冷却防重复
                    svc.set_subscription_auto_backfill({"id": sub["id"]}, True)
                    d1 = asyncio.run(backfill.run_daily_auto_backfill(svc, now=10000.0))
                    self.assertEqual(d1["checked"], 1)
                    self.assertEqual(d1["submitted"], 2)
                    d2 = asyncio.run(backfill.run_daily_auto_backfill(svc, now=10100.0))
                    self.assertEqual(d2["submitted"], 0)
            finally:
                svc.store.close()

    def test_auto_backfill_toggle_default_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                added = asyncio.run(svc.add_subscription({"title": "人生切割术", "season": 2, "tmdbid": 95396}))
                sub = added["subscription"]
                listed = svc.list_subscriptions()["items"]
                self.assertFalse(listed[0]["auto_backfill"])
                svc.set_subscription_auto_backfill({"id": sub["id"]}, True)
                self.assertTrue(svc.list_subscriptions()["items"][0]["auto_backfill"])
                svc.set_subscription_auto_backfill({"id": sub["id"]}, False)
                self.assertFalse(svc.list_subscriptions()["items"][0]["auto_backfill"])
            finally:
                svc.store.close()


class DownstreamHttpAndOverviewTests(unittest.TestCase):
    def test_downstream_url_builder_sanitize_and_manual_trigger(self) -> None:
        url = downstream._build_mp_url("http://192.168.1.10:3000/", "/api/v1/plugin/P115StrmHelper/full_sync", "tok 123")
        self.assertIn("http://192.168.1.10:3000/api/v1/plugin/P115StrmHelper/full_sync?", url)
        self.assertIn("token=tok+123", url)
        self.assertEqual(downstream._sanitize("err tok 123 end", "tok 123"), "err *** end")

        class _FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return b'{"success":true}'

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
            r = downstream._post_mp_sync(url, token="tok 123")
            self.assertTrue(r["ok"])
            self.assertEqual(r["status_code"], 200)

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
            jf = media_server._post_sync(
                "http://192.168.1.10:8096/Library/Refresh",
                api_key="jf-k",
                server_type="jellyfin",
            )
            self.assertTrue(jf["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                "save_dirs:\n  默认: '0'\n"
                "media_server:\n  enabled: true\n  type: jellyfin\n  base_url: http://192.168.1.10:8096\n"
                "downstream:\n  moviepilot_enabled: true\n  moviepilot_base_url: http://192.168.1.10:3000\n",
                encoding="utf-8",
            )
            svc = open_service(Path(tmp))
            try:
                sec_vals = {"moviepilot_api_token": "mp-t", "media_server_api_key": "jf-k"}
                with (
                    mock.patch.object(secret_store, "get", side_effect=lambda k: sec_vals.get(k)),
                    mock.patch("urllib.request.urlopen", return_value=_FakeResp()),
                ):
                    st = svc.downstream_status()
                    self.assertTrue(st["moviepilot_ready"])
                    self.assertTrue(st["jellyfin_ready"])

                    mp_t = asyncio.run(svc.test_moviepilot_sync())
                    self.assertTrue(mp_t["ok"])

                    trig_delay = asyncio.run(svc.trigger_downstream_sync(moviepilot=True, jellyfin=True))
                    self.assertTrue(trig_delay["ok"])
                    self.assertEqual(trig_delay["jellyfin_scheduled_sec"], 60)

                    trig_now = asyncio.run(svc.trigger_downstream_sync(moviepilot=True, jellyfin=True, delay_jellyfin_sec=0))
                    self.assertTrue(trig_now["ok"])
                    self.assertTrue(trig_now["jellyfin"]["ok"])

                    # 构造卡住的 need_manual（磁力僵死 + 整理冲突），验证 dashboard 返回 stuck_manual
                    c1 = PipelineContext(raw=RawMessage(source="yysub", msg_id="sm-1", text="t"))
                    c1.state = TaskState.NEED_MANUAL
                    c1.parsed = ParsedResource(is_media=True, media_type="tv", title="卡死剧", season=1, episodes=[3])
                    c1.ns("storage").update({
                        "phase": "receiving",
                        "manifest": {"cloud_kind": "magnet"},
                        "auto_recheck": {"notified": True, "since": time.time() - 3600},
                    })
                    svc.store.save_task(c1, error="磁力进度 0%")

                    c2 = PipelineContext(raw=RawMessage(source="tg", msg_id="sm-2", text="t"))
                    c2.state = TaskState.NEED_MANUAL
                    c2.parsed = ParsedResource(is_media=True, media_type="movie", title="冲突片")
                    c2.ns("organize")["pending_conflict"] = {"target_name": "x.mkv"}
                    svc.store.save_task(c2, error="同名冲突")

                    dash = svc.dashboard()
                    self.assertEqual(dash["stuck_manual"]["total"], 2)
                    self.assertEqual(dash["stuck_manual"]["magnet_stalled"], 1)
                    self.assertEqual(dash["stuck_manual"]["organize_conflicts"], 1)
            finally:
                svc.store.close()

    def test_verify_landing_movie_and_verified_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                now = time.time()
                old_ts = now - 3600
                ctx_m = PipelineContext(raw=RawMessage(source="tg", msg_id="mv-1", text="t"))
                ctx_m.state = TaskState.DONE
                ctx_m.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="沙丘2", year=2024,
                    raw_fields={"tmdbid": 693134},
                )
                ctx_m.meta["tmdb"] = {"matched": True, "tmdbid": 693134}
                svc.store.save_task(ctx_m)
                with svc.store._lock, svc.store._conn:
                    svc.store._conn.execute("UPDATE tasks SET updated_at=? WHERE task_id=?", (old_ts, ctx_m.task_id))

                cfg = config.normalize_config({
                    "media_server": {"enabled": True, "type": "jellyfin", "base_url": "http://192.168.1.10:8096", "user_id": "u1"},
                    "downstream": {"verify_landing_enabled": True, "verify_grace_min": 30},
                })

                # 第一次未见 -> 标红 missing
                async def fake_missing(url: str, **kwargs):
                    return {"Items": []}

                with mock.patch.object(media_server, "_get_json", side_effect=fake_missing):
                    r1 = asyncio.run(media_server.verify_landing_with_store(cfg, svc.store, api_key="k1", now=now))
                self.assertEqual(len(r1["missing"]), 1)
                self.assertEqual(r1["missing"][0]["media_type"], "movie")

                # 第二次在 Jellyfin 命中 TMDB 693134 -> 自动消警并记入 verified
                async def fake_found(url: str, **kwargs):
                    return {"Items": [{"Id": "m1", "Name": "Dune: Part Two", "ProviderIds": {"Tmdb": "693134"}}]}

                with mock.patch.object(media_server, "_get_json", side_effect=fake_found):
                    r2 = asyncio.run(media_server.verify_landing_with_store(cfg, svc.store, api_key="k1", now=now))
                self.assertEqual(r2["verified"], 1)
                self.assertEqual(r2["missing"], [])
            finally:
                svc.store.close()

    def test_supersede_movie_and_finalize_abandons_old_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                old_ctx = PipelineContext(raw=RawMessage(source="yysub", msg_id="m-old", text="mag"))
                old_ctx.state = TaskState.NEED_MANUAL
                old_ctx.save_dir_cid = "0"
                old_ctx.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="沙丘2", year=2024, resolution=None,
                    magnet=[{"name": "Dune.Part.Two.2024.mkv", "hash": "c" * 40, "url": "magnet:?xt=urn:btih:" + "c" * 40}],
                    raw_fields={"tmdbid": 693134},
                )
                old_ctx.meta["tmdb"] = {"matched": True, "tmdbid": 693134}
                old_ctx.ns("storage").update({
                    "phase": "receiving",
                    "manifest": {"cloud_kind": "magnet", "staging_cid": 888, "to_cid": 0, "files": []},
                    "auto_recheck": {"gave_up": True, "since": time.time() - 90000},
                })
                svc.store.save_task(old_ctx)

                # 新分享 1080p 电影命中未知画质僵死电影
                new_ctx = PipelineContext(raw=RawMessage(source="tg", msg_id="m-new", text="share"))
                new_ctx.parsed = ParsedResource(
                    is_media=True, media_type="movie", title="沙丘2", year=2024, resolution="1080p",
                    share_code="sh123", raw_fields={"tmdbid": 693134},
                )
                new_ctx.meta["tmdb"] = {"matched": True, "tmdbid": 693134}
                matched = supersede.find_stalled_magnet_match(svc.store, new_ctx)
                self.assertIsNotNone(matched)
                new_ctx.ns("supersede").update(matched)

                # 模拟新分享入库核验通过后调用 _finalize_supersede -> 自动放弃旧僵死任务
                abandoned: list[str] = []

                async def fake_abandon(ctx_arg, storage_arg):
                    abandoned.append(ctx_arg.task_id)
                    ctx_arg.state = TaskState.SKIPPED
                    svc.store.save_task(ctx_arg)

                with mock.patch.object(svc.pipeline, "_abandon", side_effect=fake_abandon):
                    asyncio.run(svc.pipeline._finalize_supersede(new_ctx))
                self.assertEqual(abandoned, [old_ctx.task_id])
                self.assertEqual(svc.store.get_task(old_ctx.task_id).state, TaskState.SKIPPED)
            finally:
                svc.store.close()

    def test_error_paths_and_worker_hooks_coverage(self) -> None:
        import urllib.error

        from reelay.core.worker import Worker

        # 1. downstream 错误处理与参数校验
        with self.assertRaises(ValueError):
            asyncio.run(downstream.trigger_moviepilot_sync({"downstream": {}}, base_url="", api_token="t"))
        with self.assertRaises(ValueError):
            asyncio.run(downstream.trigger_moviepilot_sync({"downstream": {}}, base_url="http://192.168.1.10:3000", api_token=""))

        http_err = urllib.error.HTTPError("http://x", 500, "err", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=http_err):
            with self.assertRaises(RuntimeError):
                downstream._post_mp_sync("http://192.168.1.10:3000/api?token=sec", token="sec")
            with self.assertRaises(RuntimeError):
                media_server._post_sync("http://192.168.1.10:8096/Library/Refresh", api_key="k")

        auth_err = urllib.error.HTTPError("http://x", 401, "unauth", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=auth_err):
            with self.assertRaises(ValueError):
                media_server._post_sync("http://192.168.1.10:8096/Library/Refresh", api_key="k")

        url_err = urllib.error.URLError("conn refused")
        with mock.patch("urllib.request.urlopen", side_effect=url_err):
            with self.assertRaises(RuntimeError):
                downstream._post_mp_sync("http://192.168.1.10:3000/api", token="sec")
            with self.assertRaises(RuntimeError):
                media_server._post_sync("http://192.168.1.10:8096/Library/Refresh", api_key="k")

        # 2. media_server.test_connection 与 trigger_library_refresh 边界
        async def fake_test_get(url: str, **kwargs):
            if url.endswith("/System/Info"):
                return {"ServerName": "HomeJF", "ProductName": "Jellyfin", "Version": "10.10.7"}
            return [{"Id": "u-admin", "Name": "Admin", "Policy": {"IsAdministrator": True}}]

        with mock.patch.object(media_server, "_get_json", side_effect=fake_test_get):
            info = asyncio.run(media_server.test_connection(
                base_url="http://192.168.1.10:8096", api_key="k1", server_type="jellyfin"
            ))
        self.assertTrue(info["ok"])
        self.assertEqual(info["users"][0]["id"], "u-admin")

        with self.assertRaises(ValueError):
            asyncio.run(media_server.trigger_library_refresh({"media_server": {}}, base_url="", api_key="k"))
        with self.assertRaises(ValueError):
            asyncio.run(media_server.trigger_library_refresh({"media_server": {}}, base_url="http://192.168.1.10:8096", api_key=""))

        # 3. Worker 周期钩子（_tick_downstream / _maybe_verify_landing / _maybe_auto_backfill）
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                "save_dirs:\n  默认: '0'\n"
                "schedule:\n  daily_hour: 0\n"
                "media_server:\n  enabled: true\n  type: jellyfin\n  base_url: http://192.168.1.10:8096\n"
                "downstream:\n  verify_landing_enabled: true\n  verify_grace_min: 30\n",
                encoding="utf-8",
            )
            svc = open_service(Path(tmp))
            try:
                worker = Worker(svc.pipeline, svc.store)
                with (
                    mock.patch.object(secret_store, "get", return_value="k1"),
                    mock.patch.object(media_server, "verify_landing_with_store", return_value={"checked": 0, "verified": 0, "missing": []}),
                ):
                    asyncio.run(worker._tick_downstream())
                    asyncio.run(worker._maybe_verify_landing())
                    asyncio.run(worker._maybe_auto_backfill())

                # backfill 边界：电影不支持、无搜索源报错、无匹配结果返回友好说明
                m_sub = asyncio.run(svc.add_subscription({"title": "沙丘2", "media_type": "movie", "tmdbid": 693134}))["subscription"]
                with self.assertRaises(ValueError):
                    asyncio.run(svc.preview_subscription_backfill(m_sub["id"]))
                with self.assertRaises(ValueError):
                    asyncio.run(svc.backfill_subscription(m_sub["id"]))

                tv_sub = asyncio.run(svc.add_subscription({"title": "不存在的冷门剧", "season": 1, "total": 2}))["subscription"]
                with (
                    mock.patch.object(svc, "media_sources", return_value=[]),
                ):
                    with self.assertRaises(ValueError):
                        asyncio.run(svc.backfill_subscription(tv_sub["id"]))
                with (
                    mock.patch.object(svc, "media_sources", return_value=[{"id": "btbtla", "label": "BT", "enabled": True}]),
                    mock.patch.object(svc, "media_search", return_value={"items": [], "sources": {"btbtla": {"ok": True}}}),
                ):
                    empty_res = asyncio.run(svc.backfill_subscription(tv_sub["id"]))
                    self.assertEqual(empty_res["submitted_episodes"], [])
                    self.assertEqual(empty_res["unmatched_episodes"], [1, 2])
            finally:
                svc.store.close()

    def test_p115_subtitle_collect_and_media_server_full_paths(self) -> None:
        import urllib.error

        # 1. p115._collect_share_media 与 _collect_staged_media 递归收集视频与字幕
        class _FakeShareFs:
            def iterdir(self, cid: int):
                if cid == 0:
                    return [
                        {"id": 1, "name": "Season 1", "is_directory": True},
                        {"id": 2, "name": "Movie.2025.mkv", "size": 1000},
                    ]
                return [
                    {"id": 3, "name": "Ep01.mkv", "size": 900},
                    {"id": 4, "name": "Ep01.zh.ass", "size": 50},
                ]

        vids, subs = P115Storage._collect_share_media(_FakeShareFs())
        self.assertEqual(len(vids), 2)
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["name"], "Ep01.zh.ass")
        self.assertEqual(len(P115Storage._collect_share_videos(_FakeShareFs())), 2)

        def fake_list_dir(_client, cid: int):
            if cid == 100:
                return [{"id": 101, "name": "Subs", "is_dir": True}, {"id": 102, "name": "Show.S01E01.mkv", "size": 900}]
            return [{"id": 103, "name": "Show.S01E01.srt", "size": 30}]

        with mock.patch("reelay.providers.storage.p115.list_dir", side_effect=fake_list_dir):
            svids, ssubs = P115Storage._collect_staged_media(object(), 100)
            self.assertEqual(len(svids), 1)
            self.assertEqual(len(ssubs), 1)
            self.assertEqual(len(P115Storage._collect_staged_videos(object(), 100)), 1)

        # 2. media_server._get_json_sync 正常与错误路径 + fetch_watched_matches
        class _FakeJsonResp:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload

            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self._payload

        with mock.patch("urllib.request.urlopen", return_value=_FakeJsonResp(b'{"ok":true}')):
            self.assertEqual(media_server._get_json_sync("http://192.168.1.10:8096/System/Info", api_key="k"), {"ok": True})

        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("http://x", 403, "f", {}, None)):
            with self.assertRaises(ValueError):
                media_server._get_json_sync("http://192.168.1.10:8096/System/Info", api_key="k")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("http://x", 502, "b", {}, None)):
            with self.assertRaises(RuntimeError):
                media_server._get_json_sync("http://192.168.1.10:8096/System/Info", api_key="k")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            with self.assertRaises(RuntimeError):
                media_server._get_json_sync("http://192.168.1.10:8096/System/Info", api_key="k")

        # 3. media_server.fetch_watched_matches 与 verify_landing_with_store（无 user_id 自动识别管理员 + TV 全部命中）
        cfg = config.normalize_config({
            "media_server": {"enabled": True, "type": "jellyfin", "base_url": "http://192.168.1.10:8096", "user_id": ""},
            "downstream": {"verify_landing_enabled": True, "verify_grace_min": 30},
        })

        async def fake_jf_api(url: str, **kwargs):
            if url.endswith("/Users"):
                return [{"Id": "adm1", "Name": "Admin", "Policy": {"IsAdministrator": True}}]
            if url.endswith("/Items"):
                return {"Items": [{"Id": "ser1", "Name": "Severance", "ProviderIds": {"Tmdb": "95396"}}]}
            if "/Shows/ser1/Episodes" in url:
                return {"Items": [
                    {"ParentIndexNumber": 2, "IndexNumber": 5, "UserData": {"Played": True, "LastPlayedDate": "2026-12-26T01:00:00Z"}},
                ]}
            return {"Items": []}

        with mock.patch.object(media_server, "_get_json", side_effect=fake_jf_api):
            matched = asyncio.run(media_server.fetch_watched_matches(
                cfg,
                [({"id": 1, "title": "人生切割术", "season": 2, "tmdbid": 95396}, 5)],
                api_key="k1",
            ))
        self.assertTrue(matched[1][1].watched)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                now = time.time()
                ctx_tv = PipelineContext(raw=RawMessage(source="tg", msg_id="tv-ok", text="t"))
                ctx_tv.state = TaskState.DONE
                ctx_tv.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="人生切割术", season=2, episodes=[5],
                    raw_fields={"tmdbid": 95396},
                )
                ctx_tv.meta["tmdb"] = {"matched": True, "tmdbid": 95396}
                svc.store.save_task(ctx_tv)
                with svc.store._lock, svc.store._conn:
                    svc.store._conn.execute("UPDATE tasks SET updated_at=? WHERE task_id=?", (now - 3600, ctx_tv.task_id))

                with mock.patch.object(media_server, "_get_json", side_effect=fake_jf_api):
                    vr = asyncio.run(media_server.verify_landing_with_store(cfg, svc.store, api_key="k1", now=now))
                self.assertEqual(vr["verified"], 1)
                self.assertEqual(vr["missing"], [])
            finally:
                svc.store.close()

    def test_downstream_by_path_sync_fallback_and_full_sync_cooldown(self) -> None:
        import json

        # 1. 新配置项校验
        cfg = config.normalize_config({
            "media_server": {"enabled": True, "type": "jellyfin", "base_url": "http://192.168.1.10:8096"},
            "downstream": {
                "moviepilot_enabled": True,
                "moviepilot_base_url": "http://192.168.1.10:3000/",
                "moviepilot_sync_mode": "by_path",
                "moviepilot_by_path_endpoint": "/api/v1/plugin/P115StrmHelper/api_strm_sync_create_by_path",
                "moviepilot_fallback_full_sync": True,
                "moviepilot_full_sync_cooldown_min": 15,
                "debounce_sec": 30,
                "jellyfin_refresh_after_save": True,
                "jellyfin_refresh_delay_sec": 60,
            },
        })
        self.assertEqual(cfg["downstream"]["moviepilot_sync_mode"], "by_path")
        self.assertEqual(cfg["downstream"]["moviepilot_full_sync_cooldown_min"], 15)
        self.assertTrue(cfg["downstream"]["moviepilot_fallback_full_sync"])

        with self.assertRaises(ValueError):
            config.normalize_config({"downstream": {"moviepilot_sync_mode": "invalid_mode"}})
        with self.assertRaises(ValueError):
            config.normalize_config({"downstream": {"moviepilot_by_path_endpoint": "no-leading-slash"}})

        # 2. trigger_moviepilot_by_path 请求体、成功与 10601 报错分支
        captured_reqs: list[tuple[str, dict, bytes]] = []

        class _FakeJsonResp:
            def __init__(self, body: dict) -> None:
                self.status = 200
                self._raw = json.dumps(body, ensure_ascii=False).encode("utf-8")

            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self._raw

        def make_opener(resp_body: dict):
            def _open(req, timeout=30.0):
                captured_reqs.append((req.full_url, dict(req.header_items()), req.data or b""))
                return _FakeJsonResp(resp_body)
            return _open

        with self.assertRaises(ValueError):
            asyncio.run(downstream.trigger_moviepilot_by_path(cfg, [], api_token="tok"))
        with self.assertRaises(ValueError):
            asyncio.run(downstream.trigger_moviepilot_by_path({"downstream": {}}, ["/a"], base_url="", api_token="tok"))
        with self.assertRaises(ValueError):
            asyncio.run(downstream.trigger_moviepilot_by_path({"downstream": {}}, ["/a"], base_url="http://192.168.1.10:3000", api_token=""))

        ok_body = {"code": 10200, "msg": "success", "data": {"success_count": 2, "fail_count": 0}}
        with mock.patch("urllib.request.urlopen", side_effect=make_opener(ok_body)):
            bp = asyncio.run(downstream.trigger_moviepilot_by_path(
                cfg, ["/Media/TV/Show/Season 1", "Media/TV/Show/Season 1/", "/Media/Movies/Film"], api_token="mp-tok"
            ))
        self.assertTrue(bp["ok"])
        self.assertEqual(bp["mode"], "by_path")
        self.assertEqual(bp["paths"], ["/Media/TV/Show/Season 1", "/Media/Movies/Film"])
        self.assertEqual(bp["success_count"], 2)
        req_url, req_headers, req_bytes = captured_reqs[-1]
        self.assertIn("api_strm_sync_create_by_path", req_url)
        self.assertNotIn("token=", req_url)
        lower_headers = {k.lower(): v for k, v in req_headers.items()}
        self.assertEqual(lower_headers.get("x-api-key"), "mp-tok")
        self.assertEqual(lower_headers.get("content-type"), "application/json")
        sent_json = json.loads(req_bytes.decode("utf-8"))
        self.assertEqual(sent_json["media_server_refresh"], False)
        self.assertEqual(sent_json["auto_download_mediainfo"], True)
        self.assertEqual(
            sent_json["data"],
            [{"pan_media_path": "/Media/TV/Show/Season 1"}, {"pan_media_path": "/Media/Movies/Film"}],
        )

        # 异常 code 与 10601 未配置路径映射提示
        with mock.patch("urllib.request.urlopen", side_effect=make_opener({"code": 10500, "msg": "boom"})):
            with self.assertRaises(RuntimeError) as ctx_err:
                asyncio.run(downstream.trigger_moviepilot_by_path(cfg, ["/Media/TV/Show"], api_token="mp-tok"))
            self.assertIn("10500", str(ctx_err.exception))

        unmapped_body = {
            "code": 10200,
            "msg": "done",
            "data": {
                "success_count": 0,
                "fail_count": 1,
                "fail": [{"code": 10601, "reason": "无法获取本地生成 STRM 路径"}],
            },
        }
        with mock.patch("urllib.request.urlopen", side_effect=make_opener(unmapped_body)):
            with self.assertRaises(RuntimeError) as ctx_err:
                asyncio.run(downstream.trigger_moviepilot_by_path(cfg, ["/Media/TV/Show"], api_token="mp-tok"))
            self.assertIn("API 生成 STRM", str(ctx_err.exception))

        # 3. 端到端：路径提取 + by_path 成功（≤15s 扫库）+ 10601 回退全量 + 15 分钟冷却保护 + 关闭回退
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n  剧集: '100'\n  电影: '200'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                svc.store.state_set("kernel", "save_dir_paths", {
                    "剧集": {"cid": "100", "path": "/媒体库/剧集"},
                    "电影": {"cid": "200", "path": "/媒体库/电影"},
                })

                # 3a. extract_pan_dirs 按 alias 与 cid 提取并去重
                c1 = PipelineContext(raw=RawMessage(source="tg", msg_id="bp-1", text="t"))
                c1.save_dir_alias = "剧集"
                c1.save_dir_cid = "100"
                c1.parsed = ParsedResource(is_media=True, media_type="tv", title="人生切割术", season=2, episodes=[5])
                c1.ns("organize")["plan"] = [
                    {"target_dir": "人生切割术 (2022)/Season 2", "target_name": "E05.mkv"},
                    {"target_dir": "人生切割术 (2022)/Season 2", "target_name": "E06.mkv"},
                ]
                self.assertEqual(downstream.extract_pan_dirs(svc.store, c1), ["/媒体库/剧集/人生切割术 (2022)/Season 2"])

                c2 = PipelineContext(raw=RawMessage(source="tg", msg_id="bp-2", text="t"))
                c2.save_dir_alias = None
                c2.save_dir_cid = "200"
                c2.parsed = ParsedResource(is_media=True, media_type="movie", title="沙丘2", year=2024)
                c2.ns("organize")["plan"] = [{"target_dir": "沙丘2 (2024)", "target_name": "沙丘2.mkv"}]
                self.assertEqual(downstream.extract_pan_dirs(svc.store, c2), ["/媒体库/电影/沙丘2 (2024)"])

                sec_vals = {"moviepilot_api_token": "mp-t", "media_server_api_key": "jf-k"}
                bp_calls: list[list[str]] = []
                full_calls: list[int] = []
                jf_calls: list[int] = []

                async def fake_bp(c, paths, **kwargs):
                    bp_calls.append(list(paths))
                    return {"ok": True, "mode": "by_path", "status_code": 200, "elapsed_ms": 15, "paths": list(paths)}

                async def fake_full(c, **kwargs):
                    full_calls.append(1)
                    return {"ok": True, "mode": "full_sync", "status_code": 200, "elapsed_ms": 20}

                async def fake_jf(c, **kwargs):
                    jf_calls.append(1)
                    return {"ok": True, "status_code": 204, "elapsed_ms": 5}

                with (
                    mock.patch.object(secret_store, "get", side_effect=lambda k: sec_vals.get(k)),
                    mock.patch.object(downstream, "trigger_moviepilot_by_path", side_effect=fake_bp),
                    mock.patch.object(downstream, "trigger_moviepilot_sync", side_effect=fake_full),
                    mock.patch.object(media_server, "trigger_library_refresh", side_effect=fake_jf),
                ):
                    # 连续入库两个不同目录 -> 合并为一次 by_path，不碰 full_sync，Jellyfin 自动缩短至 15 秒
                    downstream.enqueue_saved(svc.store, cfg, c1, now=2000.0)
                    downstream.enqueue_saved(svc.store, cfg, c2, now=2005.0)
                    r1 = asyncio.run(downstream.tick(svc.store, cfg, now=2036.0))
                    self.assertTrue(r1["moviepilot"])
                    self.assertFalse(r1["jellyfin"])
                    self.assertEqual(len(bp_calls), 1)
                    self.assertEqual(bp_calls[0], ["/媒体库/剧集/人生切割术 (2022)/Season 2", "/媒体库/电影/沙丘2 (2024)"])
                    self.assertEqual(len(full_calls), 0)
                    self.assertIsNone(svc.store.state_get(downstream.STATE_PLUGIN, downstream.LAST_FULL_SYNC_KEY))

                    # 15 秒后（2051s）即触发 Jellyfin（无需等 60 秒）
                    r2 = asyncio.run(downstream.tick(svc.store, cfg, now=2052.0))
                    self.assertTrue(r2["jellyfin"])
                    self.assertEqual(len(jf_calls), 1)

                    # 手动 trigger_now 带 paths 走 by_path 且延迟缩至 15 秒
                    tn_bp = asyncio.run(downstream.trigger_now(svc.store, cfg, paths=["/媒体库/电影/沙丘2 (2024)"]))
                    self.assertTrue(tn_bp["ok"])
                    self.assertEqual(tn_bp["moviepilot"]["mode"], "by_path")
                    self.assertEqual(tn_bp["jellyfin_scheduled_sec"], 15)
                    svc.store.state_delete(downstream.STATE_PLUGIN, downstream.JELLYFIN_DUE_KEY)

                # 3b. by_path 报 10601 -> 自动回退 full_sync 并记录冷却时间；冷却内第二次自动跳过全量与多余扫库
                async def fake_bp_fail(c, paths, **kwargs):
                    raise RuntimeError("精准按目录生成失败：无法获取本地生成 STRM 路径")

                with (
                    mock.patch.object(secret_store, "get", side_effect=lambda k: sec_vals.get(k)),
                    mock.patch.object(downstream, "trigger_moviepilot_by_path", side_effect=fake_bp_fail),
                    mock.patch.object(downstream, "trigger_moviepilot_sync", side_effect=fake_full),
                    mock.patch.object(media_server, "trigger_library_refresh", side_effect=fake_jf),
                ):
                    downstream.enqueue_saved(svc.store, cfg, c1, now=3000.0)
                    r3 = asyncio.run(downstream.tick(svc.store, cfg, now=3031.0))
                    self.assertTrue(r3["moviepilot"])
                    self.assertEqual(len(full_calls), 1)
                    last_run = svc.store.state_get(downstream.STATE_PLUGIN, downstream.LAST_RUN_KEY)
                    self.assertEqual(last_run["moviepilot"]["mode"], "full_sync")
                    self.assertIn("fallback_from", last_run["moviepilot"])
                    # 全量模式按 60s 延迟安排 Jellyfin
                    jf_due = svc.store.state_get(downstream.STATE_PLUGIN, downstream.JELLYFIN_DUE_KEY)
                    self.assertAlmostEqual(jf_due["due_at"], 3031.0 + 60.0)
                    svc.store.state_delete(downstream.STATE_PLUGIN, downstream.JELLYFIN_DUE_KEY)

                    # 3 分钟后又入库一条 -> 仍在 15 分钟全量冷却内，跳过全量也不额外扫 Jellyfin
                    downstream.enqueue_saved(svc.store, cfg, c2, now=3200.0)
                    r4 = asyncio.run(downstream.tick(svc.store, cfg, now=3231.0))
                    self.assertTrue(r4["moviepilot"])
                    self.assertEqual(len(full_calls), 1)  # 未再次调用 full_sync
                    last_run2 = svc.store.state_get(downstream.STATE_PLUGIN, downstream.LAST_RUN_KEY)
                    self.assertTrue(last_run2["moviepilot"]["skipped_cooldown"])
                    self.assertIsNone(svc.store.state_get(downstream.STATE_PLUGIN, downstream.JELLYFIN_DUE_KEY))

                    # 关闭自动回退时，by_path 失败直接记错不调 full_sync
                    cfg_no_fb = config.normalize_config({
                        **cfg,
                        "downstream": {**cfg["downstream"], "moviepilot_fallback_full_sync": False},
                    })
                    downstream.enqueue_saved(svc.store, cfg_no_fb, c1, now=5000.0)
                    asyncio.run(downstream.tick(svc.store, cfg_no_fb, now=5031.0))
                    self.assertEqual(len(full_calls), 1)
                    last_run3 = svc.store.state_get(downstream.STATE_PLUGIN, downstream.LAST_RUN_KEY)
                    self.assertFalse(last_run3["moviepilot"]["ok"])
                    self.assertEqual(last_run3["moviepilot"]["mode"], "by_path")
            finally:
                svc.store.close()

    def test_landing_verify_filters_deleted_115_files_aggregates_and_refreshes_by_path(self) -> None:
        class _FakeVerifyDrive:
            def __init__(self) -> None:
                self.dirs: dict[int, list[dict]] = {
                    100: [{"id": 101, "name": "心诉 (2026)", "is_dir": True}],
                    101: [{"id": 102, "name": "Season 01", "is_dir": True}],
                    102: [
                        # E01 已从 115 删除，只剩 E12、E13、E14
                        {"id": 502, "name": "心诉 - S01E12.mkv", "is_dir": False},
                        {"id": 503, "name": "心诉 - S01E13.mkv", "is_dir": False},
                        {"id": 504, "name": "心诉 - S01E14.mkv", "is_dir": False},
                    ],
                    200: [],  # 电影目录已被清空
                }

            def iterdir(self, cid: int) -> list[dict]:
                if int(cid) not in self.dirs:
                    raise FileNotFoundError(cid)
                return list(self.dirs[int(cid)])

            def get_attr(self, fid: int) -> dict:
                if int(fid) == 9999:
                    raise FileNotFoundError(fid)
                return {"id": int(fid), "name": "alive.mkv"}

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text(
                "save_dirs:\n  默认: '0'\n  剧集: '100'\n  电影: '200'\n"
                "media_server:\n  enabled: true\n  type: jellyfin\n  base_url: http://192.168.1.10:8096\n  user_id: u1\n"
                "downstream:\n  moviepilot_enabled: true\n  moviepilot_base_url: http://192.168.1.10:3000\n"
                "  verify_landing_enabled: true\n  verify_grace_min: 30\n",
                encoding="utf-8",
            )
            svc = open_service(Path(tmp))
            try:
                now = time.time()
                old_ts = now - 7200
                svc.store.state_set("kernel", "save_dir_paths", {
                    "剧集": {"cid": "100", "path": "/Media/TV"},
                    "电影": {"cid": "200", "path": "/Media/Movies"},
                })

                def save_done(msg_id: str, *, media_type: str, title: str, tmdbid: int,
                              alias: str, cid: str, season: int | None = None, eps: list[int] | None = None,
                              plan: list[dict] | None = None, landed: list[dict] | None = None) -> PipelineContext:
                    ctx = PipelineContext(raw=RawMessage(source="tg", msg_id=msg_id, text="t"))
                    ctx.state = TaskState.DONE
                    ctx.save_dir_alias = alias
                    ctx.save_dir_cid = cid
                    ctx.parsed = ParsedResource(
                        is_media=True, media_type=media_type, title=title,
                        season=season, episodes=eps or [], raw_fields={"tmdbid": tmdbid},
                    )
                    ctx.meta["tmdb"] = {"matched": True, "tmdbid": tmdbid}
                    if plan is not None:
                        ctx.ns("organize").update({"base_cid": cid, "plan": plan})
                    if landed is not None:
                        ctx.ns("storage")["landed"] = landed
                    svc.store.save_task(ctx)
                    with svc.store._lock, svc.store._conn:
                        svc.store._conn.execute("UPDATE tasks SET updated_at=? WHERE task_id=?", (old_ts, ctx.task_id))
                    return ctx

                # E01（115 已删）、E12（115 还在、JF 未见）、E13（JF 已有）、E14（115 还在、JF 未见）
                save_done(
                    "xs-1", media_type="tv", title="心诉", tmdbid=280001, alias="剧集", cid="100", season=1, eps=[1],
                    plan=[{"src_id": 501, "target_dir": "心诉 (2026)/Season 01", "target_name": "心诉 - S01E01.mkv"}],
                )
                save_done(
                    "xs-12", media_type="tv", title="心诉", tmdbid=280001, alias="剧集", cid="100", season=1, eps=[12],
                    plan=[{"src_id": 502, "target_dir": "心诉 (2026)/Season 01", "target_name": "心诉 - S01E12.mkv"}],
                )
                save_done(
                    "xs-13", media_type="tv", title="心诉", tmdbid=280001, alias="剧集", cid="100", season=1, eps=[13],
                    plan=[{"src_id": 503, "target_dir": "心诉 (2026)/Season 01", "target_name": "心诉 - S01E13.mkv"}],
                )
                save_done(
                    "xs-14", media_type="tv", title="心诉", tmdbid=280001, alias="剧集", cid="100", season=1, eps=[14],
                    plan=[{"src_id": 504, "target_dir": "心诉 (2026)/Season 01", "target_name": "心诉 - S01E14.mkv"}],
                )
                # 电影已从 115 删除 -> 应自动消警不报缺
                save_done(
                    "mv-del", media_type="movie", title="已删电影", tmdbid=280002, alias="电影", cid="200",
                    plan=[{"src_id": 601, "target_dir": "已删电影 (2025)", "target_name": "已删电影.mkv"}],
                )
                # 未整理电影文件 ID 9999 已从 115 删除 -> get_attr FileNotFoundError 自动消警
                save_done(
                    "mv-unorg", media_type="movie", title="未整理旧片", tmdbid=280003, alias="电影", cid="200",
                    landed=[{"id": 9999, "name": "old.mkv"}],
                )

                async def fake_jf(url: str, **kwargs):
                    if url.endswith("/Items"):
                        inc = (kwargs.get("params") or {}).get("IncludeItemTypes")
                        if inc == "Series":
                            return {"Items": [{"Id": "ser-xs", "Name": "心诉", "ProviderIds": {"Tmdb": "280001"}}]}
                        return {"Items": []}
                    if "/Shows/ser-xs/Episodes" in url:
                        return {"Items": [{"ParentIndexNumber": 1, "IndexNumber": 13}]}
                    return {"Items": []}

                fake_drive = _FakeVerifyDrive()
                cfg = svc.get_config()
                with mock.patch.object(media_server, "_get_json", side_effect=fake_jf):
                    res = asyncio.run(media_server.verify_landing_with_store(
                        cfg, svc.store, api_key="k1", now=now, drive_resolver=lambda _ctx: fake_drive
                    ))
                self.assertEqual(res["verified"], 1)  # E13
                self.assertEqual(res["absent_in_storage"], 3)  # E01 + 两部已删电影
                # E12 与 E14 聚合成 1 条告警，并携带精确 115 目录
                self.assertEqual(len(res["missing"]), 1)
                alert = res["missing"][0]
                self.assertEqual(alert["title"], "心诉")
                self.assertEqual(alert["missing_episodes"], [12, 14])
                self.assertEqual(len(alert["task_ids"]), 2)
                self.assertEqual(alert["pan_dirs"], ["/Media/TV/心诉 (2026)/Season 01"])

                # 一键刷新 use_landing_paths=True：直接按精确目录调 by_path，安排 15s 后扫 Jellyfin，扫库后再安排 20s 后复核
                bp_paths: list[list[str]] = []

                async def fake_bp(c, paths, **kwargs):
                    bp_paths.append(list(paths))
                    return {"ok": True, "mode": "by_path", "status_code": 200, "elapsed_ms": 10, "paths": list(paths)}

                async def fake_jf_refresh(c, **kwargs):
                    return {"ok": True, "status_code": 204, "elapsed_ms": 5}

                sec_vals = {"moviepilot_api_token": "mp-t", "media_server_api_key": "jf-k"}
                with (
                    mock.patch.object(secret_store, "get", side_effect=lambda k: sec_vals.get(k)),
                    mock.patch.object(downstream, "trigger_moviepilot_by_path", side_effect=fake_bp),
                    mock.patch.object(media_server, "trigger_library_refresh", side_effect=fake_jf_refresh),
                ):
                    trig = asyncio.run(svc.trigger_downstream_sync(moviepilot=True, jellyfin=True, use_landing_paths=True))
                    self.assertTrue(trig["ok"])
                    self.assertEqual(bp_paths, [["/Media/TV/心诉 (2026)/Season 01"]])
                    self.assertEqual(trig["jellyfin_scheduled_sec"], 15)

                    jf_due = svc.store.state_get(downstream.STATE_PLUGIN, downstream.JELLYFIN_DUE_KEY)
                    t_jf = float(jf_due["due_at"]) + 1.0
                    r_jf = asyncio.run(downstream.tick(svc.store, cfg, now=t_jf))
                    self.assertTrue(r_jf["jellyfin"])
                    self.assertFalse(r_jf["verify_due"])

                    r_ver = asyncio.run(downstream.tick(svc.store, cfg, now=t_jf + downstream.POST_REFRESH_VERIFY_DELAY_SEC + 1.0))
                    self.assertTrue(r_ver["verify_due"])

                # 单条/全部手动忽略落地告警
                dis = svc.dismiss_landing_alerts(alert["task_ids"])
                self.assertEqual(dis["dismissed"], 2)
                self.assertEqual(dis["remaining"], 0)
                self.assertEqual(media_server.get_landing_state(svc.store)["missing"], [])

                # 电影在 115 仍存在但 Jellyfin 未见 -> 保留告警；测试 dismiss_landing_alerts(None) 全部清除
                fake_drive.dirs[200] = [{"id": 201, "name": "仍在盘电影 (2026)", "is_dir": True}]
                fake_drive.dirs[201] = [{"id": 602, "name": "仍在盘电影.mkv", "is_dir": False}]
                save_done(
                    "mv-keep", media_type="movie", title="仍在盘电影", tmdbid=280004, alias="电影", cid="200",
                    plan=[{"src_id": 602, "target_dir": "仍在盘电影 (2026)", "target_name": "仍在盘电影.mkv"}],
                )
                with mock.patch.object(media_server, "_get_json", side_effect=fake_jf):
                    res2 = asyncio.run(media_server.verify_landing_with_store(
                        cfg, svc.store, api_key="k1", now=now, drive_resolver=lambda _ctx: fake_drive
                    ))
                self.assertEqual(len(res2["missing"]), 1)
                self.assertEqual(res2["missing"][0]["title"], "仍在盘电影")
                dis_all = svc.dismiss_landing_alerts(None)
                self.assertEqual(dis_all["dismissed"], 1)
                self.assertEqual(dis_all["remaining"], 0)

                # 刚提交 2 分钟正在正常下载的 magnet_waiting 不应进入 stuck_manual 红色告警
                c_wait = PipelineContext(raw=RawMessage(source="yysub", msg_id="mw-1", text="t"))
                c_wait.state = TaskState.NEED_MANUAL
                c_wait.parsed = ParsedResource(is_media=True, media_type="tv", title="正常下载中", season=1, episodes=[5])
                c_wait.ns("storage").update({
                    "phase": "receiving",
                    "manifest": {"cloud_kind": "magnet"},
                    "auto_recheck": {"since": now - 120},
                })
                svc.store.save_task(c_wait)
                dash = svc.dashboard()
                self.assertEqual(dash["stuck_manual"]["total"], 0)
                self.assertEqual(dash["stuck_manual"]["magnet_waiting"], 1)
            finally:
                svc.store.close()

    def test_reconcile_library_work_partial_and_full_removal(self) -> None:
        from reelay.core.store import DEDUP_EPISODE

        class _FakeReconcileDrive:
            def __init__(self) -> None:
                self.dirs: dict[int, list[dict]] = {
                    100: [{"id": 101, "name": "新聊斋 (2026)", "is_dir": True}],
                    101: [{"id": 102, "name": "Season 01", "is_dir": True}],
                    # 115 目录里 E01/E02 已删，只剩 E03；另单集任务 E04 也被删
                    102: [{"id": 303, "name": "新聊斋 - S01E03.mkv", "is_dir": False}],
                }

            def iterdir(self, cid: int) -> list[dict]:
                if int(cid) not in self.dirs:
                    raise FileNotFoundError(cid)
                return list(self.dirs[int(cid)])

        class _FakeStorage:
            name = "p115"
            def library(self): return _FakeReconcileDrive()

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("save_dirs:\n  默认: '0'\n  剧集: '100'\n", encoding="utf-8")
            svc = open_service(Path(tmp))
            try:
                svc.pipeline.reg.providers.setdefault("storage", {})["p115"] = _FakeStorage()

                # 任务 1：合集 E01-E03（E01/E02 已从 115 删除，E03 仍在）
                c_pack = PipelineContext(raw=RawMessage(source="tg", msg_id="rec-pack", text="t"))
                c_pack.state = TaskState.DONE
                c_pack.save_dir_cid = "100"
                c_pack.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="新聊斋", year=2026,
                    season=1, episodes=[1, 2, 3], raw_fields={"tmdbid": 284200},
                )
                c_pack.meta["tmdb"] = {"matched": True, "tmdbid": 284200}
                c_pack.ns("storage").update({
                    "provider": "p115",
                    "landed": [
                        {"id": 301, "name": "新聊斋 - S01E01.mkv", "size": 100},
                        {"id": 302, "name": "新聊斋 - S01E02.mkv", "size": 100},
                        {"id": 303, "name": "新聊斋 - S01E03.mkv", "size": 100},
                    ],
                })
                c_pack.ns("organize").update({
                    "base_cid": "100",
                    "plan": [
                        {"src_id": 301, "target_dir": "新聊斋 (2026)/Season 01", "target_name": "新聊斋 - S01E01.mkv"},
                        {"src_id": 302, "target_dir": "新聊斋 (2026)/Season 01", "target_name": "新聊斋 - S01E02.mkv"},
                        {"src_id": 303, "target_dir": "新聊斋 (2026)/Season 01", "target_name": "新聊斋 - S01E03.mkv"},
                    ],
                })
                svc.store.save_task(c_pack)
                with svc.store._lock, svc.store._conn:
                    for ep in (1, 2, 3):
                        svc.store._conn.execute(
                            "INSERT INTO dedup(kind, key, task_id, created_at) VALUES (?,?,?,?)",
                            (DEDUP_EPISODE, f"p115:100:tmdb:284200|S01|E{ep:02d}", c_pack.task_id, time.time()),
                        )

                # 任务 2：单集 E04（已从 115 删除 -> 整条任务应撤回）
                c_single = PipelineContext(raw=RawMessage(source="tg", msg_id="rec-ep4", text="t"))
                c_single.state = TaskState.DONE
                c_single.save_dir_cid = "100"
                c_single.parsed = ParsedResource(
                    is_media=True, media_type="tv", title="新聊斋", year=2026,
                    season=1, episodes=[4], raw_fields={"tmdbid": 284200},
                )
                c_single.meta["tmdb"] = {"matched": True, "tmdbid": 284200}
                c_single.ns("storage").update({
                    "provider": "p115",
                    "landed": [{"id": 304, "name": "新聊斋 - S01E04.mkv", "size": 100}],
                })
                c_single.ns("organize").update({
                    "base_cid": "100",
                    "plan": [{"src_id": 304, "target_dir": "新聊斋 (2026)/Season 01", "target_name": "新聊斋 - S01E04.mkv"}],
                })
                svc.store.save_task(c_single)
                with svc.store._lock, svc.store._conn:
                    svc.store._conn.execute(
                        "INSERT INTO dedup(kind, key, task_id, created_at) VALUES (?,?,?,?)",
                        (DEDUP_EPISODE, "p115:100:tmdb:284200|S01|E04", c_single.task_id, time.time()),
                    )

                res = asyncio.run(svc.reconcile_library_work(title="新聊斋", tmdbid=284200, media_type="tv"))
                self.assertTrue(res["ok"])
                self.assertEqual(res["checked_files"], 4)
                self.assertEqual(res["removed_files"], 3)
                self.assertEqual(res["remaining_files"], 1)
                self.assertEqual(res["deleted_tasks"], 1)
                self.assertEqual(res["updated_tasks"], 1)

                # 影库现在只剩 E03；E01/E02/E04 去重已释放可重新补集，E03 仍受去重保护
                lib = svc.library()
                self.assertEqual(len(lib["groups"]), 1)
                self.assertEqual(lib["groups"][0]["seasons"]["1"], [3])
                self.assertFalse(svc.store.seen(DEDUP_EPISODE, "p115:100:tmdb:284200|S01|E01"))
                self.assertFalse(svc.store.seen(DEDUP_EPISODE, "p115:100:tmdb:284200|S01|E02"))
                self.assertTrue(svc.store.seen(DEDUP_EPISODE, "p115:100:tmdb:284200|S01|E03"))
                self.assertFalse(svc.store.seen(DEDUP_EPISODE, "p115:100:tmdb:284200|S01|E04"))

                # 再次校准：全部一致，0 变动
                res2 = asyncio.run(svc.reconcile_library_work(title="新聊斋", tmdbid=284200, media_type="tv"))
                self.assertEqual(res2["removed_files"], 0)
                self.assertEqual(res2["remaining_files"], 1)
            finally:
                svc.store.close()


if __name__ == "__main__":
    unittest.main()
