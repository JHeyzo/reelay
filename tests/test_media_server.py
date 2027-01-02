"""Jellyfin / Emby 观看记录检测、片尾容错判定与已完结已看完标注测试。"""
from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from reelay.core import config, media_server, subscriptions
from reelay.core.bootstrap import open_service
from reelay.core.contracts import Decision, ParsedResource, PipelineContext, RawMessage, TaskState
from reelay.core.store import Store


def _ticks(minutes: float) -> int:
    return int(minutes * 60 * media_server.TICKS_PER_SEC)


class MediaServerWatchTests(unittest.TestCase):
    def test_headers_include_jellyfin_12_and_emby_auth(self) -> None:
        jf_headers = media_server._headers("  test-token-123  ", server_type="jellyfin")
        self.assertNotIn("X-Emby-Token", jf_headers)
        self.assertEqual(jf_headers["Authorization"], 'MediaBrowser Token="test-token-123"')
        self.assertEqual(jf_headers["Accept"], "application/json")

        emby_headers = media_server._headers("  test-token-123  ", server_type="emby")
        self.assertEqual(emby_headers["X-Emby-Token"], "test-token-123")
        self.assertEqual(emby_headers["Authorization"], 'MediaBrowser Token="test-token-123"')
        self.assertEqual(emby_headers["Accept"], "application/json")

    def test_evaluate_episode_watched_rules(self) -> None:
        # 1. 原生 Played=True 直接判定已看完
        r1 = media_server.evaluate_episode_watched(
            {"UserData": {"Played": True, "LastPlayedDate": "2026-12-24T01:00:00Z"}}
        )
        self.assertTrue(r1.watched)
        self.assertEqual(r1.reason, "played")
        self.assertEqual(r1.last_played_date, "2026-12-24")

        # 2. 未触发 Played，但进度 >= 85%（常规跳过片尾）
        r2 = media_server.evaluate_episode_watched(
            {"RunTimeTicks": _ticks(45), "UserData": {"Played": False, "PlaybackPositionTicks": _ticks(39)}},
            watched_percent=85,
            remaining_minutes=5,
        )
        self.assertTrue(r2.watched)
        self.assertEqual(r2.reason, "percent")
        self.assertAlmostEqual(r2.percent, 86.7, delta=0.2)

        # 3. 即使百分比阈值设得很严（95%），但 60 分钟剧集只剩 4 分钟片尾（<= 5 分钟且已播过半）依然判看完
        r3 = media_server.evaluate_episode_watched(
            {"RunTimeTicks": _ticks(60), "UserData": {"Played": False, "PlaybackPositionTicks": _ticks(56)}},
            watched_percent=95,
            remaining_minutes=5,
        )
        self.assertTrue(r3.watched)
        self.assertEqual(r3.reason, "remaining")
        self.assertEqual(r3.remaining_sec, 240)

        # 4. 超短片（3 分钟）只看了 30 秒（< 50%），尽管剩余 2.5 分钟 <= 5 分钟，不应误判已看完
        r4 = media_server.evaluate_episode_watched(
            {"RunTimeTicks": _ticks(3), "UserData": {"Played": False, "PlaybackPositionTicks": _ticks(0.5)}},
            watched_percent=85,
            remaining_minutes=5,
        )
        self.assertFalse(r4.watched)

        # 5. 普通未看完（45 分钟看了 25 分钟）
        r5 = media_server.evaluate_episode_watched(
            {"RunTimeTicks": _ticks(45), "UserData": {"Played": False, "PlaybackPositionTicks": _ticks(25)}},
            watched_percent=85,
            remaining_minutes=5,
        )
        self.assertFalse(r5.watched)
        self.assertEqual(r5.reason, "unwatched")

    def test_season_last_episode_requires_complete_season(self) -> None:
        # 已完结标记直接取完结集数
        self.assertEqual(
            media_server.season_last_episode(
                {"finished": {"date": "2026-12-20", "episodes": 10}, "total": 10},
                have=list(range(1, 11)),
                missing=[],
            ),
            10,
        )

        # 未标 finished，但 total=8 且 1..8 全部入库无缺集 -> 可检测第 8 集
        self.assertEqual(
            media_server.season_last_episode(
                {"finished": None, "total": 8},
                have=list(range(1, 9)),
                missing=[],
            ),
            8,
        )

        # 尚缺第 8 集 -> 返回 None，不提前结束订阅
        self.assertIsNone(
            media_server.season_last_episode(
                {"finished": None, "total": 8},
                have=list(range(1, 8)),
                missing=[8],
            )
        )

    def test_media_server_config_validation(self) -> None:
        cfg = config.normalize_config({
            "media_server": {
                "enabled": True,
                "type": "Jellyfin",
                "base_url": "http://192.168.1.10:8096/",
                "user_id": "abc123",
                "poll_interval_min": 15,
                "watched_percent": 88,
                "remaining_minutes": 4,
                "use_proxy": False,
            },
        })
        self.assertEqual(cfg["media_server"]["type"], "jellyfin")
        self.assertEqual(cfg["media_server"]["base_url"], "http://192.168.1.10:8096")
        self.assertEqual(cfg["media_server"]["watched_percent"], 88)

        with self.assertRaisesRegex(ValueError, "media_server.base_url"):
            config.normalize_config({"media_server": {"base_url": "ftp://bad"}})

        with self.assertRaisesRegex(ValueError, "media_server.watched_percent"):
            config.normalize_config({"media_server": {"watched_percent": 20}})

    def test_sync_watched_ends_complete_subscription_and_marks_watched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "config.yaml").write_text(
                "system:\n"
                "  save_dirs: {默认: '1001'}\n"
                "  media_server:\n"
                "    enabled: true\n"
                "    type: jellyfin\n"
                "    base_url: http://127.0.0.1:8096\n"
                "    watched_percent: 85\n"
                "    remaining_minutes: 5\n",
                encoding="utf-8",
            )
            service = open_service(data_dir)
            store = service.store
            try:
                # 1) 订阅 A：共 2 集且 2 集全部入库（尚未置 finished）
                sub_a = store.add_subscription(
                    subscriptions.key({"title": "测试美剧", "season": 1, "tmdbid": 12345}),
                    {"title": "测试美剧", "season": 1, "total": 2, "tmdbid": 12345, "auto": True},
                )
                # 2) 订阅 B：共 4 集，只存了 2 集（未全集入库）
                sub_b = store.add_subscription(
                    subscriptions.key({"title": "连载新剧", "season": 1, "tmdbid": 67890}),
                    {"title": "连载新剧", "season": 1, "total": 4, "tmdbid": 67890, "auto": True},
                )
                self.assertIsNotNone(sub_a)
                self.assertIsNotNone(sub_b)

                # 写入入库记录：测试美剧 S01E01-E02，连载新剧 S01E01-E02
                for tid, title, tmdbid, eps in (
                    ("t-a", "测试美剧", 12345, [1, 2]),
                    ("t-b", "连载新剧", 67890, [1, 2]),
                ):
                    ctx = PipelineContext(
                        task_id=tid,
                        raw=RawMessage(source="telegram:@bot", msg_id=tid, text=title),
                        state=TaskState.DONE,
                        parsed=ParsedResource(is_media=True, media_type="tv", title=title, season=1, episodes=eps),
                        decision=Decision.SAVE,
                        save_dir_alias="默认",
                        save_dir_cid="1001",
                        result={"ok": True, "provider": "p115", "storage_verified": True},
                        meta={
                            "tmdb": {"matched": True, "tmdbid": tmdbid, "title": title, "kind": "tv"},
                            "storage": {
                                "provider": "p115",
                                "identity": {
                                    "provider": "p115",
                                    "cid": "1001",
                                    "share_code": tid,
                                    "title": title,
                                    "work": {"title": title, "year": None, "tmdbid": tmdbid, "kind": "tv"},
                                    "season": 1,
                                    "episodes": eps,
                                },
                            },
                        },
                    )
                    store.finish_transfer(ctx)

                # 模拟 Jellyfin 返回订阅 A 第 2 集播至 90%（剩片尾）
                async def fake_fetch(cfg, candidates, *, api_key=None):
                    self.assertEqual(len(candidates), 1)
                    self.assertEqual(candidates[0][0]["id"], sub_a["id"])
                    self.assertEqual(candidates[0][1], 2)
                    return {
                        sub_a["id"]: (
                            2,
                            media_server.WatchCheckResult(
                                watched=True,
                                percent=90.0,
                                remaining_sec=240,
                                reason="percent",
                                last_played_date="2026-12-24",
                            ),
                        )
                    }

                with mock.patch.object(media_server, "fetch_watched_matches", fake_fetch):
                    res = asyncio.run(
                        media_server.sync_watched_with_store(
                            service.get_config(), store, service.pipeline, api_key="dummy-key"
                        )
                    )
                self.assertEqual(res["checked"], 1)
                self.assertEqual(res["skipped_incomplete"], 1)
                self.assertEqual(len(res["newly_watched"]), 1)
                self.assertEqual(res["newly_watched"][0]["title"], "测试美剧")

                # 验证：订阅 A 已自动结束（finished 置位）且 list_subscriptions 返回 watched 标注
                listed = service.list_subscriptions()["items"]
                item_a = next(i for i in listed if i["id"] == sub_a["id"])
                item_b = next(i for i in listed if i["id"] == sub_b["id"])
                self.assertIsNotNone(item_a["finished"])
                self.assertEqual(item_a["finished"]["episodes"], 2)
                self.assertIsNotNone(item_a["watched"])
                self.assertEqual(item_a["watched"]["episode"], 2)
                self.assertEqual(item_a["watched"]["percent"], 90.0)
                self.assertIsNone(item_b["finished"])
                self.assertIsNone(item_b["watched"])

                # 手动取消已看完标注 -> 保留已完结但清空 watched
                service.set_subscription_watched({"id": sub_a["id"]}, False)
                item_a2 = next(i for i in service.list_subscriptions()["items"] if i["id"] == sub_a["id"])
                self.assertIsNotNone(item_a2["finished"])
                self.assertIsNone(item_a2["watched"])

                # 手动重新标注已看完，然后继续订阅 -> 清除 finished 与 watched
                service.set_subscription_watched({"id": sub_a["id"]}, True)
                service.reopen_subscription({"id": sub_a["id"]})
                item_a3 = next(i for i in service.list_subscriptions()["items"] if i["id"] == sub_a["id"])
                self.assertIsNone(item_a3["finished"])
                self.assertIsNone(item_a3["watched"])
            finally:
                store.close()

    def test_landing_verify_path_fallback_and_misclassified_movie_diagnosis(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(f"{tmp}/reelay.db")
            try:
                cfg = {
                    "media_server": {
                        "enabled": True,
                        "type": "jellyfin",
                        "base_url": "http://jf.local:8096",
                        "user_id": "u1",
                    },
                    "downstream": {"verify_grace_min": 10},
                }
                now_ts = time.time()
                # 任务 1：西游记 1999，Jellyfin 刮错了 TMDB ID 但 Series.Path 匹配精确作品目录且集数齐全 -> 应消警
                ctx_ok = PipelineContext(
                    raw=RawMessage(source="tg", msg_id="xyj-ok", text="西游记 1999"),
                    task_id="t-xyj-ok",
                    save_dir_alias="动漫",
                    save_dir_cid="10",
                )
                ctx_ok.parsed = ParsedResource(
                    is_media=True, media_type="anime", title="西游记", year=1999, season=1, episodes=[1, 2],
                )
                ctx_ok.meta["tmdb"] = {"tmdbid": 37483}
                ctx_ok.meta["organize"] = {
                    "plan": [
                        {"target_dir": "国产动漫/西游记 (1999) [tmdbid=37483]/Season 01", "target_name": "西游记 - S01E01.mkv"},
                        {"target_dir": "国产动漫/西游记 (1999) [tmdbid=37483]/Season 01", "target_name": "西游记 - S01E02.mkv"},
                    ]
                }
                ctx_ok.state = TaskState.DONE
                store.save_task(ctx_ok)

                # 任务 2：另一部番剧被 Jellyfin 误扫进电影库（Movie/Video 路径命中，Series 未见）-> 应诊断 misclassified_as_movie
                ctx_mis = PipelineContext(
                    raw=RawMessage(source="tg", msg_id="xyj-mis", text="葫芦兄弟 1986"),
                    task_id="t-hlx-mis",
                    save_dir_alias="动漫",
                    save_dir_cid="10",
                )
                ctx_mis.parsed = ParsedResource(
                    is_media=True, media_type="anime", title="葫芦兄弟", year=1986, season=1, episodes=[1, 2],
                )
                ctx_mis.meta["tmdb"] = {"tmdbid": 99001}
                ctx_mis.meta["organize"] = {
                    "plan": [
                        {"target_dir": "国产动漫/葫芦兄弟 (1986) [tmdbid=99001]/Season 01", "target_name": "葫芦兄弟 - S01E01.mkv"},
                        {"target_dir": "国产动漫/葫芦兄弟 (1986) [tmdbid=99001]/Season 01", "target_name": "葫芦兄弟 - S01E02.mkv"},
                    ]
                }
                ctx_mis.state = TaskState.DONE
                store.save_task(ctx_mis)

                async def fake_get_json(url, *, params=None, **_kwargs):
                    params = params or {}
                    if url.endswith("/Users/u1/Items"):
                        inc = params.get("IncludeItemTypes")
                        if inc == "Series":
                            return {
                                "Items": [
                                    {
                                        "Id": "ser-xyj",
                                        "Name": "西游记",
                                        "ProviderIds": {"Tmdb": "888888"},  # Jellyfin 刮了不同 TMDB ID
                                        "Path": "/data/strm/动漫/国产动漫/西游记 (1999) [tmdbid=37483]",
                                    }
                                ]
                            }
                        if inc in ("Movie,Video", "Video"):
                            return {
                                "Items": [
                                    {
                                        "Id": "mov-hlx-1",
                                        "Name": "葫芦兄弟 - S01E01",
                                        "Path": "/data/strm/动漫/国产动漫/葫芦兄弟 (1986) [tmdbid=99001]/Season 01/葫芦兄弟 - S01E01.strm",
                                    }
                                ]
                            }
                    if url.endswith("/Shows/ser-xyj/Episodes"):
                        return {
                            "Items": [
                                {"ParentIndexNumber": 1, "IndexNumber": 1},
                                {"ParentIndexNumber": 1, "IndexNumber": 2},
                            ]
                        }
                    return {"Items": []}

                with mock.patch.object(media_server, "_get_json", side_effect=fake_get_json):
                    res = asyncio.run(
                        media_server.verify_landing_with_store(
                            cfg, store, api_key="dummy-key", now=now_ts + 3600,
                        )
                    )
                self.assertEqual(res["verified"], 1)
                self.assertEqual(len(res["missing"]), 1)
                alert = res["missing"][0]
                self.assertEqual(alert["title"], "葫芦兄弟")
                self.assertEqual(alert["reason"], "misclassified_as_movie")
                self.assertIn("误扫为电影", alert["reason_detail"])
                self.assertTrue(alert.get("checked_at"))
            finally:
                store.close()

    def test_landing_verify_defers_during_scan_and_refreshes_reason_after(self):
        from reelay.core import downstream

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(f"{tmp}/reelay.db")
            try:
                cfg = {
                    "media_server": {
                        "enabled": True,
                        "type": "jellyfin",
                        "base_url": "http://jf.local:8096",
                        "user_id": "u1",
                    },
                    "downstream": {"verify_grace_min": 10},
                }
                now_ts = time.time()
                ctx = PipelineContext(
                    raw=RawMessage(source="tg", msg_id="xyj-scan", text="西游记 1999"),
                    task_id="t-xyj-scan",
                    save_dir_alias="动漫剧集",
                    save_dir_cid="10",
                )
                ctx.parsed = ParsedResource(
                    is_media=True, media_type="anime", title="西游记", year=1999, season=1, episodes=[1, 2, 3],
                )
                ctx.meta["tmdb"] = {"tmdbid": 37483}
                ctx.meta["organize"] = {
                    "plan": [
                        {"target_dir": "国产动漫/西游记 (1999) [tmdbid=37483]/Season 01", "target_name": f"西游记 - S01E0{i}.mkv"}
                        for i in (1, 2, 3)
                    ]
                }
                ctx.state = TaskState.DONE
                store.save_task(ctx)

                # 先写入一条旧的「误扫为电影」告警
                store.state_set(
                    *media_server.LANDING_STATE_KEY,
                    {
                        "checked_at": now_ts - 600,
                        "verified": 0,
                        "missing": [{
                            "work_key": "tmdb:tv:37483:s1",
                            "title": "西游记",
                            "season": 1,
                            "reason": "misclassified_as_movie",
                            "reason_detail": "旧文案：误扫为电影",
                            "missing_episodes": [1, 2, 3],
                            "elapsed_min": 40,
                        }],
                        "dismissed": {},
                    },
                )

                # 1) Jellyfin 正在扫描媒体库（42.5%）：必须避让，不扫 Items、不报部分缺集、保留既有状态并排期 30s 后复核
                async def fake_scanning(url, *, params=None, **_kwargs):
                    if url.endswith("/ScheduledTasks"):
                        return [{
                            "Key": "RefreshLibrary",
                            "Name": "Scan Media Library",
                            "State": "Running",
                            "CurrentProgressPercentage": 42.5,
                        }]
                    raise AssertionError(f"扫库中途不应请求媒体列表：{url}")

                with mock.patch.object(media_server, "_get_json", side_effect=fake_scanning):
                    res_scan = asyncio.run(
                        media_server.verify_landing_with_store(
                            cfg, store, api_key="dummy-key", now=now_ts + 3600,
                        )
                    )
                self.assertTrue(res_scan["deferred"])
                self.assertTrue(res_scan["scanning"])
                self.assertEqual(res_scan["scan_progress"], 42.5)
                self.assertEqual(res_scan["missing"][0]["reason"], "misclassified_as_movie")
                due = store.state_get(downstream.STATE_PLUGIN, downstream.VERIFY_DUE_KEY)
                self.assertIsNotNone(due)
                self.assertGreaterEqual(float(due), now_ts + 3600 + 25)

                # 2) 扫描结束：剧集已进 Series 但缺 E03 -> 原因从 misclassified_as_movie 刷新为 missing_episodes，旧 reason_detail 清除且更新 checked_at
                async def fake_done(url, *, params=None, **_kwargs):
                    params = params or {}
                    if url.endswith("/ScheduledTasks"):
                        return [{"Key": "RefreshLibrary", "Name": "Scan Media Library", "State": "Idle"}]
                    if url.endswith("/Users/u1/Items"):
                        if params.get("IncludeItemTypes") == "Series":
                            return {
                                "Items": [{
                                    "Id": "ser-xyj",
                                    "Name": "西游记",
                                    "ProviderIds": {"Tmdb": "37483"},
                                    "Path": "/data/strm/动漫剧集/国产动漫/西游记 (1999) [tmdbid=37483]",
                                }]
                            }
                        return {"Items": []}
                    if url.endswith("/Shows/ser-xyj/Episodes"):
                        return {
                            "Items": [
                                {"ParentIndexNumber": 1, "IndexNumber": 1},
                                {"ParentIndexNumber": 1, "IndexNumber": 2},
                            ]
                        }
                    return {"Items": []}

                verify_ts = now_ts + 3660
                with mock.patch.object(media_server, "_get_json", side_effect=fake_done):
                    res_done = asyncio.run(
                        media_server.verify_landing_with_store(
                            cfg, store, api_key="dummy-key", now=verify_ts,
                        )
                    )
                self.assertFalse(res_done["deferred"])
                self.assertFalse(res_done["scanning"])
                self.assertEqual(len(res_done["missing"]), 1)
                alert = res_done["missing"][0]
                self.assertEqual(alert["reason"], "missing_episodes")
                self.assertEqual(alert["missing_episodes"], [3])
                self.assertNotIn("reason_detail", alert)
                self.assertEqual(alert["checked_at"], verify_ts)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()


class SubtitleInventoryTests(unittest.TestCase):
    def test_path_key_and_group_aggregation(self) -> None:
        inv = {"updated_at": 1, "items": [
            {"id": "1", "path_key": media_server.subtitle_path_key(
                "/media/strm/TV/欧美剧集/Show (2026)/Season 01/Show - S01E01 - 1080p.strm"),
             "status": "zh", "langs": ["zh"], "codecs": ["ass"], "external_count": 0},
            {"id": "2", "path_key": media_server.subtitle_path_key(
                "/media/strm/TV/欧美剧集/Show (2026)/Season 01/Show - S01E02 - 1080p.strm"),
             "status": "unprobed", "langs": [], "codecs": [], "external_count": 0},
        ]}
        st = media_server.subtitle_status_for_files([
            "欧美剧集/Show (2026)/Season 01/Show - S01E01 - 1080p.mkv",
            "欧美剧集/Show (2026)/Season 01/Show - S01E02 - 1080p.mkv",
        ], inv)
        self.assertEqual(st["status"], "partial_zh")
        self.assertEqual(st["label"], "中字 1/2·未探测 1")
        self.assertIsNone(media_server.subtitle_status_for_files(["Other/x.mkv"], inv))

    def test_iso_strm_double_extension(self) -> None:
        self.assertEqual(
            media_server.subtitle_path_key("/media/strm/Movies/A (1991)/A - 2160p.iso.strm"),
            media_server.subtitle_path_key("A (1991)/A - 2160p.iso"),
        )
