"""通用资源站 YAML 模板引擎（data/sites/*.yaml）单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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

    def test_directory_loader_isolates_bad_yaml_and_preserves_builtin_btbtla(self):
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

            # 验证通过 data_dir 合并内置 btbtla 与自定义 YAML 站点，且 settings 校验放行自定义站点
            prev = paths.configured_data_dir()
            try:
                paths.use_data_dir(data_dir)
                adapters = all_adapters()
                self.assertIn("btbtla", adapters)
                self.assertIn("good_feed", adapters)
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
                self.assertIn("btbtla", ws_sites)
                self.assertEqual(ws_sites["good_feed"]["base_url"], "https://mirror.good.example")
                self.assertEqual(ws_sites["good_feed"]["media_types"], ["tv"])
            finally:
                paths.use_data_dir(prev)


if __name__ == "__main__":
    unittest.main()
