"""网页资源源重构、源包导入器、网络层加固、风控时区与百集解析回归测试。"""
from __future__ import annotations

import asyncio
import io
import ssl
import tempfile
import time
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from reelay.core import config as config_mod, http_fetch, parse_rules, paths, secret_store, source_importer
from reelay.core.bootstrap import open_service
from reelay.core.registry import discover
from reelay.plugins.web_sources import WebSourcesPlugin, http_client
from reelay.plugins.web_sources.adapters import YamlSiteAdapter, all_adapters, reload_yaml_adapters


class HttpClientHardeningTests(unittest.TestCase):
    def test_ssl_context_enables_ignore_unexpected_eof_when_available(self):
        ctx = http_client.build_ssl_context()
        ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
        if ignore_eof:
            self.assertTrue(bool(ctx.options & ignore_eof))

    def test_fetch_bytes_retries_transient_ssl_eof_and_succeeds(self):
        attempts = {"n": 0}

        def _fake_once(url, **kwargs):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise ssl.SSLEOFError("EOF occurred in violation of protocol (_ssl.c:2406)")
            return b"ok-body", "utf-8"

        with (
            mock.patch.object(http_fetch, "_fetch_once", side_effect=_fake_once),
            mock.patch.object(http_fetch.time, "sleep"),
        ):
            data, charset = http_client.fetch_bytes("https://example.com/feed", retries=2)
        self.assertEqual(data, b"ok-body")
        self.assertEqual(charset, "utf-8")
        self.assertEqual(attempts["n"], 3)

    def test_fetch_bytes_does_not_retry_http_404(self):
        attempts = {"n": 0}

        def _fake_once(url, **kwargs):
            attempts["n"] += 1
            raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=None)  # type: ignore[arg-type]

        with (
            mock.patch.object(http_fetch, "_fetch_once", side_effect=_fake_once),
            mock.patch.object(http_fetch.time, "sleep"),
            self.assertRaises(urllib.error.HTTPError),
        ):
            http_client.fetch_bytes("https://example.com/missing", retries=2)
        self.assertEqual(attempts["n"], 1)

    def test_format_fetch_error_produces_actionable_chinese_messages(self):
        eof = ssl.SSLEOFError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol")
        self.assertIn("经代理 TLS 握手被中断", http_client.format_fetch_error(eof, used_proxy=True))
        self.assertIn("直连 TLS 连接被中断", http_client.format_fetch_error(eof, used_proxy=False))

        rst = ConnectionResetError(104, "Connection reset by peer")
        self.assertIn("切换代理节点", http_client.format_fetch_error(rst, used_proxy=True))
        self.assertIn("开启代理", http_client.format_fetch_error(rst, used_proxy=False))

        err403 = urllib.error.HTTPError("https://a.test", 403, "Forbidden", hdrs=None, fp=None)  # type: ignore[arg-type]
        self.assertIn("HTTP 403", http_client.format_fetch_error(err403))


class WebSourcesPerSiteControlsAndDryRunTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._data_dir = Path(self._tmp.name)
        sdir = self._data_dir / "sites"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "site_a.yaml").write_text(
            "id: site_a\n"
            "label: 仅搜不抓站\n"
            "base_url: https://a.example\n"
            "mode: rss\n"
            "default_enabled: true\n"
            "default_poll_enabled: false\n"
            "default_search_enabled: true\n"
            "proxy_mode: proxy\n"
            "listing:\n"
            "  path: /rss.xml\n"
            "search:\n"
            "  path: /rss.xml?q={query}\n"
            "  mode: rss\n",
            encoding="utf-8",
        )
        (sdir / "site_b.yaml").write_text(
            "id: site_b\n"
            "label: 直连轮询站\n"
            "base_url: https://b.example\n"
            "mode: rss\n"
            "default_enabled: true\n"
            "default_poll_enabled: true\n"
            "default_search_enabled: false\n"
            "proxy_mode: direct\n"
            "listing:\n"
            "  path: /rss.xml\n"
            "search:\n"
            "  path: /rss.xml?q={query}\n"
            "  mode: rss\n",
            encoding="utf-8",
        )
        self._prev = paths.configured_data_dir()
        paths.use_data_dir(self._data_dir)
        reload_yaml_adapters()

    def tearDown(self) -> None:
        paths.use_data_dir(self._prev)
        reload_yaml_adapters()
        self._tmp.cleanup()

    async def test_poll_vs_search_and_proxy_mode_and_dry_run_test_site(self):
        rss_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            "<item><title>Demo.Show.S01E01.2160p.WEB-DL</title>"
            "<link>https://a.example/item/1</link><guid>10001</guid>"
            '<enclosure url="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567" />'
            "</item></channel></rss>"
        )
        svc = open_service(self._data_dir)
        try:
            svc.pipeline.cfg["plugins"]["web_sources"]["enabled"] = True
            svc.pipeline.cfg["plugins"]["web_sources"]["use_proxy"] = False
            plugin: WebSourcesPlugin = next(
                obj for obj in svc.pipeline.reg.instances() if getattr(obj, "name", None) == "web_sources"
            )
            seen_calls: list[tuple[str, bool]] = []

            def _fake_fetch(url: str, *, use_proxy: bool = False, **kwargs) -> str:
                seen_calls.append((url, bool(use_proxy)))
                return rss_xml

            plugin._fetcher = _fake_fetch

            with svc.pipeline.scope():
                # 1) site_summary 精准反映 2 站、1 轮询、1 搜索
                summary = plugin.site_summary()
                self.assertEqual(summary["total"], 2)
                self.assertEqual(summary["enabled"], 2)
                self.assertEqual(summary["poll_enabled"], 1)
                self.assertEqual(summary["search_enabled"], 1)

                # 2) test_site Dry-Run：验证 site_a 使用 proxy_mode=proxy，且不写水位线、不创建任务
                tested = await plugin.test_site({"site_id": "site_a", "query": "Demo"})
                self.assertTrue(tested["ok"])
                self.assertTrue(tested["used_proxy"])
                self.assertEqual(tested["listing_count"], 1)
                self.assertEqual(tested["search"]["count"], 1)
                self.assertEqual(svc.store.list_tasks(), [])
                self.assertIsNone(plugin.status({})["sites"][0]["watermark_id"])

                # 3) fetch_now 仅轮询 poll_enabled=True 的 site_b（且直连 use_proxy=False），跳过 site_a
                seen_calls.clear()
                res = await plugin.fetch_now({})
                self.assertTrue(res["ok"])
                self.assertEqual(len(seen_calls), 1)
                self.assertTrue(seen_calls[0][0].startswith("https://b.example"))
                self.assertFalse(seen_calls[0][1])

                # 4) list_searchable_sites 中 site_a enabled=True、site_b enabled=False（search_enabled=False）
                searchable = {s["id"]: s for s in plugin.list_searchable_sites()}
                self.assertTrue(searchable["site_a"]["enabled"])
                self.assertFalse(searchable["site_b"]["enabled"])
        finally:
            svc.store.close()


class SourceImporterTests(unittest.TestCase):
    def test_resolve_download_url_github_and_raw_variants(self):
        self.assertEqual(
            source_importer.resolve_download_url("https://github.com/octo/my-sources"),
            ("https://api.github.com/repos/octo/my-sources/zipball", "zip"),
        )
        self.assertEqual(
            source_importer.resolve_download_url("https://github.com/octo/my-sources/tree/dev"),
            ("https://api.github.com/repos/octo/my-sources/zipball/dev", "zip"),
        )
        self.assertEqual(
            source_importer.resolve_download_url("https://github.com/octo/my-sources/blob/main/sites/foo.yaml"),
            ("https://raw.githubusercontent.com/octo/my-sources/main/sites/foo.yaml", "yaml"),
        )
        with self.assertRaises(ValueError):
            source_importer.resolve_download_url("ftp://bad.example/file.zip")

    def test_import_zip_bundle_loads_sites_and_external_plugin_and_blocks_zip_slip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "repo-main/sites/demo_rss.yaml",
                "id: demo_rss\nlabel: 导入测试站\nbase_url: https://rss.example\nmode: rss\nlisting:\n  path: /rss.xml\n",
            )
            zf.writestr(
                "repo-main/plugins/demo_ext/__init__.py",
                "from reelay.core.registry import register\n"
                "@register(kind='event', event='on_daily')\n"
                "class DemoExtPlugin:\n"
                "    name = 'demo_ext'\n"
                "    label = '导入外部插件'\n"
                "    ui_category = 'media_source'\n"
                "    ui_secrets = [{'key': 'demo_ext_cookie', 'label': 'Demo Cookie'}]\n"
                "    provides = {'list_media_sources': 'list_sources'}\n"
                "    def list_sources(self):\n"
                "        return [{'id': 'demo_ext', 'label': '导入外部插件', 'enabled': True}]\n",
            )
            # 恶意路径穿越条目应被静默跳过，不会写到数据目录外
            zf.writestr("../../evil.txt", "nope")
        zip_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            prev = paths.configured_data_dir()
            paths.use_data_dir(tmp_path)
            reload_yaml_adapters()
            try:
                reg = discover()
                res = source_importer.import_bytes("bundle.zip", zip_bytes, registry=reg)
                self.assertTrue(res["ok"])
                self.assertEqual([s["site_id"] for s in res["sites_imported"]], ["demo_rss"])
                self.assertEqual([p["name"] for p in res["plugins_imported"]], ["demo_ext"])
                self.assertIn("demo_rss", all_adapters())
                self.assertTrue(any(getattr(o, "name", None) == "demo_ext" for o in reg.instances()))
                self.assertIn("demo_ext_cookie", secret_store.all_names())
                self.assertFalse((tmp_path.parent / "evil.txt").exists())

                # catalog 暴露 external=True 与 category="media_source"
                cat = reg.catalog({})
                ext_meta = next(e for e in cat["events"] if e["name"] == "demo_ext")
                self.assertTrue(ext_meta["external"])
                self.assertEqual(ext_meta["category"], "media_source")

                # 删除外部插件后立即从注册表与磁盘移除
                removed = source_importer.delete_external_plugin("demo_ext", registry=reg)
                self.assertTrue(removed["removed"])
                self.assertFalse(any(getattr(o, "name", None) == "demo_ext" for o in reg.instances()))
            finally:
                paths.use_data_dir(prev)
                reload_yaml_adapters()


class LegacyConfigEpisodeParseAndCooldownTimezoneTests(unittest.TestCase):
    def test_legacy_top_level_yysub_config_is_silently_ignored(self):
        cfg = config_mod.normalize_config({
            "yysub": {"enabled": True, "base_url": "https://legacy.example", "poll_minutes": 15},
        })
        self.assertNotIn("yysub", cfg)

    def test_episode_range_supports_three_digit_and_rejects_resolution_or_audio(self):
        # 百集范围 E001-100 应完整展开 1..100
        eps = parse_rules._generic_episodes("Detective Conan E001-100 1080p WEB-DL")
        self.assertEqual(len(eps), 100)
        self.assertEqual(eps[0], 1)
        self.assertEqual(eps[-1], 100)

        # S01E01-05 正常展开 1..5
        self.assertEqual(parse_rules._generic_episodes("Show.S01E01-05.2160p"), [1, 2, 3, 4, 5])

        # E01-1080p / E01-4K / S01E01-5.1 不能把分辨率/声道误当集数终点
        self.assertEqual(parse_rules._generic_episodes("Show.E01-1080p.WEB-DL"), [1])
        self.assertEqual(parse_rules._generic_episodes("Show.E01-4K.HDR"), [1])
        self.assertEqual(parse_rules._generic_episodes("Show.S01E01-5.1.AAC"), [1])

    def test_cooldown_alert_attaches_unix_until_without_hardcoded_utc_clock(self):
        from reelay.core import cooldown

        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                until_ts = time.time() + 600
                storage = svc.pipeline.reg.get_provider("storage", "p115")
                svc.store.state_set(
                    *cooldown.state_key(storage),
                    {"until": until_ts, "reason": "请求过于频繁，请稍后重试"},
                )
                svc.store.raise_alert("p115_cooldown", "115 触发风控冷却中（请求过于频繁，请稍后重试）", ["console"])
                ov = svc.dashboard()
                cooldown_alerts = [a for a in ov["alerts"] if "cooldown" in str(a.get("key") or "")]
                self.assertEqual(len(cooldown_alerts), 1)
                alert = cooldown_alerts[0]
                self.assertAlmostEqual(alert["until"], until_ts, delta=1.0)
                # 文本不再硬编码服务端 UTC HH:MM，交给前端按浏览器本地时区渲染
                self.assertNotIn("暂停到", alert["text"])
            finally:
                svc.store.close()


class SitePersistenceErrorCleanupAndNeedManualCorrectTests(unittest.TestCase):
    def test_tls_handshake_eof_is_retryable_and_formatted(self):
        exc = ssl.SSLEOFError("TLS/SSL connection has been closed (EOF) (_ssl.c:1011)")
        self.assertTrue(http_fetch._is_retryable(exc))
        msg_proxy = http_fetch.format_fetch_error(exc, used_proxy=True)
        self.assertIn("经代理 TLS 握手被中断", msg_proxy)
        self.assertIn("强制直连", msg_proxy)
        msg_direct = http_fetch.format_fetch_error(exc, used_proxy=False)
        self.assertIn("直连 TLS 连接被中断", msg_direct)

    def test_forum_navbar_both_movie_and_tv_does_not_force_movie_to_tv(self):
        spec = {
            "id": "demo_forum",
            "label": "论坛示例",
            "base_url": "https://forum.example.org",
            "mode": "html",
            "listing": {
                "path": "/",
                "link_pattern": r'<a href="(?P<url>/t/(?P<id>\d+)\.htm)">(?P<title>[^<]+)</a>',
            },
            "detail": {
                "title_pattern": r"<h4>(.*?)</h4>",
                "media_type_movie_pattern": r"\[最新电影\]|\[高清电影\]",
                "media_type_tv_pattern": r"\[电视剧集\]|\[高清剧集\]|全\d+集",
            },
        }
        adapter = YamlSiteAdapter(spec)
        # 论坛顶部导航同时含「[最新电影]」与「[电视剧集]」，帖子本身是无季集号的电影
        html = (
            "<nav><a href='/1'>[最新电影]</a><a href='/2'>[电视剧集]</a></nav>"
            "<h4>My.Sassy.Girl.2001.2160p.UHD.BluRay</h4>"
            "<a href='magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567'>下载</a>"
        )
        from reelay.plugins.web_sources.models import FeedEntry

        entry = FeedEntry(
            site="demo_forum",
            entry_id="101",
            raw_title="My.Sassy.Girl.2001.2160p.UHD.BluRay",
            detail_url="https://forum.example.org/t/101.htm",
        )
        resolved = adapter.resolve_entry(entry, "https://forum.example.org", lambda _u: html)
        self.assertIsNotNone(resolved)
        # 不再被导航栏里的 [电视剧集] 误判为 tv
        self.assertIsNone(resolved.media_type)

    def test_status_hides_stale_poll_error_when_poll_disabled_and_test_clears_error(self):
        from reelay.plugins.web_sources import WebSourcesPlugin

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            prev = paths.configured_data_dir()
            paths.use_data_dir(data)
            svc = open_service(data)
            try:
                (data / "sites").mkdir(parents=True, exist_ok=True)
                (data / "sites" / "demo_err.yaml").write_text(
                    "id: demo_err\nlabel: 测试站\nbase_url: https://err.example\nmode: rss\n"
                    "default_poll_enabled: false\nlisting:\n  path: /rss.xml\n",
                    encoding="utf-8",
                )
                reload_yaml_adapters()
                plugin = WebSourcesPlugin()
                svc.store.state_set("web_sources", "site:demo_err", {
                    "last_error": "旧的轮询报错",
                    "consecutive_errors": 3,
                })
                with svc.pipeline.scope():
                    # poll_enabled=False 时 status() 不应展示历史轮询红框
                    st = plugin.status({})
                    site = next(s for s in st["sites"] if s["site_id"] == "demo_err")
                    self.assertEqual(site["last_error"], "")
                    self.assertEqual(site["consecutive_errors"], 0)

                    # Dry-Run 测通后应把库里的 last_error 清空
                    rss = (
                        "<rss><channel><item><guid>1</guid><title>Test.2024.1080p</title>"
                        "<link>magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567</link>"
                        "</item></channel></rss>"
                    )
                    plugin._fetcher = lambda *a, **k: rss
                    res = asyncio.run(plugin.test_site({"site_id": "demo_err", "proxy_mode": "direct"}))
                    self.assertTrue(res["ok"])
                    saved_state = svc.store.state_get("web_sources", "site:demo_err") or {}
                    self.assertEqual(saved_state.get("last_error"), "")
                    self.assertEqual(saved_state.get("consecutive_errors"), 0)
            finally:
                svc.store.close()
                paths.use_data_dir(prev)
                reload_yaml_adapters()

    def test_web_save_yaml_template_atomically_persists_proxy_mode(self):
        from fastapi.testclient import TestClient
        from reelay.web.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            prev = paths.configured_data_dir()
            paths.use_data_dir(data)
            try:
                app = create_app(data_dir=data)
                app.user_middleware = [
                    m for m in app.user_middleware if getattr(m.cls, "__name__", "") != "Guard"
                ]
                client = TestClient(app)
                yaml_text = (
                    "id: demo_direct\nlabel: 直连站\nbase_url: https://direct.example\nmode: rss\n"
                    "proxy_mode: proxy\nlisting:\n  path: /rss.xml\n"
                )
                r = client.post(
                    "/api/extensions/web_sources/actions/save_yaml_template",
                    json={
                        "content": yaml_text,
                        "site_settings": {
                            "enabled": True,
                            "poll_enabled": False,
                            "search_enabled": True,
                            "proxy_mode": "direct",
                            "media_types": ["movie"],
                            "base_url": "https://direct.example",
                        },
                    },
                )
                self.assertEqual(r.status_code, 200, r.text)
                cfg = config_mod.load_config(data / paths.CONFIG_NAME)
                saved = cfg["plugins"]["web_sources"]["sites"]["demo_direct"]
                self.assertEqual(saved["proxy_mode"], "direct")
                self.assertFalse(saved["poll_enabled"])
                self.assertTrue(saved["search_enabled"])
            finally:
                paths.use_data_dir(prev)
                reload_yaml_adapters()

    def test_need_manual_staged_task_allows_metadata_correction_to_movie(self):
        from reelay.core import messages
        from reelay.core.contracts import ParsedResource, PipelineContext, RawMessage, TaskState
        from reelay.core.service.base import ConflictError

        with tempfile.TemporaryDirectory() as tmp:
            svc = open_service(Path(tmp))
            try:
                ctx = PipelineContext(
                    task_id="staged-wrong-tv-1",
                    raw=RawMessage(source="bt1lou", msg_id="m1", text="My.Sassy.Girl.2001.2160p"),
                    state=TaskState.NEED_MANUAL,
                    parsed=ParsedResource(
                        is_media=True,
                        media_type="tv",
                        title="冰点2001",
                        year=2001,
                        season=1,
                        episodes=[1],
                    ),
                    save_dir_alias="剧集",
                    save_dir_cid="1002",
                    meta={
                        "storage": {
                            "phase": "receiving",
                            "manifest": {"staging_cid": 999, "to_cid": 1002},
                            "manual_selection_needed": True,
                            "selection_hints": {"keep_files": ["old.mkv"]},
                        },
                    },
                )
                svc.store.save_task(ctx)
                self.assertTrue(messages.correctable(ctx))
                self.assertIn("correct", svc.get_task(ctx.task_id)["actions"])

                # 禁止修改分享码
                with self.assertRaises(ConflictError):
                    svc.patch_parsed(ctx.task_id, {"share_code": "hacked"})

                # 允许将误判的剧集修正为电影，并自动清除残留季/集号与旧筛选提示
                updated = svc.patch_parsed(ctx.task_id, {
                    "title": "我的野蛮女友",
                    "media_type": "movie",
                    "year": 2001,
                })
                parsed = updated["context"]["parsed"]
                self.assertEqual(parsed["title"], "我的野蛮女友")
                self.assertEqual(parsed["media_type"], "movie")
                self.assertIsNone(parsed["season"])
                self.assertEqual(parsed["episodes"], [])
                self.assertNotIn("selection_hints", updated["context"]["meta"]["storage"])
                self.assertIsNone(updated["context"]["save_dir_alias"])
            finally:
                svc.store.close()


if __name__ == "__main__":
    unittest.main()
