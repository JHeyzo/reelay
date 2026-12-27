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


if __name__ == "__main__":
    unittest.main()
