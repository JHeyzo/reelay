"""通用资源站 YAML 模板引擎（data/sites/*.yaml）单元测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelay.core import config as config_mod, paths
from reelay.plugins.web_sources.adapters import all_adapters, yaml_load_errors
from reelay.plugins.web_sources.adapters.yaml_site import YamlSiteAdapter, load_yaml_adapters


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Demo Feed</title>
    <item>
      <title>三体.S01E05.2160p.WEB-DL.H265-DEMO</title>
      <link>https://demo.example/detail/9001</link>
      <guid>9001</guid>
      <enclosure url="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567" length="2684354560" type="application/x-bittorrent" />
      <pubDate>Fri, 25 Dec 2026 02:00:00 +0000</pubDate>
    </item>
    <item>
      <title>沙丘2.2024.TC.枪版</title>
      <link>https://demo.example/detail/9000</link>
      <guid>9000</guid>
      <description>magnet:?xt=urn:btih:abcdef0123456789abcdef0123456789abcdef01</description>
    </item>
  </channel>
</rss>
"""

HTML_LISTING_SAMPLE = """
<table>
  <tr class="torrent-row">
    <td><a href="/detail/5002.html">流浪地球2.2023.2160p.WEB-DL.mkv</a></td>
    <td><span class="size">8.5 GB</span></td>
    <td><span class="time">10分钟前</span></td>
  </tr>
</table>
"""

HTML_DETAIL_SAMPLE = """
<html>
  <h1 class="title">流浪地球2</h1>
  <div class="release-name">流浪地球2.2023.2160p.WEB-DL.H265</div>
  <p>分类：电影</p>
  <p>年份：2023</p>
  <p>大小：8.5 GB</p>
  <p>特征码：fedcba9876543210fedcba9876543210fedcba98</p>
  <p>纯净版</p>
</html>
"""


class TestYamlWebSources(unittest.TestCase):
    def test_rss_mode_parses_entries_and_resolves_without_detail_fetch(self):
        adapter = YamlSiteAdapter({
            "id": "demo_rss",
            "label": "Demo RSS",
            "base_url": "https://demo.example",
            "mode": "rss",
            "listing": {
                "path": "/rss.xml",
                "magnet_in_feed": True,
                "watermark_pattern": "TC|枪版",
            },
        })
        entries = adapter.parse_listing(RSS_SAMPLE, "https://demo.example")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].entry_id, "9001")
        self.assertFalse(entries[0].has_watermark)
        self.assertTrue(entries[1].has_watermark)

        def fail_fetch(_url: str) -> str:
            raise AssertionError("RSS 已自带磁力时不应再请求详情页")

        item = adapter.resolve_entry(entries[0], "https://demo.example", fail_fetch)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item.media_type, "tv")
        self.assertEqual(item.season, 1)
        self.assertEqual(item.episodes, [5])
        self.assertEqual(item.resolution, "2160p")
        self.assertTrue(item.magnet.startswith("magnet:?xt=urn:btih:0123456789abcdef"))

    def test_html_mode_extracts_listing_and_infohash_to_magnet(self):
        adapter = YamlSiteAdapter({
            "id": "demo_html",
            "label": "Demo HTML",
            "base_url": "https://demo.example",
            "mode": "html",
            "listing": {
                "path": "/latest.html",
                "item_split": '<tr class="torrent-row">',
                "link_pattern": r'<a[^>]+href=["\'](?P<url>/detail/(?P<id>\d+)\.html)["\'][^>]*>(?P<title>.*?)</a>',
                "size_pattern": r'<span[^>]*class=["\']size["\'][^>]*>([^<]+)</span>',
                "time_pattern": r'<span[^>]*class=["\']time["\'][^>]*>([^<]+)</span>',
            },
            "detail": {
                "infohash_pattern": r"特征码[：:]\s*([0-9a-fA-F]{40})",
                "title_pattern": r'<h1[^>]*class=["\']title["\'][^>]*>(.*?)</h1>',
                "release_title_pattern": r'<div[^>]*class=["\']release-name["\'][^>]*>(.*?)</div>',
                "year_pattern": r"年份[：:]\s*((?:19|20)\d{2})",
                "media_type_movie_pattern": r"分类[：:]\s*电影",
                "clean_edition_pattern": r"纯净版",
            },
        })
        entries = adapter.parse_listing(HTML_LISTING_SAMPLE, "https://demo.example")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].entry_id, "5002")
        self.assertEqual(entries[0].size_text, "8.5 GB")

        item = adapter.parse_detail(HTML_DETAIL_SAMPLE, entries[0], "https://demo.example")
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item.show_title, "流浪地球2")
        self.assertEqual(item.year, 2023)
        self.assertEqual(item.media_type, "movie")
        self.assertEqual(item.resolution, "2160p")
        self.assertTrue(item.is_clean_edition)
        self.assertEqual(
            item.magnet,
            "magnet:?xt=urn:btih:fedcba9876543210fedcba9876543210fedcba98",
        )

    def test_directory_loader_isolates_bad_yaml_and_has_zero_builtin_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            sites_dir = data_dir / "sites"
            sites_dir.mkdir()
            (sites_dir / "good_feed.yaml").write_text(
                "id: good_feed\nlabel: 好站\nbase_url: https://good.example\nmode: rss\nlisting:\n  path: /rss.xml\n",
                encoding="utf-8",
            )
            (sites_dir / "broken.yaml").write_text("id: INVALID ID!\nmode: unknown\n", encoding="utf-8")
            (sites_dir / "ignored.yaml.example").write_text("id: nope\n", encoding="utf-8")

            loaded, errors = load_yaml_adapters(sites_dir)
            self.assertIn("good_feed", loaded)
            self.assertNotIn("nope", loaded)
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0]["file"], "broken.yaml")

            # 主仓库零硬编码内置站点，仅加载 data_dir/sites 下的合法 YAML
            prev = paths.configured_data_dir()
            try:
                paths.use_data_dir(data_dir)
                adapters = all_adapters()
                self.assertEqual(set(adapters.keys()), {"good_feed"})
                self.assertEqual(len(yaml_load_errors()), 1)

                normalized = config_mod.normalize_config({
                    "plugins": {
                        "web_sources": {
                            "enabled": True,
                            "sites": {
                                "good_feed": {
                                    "enabled": True,
                                    "base_url": "https://mirror.good.example/",
                                    "media_types": ["tv"],
                                },
                            },
                        },
                    },
                })
                ws_sites = normalized["plugins"]["web_sources"]["sites"]
                self.assertEqual(set(ws_sites.keys()), {"good_feed"})
                self.assertEqual(ws_sites["good_feed"]["base_url"], "https://mirror.good.example")
                self.assertEqual(ws_sites["good_feed"]["media_types"], ["tv"])
            finally:
                paths.use_data_dir(prev)

    def test_web_ui_save_list_delete_yaml_template_actions(self):
        from reelay.plugins.web_sources import WebSourcesPlugin

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            prev = paths.configured_data_dir()
            try:
                paths.use_data_dir(data_dir)
                plugin = WebSourcesPlugin()
                sample = (
                    "id: my_custom_rss\n"
                    "label: 我的自定义站\n"
                    "base_url: https://custom.example\n"
                    "mode: rss\n"
                    "listing:\n"
                    "  path: /feed.xml\n"
                )
                saved = plugin.save_yaml_template({"content": sample})
                self.assertTrue(saved["ok"])
                self.assertEqual(saved["site_id"], "my_custom_rss")
                self.assertIn("my_custom_rss", all_adapters())

                listed = plugin.list_yaml_templates({})
                self.assertEqual([t["site_id"] for t in listed["templates"]], ["my_custom_rss"])

                # 非法站点 ID 仍被拦截
                with self.assertRaises(ValueError):
                    plugin.save_yaml_template({"content": sample.replace("my_custom_rss", "BAD ID!")})

                deleted = plugin.delete_yaml_template({"site_id": "my_custom_rss"})
                self.assertTrue(deleted["removed"])
                self.assertNotIn("my_custom_rss", all_adapters())
            finally:
                paths.use_data_dir(prev)

    def test_movie_same_stem_dual_container_prefers_mkv_and_user_selection_works(self):
        from reelay.core.contracts import ParsedResource
        from reelay.providers.storage.selection import NeedsManual, _select_video_items

        parsed = ParsedResource(title="无名火", media_type="movie", year=2026)
        same_stem = [
            {"name": "Movie.2026.2160p.WEB-DL-GRP.mp4", "size": 4_500_000_000},
            {"name": "Movie.2026.2160p.WEB-DL-GRP.mkv", "size": 4_500_000_000},
        ]
        res = _select_video_items(same_stem, parsed)
        self.assertEqual([f["name"] for f in res["files"]], ["Movie.2026.2160p.WEB-DL-GRP.mkv"])

        different = [
            {"name": "Movie.2026.Theatrical.2160p.mkv", "size": 4_500_000_000},
            {"name": "Movie.2026.DirectorsCut.2160p.mkv", "size": 4_800_000_000},
        ]
        with self.assertRaises(NeedsManual):
            _select_video_items(different, parsed)
        picked = _select_video_items(
            different,
            parsed,
            hints={"movie_file": "Movie.2026.Theatrical.2160p.mkv", "user_selected": True},
        )
        self.assertEqual([f["name"] for f in picked["files"]], ["Movie.2026.Theatrical.2160p.mkv"])

    def test_tracker_probe_extracts_hex_and_base32_infohashes(self):
        from reelay.core import tracker_probe

        hex_hash = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(
            tracker_probe.extract_infohash(f"magnet:?xt=urn:btih:{hex_hash.upper()}&dn=Demo"),
            hex_hash,
        )
        # 32-char base32 hash
        b32 = "AEBAGBAFAYDQQCIKBMGA2DQPCAIREEYU"
        extracted = tracker_probe.extract_infohash(f"magnet:?xt=urn:btih:{b32}")
        self.assertIsNotNone(extracted)
        assert extracted is not None
        self.assertEqual(len(extracted), 40)
        self.assertEqual(tracker_probe.classify_liveness(25, 2), "hot")
        self.assertEqual(tracker_probe.classify_liveness(3, 2), "warm")
        self.assertEqual(tracker_probe.classify_liveness(0, 2), "cold")
        self.assertEqual(tracker_probe.classify_liveness(0, 0), "unknown")

    def test_supersede_task_closes_old_task_across_states(self):
        import asyncio
        from reelay.core.contracts import PipelineContext, RawMessage, TaskState
        from reelay.core.service.tasks import TaskOpsMixin

        class _FakeStore:
            def __init__(self, tasks: dict[str, PipelineContext]):
                self.tasks = tasks

            def get_task(self, task_id: str) -> PipelineContext | None:
                return self.tasks.get(task_id)

        class _FakeService(TaskOpsMixin):
            def __init__(self, tasks: dict[str, PipelineContext]):
                self.store = _FakeStore(tasks)
                self.recorded: list[tuple] = []

            def _require_context(self, task_id: str) -> PipelineContext:
                ctx = self.store.get_task(task_id)
                assert ctx is not None
                return ctx

            def _update(self, ctx: PipelineContext, *, expected: TaskState, reset_retries: bool = False) -> None:
                self.store.tasks[ctx.task_id] = ctx

            def _record(self, *args, **kwargs) -> None:
                self.recorded.append((args, kwargs))

        def _make_ctx(tid: str, state: TaskState, storage: dict | None = None) -> PipelineContext:
            ctx = PipelineContext(raw=RawMessage(source="demo", msg_id=f"m-{tid}", text="demo"))
            ctx.task_id = tid
            ctx.state = state
            if storage:
                ctx.ns("storage").update(storage)
            return ctx

        tasks = {
            "t-receiving": _make_ctx(
                "t-receiving",
                TaskState.NEED_MANUAL,
                {"phase": "receiving", "manifest": [{"name": "a.mkv"}]},
            ),
            "t-pending": _make_ctx("t-pending", TaskState.PENDING_APPROVAL),
            "t-failed": _make_ctx("t-failed", TaskState.FAILED),
            "t-landed": _make_ctx(
                "t-landed",
                TaskState.NEED_MANUAL,
                {"phase": "stored", "landed": [{"id": "1"}]},
            ),
        }
        svc = _FakeService(tasks)

        async def _run():
            # 1) 卡在云下载/核验中的旧任务 -> 触发 abandon_transfer，立刻转 QUEUED 移出审片队列并标记 abandon
            self.assertTrue(await svc.supersede_task("t-receiving", new_task_id="t-new-1"))
            self.assertEqual(tasks["t-receiving"].state, TaskState.QUEUED)
            self.assertTrue(tasks["t-receiving"].ns("storage").get("abandon"))

            # 2) 待审批旧任务 -> 直接 SKIPPED，且不记负面偏好样本
            self.assertTrue(await svc.supersede_task("t-pending", new_task_id="t-new-2"))
            self.assertEqual(tasks["t-pending"].state, TaskState.SKIPPED)
            self.assertEqual(svc.recorded, [])

            # 3) 失败旧任务 -> 直接 SKIPPED
            self.assertTrue(await svc.supersede_task("t-failed", new_task_id="t-new-3"))
            self.assertEqual(tasks["t-failed"].state, TaskState.SKIPPED)

            # 4) 已落地文件的旧任务 -> 不静默丢弃，返回 False
            self.assertFalse(await svc.supersede_task("t-landed", new_task_id="t-new-4"))
            self.assertEqual(tasks["t-landed"].state, TaskState.NEED_MANUAL)

        asyncio.run(_run())

    def test_catalog_web_fields_includes_seasons(self):
        from reelay.core.service.catalog import _WEB_FIELDS

        self.assertIn("seasons", _WEB_FIELDS)
        self.assertIn("season_totals", _WEB_FIELDS)

    def test_organizer_cleanup_removes_magnet_junk_subfolders_but_keeps_video(self):
        from reelay.core.contracts import PipelineContext, RawMessage
        from reelay.plugins.organizer import Organizer

        class _FakeDrive:
            def __init__(self, tree: dict[int, list[dict]]):
                self.tree = tree
                self.deleted: list[int] = []

            def iterdir(self, cid: int) -> list[dict]:
                return list(self.tree.get(int(cid), []))

            def delete(self, ids: list[int]) -> None:
                for fid in ids:
                    self.deleted.append(int(fid))
                    for children in self.tree.values():
                        children[:] = [c for c in children if int(c["id"]) != int(fid)]

        org = Organizer()

        # 1) 暂存目录里只剩磁力子目录 + nfo/txt/jpg，没有视频 -> 整目录连同变空的 .reelay-tmp 一并删除
        drive_junk = _FakeDrive({
            10: [{"id": 11, "name": ".reelay-task1", "is_dir": True}],
            11: [
                {"id": 12, "name": "Some.Release.1080p", "is_dir": True},
                {"id": 13, "name": "readme.txt", "is_dir": False},
            ],
            12: [
                {"id": 14, "name": "poster.jpg", "is_dir": False},
                {"id": 15, "name": "info.nfo", "is_dir": False},
            ],
        })
        ctx1 = PipelineContext(raw=RawMessage(source="demo", msg_id="m1", text="t"))
        ctx1.ns("storage")["manifest"] = {"staging_cid": 11, "staging_parent_cid": 10}
        org._cleanup(ctx1, drive_junk)
        self.assertEqual(drive_junk.deleted, [11, 10])

        # 2) 子目录里还有未移走的视频文件 -> 保守保留，绝不误删
        drive_video = _FakeDrive({
            20: [{"id": 21, "name": ".reelay-task2", "is_dir": True}],
            21: [{"id": 22, "name": "SubFolder", "is_dir": True}],
            22: [{"id": 23, "name": "Bonus.Episode.mkv", "is_dir": False}],
        })
        ctx2 = PipelineContext(raw=RawMessage(source="demo", msg_id="m2", text="t"))
        ctx2.ns("storage")["manifest"] = {"staging_cid": 21, "staging_parent_cid": 20}
        org._cleanup(ctx2, drive_video)
        self.assertEqual(drive_video.deleted, [])

    def test_web_sources_resolve_reuses_probe_cache_for_two_level_yaml_site(self):
        from reelay.plugins.web_sources import WebSourcesPlugin

        plugin = WebSourcesPlugin()
        adapter = YamlSiteAdapter({
            "id": "demo_2lvl",
            "label": "二层测试站",
            "base_url": "https://demo.example",
            "mode": "html",
            "listing": {
                "path": "/latest",
                "link_pattern": r'<a href="(?P<url>/tdown/(?P<id>\d+)\.html)">(?P<title>[^<]+)</a>',
            },
            "search": {
                "path": "/search/{query}",
                "work_url_template": "/detail/{id}.html",
                "sub_item_split": 'class="row"',
                "sub_link_pattern": r'<a href="(?P<url>/tdown/(?P<id>\d+)\.html)">(?P<title>[^<]+)</a>',
            },
        })
        from reelay.plugins.web_sources.models import FeedEntry

        work_html = '<h1>测试电影</h1><div class="row"><a href="/tdown/12345.html">测试电影.2026.1080p.WEB-DL.mkv</a></div>'
        adapter.extract_work_downloads(
            FeedEntry(site="demo_2lvl", entry_id="999", detail_url="https://demo.example/detail/999.html", raw_title="测试电影"),
            work_html,
            "https://demo.example",
        )

        calls = {"count": 0}
        sample_html = (
            "<html><head><title>测试电影 2026</title></head><body>"
            "<h1>测试电影.2026.1080p.WEB-DL.mkv</h1>"
            '<a href="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567">磁力</a>'
            "</body></html>"
        )

        def counting_fetcher(url: str, **kwargs) -> str:
            calls["count"] += 1
            return sample_html

        plugin._fetcher = counting_fetcher
        plugin._site_fetch_params = lambda sid: (  # type: ignore[method-assign]
            adapter,
            "https://demo.example",
            False,
            8.0,
            {},
        )
        # 第一次测活请求详情页并写入 _resolved_cache
        probed = plugin.probe_site_hashes("demo_2lvl", ["12345"])
        self.assertIn("12345", probed)
        self.assertEqual(calls["count"], 1)

        # 紧接着提交同一条 -> 直接命中缓存，不再发起网络请求
        resolved = plugin.resolve_site_items("demo_2lvl", "999", ["12345"])
        self.assertEqual(calls["count"], 1)
        self.assertTrue(resolved["urls"])

    def test_p115_trash_files_and_prune_removes_empty_season_and_show_dirs_only(self):
        from unittest.mock import patch
        from reelay.providers.storage.p115 import P115Storage

        # 目录树：10(TV, 保存根目录) -> 20(国产剧集, 分类保护目录) -> 30(隐瞒之事 (2026)) -> 40(Season 01) -> 50(ep13.mkv)
        items: dict[int, dict] = {
            10: {"id": 10, "parent_id": 0, "name": "TV", "is_dir": True},
            20: {"id": 20, "parent_id": 10, "name": "国产剧集", "is_dir": True},
            30: {"id": 30, "parent_id": 20, "name": "隐瞒之事 (2026) [tmdbid=254364]", "is_dir": True},
            40: {"id": 40, "parent_id": 30, "name": "Season 01", "is_dir": True},
            50: {"id": 50, "parent_id": 40, "name": "隐瞒之事 - S01E13.mkv", "is_dir": False},
        }
        deleted: list[int] = []

        class _FakeAuth:
            has_cookie = True
            has_oauth = False

            def delete(self, ids: list[int]) -> None:
                for fid in ids:
                    deleted.append(int(fid))
                    items.pop(int(fid), None)

        class _FakeDrive:
            def get_attr(self, fid: int) -> dict:
                return dict(items[int(fid)])

        storage = P115Storage(auth=_FakeAuth())
        storage.library = lambda: _FakeDrive()  # type: ignore[method-assign]
        storage._require_client = lambda: object()  # type: ignore[method-assign]

        def _fake_list_dir(_client, cid: int) -> list[dict]:
            if int(cid) not in items:
                raise FileNotFoundError(f"missing {cid}")
            return [dict(v) for v in items.values() if int(v["parent_id"]) == int(cid)]

        with patch("reelay.providers.storage.p115.list_dir", side_effect=_fake_list_dir):
            res = storage.trash_files_and_prune(["50"], stop_cids={"10"})

        self.assertEqual(res["trashed"], ["50"])
        self.assertEqual(res["pruned_dirs"], ["40", "30"])
        self.assertEqual(deleted, [50, 40, 30])
        self.assertIn(20, items)  # 分类目录「国产剧集」绝不被误删
        self.assertIn(10, items)  # 保存根目录 TV 绝不被误删

    def test_p115_abandon_succeeds_when_parent_staging_dir_already_missing(self):
        from unittest.mock import patch
        from reelay.providers.storage.drive import DirectoryMissing
        from reelay.providers.storage.p115 import P115Storage

        class _FakeAuth:
            has_cookie = True
            has_oauth = False

            def delete(self, ids: list[int]) -> None:
                raise AssertionError("already missing dir should not fail")

        storage = P115Storage(auth=_FakeAuth())
        storage._require_client = lambda: object()  # type: ignore[method-assign]

        def _always_missing(_client, cid: int):
            raise DirectoryMissing(f"115 目录 {cid} 不存在")

        with patch("reelay.providers.storage.p115.list_dir", side_effect=_always_missing):
            # 不应抛异常，直接按已清理完成返回
            storage._abandon_sync(stage=999, parent=888, cleanup_parent=True)

    def test_p115_trash_files_and_prune_removes_shell_dirs_with_nfo_only_and_protects_custom_category(self):
        from reelay.providers.storage.p115 import P115Storage

        deleted_batches: list[list[int]] = []
        # TV 目录树：500(剧集) -> 510(剧名) [含 tvshow.nfo] -> 511(Season 01) [含 S01E01.mkv + S01E01.nfo]
        # 电影目录树：600(我的私藏分类) -> 610(电影名) [含 movie.mkv + poster.jpg]
        attrs = {
            901: {"id": 901, "name": "S01E01.mkv", "parent_id": 511, "is_dir": False},
            511: {"id": 511, "name": "Season 01", "parent_id": 510, "is_dir": True},
            510: {"id": 510, "name": "测试剧 (2025)", "parent_id": 500, "is_dir": True},
            500: {"id": 500, "name": "剧集", "parent_id": 0, "is_dir": True},
            902: {"id": 902, "name": "movie.mkv", "parent_id": 610, "is_dir": False},
            610: {"id": 610, "name": "测试电影 (2025)", "parent_id": 600, "is_dir": True},
            600: {"id": 600, "name": "我的私藏分类", "parent_id": 0, "is_dir": True},
        }
        tree: dict[int, list[dict]] = {
            511: [
                {"id": 901, "name": "S01E01.mkv", "is_dir": False},
                {"id": 911, "name": "S01E01.nfo", "is_dir": False},
            ],
            510: [
                {"id": 511, "name": "Season 01", "is_dir": True},
                {"id": 912, "name": "tvshow.nfo", "is_dir": False},
                {"id": 913, "name": "poster.jpg", "is_dir": False},
            ],
            610: [
                {"id": 902, "name": "movie.mkv", "is_dir": False},
                {"id": 921, "name": "poster.jpg", "is_dir": False},
            ],
            600: [{"id": 610, "name": "测试电影 (2025)", "is_dir": True}],
        }

        class _FakeAuth:
            has_cookie = True
            has_oauth = False

            def delete(self, ids: list[int]) -> None:
                deleted_batches.append(list(ids))
                for fid in ids:
                    for children in tree.values():
                        children[:] = [c for c in children if int(c["id"]) != int(fid)]

        class _FakeDrive:
            def get_attr(self, fid: int) -> dict:
                return attrs[int(fid)]

        storage = P115Storage(auth=_FakeAuth())
        storage.library = lambda: _FakeDrive()  # type: ignore[method-assign]
        storage._require_client = lambda: object()  # type: ignore[method-assign]

        with patch("reelay.providers.storage.p115.list_dir", side_effect=lambda _c, cid: list(tree.get(int(cid), []))):
            res = storage.trash_files_and_prune(["901", "902"], stop_cids={"500"}, sample_ids=["901", "902"])

        self.assertEqual(res["trashed"], ["901", "902"])
        # 511(Season 01)、510(测试剧)、610(测试电影) 仅剩 .nfo/.jpg 均应被清理；
        # 600(我的私藏分类) 非季目录上层，绝不误删
        self.assertEqual(set(res["pruned_dirs"]), {"511", "510", "610"})
        self.assertNotIn("600", res["pruned_dirs"])

    def test_external_media_probe_checks_all_12_items_without_truncating_at_8(self):
        from reelay.core.bootstrap import open_service

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                svc = open_service(Path(tmp))
                try:
                    ids = [f"item{i}" for i in range(12)]

                    class _FakeExtMediaPlugin:
                        name = "ext_hub"
                        provides = {
                            "list_media_sources": "list_sources",
                            "probe_media_hashes": "probe_hashes",
                        }

                        def list_sources(self) -> list[dict]:
                            return [{"id": "ext_hub", "label": "外部资源站", "enabled": True}]

                        def probe_hashes(self, source_id: str, rid: str, item_ids: list[str]) -> dict[str, str]:
                            out = {}
                            for tid in item_ids:
                                idx = int(tid.replace("item", ""))
                                out[tid] = f"magnet:?xt=urn:btih:{idx:040x}"
                            return out

                    def _fake_probe(hashes: list[str]):
                        return (
                            {h: {"seeders": 15, "leechers": 2, "status": "hot"} for h in hashes},
                            2,
                        )

                    svc.pipeline.reg.listeners.setdefault("ext_test", []).append(_FakeExtMediaPlugin())
                    with patch("reelay.core.tracker_probe.probe_infohashes", side_effect=_fake_probe):
                        res = await svc.media_probe("ext_hub", "42", ids)
                    self.assertEqual(len(res["results"]), 12)
                    self.assertEqual(set(res["results"].keys()), set(ids))
                    self.assertEqual(res["trackers_ok"], 2)
                finally:
                    svc.store.close()

        asyncio.run(_run())

    def test_custom_yaml_site_with_search_integrates_search_resource_probe_and_submit(self):
        from reelay.core import paths
        from reelay.core.bootstrap import open_service
        from reelay.core.contracts import TaskState
        from reelay.plugins.web_sources import adapters

        yaml_text = """
id: custom_hub
label: 自定义测试站
base_url: https://hub.example.org
mode: html
default_enabled: true
listing:
  path: /latest
  link_pattern: '<a href="(?P<url>/item/(?P<id>\\d+))">(?P<title>[^<]+)</a>'
search:
  path: /search?q={query}
detail:
  title_pattern: '<h1>([^<]+)</h1>'
"""
        search_html = '<div><a href="/item/7788">沙丘 2021 4K REMUX</a></div>'
        detail_html = (
            "<h1>沙丘</h1>"
            '<a href="magnet:?xt=urn:btih:1111111111111111111111111111111111111111&dn=Dune.2021.2160p.mkv">4K</a>'
            '<a href="magnet:?xt=urn:btih:2222222222222222222222222222222222222222&dn=Dune.2021.1080p.mkv">1080p</a>'
        )

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                sdir = tmp_path / "sites"
                sdir.mkdir(parents=True, exist_ok=True)
                (sdir / "custom_hub.yaml").write_text(yaml_text, encoding="utf-8")

                def _fake_fetch(url: str, **kwargs) -> str:
                    if "/search?q=" in url:
                        return search_html
                    if "/item/7788" in url:
                        return detail_html
                    raise AssertionError(f"unexpected url: {url}")

                with (
                    patch.object(paths, "DATA", tmp_path),
                    patch("reelay.plugins.web_sources.http_client.fetch_html", side_effect=_fake_fetch),
                ):
                    adapters.reload_yaml_adapters()
                    try:
                        svc = open_service(tmp_path)
                        try:
                            sources = await svc.media_sources()
                            source_ids = [s["id"] for s in sources]
                            self.assertIn("custom_hub", source_ids)

                            searched = await svc.media_search("沙丘", source="custom_hub")
                            self.assertEqual(len(searched["items"]), 1)
                            self.assertEqual(searched["items"][0]["source"], "custom_hub")
                            self.assertEqual(searched["items"][0]["id"], "7788")

                            resource = await svc.media_resource("custom_hub", "7788")
                            self.assertEqual(resource["source"], "custom_hub")
                            self.assertEqual(len(resource["items"]), 2)
                            self.assertIn("2160p", resource["resolutions"])
                            self.assertIn("1080p", resource["resolutions"])

                            item_ids = [it["item_id"] for it in resource["items"]]
                            with patch(
                                "reelay.core.tracker_probe.probe_infohashes",
                                side_effect=lambda hs: ({h: {"seeders": 25, "leechers": 3, "status": "hot"} for h in hs}, 2),
                            ):
                                probed = await svc.media_probe("custom_hub", "7788", item_ids)
                            self.assertEqual(set(probed["results"].keys()), set(item_ids))

                            task = await svc.media_submit("custom_hub", "7788", [item_ids[0]])
                            self.assertEqual(task["state"], TaskState.QUEUED.value)
                            self.assertEqual(task["context"]["raw"]["source"], "custom_hub")
                        finally:
                            svc.store.close()
                    finally:
                        adapters.reload_yaml_adapters()

        asyncio.run(_run())

    def test_lookup_metadata_skips_disabled_site(self):
        from reelay.core import runtime
        from reelay.plugins.web_sources import WebSourcesPlugin

        plugin = WebSourcesPlugin()
        called = False

        def _should_not_fetch(*args, **kwargs):
            nonlocal called
            called = True
            return ""

        plugin._fetcher = _should_not_fetch
        adapter = YamlSiteAdapter({
            "id": "demo_meta",
            "label": "演示站",
            "base_url": "https://demo.example",
            "mode": "html",
            "listing": {"path": "/list", "link_pattern": r'<a href="(?P<url>/item/(?P<id>\d+))">(?P<title>[^<]+)</a>'},
            "search": {"path": "/search?q={query}"},
        })
        cfg = {"plugins": {"web_sources": {"sites": {"demo_meta": {"enabled": False}}}}}
        with (
            patch("reelay.plugins.web_sources.all_adapters", return_value={"demo_meta": adapter}),
            runtime.scope(cfg=cfg),
        ):
            res = plugin.lookup_metadata("沙丘", year=2021)
        self.assertIsNone(res)
        self.assertFalse(called)

    def test_web_sources_http_client_bounds_size_and_direct_bypasses_env_proxy(self):
        import io
        from reelay.plugins.web_sources import http_client

        # 超限响应体直接报错，防止内存暴涨
        with self.assertRaises(ValueError):
            http_client._read_bounded(io.BytesIO(b"x" * 1024), limit=512)

        # use_proxy=False 时走 _DIRECT_OPENER（显式绕过 HTTP_PROXY 环境变量）
        class _FakeResp:
            headers = type("H", (), {"get_content_charset": lambda self: "utf-8"})()

            def __init__(self, data: bytes) -> None:
                self._buf = io.BytesIO(data)

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with (
            patch.object(http_client._DIRECT_OPENER, "open", return_value=_FakeResp(b"<html>ok</html>")) as mock_direct,
            patch("urllib.request.urlopen") as mock_env_urlopen,
        ):
            text = http_client.fetch_html("https://example.com/test", use_proxy=False)
        self.assertEqual(text, "<html>ok</html>")
        mock_direct.assert_called_once()
        mock_env_urlopen.assert_not_called()

    def test_library_and_meta_reflect_tv_subscription_status(self):
        from reelay.core.bootstrap import open_service
        from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage, TaskState

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                svc = open_service(Path(tmp))
                try:
                    ctx = PipelineContext(
                        raw=RawMessage(source="@chan", msg_id="lib-sub-1", text="《哈利·波特》S01E01"),
                        parsed=ParsedResource(
                            is_media=True,
                            media_type="tv",
                            title="哈利·波特",
                            year=2026,
                            season=1,
                            episodes=[1, 2],
                            resolution="2160p",
                            raw_fields={"tmdbid": 225171},
                        ),
                        state=TaskState.DONE,
                        meta={"tmdb": {"matched": True, "tmdbid": 225171, "media_type": "tv"}},
                    )
                    svc.store.save_task(ctx)

                    # 订阅前：影库与详情元数据均显示未订阅
                    before_lib = svc.library()
                    self.assertFalse(before_lib["groups"][0]["subscribed"])
                    before_meta = await svc.library_work_meta(tmdbid=225171, media_type="tv")
                    self.assertFalse(before_meta["subscribed"])

                    # 加入追剧后：均回显 subscribed=True 及 subscription_id
                    added = await svc.add_subscription({"title": "哈利·波特", "season": 1, "tmdbid": 225171, "total": 8})
                    sub_id = added["subscription"]["id"]
                    after_lib = svc.library()
                    self.assertTrue(after_lib["groups"][0]["subscribed"])
                    self.assertEqual(after_lib["groups"][0]["subscription_id"], sub_id)
                    after_meta = await svc.library_work_meta(tmdbid=225171, media_type="tv")
                    self.assertTrue(after_meta["subscribed"])
                    self.assertEqual(after_meta["subscription_id"], sub_id)
                    self.assertEqual(after_meta["subscribed_seasons"], [1])

                    # 标为已完结后：subscribed=False, subscription_finished=True
                    svc.store.set_subscription_finished(sub_id, {"date": "2026-12-25", "episodes": 8})
                    fin_meta = await svc.library_work_meta(tmdbid=225171, media_type="tv")
                    self.assertFalse(fin_meta["subscribed"])
                    self.assertTrue(fin_meta["subscription_finished"])
                finally:
                    svc.store.close()

        asyncio.run(_run())

    def test_subscribe_reopen_and_submit_auto_unignore_blocked_work(self):
        from reelay.core.bootstrap import open_service
        from reelay.core.contracts import TaskState

        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                svc = open_service(Path(tmp))
                try:
                    # 1. 添加订阅时自动移出「不再接收」
                    svc.store.add_ignored_work("tv:297430", {"title": "紫色大丽花", "tmdbid": 297430, "kind": "tv"})
                    self.assertEqual(len(svc.store.ignored_works()), 1)
                    added = await svc.add_subscription({"title": "紫色大丽花", "season": 1, "tmdbid": 297430})
                    self.assertTrue(added["unignored"])
                    self.assertEqual(added["unignored_title"], "紫色大丽花")
                    self.assertEqual(svc.store.ignored_works(), [])

                    # 2. 恢复已完结订阅时同样自动移出「不再接收」
                    sub_id = added["subscription"]["id"]
                    svc.store.set_subscription_finished(sub_id, {"date": "2026-12-25", "episodes": 12})
                    svc.store.add_ignored_work("tv:297430", {"title": "紫色大丽花", "tmdbid": 297430, "kind": "tv"})
                    svc.reopen_subscription({"id": sub_id, "title": "紫色大丽花", "season": 1, "tmdbid": 297430})
                    self.assertEqual(svc.store.ignored_works(), [])

                    # 3. 聚合搜片直存（submit_message auto_approve=True）时自动移出「不再接收」
                    svc.store.add_ignored_work("title:紫色大丽花", {"title": "紫色大丽花", "kind": "tv"})
                    self.assertEqual(len(svc.store.ignored_works()), 1)
                    task = await svc.submit_message(
                        "《紫色大丽花》第1季 S01E01 1080p",
                        urls=["magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
                        source="btbtla",
                        extra={
                            "structured_media": {
                                "title": "紫色大丽花",
                                "media_type": "tv",
                                "season": 1,
                                "episodes": [1],
                            }
                        },
                        auto_approve=True,
                    )
                    self.assertEqual(task["state"], TaskState.QUEUED.value)
                    self.assertEqual(svc.store.ignored_works(), [])
                    self.assertEqual(task["context"]["meta"]["task"].get("auto_unignored"), "紫色大丽花")
                finally:
                    svc.store.close()

        asyncio.run(_run())

    def test_save_yaml_template_strips_bom_and_fences_and_validates_examples(self):
        from unittest.mock import patch
        import yaml
        from reelay.core import paths
        from reelay.plugins.web_sources import WebSourcesPlugin
        from reelay.plugins.web_sources.adapters import YamlSiteAdapter

        # 1) 仓库内置示例 YAML 必须可直接解析且通过 YamlSiteAdapter 校验
        fpath = paths.PROJECT_ROOT / "sites" / "site.yaml.example"
        self.assertTrue(fpath.is_file(), "缺少示例文件 site.yaml.example")
        raw = yaml.safe_load(fpath.read_text(encoding="utf-8"))
        adapter = YamlSiteAdapter(raw)
        self.assertTrue(adapter.site_id)

        # 2) save_yaml_template 自动剥离 UTF-8 BOM 和 AI 常见的 ```yaml 代码块围栏，并对双引号转义错误给出单引号提示
        plugin = WebSourcesPlugin()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fenced = (
                "\ufeff```yaml\n"
                "id: demo_upload\n"
                "label: 上传测试站\n"
                "base_url: https://example.com\n"
                "mode: rss\n"
                "listing:\n"
                "  path: /rss.xml\n"
                "```\n"
            )
            with (
                patch("reelay.plugins.web_sources.sites_dir", return_value=tmp_dir),
                patch("reelay.plugins.web_sources.reload_yaml_adapters"),
            ):
                res = plugin.save_yaml_template({"content": fenced})
                self.assertTrue(res["ok"])
                self.assertEqual(res["site_id"], "demo_upload")
                saved_text = (tmp_dir / "demo_upload.yaml").read_text(encoding="utf-8")
                self.assertFalse(saved_text.startswith("\ufeff"))
                self.assertFalse(saved_text.startswith("```"))

                bad_quotes = (
                    "id: bad_quote\n"
                    "label: 错误双引号\n"
                    "base_url: https://example.com\n"
                    "mode: html\n"
                    "listing:\n"
                    "  path: /list\n"
                    '  link_pattern: "<a href=\\"(?P<url>/\\d+)\\">(?P<title>.*)</a>"\n'
                )
                with self.assertRaises(ValueError) as ctx:
                    plugin.save_yaml_template({"content": bad_quotes})
                self.assertIn("单引号", str(ctx.exception))

    def test_rss_nyaa_torznab_infohash_and_post_search(self):
        from unittest.mock import patch
        from reelay.plugins.web_sources import WebSourcesPlugin
        from reelay.plugins.web_sources.adapters import YamlSiteAdapter

        # 1) Nyaa RSS: <nyaa:infoHash> + <nyaa:size> + .torrent link 回退 guid 详情页
        nyaa = YamlSiteAdapter({
            "id": "nyaa_anime",
            "label": "Nyaa",
            "base_url": "https://nyaa.si",
            "mode": "rss",
            "listing": {"path": "/?page=rss&c=1_0"},
            "search": {"path": "/?page=rss&c=1_0&q={query}", "mode": "rss"},
        })
        nyaa_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:nyaa="https://nyaa.si/xmlns/nyaa">
  <channel>
    <item>
      <title>[ANi] Frieren S01E01 - 1080P.mkv</title>
      <link>https://nyaa.si/download/1888001.torrent</link>
      <guid isPermaLink="true">https://nyaa.si/view/1888001</guid>
      <nyaa:infoHash>0123456789ABCDEF0123456789ABCDEF01234567</nyaa:infoHash>
      <nyaa:size>1.4 GiB</nyaa:size>
      <description><![CDATA[<a href="https://nyaa.si/view/1888001">#1888001</a>]]></description>
    </item>
  </channel>
</rss>"""
        entries = nyaa.parse_listing(nyaa_xml, "https://nyaa.si")
        self.assertEqual(len(entries), 1)
        e0 = entries[0]
        self.assertEqual(e0.entry_id, "1888001")
        self.assertEqual(e0.detail_url, "https://nyaa.si/view/1888001")
        self.assertEqual(e0.size_text, "1.4 GiB")
        self.assertEqual(e0.extra["magnet"], "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567")

        # 2) Torznab RSS: <torznab:attr name="infohash" / "size">
        tz_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <item>
      <title>Dune.Part.Two.2024.2160p.mkv</title>
      <link>https://idx.example/dl/55.torrent</link>
      <guid>https://idx.example/view/55</guid>
      <torznab:attr name="infohash" value="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" />
      <torznab:attr name="size" value="2147483648" />
    </item>
  </channel>
</rss>"""
        tz_entries = nyaa.parse_listing(tz_xml, "https://idx.example")
        self.assertEqual(len(tz_entries), 1)
        self.assertEqual(tz_entries[0].extra["magnet"], "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        self.assertEqual(tz_entries[0].size_text, "2.00 GB")

        # 3) POST 表单搜索（dict post_body 与 query-in-path 两种写法均支持）
        post_dict_adapter = YamlSiteAdapter({
            "id": "demo_post",
            "label": "POST 测试站",
            "base_url": "https://www.example.org",
            "mode": "html",
            "listing": {
                "path": "/movie/",
                "link_pattern": r'<a[^>]+href=["\'](?P<url>/movie/(?P<id>\d+)\.html)["\'][^>]*>(?P<title>.*?)</a>',
            },
            "search": {
                "path": "/e/search/index.php",
                "method": "post",
                "post_body": {"keyboard": "{query}", "show": "title", "tempid": "1", "classid": "1,2"},
            },
        })
        method, url, body = post_dict_adapter.build_search_request("https://www.example.org", "星际穿越")
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://www.example.org/e/search/index.php")
        self.assertIn("show=title", body or "")
        self.assertIn("classid=1%2C2", body or "")

        post_qs_adapter = YamlSiteAdapter({
            "id": "demo_post_qs",
            "label": "POST 简写站",
            "base_url": "https://www.example.org",
            "mode": "html",
            "listing": {
                "path": "/movie/",
                "link_pattern": r'<a[^>]+href=["\'](?P<url>/movie/(?P<id>\d+)\.html)["\'][^>]*>(?P<title>.*?)</a>',
            },
            "search": {
                "path": "/e/search/index.php?keyboard={query}&show=title&classid=1,2",
                "method": "post",
            },
        })
        m2, u2, b2 = post_qs_adapter.build_search_request("https://www.example.org", "Dune")
        self.assertEqual((m2, u2, b2), ("POST", "https://www.example.org/e/search/index.php", "keyboard=Dune&show=title&classid=1,2"))

        # 验证 WebSourcesPlugin.search_site 透传 method="POST" 与 body
        calls: list[tuple[str, str, str | None]] = []

        def fake_fetcher(req_url, *, method="GET", body=None, **_kw):
            calls.append((method, req_url, body))
            return '<a href="/movie/7788.html">星际穿越 2014 2160p</a>'

        plugin = WebSourcesPlugin()
        plugin._fetcher = fake_fetcher
        with (
            patch("reelay.plugins.web_sources.all_adapters", return_value={"demo_post": post_dict_adapter}),
            patch.object(plugin, "_effective_config", return_value={"sites": {"demo_post": {"enabled": True, "base_url": "https://www.example.org"}}}),
        ):
            hits = plugin.search_site("demo_post", "星际穿越")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "POST")
        self.assertEqual(calls[0][1], "https://www.example.org/e/search/index.php")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "7788")

    def test_exclude_pattern_filters_html_rss_json_and_search_inheritance(self):
        # 1) HTML 切块模式：支持命中原始块或标题，search 默认继承且可独立覆盖/清空
        html_page = (
            '<li class="row"><span class="badge">置顶</span><a href="/t/1001.htm">版规公告</a></li>'
            '<li class="row"><a href="/t/1002.htm">三体.S01E01.2160p [纯网盘无种子]</a></li>'
            '<li class="row"><a href="/t/1003.htm">流浪地球2.2023.2160p.WEB-DL</a></li>'
        )
        adapter_inherit = YamlSiteAdapter({
            "id": "demo_ex_html",
            "label": "排除示例",
            "base_url": "https://demo.example",
            "mode": "html",
            "listing": {
                "path": "/latest",
                "item_split": '<li class="row">',
                "link_pattern": r'<a href="(?P<url>/t/(?P<id>\d+)\.htm)">(?P<title>[^<]+)</a>',
                "exclude_pattern": r"置顶|纯网盘",
            },
            "search": {"path": "/search?q={query}"},
        })
        entries = adapter_inherit.parse_listing(html_page, "https://demo.example")
        self.assertEqual([e.entry_id for e in entries], ["1003"])
        # search 未单独设置 exclude_pattern 时自动继承 listing.exclude_pattern
        search_hits = adapter_inherit.parse_search(html_page, "https://demo.example")
        self.assertEqual([h["id"] for h in search_hits], ["1003"])

        # search 显式设空字符串可取消继承
        adapter_override = YamlSiteAdapter({
            "id": "demo_ex_override",
            "label": "覆盖示例",
            "base_url": "https://demo.example",
            "mode": "html",
            "listing": {
                "path": "/latest",
                "item_split": '<li class="row">',
                "link_pattern": r'<a href="(?P<url>/t/(?P<id>\d+)\.htm)">(?P<title>[^<]+)</a>',
                "exclude_pattern": r"置顶|纯网盘",
            },
            "search": {"path": "/search?q={query}", "exclude_pattern": ""},
        })
        self.assertEqual(len(adapter_override.parse_search(html_page, "https://demo.example")), 3)

        # 2) RSS 排除
        rss_xml = """<rss version="2.0"><channel>
          <item><title>[广告] 推广通知</title><link>https://demo.example/1</link><guid>1001</guid></item>
          <item><title>星际穿越.2014.2160p</title><link>https://demo.example/2</link><guid>1002</guid></item>
        </channel></rss>"""
        rss_adapter = YamlSiteAdapter({
            "id": "demo_ex_rss",
            "label": "RSS排除",
            "base_url": "https://demo.example",
            "mode": "rss",
            "listing": {"path": "/rss", "exclude_pattern": r"广告|推广"},
        })
        rss_entries = rss_adapter.parse_listing(rss_xml, "https://demo.example")
        self.assertEqual([e.entry_id for e in rss_entries], ["1002"])

    def test_json_listing_and_search_mode_with_nested_fields_mark_strip_and_timestamps(self):
        import json

        # 1) 嵌套 items_path + 点分字段 + url_template + <mark> 剥离 + 秒/毫秒时间戳 + exclude_pattern
        payload = json.dumps({
            "code": 0,
            "data": {
                "hits": [
                    {
                        "tid": "88001",
                        "title": "<mark>沙丘2</mark> &amp; Dune Part Two 2024 2160p",
                        "created_at": 1735689600,
                        "bytes": 12884901888,
                        "meta": {"poster": "/img/dune2.jpg", "summary": "<b>史诗科幻</b>巨制"},
                    },
                    {
                        "tid": "88002",
                        "title": "<mark>沙丘2</mark> 1080p",
                        "created_at": 1735776000000,
                        "meta": {"url": "/custom/88002.html", "summary": "4.2 GB 纯净版"},
                    },
                    {
                        "tid": "88003",
                        "title": "全站置顶公告",
                        "created_at": 1735776000,
                        "meta": {"tag": "pinned"},
                    },
                ],
            },
        })
        adapter = YamlSiteAdapter({
            "id": "demo_json",
            "label": "JSON 站点",
            "base_url": "https://api.example.org",
            "mode": "json",
            "listing": {
                "path": "/api/latest",
                "items_path": "data.hits",
                "id_field": "tid",
                "title_field": "title",
                "url_field": "meta.url",
                "url_template": "/thread-{id}.htm",
                "time_field": "created_at",
                "size_field": "bytes",
                "poster_field": "meta.poster",
                "overview_field": "meta.summary",
                "exclude_pattern": r"pinned|公告",
            },
            "search": {
                "path": "/api/search?q={query}",
                "mode": "json",
            },
        })
        entries = adapter.parse_listing(payload, "https://api.example.org")
        self.assertEqual([e.entry_id for e in entries], ["88001", "88002"])
        self.assertEqual(entries[0].raw_title, "沙丘2 & Dune Part Two 2024 2160p")
        self.assertEqual(entries[0].detail_url, "https://api.example.org/thread-88001.htm")
        self.assertEqual(entries[0].published_at, "2025-01-01 00:00")
        self.assertEqual(entries[0].size_text, "12.00 GB")
        self.assertEqual(entries[1].detail_url, "https://api.example.org/custom/88002.html")
        self.assertEqual(entries[1].published_at, "2025-01-02 00:00")
        self.assertEqual(entries[1].size_text, "4.2 GB")

        search_items = adapter.parse_search(payload, "https://api.example.org")
        self.assertEqual(len(search_items), 2)
        self.assertEqual(search_items[0]["poster"], "https://api.example.org/img/dune2.jpg")
        self.assertEqual(search_items[0]["overview"], "史诗科幻 巨制")

        # 2) 顶层数组（items_path 为空）+ HTML 列表混合 search.mode: json
        top_array_json = json.dumps([
            {"id": "9012", "name": "<mark>奥本海默</mark> 2023 2160p", "ts": "1735689600"},
        ])
        hybrid = YamlSiteAdapter({
            "id": "demo_hybrid_json",
            "label": "混合站",
            "base_url": "https://hybrid.example.org",
            "mode": "html",
            "listing": {
                "path": "/",
                "link_pattern": r'<a href="(?P<url>/t/(?P<id>\d+))">(?P<title>[^<]+)</a>',
            },
            "search": {
                "path": "/api/search?q={query}",
                "mode": "json",
                "items_path": "",
                "id_field": "id",
                "title_field": "name",
                "url_template": "/t/{id}",
                "time_field": "ts",
            },
        })
        hybrid_hits = hybrid.parse_search(top_array_json, "https://hybrid.example.org")
        self.assertEqual(len(hybrid_hits), 1)
        self.assertEqual(hybrid_hits[0]["title"], "奥本海默 2023 2160p")
        cached = hybrid.get_cached_search_entry("9012")
        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertEqual(cached.detail_url, "https://hybrid.example.org/t/9012")
        self.assertEqual(cached.published_at, "2025-01-01 00:00")

    def test_torrent_pattern_downloads_bencode_converts_to_magnet_and_preserves_existing_magnet(self):
        import hashlib
        import os
        import urllib.parse
        from reelay.plugins.web_sources import WebSourcesPlugin
        from reelay.plugins.web_sources.adapters.yaml_site import torrent_bytes_to_magnet

        def _make_torrent(name: str, piece_len: int = 262144) -> tuple[bytes, str]:
            name_b = name.encode("utf-8")
            info_b = (
                b"d6:lengthi1048576e"
                + b"4:name" + str(len(name_b)).encode("ascii") + b":" + name_b
                + b"12:piece lengthi" + str(piece_len).encode("ascii") + b"e"
                + b"6:pieces20:" + (b"\xab" * 20)
                + b"e"
            )
            torrent_b = b"d8:announce19:http://t.example/an4:info" + info_b + b"e"
            return torrent_b, hashlib.sha1(info_b).hexdigest().lower()

        t1_bytes, t1_hash = _make_torrent("沙丘2.2024.2160p.WEB-DL.mkv")
        t2_bytes, t2_hash = _make_torrent("Dune.Part.Two.2024.1080p.mkv", piece_len=524288)

        # 1) 纯标准库 bencode 解析校验 infoHash 与 dn 编码
        mag1 = torrent_bytes_to_magnet(t1_bytes)
        self.assertEqual(
            mag1,
            f"magnet:?xt=urn:btih:{t1_hash}&dn={urllib.parse.quote('沙丘2.2024.2160p.WEB-DL.mkv', safe='')}",
        )
        with self.assertRaises(ValueError):
            torrent_bytes_to_magnet(b"<html>not a torrent</html>")

        adapter = YamlSiteAdapter({
            "id": "demo_attach",
            "label": "附件论坛",
            "base_url": "https://bbs.example.org",
            "mode": "html",
            "cookie_env": "TEST_DEMO_ATTACH_COOKIE",
            "headers": {"X-Custom": "ok"},
            "listing": {
                "path": "/forum.htm",
                "link_pattern": r'<a href="(?P<url>/thread-(?P<id>\d+)\.htm)">(?P<title>[^<]+)</a>',
            },
            "detail": {
                "title_pattern": r"<h1>(.*?)</h1>",
                "torrent_pattern": r'href=["\'](?P<url>attach-download-\d+\.htm)["\']',
            },
            "search": {"path": "/search?q={query}"},
        })

        # 2) 详情页无磁力时，resolve_entry 走 torrent_pattern 下载并跳过坏种子
        detail_html = (
            "<h1>沙丘2 (2024)</h1>"
            '<a href="attach-download-999.htm">broken.torrent</a>'
            '<a href="attach-download-101.htm">good1.torrent</a>'
            '<a href="attach-download-102.htm">good2.torrent</a>'
        )
        listing_html = '<a href="/thread-5555.htm">沙丘2 2024 2160p</a>'
        entries = adapter.parse_listing(listing_html, "https://bbs.example.org")
        fetched_urls: list[str] = []

        def fake_bytes(url: str) -> bytes:
            fetched_urls.append(url)
            if url.endswith("999.htm"):
                return b"<html>login required</html>"
            if url.endswith("101.htm"):
                return t1_bytes
            if url.endswith("102.htm"):
                return t2_bytes
            raise RuntimeError("timeout")

        resolved = adapter.resolve_entry(
            entries[0],
            "https://bbs.example.org",
            lambda _u: detail_html,
            fetch_bytes=fake_bytes,
        )
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertTrue(resolved.magnet.startswith(f"magnet:?xt=urn:btih:{t1_hash}"))
        self.assertEqual(
            fetched_urls,
            [
                "https://bbs.example.org/attach-download-999.htm",
                "https://bbs.example.org/attach-download-101.htm",
            ],
        )

        # 3) 详情页已有磁力时，不应下载 .torrent
        fetched_urls.clear()
        has_mag_html = (
            "<h1>沙丘2</h1>"
            "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
            '<a href="attach-download-101.htm">good1.torrent</a>'
        )
        resolved_direct = adapter.parse_detail(
            has_mag_html,
            entries[0],
            "https://bbs.example.org",
            fetch_bytes=fake_bytes,
        )
        self.assertIsNotNone(resolved_direct)
        assert resolved_direct is not None
        self.assertIn("0123456789abcdef", resolved_direct.magnet)
        self.assertEqual(fetched_urls, [])

        # 4) extract_work_downloads 展开多条 .torrent 附件为可选版本
        work, rmap = adapter.extract_work_downloads(
            entries[0],
            detail_html,
            "https://bbs.example.org",
            fetch_bytes=fake_bytes,
        )
        self.assertEqual(len(work["items"]), 2)
        self.assertEqual(
            {item.magnet.split("&", 1)[0] for item in rmap.values()},
            {f"magnet:?xt=urn:btih:{t1_hash}", f"magnet:?xt=urn:btih:{t2_hash}"},
        )

        # 5) WebSourcesPlugin.test_site 与 fetch_site_resource 透传 headers / cookie_env / use_proxy
        plugin = WebSourcesPlugin()
        bytes_calls: list[dict] = []

        def fake_html_fetcher(url: str, **_kw) -> str:
            return listing_html if "forum.htm" in url else detail_html

        def fake_bytes_fetcher(url: str, **kw) -> tuple[bytes, str]:
            bytes_calls.append({"url": url, **kw})
            return (t1_bytes if url.endswith("101.htm") else b"bad"), "binary"

        plugin._fetcher = fake_html_fetcher
        plugin._bytes_fetcher = fake_bytes_fetcher
        old_cookie = os.environ.get("TEST_DEMO_ATTACH_COOKIE")
        os.environ["TEST_DEMO_ATTACH_COOKIE"] = "sid=secret123"
        try:
            with (
                patch("reelay.plugins.web_sources.all_adapters", return_value={"demo_attach": adapter}),
                patch.object(
                    plugin,
                    "_effective_config",
                    return_value={
                        "use_proxy": True,
                        "sites": {"demo_attach": {"enabled": True, "base_url": "https://bbs.example.org"}},
                    },
                ),
            ):
                test_res = asyncio.run(plugin.test_site({"site_id": "demo_attach"}))
            self.assertTrue(test_res["ok"])
            self.assertTrue(test_res["detail_checked"])
            self.assertTrue(test_res["detail_magnet_ok"])
            self.assertGreaterEqual(len(bytes_calls), 1)
            self.assertEqual(bytes_calls[0]["extra_headers"]["Cookie"], "sid=secret123")
            self.assertEqual(bytes_calls[0]["extra_headers"]["X-Custom"], "ok")
            self.assertTrue(bytes_calls[0]["use_proxy"])
            self.assertEqual(bytes_calls[0]["max_bytes"], 2 * 1024 * 1024)
        finally:
            if old_cookie is None:
                os.environ.pop("TEST_DEMO_ATTACH_COOKIE", None)
            else:
                os.environ["TEST_DEMO_ATTACH_COOKIE"] = old_cookie

    def test_rss_long_guid_does_not_collide_on_resolution_or_year_and_reads_nested_pubdate(self):
        from reelay.plugins.web_sources.adapters.yaml_site import _entry_id_from

        # 1) 超长非 URL guid 包含 1080p 与 2026，不能误提取 1080 / 2026 造成碰撞
        long_guid_a = "[FansubGroup] Long Anime Title Season 2 - Episode 01 [1080p][HEVC][2026][CHS].mkv"
        long_guid_b = "[FansubGroup] Long Anime Title Season 2 - Episode 02 [1080p][HEVC][2026][CHS].mkv"
        id_a = _entry_id_from(long_guid_a, "https://rss.example/item/ep-one", long_guid_a)
        id_b = _entry_id_from(long_guid_b, "https://rss.example/item/ep-two", long_guid_b)
        self.assertNotIn(id_a, ("1080", "2026"))
        self.assertNotEqual(id_a, id_b)

        # detail_url 含 40 位 hex hash 时优先提取 hash
        h40 = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(
            _entry_id_from(long_guid_a, f"https://rss.example/torrent/{h40}.html", long_guid_a),
            h40,
        )
        # detail_url 含真实数字 ID 时优先提取 URL ID
        self.assertEqual(
            _entry_id_from(long_guid_a, "https://rss.example/view/987654", long_guid_a),
            "987654",
        )

        # 2) RSS <pubDate> 嵌套在 <torrent> 子元素内且 <guid isPermaLink="false"> 为超长标题
        nested_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <guid isPermaLink="false">{long_guid_a}</guid>
      <title>{long_guid_a}</title>
      <link>https://rss.example/Home/Episode/aaa111</link>
      <torrent xmlns="https://rss.example/ns">
        <pubDate>2026-12-29T18:30:00</pubDate>
      </torrent>
      <enclosure url="magnet:?xt=urn:btih:1111111111111111111111111111111111111111" type="application/x-bittorrent" />
    </item>
    <item>
      <guid isPermaLink="false">{long_guid_b}</guid>
      <title>{long_guid_b}</title>
      <link>https://rss.example/Home/Episode/bbb222</link>
      <torrent xmlns="https://rss.example/ns">
        <pubDate>2026-12-29T19:45:00</pubDate>
      </torrent>
      <enclosure url="magnet:?xt=urn:btih:2222222222222222222222222222222222222222" type="application/x-bittorrent" />
    </item>
  </channel>
</rss>"""
        adapter = YamlSiteAdapter({
            "id": "demo_nested_rss",
            "label": "嵌套 RSS",
            "base_url": "https://rss.example",
            "mode": "rss",
            "listing": {"path": "/rss.xml"},
        })
        entries = adapter.parse_listing(nested_rss, "https://rss.example")
        self.assertEqual(len(entries), 2)
        self.assertNotEqual(entries[0].entry_id, entries[1].entry_id)
        self.assertEqual(entries[0].published_at, "2026-12-29T18:30:00")
        self.assertEqual(entries[1].published_at, "2026-12-29T19:45:00")


if __name__ == "__main__":
    unittest.main()
