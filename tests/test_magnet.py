"""磁力链接：解析（Hex/Base32 BTIH、dn/xl/tr、优先级）、描述、卡片、telegra.ph 及 115 云下载全链路测试。"""
from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelay.core import messages
from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage, TaskState
from reelay.core.parse_rules import parse_magnet
from reelay.core.pipeline import Pipeline
from reelay.core.registry import Registry
from reelay.core.service import ManagementService
from reelay.core.store import Store
from reelay.core.validation import validate_resource
from reelay.plugins.organizer import LibraryRouter, Organizer
from reelay.plugins.share_probe import ShareProbe
from reelay.plugins.telegraph_links import has_link, page_links
from reelay.providers.parser import RegexParser
from reelay.providers.storage import p115
from reelay.providers.storage.selection import describe_magnet, magnet_listing

from tests.test_storage import Cloud, CloudCredentials

HEX_HASH = "0123456789abcdef0123456789abcdef01234567"
B32_HASH = base64.b32encode(bytes.fromhex(HEX_HASH)).decode("ascii")
HEX_HASH_2 = "fedcba9876543210fedcba9876543210fedcba98"
MAGNET_HEX = (
    f"magnet:?xt=urn:btih:{HEX_HASH.upper()}"
    "&dn=Example.Show.2026.S01E05.2160p.WEB-DL.H265.mkv"
    "&xl=2147483648&tr=udp%3A%2F%2Ftracker.example.com%3A80"
)
MAGNET_B32 = f"magnet:?dn=Show+S01E05&xt=urn:btih:{B32_HASH}"
DOULUO_ED2K = (
    "ed2k://|file|斗罗大陆Ⅱ绝世唐门.2023.S01E177.WEB-DL.2160p.SDR.HEVC.EAC3.mkv|1412118844|"
    "5cb8d06865e9eec6fec50acf81818cde|/"
)


def context(text: str, urls=()) -> PipelineContext:
    ctx = PipelineContext(RawMessage("@bot", "1", text, list(urls)))
    ctx.source_rule = {}
    return ctx


class TestParseMagnet(unittest.TestCase):
    def test_hex_and_base32_btih_are_normalized_and_deduplicated(self):
        links = parse_magnet(f"下载：{MAGNET_HEX}。", [MAGNET_B32])
        self.assertEqual(len(links), 1)
        item = links[0]
        self.assertEqual(item["hash"], HEX_HASH)
        self.assertEqual(item["name"], "Example.Show.2026.S01E05.2160p.WEB-DL.H265.mkv")
        self.assertEqual(item["size"], 2147483648)
        self.assertTrue(item["url"].startswith(f"magnet:?xt=urn:btih:{HEX_HASH}"))
        self.assertIn("tr=udp://tracker.example.com:80", item["url"])

        only_b32 = parse_magnet(MAGNET_B32, [])
        self.assertEqual(only_b32[0]["hash"], HEX_HASH)
        self.assertEqual(only_b32[0]["name"], "Show S01E05")
        self.assertIsNone(only_b32[0]["size"])
        self.assertTrue(only_b32[0]["url"].startswith(f"magnet:?xt=urn:btih:{HEX_HASH}"))

    def test_html_escaped_and_trailing_punctuation_and_truncated_magnets(self):
        escaped = f"(magnet:?xt=urn:btih:{HEX_HASH}&amp;dn=Film.(2026).1080p.mkv)!"
        links = parse_magnet(escaped, [])
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["name"], "Film.(2026).1080p.mkv")

        truncated = "magnet:?xt=urn:btih:0123456789abcdef"
        self.assertEqual(parse_magnet(truncated, []), [])
        self.assertEqual(parse_magnet("magnet:?dn=NoHash", []), [])

    def test_parser_priority_and_magnet_only_fallback(self):
        async def parse(text, urls=()):
            return await RegexParser().parse(context(text, urls))

        # 只有磁力链接（正文没有额外标题）时，从 dn 补出标题与版本信息
        only_magnet = asyncio.run(parse(MAGNET_HEX))
        self.assertTrue(only_magnet.is_media)
        self.assertTrue(only_magnet.has_link())
        self.assertEqual(only_magnet.title, "Example Show")
        self.assertEqual(only_magnet.year, 2026)
        self.assertEqual(only_magnet.season, 1)
        self.assertEqual(only_magnet.episodes, [5])
        self.assertEqual(only_magnet.resolution, "2160p")
        self.assertEqual(only_magnet.link_code(), f"magnet{HEX_HASH}")

        # 优先级：115 分享 > 电驴 > 磁力
        with_115 = asyncio.run(parse(f"剧 第5集 https://115.com/s/abc123?password=abcd {MAGNET_HEX}"))
        self.assertEqual((with_115.share_code, with_115.ed2k, with_115.magnet), ("abc123", [], []))

        with_ed2k = asyncio.run(parse(f"剧 第5集 {DOULUO_ED2K} {MAGNET_HEX}"))
        self.assertEqual((len(with_ed2k.ed2k), with_ed2k.magnet), (1, []))

        # 多条磁力生成稳定摘要去重键
        multi = ParsedResource(
            is_media=True,
            magnet=parse_magnet(
                f"magnet:?xt=urn:btih:{HEX_HASH} magnet:?xt=urn:btih:{HEX_HASH_2}",
                [],
            ),
        )
        self.assertTrue(multi.link_code().startswith("magnet"))
        self.assertEqual(len(multi.link_code()), len("magnet") + 32)

    def test_validation_and_telegraph_links(self):
        validated = validate_resource({"magnet": parse_magnet(MAGNET_HEX, [])})
        self.assertEqual(validated["magnet"][0]["hash"], HEX_HASH)
        with self.assertRaises(ValueError):
            validate_resource({"magnet": [{"name": "x", "size": None, "hash": "bad", "url": "magnet:?xt=urn:btih:bad"}]})

        self.assertTrue(has_link(MAGNET_HEX, []))
        nodes = [{"tag": "p", "children": [f"磁力：{MAGNET_B32}"]}]
        extracted = page_links(nodes)
        self.assertEqual(len(extracted), 1)
        self.assertTrue(extracted[0].startswith(f"magnet:?xt=urn:btih:{HEX_HASH}"))


class TestDescribeAndCards(unittest.TestCase):
    def test_describe_magnet_and_cards(self):
        parsed = ParsedResource(
            is_media=True,
            title="示例剧集",
            media_type="tv",
            season=1,
            episodes=[5],
            magnet=parse_magnet(MAGNET_HEX, []),
        )
        desc = describe_magnet(parsed)
        self.assertEqual(desc["status"], "available")
        self.assertEqual(desc["kind"], "magnet")
        self.assertEqual(desc["videos"], 1)
        self.assertEqual(desc["resolution"], "2160p")
        self.assertEqual(desc["release"]["source"], "web-dl")
        self.assertEqual(desc["size"], 2147483648)

        summary = ShareProbe._summary({**desc, "size_text": "2.0 GB"})
        self.assertIn("读取磁力链接：1 条 2.0 GB", summary)

        ctx = context("消息")
        ctx.parsed = parsed
        ctx.meta["share"] = {**desc, "size_text": "2.0 GB"}
        card = messages.approval_card(ctx)
        self.assertIn("磁力链接：由 115 云下载", card)
        self.assertIn("🖥 分辨率：2160p", card)
        self.assertIn("📦 大小：2.0 GB", card)

        ctx.state = TaskState.NEED_MANUAL
        ctx.meta["storage"] = {"phase": "receiving", "manifest": {"files": []}}
        self.assertEqual(messages.problem_reason(ctx)[0], "已交给 115 云下载，还没下完")

    def test_magnet_listing_disambiguates_empty_or_duplicate_names(self):
        parsed = ParsedResource(
            is_media=True,
            magnet=[
                {"name": "", "size": None, "hash": HEX_HASH, "url": f"magnet:?xt=urn:btih:{HEX_HASH}"},
                {"name": "", "size": None, "hash": HEX_HASH_2, "url": f"magnet:?xt=urn:btih:{HEX_HASH_2}"},
            ],
        )
        listing = magnet_listing(parsed)
        self.assertEqual(len({item["name"] for item in listing}), 2)
        self.assertEqual([item["id"] for item in listing], [HEX_HASH, HEX_HASH_2])


class MagnetCloud(Cloud):
    """支持磁力链接（含嵌套子目录、多文件、花絮/非视频文件）的 115 内存模拟。"""

    def __init__(self) -> None:
        super().__init__()
        self.magnet_payloads: dict[str, list[tuple[str, int, str | None]]] = {}

    def clouddownload_task_add_urls(self, payload: dict) -> dict:
        stage = int(payload["wp_path_id"])
        urls = [payload[k] for k in sorted(payload) if k.startswith("url[")]
        results = []
        for url in urls:
            if not url.lower().startswith("magnet:?"):
                return super().clouddownload_task_add_urls(payload)
            parsed = parse_magnet(url, [])
            digest = parsed[0]["hash"]
            name = parsed[0]["name"] or f"magnet-{digest[:8]}"
            self.calls.append(("cloud_add", digest, stage))
            if digest in self.cloud_tasks:
                results.append({"state": False, "errcode": 10008, "error_msg": "任务已存在",
                                "info_hash": digest, "url": url})
                continue
            mode = self.cloud_mode.get(digest, "instant")
            status = 2 if mode == "instant" else (-1 if mode == "fail" else 1)
            percent = 100 if mode == "instant" else (0 if mode == "fail" else 40)
            self.cloud_tasks[digest] = {
                "info_hash": digest, "status": status, "percentDone": percent,
                "name": name, "size": parsed[0]["size"] or 0, "wp_path_id": str(stage),
            }
            if mode == "instant":
                self._materialize_magnet(digest, stage)
            results.append({"state": True, "info_hash": digest, "url": url, "name": name})
        return {"state": True, "data": {"result": results}}

    def _materialize_magnet(self, digest: str, stage: int) -> None:
        entries = self.magnet_payloads.get(digest) or [
            ("Film.2026.2160p.WEB-DL.mkv", 2 << 30, "Film.2026.Release"),
        ]
        dirs: dict[str, int] = {}
        for filename, size, subdir in entries:
            parent = stage
            if subdir:
                if subdir not in dirs:
                    folder = self.add(Cloud.directory(0, stage, subdir), stage)
                    dirs[subdir] = folder["id"]
                parent = dirs[subdir]
            self.add({"name": filename, "size": size, "is_dir": False, "sha1": None}, parent)

    def magnet_finish(self, digest: str) -> None:
        task = self.cloud_tasks[digest]
        task.update(status=2, percentDone=100)
        self._materialize_magnet(digest, int(task["wp_path_id"]))


class TestMagnetCloudDownload(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.cloud = MagnetCloud()
        self.sdk = patch.dict("sys.modules", {"p115client": self.cloud.sdk()})
        self.sdk.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "reelay.db")
        self.credentials = CloudCredentials(self.cloud, self.root / "credentials.json")
        self.storage = p115.P115Storage(auth=self.credentials)
        self.reg = Registry()
        self.reg.add_provider("storage", self.storage)
        self.reg.add_hook(LibraryRouter())
        self.reg.add_hook(Organizer())
        cfg = {
            "save_dirs": {"默认": "2"},
            "defaults": {"save_to": "默认"},
            "providers": {"notify": []},
            "plugins": {"organizer": {"enabled": True, "layout": "none"}},
        }
        self.pipeline = Pipeline(self.reg, self.store, cfg)
        self.service = ManagementService(self.store, self.pipeline, config_path=self.root / "config.yaml")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()
        self.sdk.stop()
        self.env.stop()

    def task(
        self,
        *,
        title: str = "示例电影",
        media_type: str = "movie",
        year: int = 2026,
        season: int | None = None,
        episodes: tuple[int, ...] = (),
        links: list[dict] | None = None,
        rule: dict | None = None,
    ) -> PipelineContext:
        ctx = PipelineContext(RawMessage("@bot", f"m-{id(links)}-{title}-{episodes}", title, []))
        ctx.state = TaskState.QUEUED
        ctx.save_dir_alias = "默认"
        ctx.source_rule = rule or {}
        ctx.parsed = ParsedResource(
            is_media=True,
            confidence=0.95,
            media_type=media_type,
            title=title,
            year=year,
            season=season,
            episodes=list(episodes),
            magnet=links or parse_magnet(MAGNET_HEX, []),
        )
        self.store.save_task(ctx)
        return ctx

    async def execute(self, ctx: PipelineContext) -> PipelineContext:
        await self.pipeline.execute_save(self.store.get_task(ctx.task_id))
        return self.store.get_task(ctx.task_id)

    async def test_instant_movie_magnet_filters_extras_and_organizes_nested_video(self):
        """磁力落地在子目录中，含正片、花絮与非视频文件：只挑出正片、整理入库并清理云下载记录。"""
        self.cloud.magnet_payloads[HEX_HASH] = [
            ("Example.Film.2026.2160p.WEB-DL.mkv", 4 << 30, "Example.Film.2026.Release"),
            ("Sample.mkv", 50 << 20, "Example.Film.2026.Release"),
            ("poster.jpg", 200_000, "Example.Film.2026.Release"),
            ("README.txt", 1024, "Example.Film.2026.Release"),
        ]
        done = await self.execute(self.task(title="示例电影", media_type="movie"))
        self.assertEqual(done.state, TaskState.DONE)
        self.assertEqual(done.result["via"], "cloud_download")
        self.assertEqual(done.result["saved_files"], ["Example.Film.2026.2160p.WEB-DL.mkv"])
        self.assertEqual(self.cloud.cloud_tasks, {})  # 云下载记录已清理

    async def test_season_pack_magnet_discovers_episodes_and_updates_dedup(self):
        """消息未写集数的剧集磁力合集：下载完成后递归识别全部剧集，更新任务集数并入库整理。"""
        self.cloud.magnet_payloads[HEX_HASH] = [
            ("Show.2026.S01E01.2160p.mkv", 2 << 30, "Show.S01.Complete"),
            ("Show.2026.S01E02.2160p.mkv", 2 << 30, "Show.S01.Complete"),
            ("Show.2026.S01E01.ass", 50_000, "Show.S01.Complete"),
        ]
        done = await self.execute(self.task(title="示例剧集", media_type="tv", season=1, episodes=()))
        self.assertEqual(done.state, TaskState.DONE)
        self.assertEqual(done.parsed.episodes, [1, 2])
        self.assertEqual(sorted(done.result["saved_files"]),
                         ["Show.2026.S01E01.2160p.mkv", "Show.2026.S01E02.2160p.mkv"])

        # 第二次同剧 E01-E02 的磁力在执行前去重阶段即跳过，不再向 115 添加云下载
        self.cloud.calls.clear()
        links2 = parse_magnet(f"magnet:?xt=urn:btih:{HEX_HASH_2}&dn=Show.S01E01-E02", [])
        skipped = await self.execute(self.task(title="示例剧集", media_type="tv", season=1, episodes=(1, 2), links=links2))
        self.assertEqual(skipped.state, TaskState.SKIPPED)
        self.assertEqual([c for c in self.cloud.calls if c[0] == "cloud_add"], [])

    async def test_slow_magnet_waits_with_progress_then_completes_on_recheck(self):
        self.cloud.cloud_mode[HEX_HASH] = "slow"
        self.cloud.magnet_payloads[HEX_HASH] = [
            ("Show.S01E05.2160p.mkv", 1 << 30, "Show.S01E05"),
        ]
        with patch.object(p115, "CLOUD_WAIT", 0):
            manual = await self.execute(self.task(title="示例剧集", media_type="tv", season=1, episodes=(5,)))
        self.assertEqual(manual.state, TaskState.NEED_MANUAL)
        error = self.store.get_task_record(manual.task_id)["error"]
        self.assertIn("已完成 0/1 个磁力任务", error)
        self.assertIn("1 个还在下载，进度 40%", error)

        # 任务标为已完成但文件尚未落到暂存目录：等待核验，不报还在下载
        self.cloud.cloud_tasks[HEX_HASH].update(status=2, percentDone=100)
        await self.service.reconcile_transfer(manual.task_id)
        waiting = await self.execute(manual)
        self.assertEqual(waiting.state, TaskState.NEED_MANUAL)
        self.assertIn("等待暂存目录文件核验", self.store.get_task_record(manual.task_id)["error"])

        # 文件落地后复查通过并入库，绝不重复添加云下载
        self.cloud.magnet_finish(HEX_HASH)
        await self.service.reconcile_transfer(manual.task_id)
        done = await self.execute(waiting)
        self.assertEqual(done.state, TaskState.DONE)
        self.assertEqual(len([c for c in self.cloud.calls if c[0] == "cloud_add"]), 1)

    async def test_failed_and_abandoned_magnet_tasks(self):
        self.cloud.cloud_mode[HEX_HASH] = "fail"
        with patch.object(p115, "CLOUD_WAIT", 0):
            failed = await self.execute(self.task(title="失败片"))
        self.assertEqual(failed.state, TaskState.FAILED)
        self.assertTrue(failed.ns("task").get("no_auto_retry"))
        self.assertIn("115 云下载失败", self.store.get_task_record(failed.task_id)["error"])

        self.cloud.cloud_mode[HEX_HASH_2] = "slow"
        links2 = parse_magnet(f"magnet:?xt=urn:btih:{HEX_HASH_2}&dn=Slow.Film.2026", [])
        with patch.object(p115, "CLOUD_WAIT", 0):
            manual = await self.execute(self.task(title="慢片", links=links2))
        stage = manual.ns("storage")["manifest"]["staging_cid"]
        await self.service.abandon_transfer(manual.task_id)
        abandoned = await self.execute(manual)
        self.assertEqual(abandoned.state, TaskState.SKIPPED)
        self.assertNotIn(HEX_HASH_2, self.cloud.cloud_tasks)
        self.assertNotIn(stage, self.cloud.items)

    async def test_patch_parsed_rejects_modifying_magnet(self):
        ctx = self.task()
        ctx.state = TaskState.PENDING_APPROVAL
        self.store.save_task(ctx)
        with self.assertRaisesRegex(ValueError, "磁力链接按消息原文识别"):
            self.service.patch_parsed(ctx.task_id, {"magnet": []})

    async def test_submit_message_parses_magnet_into_pending_approval_inbox(self):
        from reelay.providers.decision import DefaultDecision
        self.reg.add_provider("parser", RegexParser())
        self.reg.add_provider("decision", DefaultDecision())
        self.reg.add_hook(ShareProbe())
        self.pipeline.cfg["defaults"] = {**self.pipeline.cfg["defaults"], "parser": "regex", "decision": "default"}

        with self.assertRaisesRegex(ValueError, "未在内容中识别到"):
            await self.service.submit_message("没有链接的纯文本")

        detail = await self.service.submit_message(MAGNET_HEX)
        self.assertEqual(detail["state"], TaskState.PENDING_APPROVAL.value)
        self.assertEqual(detail["title"], "Example Show")
        inbox = self.service.inbox("pending_approval")
        item = next(i for i in inbox["items"] if i["task_id"] == detail["task_id"])
        self.assertEqual(item["share"]["kind"], "magnet")
        self.assertEqual(item["preview"], "Example.Show.2026.S01E05.2160p.WEB-DL.H265.mkv")

    async def test_magnet_pack_auto_skips_already_owned_episodes_and_cleans_staging(self):
        # 1. 先真实入库心诉 S01E21-E23（写入真实 dedup 表与 115 目录）
        first_hash = "1" * 40
        self.cloud.magnet_payloads[first_hash] = [
            ("Sentencing.S01E21.2160p.mkv", 1000, "Sentencing.First"),
            ("Sentencing.S01E22.2160p.mkv", 1000, "Sentencing.First"),
            ("Sentencing.S01E23.2160p.mkv", 1000, "Sentencing.First"),
        ]
        first_links = parse_magnet(f"magnet:?xt=urn:btih:{first_hash}&dn=Sentencing.S01E21-E23.2160p", [])
        first_done = await self.execute(self.task(title="心诉", media_type="tv", season=1, episodes=[21, 22, 23], links=first_links))
        self.assertEqual(first_done.state, TaskState.DONE)

        # 2. 缺 E24 时提交 21-24 多集包：应自动跳过已入库的 E21-E23、仅整理 E24，并自动清理暂存目录
        self.cloud.magnet_payloads[HEX_HASH_2] = [
            ("Sentencing.S01E21.2160p.mkv", 1000, "Sentencing.Pack"),
            ("Sentencing.S01E22.2160p.mkv", 1000, "Sentencing.Pack"),
            ("Sentencing.S01E23.2160p.mkv", 1000, "Sentencing.Pack"),
            ("Sentencing.S01E24.2160p.mkv", 1000, "Sentencing.Pack"),
        ]
        pack_links = parse_magnet(f"magnet:?xt=urn:btih:{HEX_HASH_2}&dn=Sentencing.S01E21-E24.2160p", [])
        ctx = self.task(title="心诉", media_type="tv", season=1, episodes=[21, 22, 23, 24], links=pack_links)
        done = await self.execute(ctx)
        self.assertEqual(done.state, TaskState.DONE)
        manifest = done.ns("storage")["manifest"]
        self.assertEqual(manifest["episodes"], [24])
        self.assertEqual(manifest["pairs"], [[1, 24]])
        self.assertEqual(len(manifest.get("skipped_duplicate_ids") or []), 3)
        # Organizer 已将 E24 移入媒体库，且识别到暂存目录里只剩跳过的 E21-E23，自动清理了暂存目录
        self.assertNotIn(manifest["staging_cid"], self.cloud.items)


if __name__ == "__main__":
    unittest.main()
