"""网页资源源插件（web_sources）与通用 YAML HTML 适配器单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reelay.core import paths
from reelay.core.config import normalize_config
from reelay.core.contracts import TaskState
from reelay.core.pipeline import Pipeline
from reelay.core.registry import discover
from reelay.core.store import Store
from reelay.plugins.web_sources import WebSourcesPlugin
from reelay.plugins.web_sources.adapters import reload_yaml_adapters
from reelay.plugins.web_sources.adapters.yaml_site import YamlSiteAdapter
from reelay.plugins.web_sources.models import FeedEntry, ResolvedItem
from reelay.plugins.web_sources.selector import SelectionLedger, item_filter_reason, listing_filter_reason
from reelay.providers import dryrun

DEMO_HTML_SITE_SPEC = {
    "id": "demo_bt",
    "label": "示例站点 (demo.bt.example)",
    "base_url": "https://demo.bt.example",
    "mode": "html",
    "default_enabled": True,
    "default_poll_enabled": True,
    "default_search_enabled": True,
    "listing": {
        "path": "/tt/gxlist.html",
        "item_split": 'class="tgxtablerow',
        "link_pattern": r'<a[^>]+href=["\'](?P<url>/tdown/(?P<id>\d+)\.html)["\'][^>]*>(?P<title>.*?)</a>',
        "size_pattern": r'badge-secondary[^>]*>([^<]+)<',
        "time_pattern": r'<small[^>]*>([^<]+)</small>',
        "watermark_pattern": r'有水印|TC|TS|枪版|\[水印\]',
    },
    "detail": {
        "infohash_pattern": r'\b([0-9a-fA-F]{40})\b',
        "title_pattern": r'<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>',
        "release_title_pattern": r'<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\s*种子片名[^<]*</span>\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>',
        "year_pattern": r'<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\s*((?:19|20)\d{2})\s*</a>',
        "size_pattern": r'<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\s*影片大小[^<]*</span>\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>',
        "media_type_movie_pattern": r'video-tag-icon[^>]*>(?:<[^>]+>|\s)*(?:电影|movie)',
        "media_type_tv_pattern": r'video-tag-icon[^>]*>(?:<[^>]+>|\s)*(?:电视|剧|tv)|第\d+季|全\d+集',
        "clean_edition_pattern": r'纯净版|无水印',
    },
}

DEMO_HTML_SITE_YAML = """id: demo_bt
label: 示例站点 (demo.bt.example)
base_url: https://demo.bt.example
mode: html
default_enabled: true
default_poll_enabled: true
default_search_enabled: true
listing:
  path: /tt/gxlist.html
  item_split: 'class="tgxtablerow'
  link_pattern: '<a[^>]+href=["''](?P<url>/tdown/(?P<id>\\d+)\\.html)["''][^>]*>(?P<title>.*?)</a>'
  size_pattern: 'badge-secondary[^>]*>([^<]+)<'
  time_pattern: '<small[^>]*>([^<]+)</small>'
  watermark_pattern: '有水印|TC|TS|枪版|\\[水印\\]'
detail:
  infohash_pattern: '\\b([0-9a-fA-F]{40})\\b'
  title_pattern: '<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>'
  release_title_pattern: '<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\\s*种子片名[^<]*</span>\\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>'
  year_pattern: '<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\\s*((?:19|20)\\d{2})\\s*</a>'
  size_pattern: '<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\\s*影片大小[^<]*</span>\\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>'
  media_type_movie_pattern: 'video-tag-icon[^>]*>(?:<[^>]+>|\\s)*(?:电影|movie)'
  media_type_tv_pattern: 'video-tag-icon[^>]*>(?:<[^>]+>|\\s)*(?:电视|剧|tv)|第\\d+季|全\\d+集'
  clean_edition_pattern: '纯净版|无水印'
"""

SAMPLE_GXLIST_HTML = """
<div class="tgxtable">
  <div class="tgxtablerow txlight">
    <div class="tgxtablecell"><a class="txlight" href="/tdown/868126180.html"><b>Sentencing.S01.2026.2160p.WEB-DL.DDP5.1.H265-MiniTV 1.60GB.torrent</b></a></div>
    <div class="tgxtablecell"> </div>
    <div class="tgxtablecell"><span class="badge badge-secondary">1.71GB</span></div>
    <div class="tgxtablecell"><span>0</span></div>
    <div class="tgxtablecell"><small>12-23 22:53</small></div>
  </div>
  <div class="tgxtablerow txlight">
    <div class="tgxtablecell"><a class="txlight" href="/tdown/868125654.html"><b>Sentencing.S01.2026.1080p.WEB-DL.H264-MiniTV 1.05GB.torrent</b></a></div>
    <div class="tgxtablecell"> </div>
    <div class="tgxtablecell"><span class="badge badge-secondary">1.16GB</span></div>
    <div class="tgxtablecell"><span>0</span></div>
    <div class="tgxtablecell"><small>12-23 22:50</small></div>
  </div>
  <div class="tgxtablerow txlight">
    <div class="tgxtablecell"><a class="txlight" href="/tdown/868125000.html"><b>Some.Movie.2026.720p.WEB-DL.H264.torrent</b></a></div>
    <div class="tgxtablecell"><span class="badge">有水印</span></div>
    <div class="tgxtablecell"><span class="badge badge-secondary">900MB</span></div>
    <div class="tgxtablecell"><span>0</span></div>
    <div class="tgxtablecell"><small>12-23 22:40</small></div>
  </div>
</div>
"""

SAMPLE_TV_2160_HTML = """
<div class="video-info-header">
  <h1 class="page-title">心诉</h1>
  <h2 class="video-subtitle">雷霆公诉,极限刑诉</h2>
  <span class="video-tag-icon"><i class="icon-cate-ds"></i> TV </span>
  <a class="tag-link" href="/">2026</a>
</div>
<div class="video-info-main">
  <div class="video-info-items"><span class="video-info-itemtitle">集数：</span><div class="video-info-item">30</div></div>
  <div class="video-info-items"><span class="video-info-itemtitle">种子片名:</span>
    <div class="video-info-item"><span class="slash">/</span>心诉[第13-14集][国语音轨&#43;简繁英字幕].Sentencing.S01.2026.2160p.WEB-DL.DDP5.1.H265-MiniTV</div>
  </div>
  <div class="video-info-items"><span class="video-info-itemtitle">Hash:</span>
    <div class="video-info-item"><span class="slash">/</span>5917e0f771d65eb4eb549f492f0bda78ef80a1ed</div>
  </div>
  <div class="video-info-items"><span class="video-info-itemtitle">影片大小:</span><div class="video-info-item">1.71GB</div></div>
  <div class="video-info-items"><span class="video-info-itemtitle">种子时间:</span><div class="video-info-item">2026-12-23 22:53:21 &#43;0800 CST</div></div>
</div>
<a href="magnet:?xt=urn:btih:5917e0f771d65eb4eb549f492f0bda78ef80a1ed" class="btn-important">磁力链接</a>
"""

SAMPLE_TV_1080_HTML = SAMPLE_TV_2160_HTML.replace(
    "2160p.WEB-DL.DDP5.1.H265-MiniTV", "1080p.WEB-DL.H264-MiniTV"
).replace(
    "5917e0f771d65eb4eb549f492f0bda78ef80a1ed", "1111111111111111111111111111111111111111"
).replace("1.71GB", "1.16GB")

SAMPLE_MOVIE_HTML = """
<div class="video-info-header">
  <h1 class="page-title">用武之地</h1>
  <h2 class="video-subtitle" title="又名：Escape From The Outland">Escape From The Outland</h2>
  <span class="video-tag-icon"><i class="icon-cate-dy"></i> Movie </span>
  <a class="tag-link" href="/">2025</a>
</div>
<div class="video-info-main">
  <div class="video-info-items"><span class="video-info-itemtitle">种子片名:</span>
    <div class="video-info-item"><span class="slash">/</span>用武之地[国语配音&#43;中文字幕].Escape.From.The.Outland.2025.2160p.WEB-DL.H265.DV.DDP5.1-PandaQT [纯净版]</div>
  </div>
  <div class="video-info-items"><span class="video-info-itemtitle">Hash:</span>
    <div class="video-info-item"><span class="slash">/</span>aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa</div>
  </div>
  <div class="video-info-items"><span class="video-info-itemtitle">影片大小:</span><div class="video-info-item">11.16GB</div></div>
</div>
<a href="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">磁力链接</a>
"""


def _make_item(
    entry_id: str,
    release_title: str,
    *,
    show_title: str = "心诉",
    media_type: str = "tv",
    year: int = 2026,
    season: int | None = 1,
    episodes: list[int] | None = None,
    resolution: str = "1080p",
    size_text: str = "1.5GB",
    magnet_hash: str | None = None,
    has_watermark: bool = False,
    is_clean: bool = False,
) -> ResolvedItem:
    h = magnet_hash or (entry_id.rjust(40, "0"))
    return ResolvedItem(
        site="demo_bt",
        site_label="示例站点 (demo.bt.example)",
        entry_id=entry_id,
        detail_url=f"https://demo.bt.example/tdown/{entry_id}.html",
        release_title=release_title,
        show_title=show_title,
        media_type=media_type,
        year=year,
        season=season,
        episodes=list(episodes) if episodes is not None else ([13, 14] if media_type == "tv" else []),
        resolution=resolution,
        size_text=size_text,
        magnet=f"magnet:?xt=urn:btih:{h}",
        has_watermark=has_watermark,
        is_clean_edition=is_clean,
    )


class TestYamlHtmlAdapter(unittest.TestCase):
    def test_parse_listing_extracts_entries_and_watermark(self):
        adapter = YamlSiteAdapter(DEMO_HTML_SITE_SPEC)
        entries = adapter.parse_listing(SAMPLE_GXLIST_HTML, "https://demo.bt.example")
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0].entry_id, "868126180")
        self.assertEqual(entries[0].detail_url, "https://demo.bt.example/tdown/868126180.html")
        self.assertEqual(entries[0].size_text, "1.71GB")
        self.assertFalse(entries[0].has_watermark)
        self.assertEqual(entries[2].entry_id, "868125000")
        self.assertTrue(entries[2].has_watermark)

    def test_parse_detail_tv_and_movie(self):
        adapter = YamlSiteAdapter(DEMO_HTML_SITE_SPEC)
        tv_entry = FeedEntry(
            site="demo_bt",
            entry_id="868126180",
            detail_url="https://demo.bt.example/tdown/868126180.html",
            raw_title="Sentencing.S01.2026.2160p",
        )
        tv = adapter.parse_detail(SAMPLE_TV_2160_HTML, tv_entry, "https://demo.bt.example")
        self.assertIsNotNone(tv)
        assert tv is not None
        self.assertEqual(tv.show_title, "心诉")
        self.assertEqual(tv.media_type, "tv")
        self.assertEqual(tv.year, 2026)
        self.assertEqual(tv.season, 1)
        self.assertEqual(tv.episodes, [13, 14])
        self.assertEqual(tv.resolution, "2160p")
        self.assertEqual(tv.magnet, "magnet:?xt=urn:btih:5917e0f771d65eb4eb549f492f0bda78ef80a1ed")

        mv_entry = FeedEntry(
            site="demo_bt",
            entry_id="861995650",
            detail_url="https://demo.bt.example/tdown/861995650.html",
            raw_title="Escape.From.The.Outland.2025.2160p",
        )
        mv = adapter.parse_detail(SAMPLE_MOVIE_HTML, mv_entry, "https://demo.bt.example")
        self.assertIsNotNone(mv)
        assert mv is not None
        self.assertEqual(mv.show_title, "用武之地")
        self.assertEqual(mv.media_type, "movie")
        self.assertEqual(mv.year, 2025)
        self.assertEqual(mv.episodes, [])
        self.assertTrue(mv.is_clean_edition)


class TestSelector(unittest.TestCase):
    def test_hard_filters(self):
        cfg = {
            "exclude_watermark": True,
            "min_resolution": "1080p",
            "exclude_keywords": ["TC", "枪版"],
            "include_keywords": [],
            "subscriptions_only": False,
        }
        wm = FeedEntry(site="demo_bt", entry_id="1", detail_url="u", raw_title="Movie.1080p", has_watermark=True)
        self.assertEqual(listing_filter_reason(wm, cfg), "watermark")

        low = FeedEntry(site="demo_bt", entry_id="2", detail_url="u", raw_title="Movie.720p.WEB-DL")
        self.assertTrue((listing_filter_reason(low, cfg) or "").startswith("low_resolution"))

        tc = FeedEntry(site="demo_bt", entry_id="3", detail_url="u", raw_title="Movie.2026.TC.1080p")
        self.assertEqual(listing_filter_reason(tc, cfg), "exclude_keyword:TC")

        # 单词边界校验：含 "catch" 不应误伤关键词 "TC"
        ok = FeedEntry(site="demo_bt", entry_id="4", detail_url="u", raw_title="Catch.Me.2026.1080p.WEB-DL")
        self.assertIsNone(listing_filter_reason(ok, cfg))

        # 仅订阅过滤
        sub_cfg = {**cfg, "subscriptions_only": True}
        item = _make_item("10", "心诉[第13-14集].1080p.WEB-DL", show_title="心诉")
        self.assertEqual(item_filter_reason(item, sub_cfg, subscribed_titles={"凡人修仙传"}), "not_subscribed")
        self.assertIsNone(item_filter_reason(item, sub_cfg, subscribed_titles={"心诉"}))

    def test_async_upgrade_and_downgrade_blocking(self):
        prefs = {"prefer_subtitles": ["chs", "cht"], "prefer_audio": [], "hdr": "any", "prefer_sources": []}
        ledger = SelectionLedger()

        # 第 1 轮先到 1080p → 放行
        low = _make_item(
            "100",
            "心诉[第13-14集][中文字幕].Sentencing.S01.2026.1080p.WEB-DL.H264-MiniTV",
            resolution="1080p",
            size_text="1.16GB",
        )
        ready1, skip1, held1 = ledger.select_batch([low], dedup_mode="upgrade", hold_minutes=0, release_prefs=prefs, now=1000.0)
        self.assertEqual(len(ready1), 1)
        self.assertEqual(skip1, 0)
        self.assertEqual(held1, 0)

        # 第 2 轮异步来了更优的 2160p → 晋级放行
        high = _make_item(
            "101",
            "心诉[第13-14集][中文字幕].Sentencing.S01.2026.2160p.WEB-DL.H265-BlackTV",
            resolution="2160p",
            size_text="3.60GB",
        )
        ready2, skip2, _ = ledger.select_batch([high], dedup_mode="upgrade", hold_minutes=0, release_prefs=prefs, now=1900.0)
        self.assertEqual(len(ready2), 1)
        self.assertEqual(ready2[0][1].entry_id, "101")
        self.assertEqual(skip2, 0)

        # 第 3 轮后来了一个更低的 1080p → 静默拦截
        later_low = _make_item(
            "102",
            "心诉[第13-14集][中文字幕].Sentencing.S01.2026.1080p.WEB-DL.H264-Other",
            resolution="1080p",
            size_text="1.20GB",
        )
        ready3, skip3, _ = ledger.select_batch([later_low], dedup_mode="upgrade", hold_minutes=0, release_prefs=prefs, now=2500.0)
        self.assertEqual(len(ready3), 0)
        self.assertEqual(skip3, 1)

    def test_hold_window_picks_best_after_expiry(self):
        prefs = {"prefer_subtitles": ["chs"], "prefer_audio": [], "hdr": "any", "prefer_sources": []}
        ledger = SelectionLedger()

        v1080 = _make_item("200", "心诉[第15集][中文字幕].1080p.WEB-DL", episodes=[15], resolution="1080p", size_text="1GB")
        v2160 = _make_item("201", "心诉[第15集][中文字幕].2160p.WEB-DL", episodes=[15], resolution="2160p", size_text="3GB")

        ready1, _, held1 = ledger.select_batch([v1080], dedup_mode="upgrade", hold_minutes=15, release_prefs=prefs, now=1000.0)
        self.assertEqual(ready1, [])
        self.assertEqual(held1, 1)

        # 5 分钟后更高配到达，替换暂存中的版本
        ready2, _, held2 = ledger.select_batch([v2160], dedup_mode="upgrade", hold_minutes=15, release_prefs=prefs, now=1300.0)
        self.assertEqual(ready2, [])
        self.assertEqual(held2, 1)

        # 10 分钟时仍未到期
        self.assertEqual(ledger.flush_due_pending(dedup_mode="upgrade", hold_minutes=15, release_prefs=prefs, now=1600.0), [])

        # 满 15 分钟后放出最优的 2160p
        due = ledger.flush_due_pending(dedup_mode="upgrade", hold_minutes=15, release_prefs=prefs, now=1905.0)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0][1].entry_id, "201")


class TestWebSourcesPluginIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._data_dir = Path(self._tmp.name)
        sdir = self._data_dir / "sites"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "demo_bt.yaml").write_text(DEMO_HTML_SITE_YAML, encoding="utf-8")
        self._prev_data_dir = paths.configured_data_dir()
        paths.use_data_dir(self._data_dir)
        reload_yaml_adapters()

    def tearDown(self) -> None:
        paths.use_data_dir(self._prev_data_dir)
        reload_yaml_adapters()
        self._tmp.cleanup()

    def _make_pipeline(self, plugin_cfg: dict | None = None) -> tuple[Pipeline, WebSourcesPlugin]:
        reg = discover()
        dryrun.install(reg)
        cfg = normalize_config({
            "providers": {"source": "dryrun", "notify": ["console"]},
            "defaults": {"parser": "regex", "storage": "dryrun", "approval_mode": "manual"},
            "plugins": {
                "web_sources": {
                    "enabled": True,
                    "poll_interval_minutes": 15,
                    "min_resolution": "1080p",
                    "exclude_watermark": True,
                    "dedup_mode": "upgrade",
                    "hold_minutes": 0,
                    **(plugin_cfg or {}),
                },
            },
        })
        reg.validate_config(cfg)
        store = Store(":memory:")
        pipeline = Pipeline(reg, store, cfg)
        plugin = next(obj for obj in reg.instances() if getattr(obj, "name", None) == "web_sources")
        plugin._detail_spacing_sec = 0.0
        return pipeline, plugin

    def test_config_validation_rejects_invalid_values(self):
        with self.assertRaises(ValueError):
            normalize_config({"plugins": {"web_sources": {"poll_interval_minutes": 2}}})
        with self.assertRaises(ValueError):
            normalize_config({"plugins": {"web_sources": {"min_resolution": "480p"}}})
        with self.assertRaises(ValueError):
            normalize_config({"plugins": {"web_sources": {"sites": {"demo_bt": {"base_url": "ftp://bad"}}}}})
        with self.assertRaises(ValueError):
            normalize_config({"plugins": {"web_sources": {"sites": {"demo_bt": {"media_types": []}}}}})
        with self.assertRaises(ValueError):
            normalize_config({"plugins": {"web_sources": {"sites": {"demo_bt": {"proxy_mode": "invalid"}}}}})

    async def test_fetch_now_dedups_batch_and_enters_pending_approval(self):
        pipeline, plugin = self._make_pipeline()
        pages = {
            "https://demo.bt.example/tt/gxlist.html": SAMPLE_GXLIST_HTML,
            "https://demo.bt.example/tdown/868126180.html": SAMPLE_TV_2160_HTML,
            "https://demo.bt.example/tdown/868125654.html": SAMPLE_TV_1080_HTML,
        }
        plugin._fetcher = lambda url, **kw: pages[url]

        with pipeline.scope():
            res = await plugin.fetch_now({})

        self.assertTrue(res["ok"])
        self.assertEqual(res["scanned"], 3)
        # 868125000 带水印在列表阶段即被硬过滤；另外两条同集聚合优选，只推 2160p 1 条
        self.assertEqual(res["filtered"], 1)
        self.assertEqual(res["dedup_skipped"], 1)
        self.assertEqual(res["submitted"], 1)

        # 走完整管线解析与决策，应直接落入 pending_approval 并携带磁力链接
        received = pipeline.store.list_by_state(TaskState.RECEIVED, 10)
        self.assertEqual(len(received), 1)
        ctx = pipeline.store.get_task(received[0]["task_id"])
        assert ctx is not None
        self.assertEqual(ctx.raw.source, "demo_bt")
        await pipeline.process_received(ctx)
        self.assertEqual(ctx.state, TaskState.PENDING_APPROVAL)
        self.assertEqual(ctx.parsed.title, "心诉")
        self.assertEqual(ctx.parsed.resolution, "2160p")
        self.assertEqual(ctx.parsed.magnet[0]["url"], "magnet:?xt=urn:btih:5917e0f771d65eb4eb549f492f0bda78ef80a1ed")

        # 再次执行 fetch_now，受水位线保护不会重复拉取旧条目
        with pipeline.scope():
            res2 = await plugin.fetch_now({})
            st = plugin.status({})
        self.assertEqual(res2["submitted"], 0)
        self.assertEqual(res2["fetched"], 0)
        self.assertEqual(st["sites"][0]["watermark_id"], "868126180")
        self.assertEqual(len(st["recent_items"]), 1)

        # 重置状态后可重新拉取
        with pipeline.scope():
            cleared = plugin.reset_state({})
            st2 = plugin.status({})
        self.assertTrue(cleared["ok"])
        self.assertIsNone(st2["sites"][0]["watermark_id"])
        pipeline.store.close()

    async def test_tick_handles_error_backoff_and_daily_prune(self):
        pipeline, plugin = self._make_pipeline({"poll_interval_minutes": 10})
        plugin._next_poll_at = 0.0

        def boom(url, **kw):
            raise RuntimeError("连接超时")

        plugin._fetcher = boom
        with pipeline.scope():
            await plugin.tick()
            st = plugin.status({})
            await plugin.handle(None)  # type: ignore[arg-type]

        self.assertEqual(st["sites"][0]["consecutive_errors"], 1)
        self.assertIn("连接超时", st["sites"][0]["last_error"])
        self.assertGreater(plugin._next_poll_at, 0.0)
        pipeline.store.close()

    async def test_manual_submit_resolves_yaml_site_detail_url_and_reports_health(self):
        from reelay.core.service import ManagementService

        pipeline, plugin = self._make_pipeline()
        plugin._fetcher = lambda url, **kw: SAMPLE_TV_2160_HTML
        with tempfile.TemporaryDirectory() as tmp:
            service = ManagementService(pipeline.store, pipeline, config_path=Path(tmp) / "config.yaml")

            task = await service.submit_message("https://demo.bt.example/tdown/868126180.html")
            self.assertEqual(task["state"], TaskState.PENDING_APPROVAL.value)
            self.assertEqual(task["title"], "心诉")
            self.assertEqual(
                task["context"]["parsed"]["magnet"][0]["url"],
                "magnet:?xt=urn:btih:5917e0f771d65eb4eb549f492f0bda78ef80a1ed",
            )

            # 触发一次正常抓取并核验总览健康看板能看到 web_sources 状态
            pages = {
                "https://demo.bt.example/tt/gxlist.html": SAMPLE_GXLIST_HTML,
                "https://demo.bt.example/tdown/868126180.html": SAMPLE_TV_2160_HTML,
                "https://demo.bt.example/tdown/868125654.html": SAMPLE_TV_1080_HTML,
            }
            plugin._fetcher = lambda url, **kw: pages[url]
            with pipeline.scope():
                await plugin.fetch_now({})
            conns = service.connection_status()
            self.assertIn("web_sources", conns)
            self.assertEqual(conns["web_sources"]["status"], "connected")
        pipeline.store.close()


if __name__ == "__main__":
    unittest.main()
