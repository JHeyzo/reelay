"""YYSUB（www.yysub.cc）解析、配置、轮询器与服务层单元测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelay.core import secret_store, yysub, yysub_poller
from reelay.core.config import normalize_config
from reelay.core.contracts import RawMessage, TaskState
from reelay.core.pipeline import Pipeline
from reelay.core.registry import discover
from reelay.core.service import ManagementService
from reelay.core.store import Store

HOME_HTML = """
<h2>今日播出 <span>2026-12-23 周三</span><a href="/tv/schedule">更多</a></h2>
<div class="box list"><div class="today-list-wrap"><ul>
  <li><a href="/resource/43319" target="_blank"><strong>一杆入魂</strong> Stick S02E09</a></li>
  <li><a href="/resource/42920" target="_blank"><strong>坏猴子</strong> Bad Monkey S02E04</a></li>
</ul></div></div>
<h2>最後更新<a href="/resourcelist">更多</a></h2>
<ul>
  <li>
    <div class="img"><a href="/resource/42920"></a></div>
    <div class="t">
      <div class="m-tags"><label class="m-tag1">美剧</label></div>
      <a href="/resource/42920"><strong>坏猴子</strong></a>
    </div>
    <p>原名：<strong>Bad Monkey</strong></p>
  </li>
  <li>
    <div class="img"><a href="/resource/43974"></a></div>
    <div class="t">
      <div class="m-tags"><label class="m-tag1">电影</label></div>
      <a href="/resource/43974"><strong>以他人之名</strong></a>
    </div>
    <p>原名：<strong>En nombre de otro</strong></p>
  </li>
</ul>
"""

SCHEDULE_HTML = """
<table><tr>
  <td><dl><dt>22号</dt><dd><a href="/resource/43069">圣丹尼斯医院 <span>S03E07</span></a></dd></dl></td>
  <td class="ihbg cur"><dl><dt>23号</dt><dd><a href="/resource/43319">一杆入魂 <span>S02E09</span></a></dd></dl></td>
  <td><dl><dt>24号</dt><dd><a href="/resource/99999">明天剧集 <span>S01E01</span></a></dd></dl></td>
</tr></table>
"""

SEARCH_HTML = """
<div class="search-result"><ul>
  <li>
    <div class="clearfix search-item">
      <div class="fl-img">
        <a href="/resource/43319"><img src="https://ftp.yysub.cc/poster.webp"></a>
        <em>电视剧</em>
      </div>
      <div class="fl-info">
        <div class="t f14"><a href="/resource/43319"><strong class="list_title">《一杆入魂》(Stick)</strong>2025</a></div>
        <p>发布：<span class="f4 time">1748705530</span></p>
        <p>更新：<span class="f1 time">1798009255</span></p>
      </div>
    </div>
  </li>
</ul></div>
"""

DETAIL_HTML = """
<title>一杆入魂Stick(2025) | 第2季连载中 | YYeTs人人影视</title>
<div class="resource-tit"><h1>[ 美剧 ]《一杆入魂》</h1></div>
<li><span>原名：</span><strong>Stick</strong></li>
<li><span>首播：</span><strong>2025-06-04 周三</strong></li>
<li><a href="https://www.imdb.com/title/tt31710249/">IMDB</a></li>
"""

LIST_HTML = """
<div class="download-tab res-view-top">
  <div class="resource-tit">
    <h2><span class="tv">美剧</span>《一杆入魂》第2季连载中<a href="https://www.yysub.cc/resource/43319">返回详情介绍页</a></h2>
  </div>
</div>
<div class="media-tab clearfix"><a season="2" class="selected">第2季</a><a season="1">第1季</a></div>
<div class="media-box">
  <div class="media-list">
    <h2 class="it">WEB-1080P</h2>
    <ul>
      <li class="clearfix" format="WEB-1080P" season="2" episode="1">
        <div class="fl"><input type="checkbox">Stick S02E01 1080p WEB H264-CAKES<font class="f3">(2.20 GB)</font></div>
        <div class="fr"><a class="d_magnet" data-id="220237">磁力</a></div>
      </li>
      <li class="clearfix" format="WEB-1080P" season="2" episode="1">
        <div class="fl"><input type="checkbox">[内嵌中文字幕]Stick S02E01 1080p WEB H264-CAKES<font class="f3">(2.30 GB)</font></div>
        <div class="fr"><a class="d_magnet" data-id="220238">磁力</a></div>
      </li>
      <li class="clearfix" format="WEB-1080P" season="2" episode="2">
        <div class="fl"><input type="checkbox">Stick S02E02 1080p WEB H264-CAKES<font class="f3">(2.10 GB)</font></div>
        <div class="fr"><a class="d_magnet" data-id="220239">磁力</a></div>
      </li>
      <li class="clearfix" format="WEB-1080P" season="1" episode="1">
        <div class="fl"><input type="checkbox">Stick S01E01 1080p WEB<font class="f3">(2.00 GB)</font></div>
        <div class="fr"><a class="d_magnet" data-id="211472">磁力</a></div>
      </li>
    </ul>
  </div>
  <div class="media-list">
    <h2 class="it">WEB-2160P</h2>
    <ul>
      <li class="clearfix" format="WEB-2160P" season="2" episode="2">
        <div class="fl"><input type="checkbox">Stick S02E02 2160p ATVP WEB-DL HDR<font class="f3">(5.3 GiB)</font></div>
        <div class="fr"><a class="d_magnet" data-id="220396">磁力</a></div>
      </li>
    </ul>
  </div>
  <div class="media-list">
    <h2 class="it">WEB-720P</h2>
    <ul>
      <li class="clearfix" format="WEB-720P" season="2" episode="1">
        <div class="fl"><input type="checkbox">Stick S02E01 720p WEB<font class="f3">(800 MB)</font></div>
        <div class="fr"><a class="d_magnet" data-id="220500">磁力</a></div>
      </li>
    </ul>
  </div>
</div>
<div class="media-control"></div>
"""

RESTRICTED_LIST_HTML = """
<div class="download-tab res-view-top"><div class="resource-tit"><h2>《一杆入魂》</h2></div></div>
<div id="resource_view_tips"><p>貌似本片无资源，或者您的等级不够，请努力升级吧</p></div>
"""


class FakeYysubClient(yysub.YysubClient):
    """不发网络请求的假客户端，用于测试轮询器与服务层。"""

    def __init__(self, *, auth_ok: bool = True, cookie: str = "PHPSESSID=abc; GINFO=uid%3D12345") -> None:
        super().__init__(cookie=cookie)
        self.auth_ok = auth_ok
        self.link_calls: list[tuple[str, int]] = []

    def probe_auth(self) -> dict:
        if not self.auth_ok:
            raise yysub.YysubAuthError("YYSUB Cookie 已失效")
        return {"ok": True, "uid": "12345", "nickname": "Tester", "group_name": "至尊会员"}

    def fetch_home(self):
        return yysub.parse_home_updates(HOME_HTML)

    def fetch_schedule_today(self):
        return yysub.parse_schedule_today(SCHEDULE_HTML)

    def search(self, keyword: str):
        return yysub.parse_search_results(SEARCH_HTML) if "一杆入魂" in keyword or "stick" in keyword.lower() else []

    def fetch_detail(self, rid: str):
        return yysub.parse_resource_detail(DETAIL_HTML, rid)

    def fetch_list(self, rid: str):
        if rid == "43319":
            return yysub.parse_resource_list(LIST_HTML, rid)
        return yysub.YysubResourceList(rid=rid, title=f"剧集{rid}", items=[])

    def fetch_link(self, item_id: str, *, way: int = yysub.LINK_WAY_MAGNET, rid: str | None = None) -> str:
        self.link_calls.append((item_id, way))
        digest = f"{int(item_id):040x}"
        return f"magnet:?xt=urn:btih:{digest}"


class YysubParserTests(unittest.TestCase):
    def test_extract_rid_and_uid(self) -> None:
        self.assertEqual(yysub.extract_rid("43319"), "43319")
        self.assertEqual(yysub.extract_rid("https://www.yysub.cc/resource/43319"), "43319")
        self.assertEqual(yysub.extract_rid("https://www.yysub.cc/resource/list/43319"), "43319")
        self.assertIsNone(yysub.extract_rid("一杆入魂"))
        self.assertEqual(
            yysub.parse_uid_from_cookie("PHPSESSID=xyz; GINFO=uid%3D3723672%26nickname%3DTues; GKEY=abc"),
            "3723672",
        )
        self.assertIsNone(yysub.parse_uid_from_cookie("PHPSESSID=xyz"))

    def test_inject_magnet_dn(self) -> None:
        bare = "magnet:?xt=urn:btih:" + "a" * 40
        enriched = yysub.inject_magnet_dn(bare, "Stick S02E01 1080p.mkv")
        self.assertIn("&dn=Stick%20S02E01%201080p.mkv", enriched)
        # 已有 dn 时不重复添加
        self.assertEqual(yysub.inject_magnet_dn(enriched, "Other.mkv"), enriched)

    def test_parse_home_schedule_search_detail(self) -> None:
        home = yysub.parse_home_updates(HOME_HTML)
        self.assertEqual([h.rid for h in home], ["43319", "42920", "43974"])
        self.assertEqual(home[0].episode_hint, "S02E09")
        self.assertEqual(home[1].original_title, "Bad Monkey")
        self.assertEqual(home[2].category, "电影")

        sched = yysub.parse_schedule_today(SCHEDULE_HTML)
        self.assertEqual({s.rid for s in sched}, {"43069", "43319"})

        sr = yysub.parse_search_results(SEARCH_HTML)
        self.assertEqual(len(sr), 1)
        self.assertEqual(sr[0].rid, "43319")
        self.assertEqual(sr[0].title, "一杆入魂")
        self.assertEqual(sr[0].original_title, "Stick")
        self.assertEqual(sr[0].year, 2025)

        det = yysub.parse_resource_detail(DETAIL_HTML, "43319")
        self.assertEqual(det.imdb_id, "tt31710249")
        self.assertEqual(det.year, 2025)
        self.assertEqual(det.original_title, "Stick")

    def test_parse_list_and_preferred_selection(self) -> None:
        res = yysub.parse_resource_list(LIST_HTML, "43319")
        self.assertFalse(res.restricted)
        self.assertEqual(res.title, "一杆入魂")
        self.assertEqual(res.seasons, [2, 1])
        self.assertEqual(res.formats, ["WEB-1080P", "WEB-2160P", "WEB-720P"])
        self.assertEqual(len(res.items), 6)

        # 优先 2160P 再 1080P：E01 选 1080P 中字版（220238），E02 选 2160P（220396）
        picked = yysub.select_preferred_items(res.items, ["WEB-2160P", "WEB-1080P"], season=2)
        self.assertEqual([p.item_id for p in picked], ["220238", "220396"])

        restricted = yysub.parse_resource_list(RESTRICTED_LIST_HTML, "43319")
        self.assertTrue(restricted.restricted)
        self.assertEqual(restricted.items, [])

    def test_config_validation(self) -> None:
        cfg = normalize_config({})
        self.assertFalse(cfg["yysub"]["enabled"])
        self.assertEqual(cfg["yysub"]["poll_interval_min"], 30)
        self.assertEqual(cfg["yysub"]["base_url"], "https://www.yysub.cc")

        with self.assertRaises(ValueError):
            normalize_config({"yysub": {"poll_interval_min": 1}})
        with self.assertRaises(ValueError):
            normalize_config({"yysub": {"base_url": "ftp://yysub.cc"}})
        with self.assertRaises(ValueError):
            normalize_config({"yysub": {"source_name": "   "}})


class YysubPollerAndServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.yaml"
        self.cfg = normalize_config({
            "save_dirs": {"剧集": "10", "默认": "0"},
            "providers": {"source": "dryrun", "notify": ["console"]},
            "defaults": {"parser": "regex", "storage": "dryrun", "save_to": "剧集"},
            "yysub": {
                "enabled": True,
                "preferred_formats": ["WEB-2160P", "WEB-1080P"],
                "watch_home": True,
                "watch_subscriptions": True,
            },
        })
        self.reg = discover()
        from reelay.providers import dryrun
        dryrun.install(self.reg)
        self.store = Store(Path(self.tmp.name) / "reelay.db")
        self.pipeline = Pipeline(self.reg, self.store, self.cfg)
        self.service = ManagementService(self.store, self.pipeline, config_path=self.cfg_path)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_poll_once_emits_preferred_and_dedups(self) -> None:
        emitted: list[RawMessage] = []

        async def emit(raw: RawMessage) -> None:
            emitted.append(raw)

        client = FakeYysubClient()
        res1 = asyncio.run(yysub_poller.poll_once(self.pipeline, emit, client=client, pace_sec=0))
        self.assertEqual(res1["status"], "ok")
        self.assertEqual(res1["emitted"], 1)
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0].source, "yysub")
        self.assertEqual(emitted[0].extra["yysub_item_ids"], ["220238", "220396"])
        # 磁力自动补齐了 dn=
        self.assertTrue(all("&dn=" in u for u in emitted[0].urls))

        # 第二次轮询应幂等去重，不再重复推送
        res2 = asyncio.run(yysub_poller.poll_once(self.pipeline, emit, client=client, pace_sec=0))
        self.assertEqual(res2["status"], "ok")
        self.assertEqual(res2["emitted"], 0)
        self.assertEqual(len(emitted), 1)

    def test_poll_once_auth_failure_raises_alert(self) -> None:
        async def emit(_raw: RawMessage) -> None:
            pass

        bad_client = FakeYysubClient(auth_ok=False)
        res = asyncio.run(yysub_poller.poll_once(self.pipeline, emit, client=bad_client, pace_sec=0))
        self.assertEqual(res["status"], "auth_failed")
        health = self.store.health_status().get("yysub") or {}
        self.assertEqual(health.get("status"), "auth_failed")

    def test_service_search_and_submit_enters_pending_approval(self) -> None:
        fake = FakeYysubClient()
        with secret_store.override(yysub_cookie="PHPSESSID=abc; GINFO=uid%3D12345"):
            with patch.object(self.service, "_yysub_client", return_value=fake):
                sr = asyncio.run(self.service.yysub_search("Stick"))
                self.assertEqual(len(sr["items"]), 1)
                self.assertEqual(sr["items"][0]["rid"], "43319")

                # 直接粘贴 URL 也能搜出对应作品
                by_url = asyncio.run(self.service.yysub_search("https://www.yysub.cc/resource/43319"))
                self.assertEqual(by_url["items"][0]["rid"], "43319")

                task = asyncio.run(self.service.yysub_submit("43319", ["220238", "220396"], save_dir_alias="剧集"))
                self.assertEqual(task["state"], TaskState.PENDING_APPROVAL.value)
                self.assertEqual(len(task["context"]["parsed"]["magnet"]), 2)
                # 已同步记入 seen_items，防止后台重复推
                seen = self.store.state_get("yysub", "seen_items", [])
                self.assertIn("220238", seen)
                self.assertIn("220396", seen)

    def test_poll_once_blocks_concurrent_reentry_via_lease(self) -> None:
        import time

        async def emit(raw: RawMessage) -> None:
            pass

        self.store.state_set(yysub_poller.STATE_PLUGIN, "poll_inflight", time.time())
        try:
            res = asyncio.run(yysub_poller.poll_once(self.pipeline, emit, client=FakeYysubClient(), pace_sec=0))
            self.assertEqual(res["status"], "busy")
        finally:
            self.store.state_delete(yysub_poller.STATE_PLUGIN, "poll_inflight")


class YysubWebApiTests(unittest.TestCase):
    def test_yysub_http_routes_end_to_end(self) -> None:
        from fastapi.testclient import TestClient
        from reelay.web.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(data_dir=Path(tmp))
            with TestClient(
                app,
                base_url="http://127.0.0.1:28080",
                client=("127.0.0.1", 50000),
                headers={"Origin": "http://127.0.0.1:28080"},
            ) as client:
                service = app.state.service
                fake = FakeYysubClient()
                with secret_store.override(yysub_cookie="PHPSESSID=abc; GINFO=uid%3D12345"):
                    with patch.object(service, "_yysub_client", return_value=fake):
                        st = client.get("/api/yysub/status")
                        self.assertEqual(st.status_code, 200, st.text)
                        self.assertTrue(st.json()["cookie_set"])

                        probe = client.post("/api/yysub/test", json={})
                        self.assertEqual(probe.status_code, 200, probe.text)
                        self.assertEqual(probe.json()["uid"], "12345")

                        sr = client.get("/api/yysub/search", params={"q": "Stick"})
                        self.assertEqual(sr.status_code, 200, sr.text)
                        self.assertEqual(sr.json()["items"][0]["rid"], "43319")

                        res = client.get("/api/yysub/resource/43319")
                        self.assertEqual(res.status_code, 200, res.text)
                        self.assertEqual(res.json()["seasons"], [2, 1])

                        sub = client.post(
                            "/api/yysub/submit",
                            json={"rid": "43319", "item_ids": ["220238"], "season": 2},
                        )
                        self.assertEqual(sub.status_code, 200, sub.text)
                        self.assertEqual(sub.json()["state"], TaskState.PENDING_APPROVAL.value)


if __name__ == "__main__":
    unittest.main()
