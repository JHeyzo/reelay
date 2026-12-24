"""结构化来源解析（免 AI 降级）、未配置 AI 的置信度逻辑、BT影视站内搜索与免审直通 115 回归测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reelay.core import confidence
from reelay.core.contracts import Decision, PipelineContext, RawMessage, TaskState
from reelay.core.bootstrap import open_service
from reelay.plugins.web_sources.adapters.btbtla import BtbtlaAdapter
from reelay.providers.decision import DefaultDecision
from reelay.providers.parser import LLMParser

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
            source="yysub",
            msg_id="yysub-1",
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
                    "source_label": "YYSUB",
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


class BtbtlaSearchAndDirectSubmitTests(unittest.IsolatedAsyncioTestCase):
    def test_btbtla_parse_search_and_work_downloads(self):
        adapter = BtbtlaAdapter()
        found = adapter.parse_search(SAMPLE_BT_SEARCH_HTML, "https://www.btbtla.com")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["source"], "btbtla")
        self.assertEqual(found[0]["id"], "3435306")
        self.assertEqual(found[0]["title"], "沙丘")
        self.assertIn("厄拉科斯", found[0]["overview"])

        work = adapter.parse_work_downloads(SAMPLE_BT_WORK_HTML, "27428796", "https://www.btbtla.com")
        self.assertEqual(work["title"], "大楼里只有谋杀")
        self.assertEqual(work["media_type"], "tv")
        self.assertEqual(work["seasons"], [6])
        self.assertEqual(work["resolutions"], ["2160p", "1080p"])
        # 无水印 + 高画质应排最前，水印版排最后
        self.assertEqual([it["item_id"] for it in work["items"]], ["1002", "1003", "1001"])
        self.assertFalse(work["items"][0]["has_watermark"])
        self.assertTrue(work["items"][-1]["has_watermark"])

    async def test_media_submit_btbtla_direct_to_queued_skipping_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "reelay.plugins.web_sources.http_client.fetch_html",
                return_value=SAMPLE_BT_TDOWN_HTML,
            ):
                svc = open_service(Path(tmp))
                try:
                    task = await svc.media_submit("btbtla", "27428796", ["1002"])
                    self.assertEqual(task["state"], TaskState.QUEUED.value)
                    self.assertEqual(task["context"]["raw"]["source"], "btbtla")
                    self.assertEqual(task["context"]["parsed"]["title"], "大楼里只有谋杀")
                    self.assertEqual(task["context"]["parsed"]["season"], 6)
                    self.assertEqual(task["context"]["parsed"]["episodes"], [1])
                finally:
                    svc.store.close()

    def test_legacy_yysub_fallback_task_dynamically_cleared(self):
        from reelay.core.contracts import ParsedResource

        ctx = PipelineContext(
            raw=RawMessage(source="yysub", msg_id="old-1", text="《坏猴子》"),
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

    def test_yysub_s00_without_positive_episode_treated_as_movie(self):
        from reelay.core import yysub, yysub_poller

        res_list = yysub.YysubResourceList(rid="999", title="你能看到一切", category="电影")
        item = yysub.YysubItem(
            item_id="1",
            format="WEB-2160P",
            season=0,
            episode=None,
            name="You.Can.See.Everything.2026.2160p",
            size="6.95 GiB",
            has_magnet=True,
            has_ed2k=False,
        )
        sm = yysub_poller.build_structured_media(
            res_list,
            [(item, "magnet:?xt=urn:btih:1111111111111111111111111111111111111111")],
            season=0,
            year=2026,
            original_title="You Can See Everything",
            imdb_id="tt1234567",
            overview="站点自带剧情简介",
        )
        self.assertEqual(sm["media_type"], "movie")
        self.assertIsNone(sm["season"])
        self.assertEqual(sm["imdb_id"], "tt1234567")
        self.assertEqual(sm["overview"], "站点自带剧情简介")

    async def test_tmdb_missing_falls_back_to_btbtla_metadata(self):
        from reelay.plugins.tmdb_enrich import TmdbEnrich

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "reelay.plugins.web_sources.http_client.fetch_html",
                return_value=SAMPLE_BT_SEARCH_HTML,
            ):
                svc = open_service(Path(tmp))
                try:
                    raw = RawMessage(
                        source="@channel",
                        msg_id="m-dune",
                        text="《沙丘》 2021",
                    )
                    from reelay.core.contracts import ParsedResource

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
                    self.assertEqual(ctx.parsed.raw_fields.get("metadata_source"), "BT影视")
                    self.assertIn("厄拉科斯", ctx.parsed.raw_fields.get("overview", ""))
                    self.assertEqual(
                        ctx.parsed.raw_fields.get("poster_path"),
                        "https://image.tmdb.org/t/p/w200/dune.jpg",
                    )
                finally:
                    svc.store.close()


if __name__ == "__main__":
    asyncio.run(unittest.main())
