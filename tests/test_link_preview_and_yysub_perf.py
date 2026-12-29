"""裸链预识别（115 分享 / 电驴 / 磁力，AI 与无 AI 规则双模式）及外部资源渠道插件缓存与直存测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelay.core import ai, tmdb
from reelay.core.bootstrap import open_service
from reelay.core.contracts import TaskState


class _CountingExternalMediaPlugin:
    """统计调用次数的模拟外部资源渠道插件，验证详情缓存与测活/直存统一路由。"""

    name = "ext_media"
    label = "外部资源站"
    ui_category = "media_source"
    provides = {
        "list_media_sources": "list_sources",
        "search_media_source": "search_source",
        "fetch_media_resource": "fetch_resource",
        "probe_media_hashes": "probe_hashes",
        "resolve_media_items": "resolve_items",
    }

    def __init__(self) -> None:
        self.resource_calls = 0
        self.probe_calls: list[list[str]] = []
        self.resolve_calls: list[list[str]] = []

    def list_sources(self) -> list[dict]:
        return [{"id": "ext_media", "label": "外部资源站", "enabled": True}]

    def search_source(self, source_id: str, query: str) -> list[dict]:
        return [{"source": "ext_media", "id": "43319", "title": "测试美剧", "year": 2025}]

    def fetch_resource(self, source_id: str, rid: str) -> dict:
        self.resource_calls += 1
        return {
            "source": "ext_media",
            "id": rid,
            "title": "测试美剧",
            "media_type": "tv",
            "seasons": [1],
            "resolutions": ["1080p"],
            "items": [
                {
                    "item_id": "9001",
                    "name": "Test.Show.S01E01.1080p.WEB-DL.mkv",
                    "season": 1,
                    "episode": 1,
                    "resolution": "1080p",
                    "size": "1.5 GB",
                },
                {
                    "item_id": "9002",
                    "name": "Test.Show.S01E02.1080p.WEB-DL.mkv",
                    "season": 1,
                    "episode": 2,
                    "resolution": "1080p",
                    "size": "1.6 GB",
                },
            ],
        }

    def probe_hashes(self, source_id: str, rid: str, item_ids: list[str]) -> dict[str, str]:
        self.probe_calls.append(list(item_ids))
        return {
            iid: ("aa" if iid == "9001" else "bb") * 20
            for iid in item_ids
        }

    def resolve_items(self, source_id: str, rid: str, item_ids: list[str], *, season: int | None = None) -> dict:
        self.resolve_calls.append(list(item_ids))
        urls = [f"magnet:?xt=urn:btih:{('aa' if iid == '9001' else 'bb') * 20}" for iid in item_ids]
        return {
            "source": "ext_media",
            "text": "《测试美剧》 S01E01-E02\n" + "\n".join(urls),
            "urls": urls,
            "structured_media": {
                "title": "测试美剧",
                "media_type": "tv",
                "year": 2025,
                "season": 1,
                "episodes": [1, 2],
                "resolution": "1080p",
                "source_label": "外部资源站",
            },
        }


class _PreviewShareStorage:
    name = "p115"

    def __init__(self, preview_payload: dict) -> None:
        self._payload = preview_payload

    def ready(self) -> bool:
        return True

    def preview_share(self, share_code: str, receive_code: str | None = None) -> dict:
        return dict(self._payload)


class LinkPreviewDualModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_rule_mode_without_ai_for_ed2k_115_and_magnet(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                svc.pipeline.cfg["save_dirs"] = {"默认": "100", "电影": "100", "剧集": "200"}
                svc.pipeline.save_dirs = {"默认": "100", "电影": "100", "剧集": "200"}

                # 1. 裸电驴多集（未配置 AI）
                ed2k_text = "\n".join([
                    "ed2k://|file|Severance.S02E01.2160p.WEB-DL.mkv|2147483648|" + "1" * 32 + "|/",
                    "ed2k://|file|Severance.S02E02.2160p.WEB-DL.mkv|2147483648|" + "2" * 32 + "|/",
                ])
                with (
                    mock.patch.object(ai, "make_client", return_value=(None, "")),
                    mock.patch.object(tmdb, "api_key", return_value=None),
                ):
                    res = await svc.preview_link(ed2k_text)
                self.assertFalse(res["ai_configured"])
                self.assertEqual(res["mode"], "rule")
                self.assertEqual(res["link_kind"], "ed2k")
                self.assertEqual(res["link_count"], 2)
                self.assertEqual(res["media_type"], "tv")
                self.assertEqual(res["season"], 2)
                self.assertEqual(res["episodes"], [1, 2])
                self.assertEqual(res["resolution"], "2160p")
                self.assertIn("Severance", res["title"])

                # 2. 裸 115 分享（多电影合集，只读预览拿目录名和视频清单）
                fake_storage = _PreviewShareStorage(
                    {
                        "ok": True,
                        "unavailable": None,
                        "root_names": ["Harry Potter 4K Collection"],
                        "files": [
                            {"name": "1.Harry.Potter.and.the.Sorcerer's.Stone.2001.2160p.mkv", "size": 30_000_000_000},
                            {"name": "2.Harry.Potter.and.the.Chamber.of.Secrets.2002.2160p.mkv", "size": 32_000_000_000},
                        ],
                        "total_size": 62_000_000_000,
                    }
                )
                svc.pipeline.services.storage_for = lambda _ctx: fake_storage
                with (
                    mock.patch.object(ai, "make_client", return_value=(None, "")),
                    mock.patch.object(tmdb, "api_key", return_value=None),
                ):
                    p115_res = await svc.preview_link("https://115cdn.com/s/sw3abcd1234?password=efgh")
                self.assertEqual(p115_res["link_kind"], "p115")
                self.assertEqual(p115_res["mode"], "rule")
                self.assertTrue(p115_res["is_collection_hint"])
                self.assertEqual(len(p115_res["files"]), 2)
                self.assertIn("Harry Potter", p115_res["title"])

                # 3. 纯哈希裸磁力（无 dn）→ 标 bare_magnet 且允许直存 115
                bare_magnet = "magnet:?xt=urn:btih:" + "cd" * 20
                with (
                    mock.patch.object(ai, "make_client", return_value=(None, "")),
                    mock.patch.object(tmdb, "api_key", return_value=None),
                ):
                    m_res = await svc.preview_link(bare_magnet)
                    self.assertTrue(m_res["bare_magnet"])
                    submitted = await svc.submit_message(bare_magnet, auto_approve=True)
                self.assertEqual(submitted["state"], TaskState.QUEUED.value)
                self.assertTrue(submitted["context"]["parsed"]["title"].startswith("磁力资源-"))
            finally:
                svc.store.close()

    async def test_ai_mode_when_configured_and_rule_toggle(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                fake_ai_reply = (
                    {
                        "media_type": "movie",
                        "title": "沙丘2",
                        "original_title": "Dune: Part Two",
                        "year": 2024,
                        "season": None,
                        "episodes": [],
                        "resolution": "2160p",
                        "is_collection": False,
                        "reason": "由磁力文件名识别",
                    },
                    1,
                )
                magnet_dn = (
                    "magnet:?xt=urn:btih:" + "ef" * 20 + "&dn=Dune.Part.Two.2024.2160p.UHD.BluRay.x265-GRP.mkv"
                )
                with (
                    mock.patch.object(ai, "make_client", return_value=(object(), "mock-model")),
                    mock.patch.object(ai, "complete_json", new=mock.AsyncMock(return_value=fake_ai_reply)) as mock_ai,
                    mock.patch.object(tmdb, "api_key", return_value=None),
                ):
                    # 已配置 AI：默认自动走 AI 模式
                    res_ai = await svc.preview_link(magnet_dn)
                    self.assertTrue(res_ai["ai_configured"])
                    self.assertEqual(res_ai["mode"], "ai")
                    self.assertEqual(res_ai["title"], "沙丘2")
                    self.assertEqual(res_ai["year"], 2024)
                    self.assertEqual(mock_ai.await_count, 1)

                    # 显式切 use_ai=False：走纯规则，不额外调用 AI
                    res_rule = await svc.preview_link(magnet_dn, use_ai=False)
                    self.assertTrue(res_rule["ai_configured"])
                    self.assertEqual(res_rule["mode"], "rule")
                    self.assertEqual(mock_ai.await_count, 1)
                    self.assertEqual(res_rule["year"], 2024)
            finally:
                svc.store.close()


class ExternalMediaSourceCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_external_media_resource_cache_probe_and_direct_submit(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                svc.pipeline.cfg["save_dirs"] = {"默认": "100", "剧集": "200"}
                svc.pipeline.save_dirs = {"默认": "100", "剧集": "200"}
                plugin = _CountingExternalMediaPlugin()
                svc.pipeline.reg.listeners.setdefault("ext_test", []).append(plugin)

                with mock.patch("reelay.core.tracker_probe.probe_infohashes", return_value=({}, 1)):
                    # 1. 打开详情页两次：命中 5 分钟缓存，插件仅被拉取 1 次
                    res1 = await svc.media_resource("ext_media", "43319")
                    res2 = await svc.media_resource("ext_media", "43319")
                    self.assertEqual(res1["title"], "测试美剧")
                    self.assertEqual(res2["title"], "测试美剧")
                    self.assertEqual(plugin.resource_calls, 1)

                    # 2. 测活：路由到外部插件的 probe_media_hashes 能力
                    await svc.media_probe("ext_media", "43319", ["9001", "9002"])
                    self.assertEqual(plugin.probe_calls, [["9001", "9002"]])

                    # 3. 直接收进 115：路由到外部插件的 resolve_media_items 并进入 QUEUED
                    with mock.patch.object(tmdb, "api_key", return_value=None):
                        task = await svc.media_submit("ext_media", "43319", ["9001", "9002"], save_dir_alias="剧集")
                    self.assertEqual(task["state"], TaskState.QUEUED.value)
                    self.assertEqual(task["context"]["raw"]["source"], "ext_media")
                    self.assertEqual(plugin.resolve_calls, [["9001", "9002"]])
            finally:
                svc.store.close()


if __name__ == "__main__":
    unittest.main()
