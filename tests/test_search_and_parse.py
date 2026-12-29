"""结构化来源解析（免 AI 降级）、未配置 AI 的置信度逻辑、二层 YAML 站内搜索与免审直通 115 回归测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelay.core import confidence, paths
from reelay.core.bootstrap import open_service
from reelay.core.contracts import Decision, ParsedResource, PipelineContext, RawMessage, TaskState
from reelay.plugins.web_sources.adapters import reload_yaml_adapters
from reelay.plugins.web_sources.adapters.yaml_site import YamlSiteAdapter
from reelay.providers.decision import DefaultDecision
from reelay.providers.parser import LLMParser

TWO_LEVEL_SITE_SPEC = {
    "id": "demo_bt",
    "label": "示例二层站",
    "base_url": "https://demo.bt.example",
    "mode": "html",
    "default_enabled": True,
    "listing": {
        "path": "/tt/gxlist.html",
        "link_pattern": r'<a[^>]+href=["\'](?P<url>/tdown/(?P<id>\d+)\.html)["\'][^>]*>(?P<title>.*?)</a>',
    },
    "detail": {
        "title_pattern": r'<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>',
        "release_title_pattern": r'<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\s*种子片名[^<]*</span>\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>',
        "year_pattern": r'<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\s*((?:19|20)\d{2})\s*</a>',
        "size_pattern": r'<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\s*影片大小[^<]*</span>\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>',
        "media_type_tv_pattern": r'video-tag-icon[^>]*>[^<]*TV',
    },
    "search": {
        "path": "/search/{query}",
        "mode": "html",
        "item_split": 'class="module-item"',
        "link_pattern": r'<a[^>]+href=["\'](?P<url>/detail/(?P<id>\d+)\.html)["\'][^>]*title=["\'](?P<title>[^"\']+)["\']',
        "poster_pattern": r'<img[^>]+(?:data-src|src)=["\']([^"\']+)["\']',
        "overview_pattern": r'class="[^"]*video-text[^"]*"[^>]*>(.*?)</div>',
        "genres_pattern": r'class="[^"]*video-class[^"]*"[^>]*>(.*?)</span>',
        "work_url_template": "/detail/{id}.html",
        "work_title_pattern": r'<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>',
        "work_year_pattern": r'<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\s*((?:19|20)\d{2})\s*</a>',
        "sub_item_split": 'class="module-row-info"',
        "sub_link_pattern": r'<a[^>]+href=["\'](?P<url>/tdown/(?P<id>\d+)\.html)["\'][^>]*>(?P<title>.*?)</a>',
        "sub_size_pattern": r'\[([0-9.]+\s*(?:GB|MB|TB|G|M))\]',
        "sub_watermark_pattern": r'class=["\']wk["\']|\[水印\]',
    },
}

TWO_LEVEL_SITE_YAML = """id: demo_bt
label: 示例二层站
base_url: https://demo.bt.example
mode: html
default_enabled: true
listing:
  path: /tt/gxlist.html
  link_pattern: '<a[^>]+href=["''](?P<url>/tdown/(?P<id>\\d+)\\.html)["''][^>]*>(?P<title>.*?)</a>'
detail:
  title_pattern: '<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>'
  release_title_pattern: '<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\\s*种子片名[^<]*</span>\\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>'
  year_pattern: '<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\\s*((?:19|20)\\d{2})\\s*</a>'
  size_pattern: '<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>\\s*影片大小[^<]*</span>\\s*<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>'
  media_type_tv_pattern: 'video-tag-icon[^>]*>(?:<[^>]+>|\\s)*TV'
search:
  path: /search/{query}
  mode: html
  item_split: 'class="module-item"'
  link_pattern: '<a[^>]+href=["''](?P<url>/detail/(?P<id>\\d+)\\.html)["''][^>]*title=["''](?P<title>[^"'']+)["'']'
  poster_pattern: '<img[^>]+(?:data-src|src)=["'']([^"'']+)["'']'
  overview_pattern: 'class="[^"]*video-text[^"]*"[^>]*>(.*?)</div>'
  genres_pattern: 'class="[^"]*video-class[^"]*"[^>]*>(.*?)</span>'
  work_url_template: '/detail/{id}.html'
  work_title_pattern: '<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>'
  work_year_pattern: '<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\\s*((?:19|20)\\d{2})\\s*</a>'
  sub_item_split: 'class="module-row-info"'
  sub_link_pattern: '<a[^>]+href=["''](?P<url>/tdown/(?P<id>\\d+)\\.html)["''][^>]*>(?P<title>.*?)</a>'
  sub_size_pattern: '\\[([0-9.]+\\s*(?:GB|MB|TB|G|M))\\]'
  sub_watermark_pattern: 'class=["'']wk["'']|\\[水印\\]'
"""

SAMPLE_BT_SEARCH_HTML = """
<div class="module-items">
  <div class="module-item">
    <div class="module-item-cover">
      <div class="module-item-pic">
        <a href="/detail/3435306.html" title="沙丘"></a>
        <img data-src="https://image.tmdb.org/t/p/w200/dune.jpg" alt="沙丘">
      </div>
      <div class="module-item-caption">
        <span class="video-class">科幻,冒险</span>
      </div>
      <div class="module-item-content">
        <div class="module-item-style video-name">
          <a href="/detail/3435306.html" title="沙丘">沙丘</a>
        </div>
        <div class="module-item-style video-text">少年保罗踏上厄拉科斯星球的命运之旅。</div>
      </div>
    </div>
  </div>
</div>
"""

SAMPLE_BT_WORK_HTML = """
<div class="video-info-header">
  <h1 class="page-title">大楼里只有谋杀</h1>
  <h2 class="video-subtitle">Only Murders in the Building</h2>
  <span class="video-tag-icon">TV</span>
  <a class="tag-link">2021</a>
</div>
<div class="module-row-one">
  <div class="module-row-info">
    <a class="module-row-text" href="/tdown/1001.html" title="wm">
      <h4>Only.Murders.in.the.Building.S06E01.1080p.WEB-DL <span>[1.20GB]</span> <span class="wk">[水印]</span></h4>
    </a>
  </div>
  <div class="module-row-info">
    <a class="module-row-text" href="/tdown/1002.html" title="clean4k">
      <h4>Only.Murders.in.the.Building.S06E01.2160p.WEB-DL.H265 <span>[3.60GB]</span></h4>
    </a>
  </div>
  <div class="module-row-info">
    <a class="module-row-text" href="/tdown/1003.html" title="clean1080">
      <h4>Only.Murders.in.the.Building.S06E02.1080p.WEB-DL.H264 <span>[1.42GB]</span></h4>
    </a>
  </div>
</div>
"""

SAMPLE_BT_TDOWN_HTML = """
<h1 class="page-title">大楼里只有谋杀</h1>
<span class="video-tag-icon">TV</span>
<a class="tag-link">2021</a>
<span class="video-info-itemtitle">种子片名：</span>
<div class="video-info-item">Only.Murders.in.the.Building.S06E01.2160p.WEB-DL.H265</div>
<span class="video-info-itemtitle">影片大小：</span>
<div class="video-info-item">3.60 GB</div>
<a href="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Only.Murders.S06E01.2160p">磁力</a>
"""


class StructuredParseAndConfidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_structured_web_source_bypasses_llm_fallback_and_caps(self):
        raw = RawMessage(
            source="ext_media",
            msg_id="ext-1",
            text="《大楼里只有谋杀》 2021 第6季\nmagnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
            urls=["magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"],
            extra={
                "structured_media": {
                    "title": "大楼里只有谋杀",
                    "media_type": "tv",
                    "year": 2021,
                    "season": 6,
                    "episodes": [1, 2, 3, 4, 5],
                    "resolution": "1080p",
                    "size": "1.42 GB",
                    "source_label": "外部资源渠道",
                }
            },
        )
        ctx = PipelineContext(raw=raw, source_rule={"approval_mode": "auto"})
        parser = LLMParser()
        parser._client = None  # 未配置 AI API Key

        ctx.parsed = await parser.parse(ctx)
        confidence.apply(ctx)

        self.assertFalse(ctx.meta.get("parse", {}).get("fallback"))
        self.assertTrue(ctx.meta.get("parse", {}).get("structured"))
        self.assertEqual(ctx.parsed.title, "大楼里只有谋杀")
        self.assertEqual(ctx.parsed.season, 6)
        self.assertEqual(ctx.parsed.episodes, [1, 2, 3, 4, 5])
        self.assertEqual(ctx.parsed.confidence, 1.0)
        self.assertNotIn("parse_fallback", ctx.meta["confidence"]["caps"])
        self.assertEqual(await DefaultDecision().decide(ctx), Decision.SAVE)

    async def test_unconfigured_ai_with_tmdb_confirmed_not_penalized_40_percent(self):
        raw = RawMessage(
            source="@channel",
            msg_id="tg-1",
            text="《沙丘》 2021 2160p\nmagnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            urls=["magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
        )
        ctx = PipelineContext(raw=raw, source_rule={"approval_mode": "auto"})
        parser = LLMParser()
        parser._client = None
        ctx.parsed = await parser.parse(ctx)
        ctx.parsed.media_type = "movie"  # 模拟 tmdb_enrich 回填媒体类型
        ctx.ns("tmdb").update(matched=True, tmdbid=438631, kind="movie", score=0.98)
        confidence.apply(ctx)

        self.assertFalse(confidence.is_fallback_penalized(ctx))
        self.assertGreaterEqual(ctx.parsed.confidence, 0.9)
        self.assertNotIn("parse_fallback", ctx.meta["confidence"]["caps"])


class TwoLevelSiteSearchAndDirectSubmitTests(unittest.IsolatedAsyncioTestCase):
    def test_yaml_two_level_parse_search_and_work_downloads(self):
        adapter = YamlSiteAdapter(TWO_LEVEL_SITE_SPEC)
        found = adapter.parse_search(SAMPLE_BT_SEARCH_HTML, "https://demo.bt.example")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["source"], "demo_bt")
        self.assertEqual(found[0]["id"], "3435306")
        self.assertEqual(found[0]["title"], "沙丘")
        self.assertIn("厄拉科斯", found[0]["overview"])

        from reelay.plugins.web_sources.models import FeedEntry

        work_entry = FeedEntry(
            site="demo_bt",
            entry_id="27428796",
            detail_url="https://demo.bt.example/detail/27428796.html",
            raw_title="大楼里只有谋杀",
        )
        work, _ = adapter.extract_work_downloads(work_entry, SAMPLE_BT_WORK_HTML, "https://demo.bt.example")
        self.assertEqual(work["title"], "大楼里只有谋杀")
        self.assertEqual(work["media_type"], "tv")
        self.assertEqual(work["seasons"], [6])
        self.assertEqual(work["resolutions"], ["2160p", "1080p"])
        # 无水印 + 高画质应排最前，水印版排最后
        self.assertEqual([it["item_id"] for it in work["items"]], ["1002", "1003", "1001"])
        self.assertFalse(work["items"][0]["has_watermark"])
        self.assertTrue(work["items"][-1]["has_watermark"])

    async def test_media_submit_two_level_yaml_direct_to_queued_skipping_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sdir = tmp_path / "sites"
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "demo_bt.yaml").write_text(TWO_LEVEL_SITE_YAML, encoding="utf-8")

            def _fake_fetch(url: str, **kwargs) -> str:
                if "/detail/" in url:
                    return SAMPLE_BT_WORK_HTML
                if "/tdown/" in url:
                    return SAMPLE_BT_TDOWN_HTML
                raise AssertionError(f"unexpected url: {url}")

            prev = paths.configured_data_dir()
            paths.use_data_dir(tmp_path)
            reload_yaml_adapters()
            try:
                with mock.patch("reelay.plugins.web_sources.http_client.fetch_html", side_effect=_fake_fetch):
                    svc = open_service(tmp_path)
                    try:
                        # 先拉一次作品页填充二层子项映射，再选中 1002 直存
                        work = await svc.media_resource("demo_bt", "27428796")
                        self.assertEqual(len(work["items"]), 3)
                        task = await svc.media_submit("demo_bt", "27428796", ["1002"])
                        self.assertEqual(task["state"], TaskState.QUEUED.value)
                        self.assertEqual(task["context"]["raw"]["source"], "demo_bt")
                        self.assertEqual(task["context"]["parsed"]["title"], "大楼里只有谋杀")
                        self.assertEqual(task["context"]["parsed"]["season"], 6)
                        self.assertEqual(task["context"]["parsed"]["episodes"], [1])
                    finally:
                        svc.store.close()
            finally:
                paths.use_data_dir(prev)
                reload_yaml_adapters()

    def test_legacy_structured_fallback_task_dynamically_cleared(self):
        ctx = PipelineContext(
            raw=RawMessage(source="ext_media", msg_id="old-1", text="《坏猴子》", extra={"structured_media": {"title": "坏猴子"}}),
            parsed=ParsedResource(
                is_media=True,
                media_type="tv",
                title="坏猴子",
                year=2024,
                season=2,
                episodes=[1, 2],
                confidence=0.4,
                magnet=[{"url": "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "name": "bm"}],
            ),
            meta={
                "parse": {"fallback": True, "category": "unavailable"},
                "tmdb": {"matched": True, "tmdbid": 130853},
                "confidence": {"score": 0.4, "caps": ["parse_fallback"]},
            },
        )
        score, caps, penalized, cat = confidence.effective(ctx)
        self.assertFalse(penalized)
        self.assertEqual(cat, "unavailable")
        self.assertEqual(score, 1.0)
        self.assertNotIn("parse_fallback", caps)

    async def test_tmdb_missing_falls_back_to_web_source_metadata(self):
        from reelay.plugins.tmdb_enrich import TmdbEnrich

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sdir = tmp_path / "sites"
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "demo_bt.yaml").write_text(TWO_LEVEL_SITE_YAML, encoding="utf-8")

            prev = paths.configured_data_dir()
            paths.use_data_dir(tmp_path)
            reload_yaml_adapters()
            try:
                with mock.patch(
                    "reelay.plugins.web_sources.http_client.fetch_html",
                    return_value=SAMPLE_BT_SEARCH_HTML,
                ):
                    svc = open_service(tmp_path)
                    try:
                        raw = RawMessage(
                            source="@channel",
                            msg_id="m-dune",
                            text="《沙丘》 2021",
                        )
                        ctx = PipelineContext(
                            raw=raw,
                            parsed=ParsedResource(
                                is_media=True,
                                media_type="movie",
                                title="沙丘",
                                year=2021,
                                magnet=[{"url": "magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "name": "d"}],
                            ),
                        )
                        hook = TmdbEnrich()
                        with svc.pipeline.scope(ctx):
                            await hook.run(ctx)
                        self.assertEqual(ctx.parsed.raw_fields.get("metadata_source"), "示例二层站")
                        self.assertIn("厄拉科斯", ctx.parsed.raw_fields.get("overview", ""))
                        self.assertEqual(
                            ctx.parsed.raw_fields.get("poster_path"),
                            "https://image.tmdb.org/t/p/w200/dune.jpg",
                        )
                    finally:
                        svc.store.close()
            finally:
                paths.use_data_dir(prev)
                reload_yaml_adapters()


if __name__ == "__main__":
    asyncio.run(unittest.main())
