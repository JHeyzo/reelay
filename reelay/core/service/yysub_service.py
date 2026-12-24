"""YYSUB（www.yysub.cc）业务服务：测试登录态、搜剧、拉取剧集列表、换链入库与手动触发巡检。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from .. import secret_store, yysub_poller
from ..contracts import PipelineContext, RawMessage
from ..yysub import (
    DEFAULT_BASE_URL,
    YysubAuthError,
    YysubBlockedError,
    YysubClient,
    YysubError,
    extract_rid,
)
from .base import ServiceBase


class YysubMixin(ServiceBase):
    """YYSUB 交互与管理接口。"""

    def _yysub_cfg(self) -> dict[str, Any]:
        self.pipeline.reload_config()
        return dict(self.pipeline.cfg.get("yysub") or {})

    def _yysub_client(
        self,
        *,
        cookie: str | None = None,
        base_url: str | None = None,
        use_proxy: bool | None = None,
    ) -> YysubClient:
        cfg = self._yysub_cfg()
        effective_base = (base_url if base_url is not None else cfg.get("base_url")) or DEFAULT_BASE_URL
        saved_base = (cfg.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
        clean_base = str(effective_base).strip().rstrip("/") or DEFAULT_BASE_URL
        # 若表单临时改了地址，不把旧地址保存的 Cookie 发过去
        if cookie is not None and cookie.strip():
            effective_cookie = cookie.strip()
        elif clean_base == saved_base:
            effective_cookie = secret_store.get("yysub_cookie") or ""
        else:
            effective_cookie = ""
        effective_proxy = bool(cfg.get("use_proxy", False)) if use_proxy is None else bool(use_proxy)
        return YysubClient(base_url=clean_base, cookie=effective_cookie, use_proxy=effective_proxy)

    def yysub_status(self) -> dict[str, Any]:
        cfg = self._yysub_cfg()
        health = self.store.health_status().get("yysub") or {}
        sub_map = self.store.state_get(yysub_poller.STATE_PLUGIN, "sub_rid_map", {}) or {}
        seen = self.store.state_get(yysub_poller.STATE_PLUGIN, "seen_items", []) or []
        return {
            "enabled": bool(cfg.get("enabled")),
            "cookie_set": bool(secret_store.get("yysub_cookie")),
            "config": cfg,
            "health": health,
            "mapped_subscriptions": sum(1 for item in sub_map.values() if isinstance(item, dict) and item.get("rid")),
            "seen_count": len(seen),
        }

    async def yysub_test(
        self,
        *,
        cookie: str | None = None,
        base_url: str | None = None,
        use_proxy: bool | None = None,
    ) -> dict[str, Any]:
        client = self._yysub_client(cookie=cookie, base_url=base_url, use_proxy=use_proxy)
        try:
            info = await asyncio.to_thread(client.probe_auth)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None
        return info

    async def yysub_search(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"items": []}
        client = self._yysub_client()
        rid = extract_rid(q)
        try:
            if rid:
                detail = await asyncio.to_thread(client.fetch_detail, rid)
                return {"items": [{
                    "rid": detail.rid,
                    "title": detail.title,
                    "original_title": detail.original_title,
                    "year": detail.year,
                    "category": detail.category,
                    "poster": "",
                    "episode_hint": "",
                    "published_at": None,
                    "updated_at": None,
                }]}
            items = await asyncio.to_thread(client.search, q)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None
        return {"items": [item.to_dict() for item in items]}

    async def yysub_resource(self, rid: str) -> dict[str, Any]:
        clean = extract_rid(rid)
        if not clean:
            raise ValueError("无效的 YYSUB 资源编号或链接")
        client = self._yysub_client()
        try:
            res_list = await asyncio.to_thread(client.fetch_list, clean)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None
        detail_dict: dict[str, Any] = {}
        try:
            detail = await asyncio.to_thread(client.fetch_detail, clean)
            detail_dict = detail.to_dict()
        except Exception:  # noqa: BLE001 - 详情元数据补全失败不影响返回下载列表
            pass
        return {**res_list.to_dict(), "detail": detail_dict}

    async def yysub_submit(
        self,
        rid: str,
        item_ids: list[str],
        *,
        save_dir_alias: str | None = None,
        season: int | None = None,
    ) -> dict[str, Any]:
        clean_rid = extract_rid(rid)
        if not clean_rid:
            raise ValueError("无效的 YYSUB 资源编号")
        wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))
        if not wanted:
            raise ValueError("请至少选择一条资源")
        if len(wanted) > 60:
            raise ValueError("单次最多提交 60 条资源，请按季或按清晰度分批提交")

        client = self._yysub_client()
        try:
            res_list = await asyncio.to_thread(client.fetch_list, clean_rid)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None

        by_id = {item.item_id: item for item in res_list.items}
        selected = [by_id[iid] for iid in wanted if iid in by_id]
        if not selected:
            raise ValueError("选中的条目已不存在，请刷新资源列表后重试")

        resolved = []
        for idx, item in enumerate(selected):
            if idx > 0:
                await asyncio.sleep(0.4)
            try:
                link = await asyncio.to_thread(yysub_poller._resolve_item_link, client, item, clean_rid)
            except (YysubAuthError, YysubBlockedError, YysubError) as exc:
                raise ValueError(str(exc)) from None
            if link:
                resolved.append((item, link))
        if not resolved:
            raise ValueError("未能获取到任何有效的磁力或电驴链接")

        detail_orig = ""
        detail_year: int | None = None
        try:
            detail = await asyncio.to_thread(client.fetch_detail, clean_rid)
            detail_orig, detail_year = detail.original_title, detail.year
        except Exception:  # noqa: BLE001
            pass

        inferred_seasons = {item.season for item, _ in resolved if item.season is not None}
        effective_season = season if season is not None else (
            next(iter(inferred_seasons)) if len(inferred_seasons) == 1 else None
        )
        text, urls = yysub_poller.build_resource_message(
            res_list,
            resolved,
            season=effective_season,
            original_title=detail_orig,
            year=detail_year,
            base_url=client.base_url,
        )
        structured_media = yysub_poller.build_structured_media(
            res_list,
            resolved,
            season=effective_season,
            year=detail_year,
        )
        task = await self.submit_message(
            text,
            urls=urls,
            save_dir_alias=save_dir_alias,
            source="yysub",
            extra={
                "yysub_rid": clean_rid,
                "yysub_item_ids": [item.item_id for item, _ in resolved],
                "structured_media": structured_media,
            },
            auto_approve=True,
        )

        # 记入已见条目，避免后台巡检重复投递同一批集数
        seen = list(self.store.state_get(yysub_poller.STATE_PLUGIN, "seen_items", []) or [])
        seen_set = set(seen)
        for item, _ in resolved:
            if item.item_id not in seen_set:
                seen.append(item.item_id)
                seen_set.add(item.item_id)
        if len(seen) > yysub_poller.MAX_SEEN_ITEMS:
            seen = seen[-yysub_poller.MAX_SEEN_ITEMS:]
        self.store.state_set(yysub_poller.STATE_PLUGIN, "seen_items", seen)
        return task

    async def yysub_poll_now(self) -> dict[str, Any]:
        """立即执行一轮巡检：发现的新资源写入 RECEIVED 队列，由 Worker 立即识别与转存。"""
        async def emit(raw: RawMessage) -> None:
            await self.pipeline.accept(PipelineContext(raw=raw))

        result = await yysub_poller.poll_once(self.pipeline, emit, pace_sec=0.8, force=True)
        if result.get("status") in ("busy", "not_configured", "auth_failed", "blocked", "error"):
            raise ValueError(str(result.get("error") or "YYSUB 巡检失败"))
        self.store.state_set(yysub_poller.STATE_PLUGIN, "last_manual_poll", time.time())
        return result

    # ------------------------------------------------------------------ #
    # 双源统一聚合搜片（BT影视 + YYSUB）与免审直通 115 转存
    # ------------------------------------------------------------------ #

    def _btbtla_options(self) -> tuple[str, bool, float]:
        self.pipeline.reload_config()
        ws_cfg = (self.pipeline.cfg.get("plugins") or {}).get("web_sources") or {}
        sites = ws_cfg.get("sites") if isinstance(ws_cfg, dict) else {}
        site_cfg = sites.get("btbtla") if isinstance(sites, dict) else {}
        base_url = str((site_cfg or {}).get("base_url") or "https://www.btbtla.com").strip().rstrip("/")
        use_proxy = bool(ws_cfg.get("use_proxy", False)) if isinstance(ws_cfg, dict) else False
        timeout = float(ws_cfg.get("timeout", 15.0) or 15.0) if isinstance(ws_cfg, dict) else 15.0
        return base_url, use_proxy, timeout

    async def media_search(self, query: str, *, source: str = "all") -> dict[str, Any]:
        """统一聚合搜片：支持全部 / BT影视 / YYSUB，返回完全同构的影视列表与各源状态。"""
        import urllib.parse
        from ...plugins.web_sources import http_client as ws_http
        from ...plugins.web_sources.adapters.btbtla import BtbtlaAdapter

        q = (query or "").strip()
        src = (source or "all").strip().lower()
        if src not in ("all", "btbtla", "yysub"):
            raise ValueError("不支持的搜索来源")
        if not q:
            return {"items": [], "sources": {}}

        wanted_bt = src in ("all", "btbtla")
        wanted_yy = src in ("all", "yysub")

        async def search_bt() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            base_url, use_proxy, timeout = self._btbtla_options()
            adapter = BtbtlaAdapter()
            url = f"{base_url}/search/{urllib.parse.quote(q)}"
            try:
                html_text = await asyncio.to_thread(
                    ws_http.fetch_html, url, timeout=timeout, use_proxy=use_proxy, cfg=self.pipeline.cfg
                )
                found = adapter.parse_search(html_text, base_url)
                return found, {"ok": True, "count": len(found), "note": ""}
            except Exception as exc:  # noqa: BLE001
                return [], {"ok": False, "count": 0, "note": f"BT影视查询失败：{exc}"}

        async def search_yy() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            if not (secret_store.get("yysub_cookie") or "").strip():
                return [], {"ok": False, "count": 0, "note": "尚未配置 YYSUB Cookie"}
            try:
                res = await self.yysub_search(q)
                raw_items = res.get("items") or []
                normalized: list[dict[str, Any]] = []
                for it in raw_items:
                    cat = str(it.get("category") or "")
                    hint = str(it.get("episode_hint") or "")
                    normalized.append({
                        "source": "yysub",
                        "id": str(it.get("rid") or ""),
                        "title": str(it.get("title") or ""),
                        "original_title": str(it.get("original_title") or ""),
                        "year": it.get("year"),
                        "media_type": "movie" if "电影" in cat and not hint else "tv",
                        "category": cat,
                        "poster": str(it.get("poster") or ""),
                        "subtitle": " · ".join(p for p in (cat, hint) if p),
                        "overview": "",
                    })
                return normalized, {"ok": True, "count": len(normalized), "note": ""}
            except Exception as exc:  # noqa: BLE001
                return [], {"ok": False, "count": 0, "note": str(exc)}

        tasks = []
        if wanted_bt:
            tasks.append(("btbtla", search_bt()))
        if wanted_yy:
            tasks.append(("yysub", search_yy()))
        results = await asyncio.gather(*(coro for _, coro in tasks))

        by_src: dict[str, list[dict[str, Any]]] = {}
        sources_meta: dict[str, dict[str, Any]] = {}
        for (name, _), (items, meta) in zip(tasks, results, strict=True):
            by_src[name] = items
            sources_meta[name] = meta

        # 全部模式下交替混排，兼顾两个来源的首屏曝光
        merged: list[dict[str, Any]] = []
        if src == "all":
            bt_list = by_src.get("btbtla") or []
            yy_list = by_src.get("yysub") or []
            max_len = max(len(bt_list), len(yy_list))
            for i in range(max_len):
                if i < len(bt_list):
                    merged.append(bt_list[i])
                if i < len(yy_list):
                    merged.append(yy_list[i])
        else:
            merged = by_src.get(src) or []

        return {"items": merged, "sources": sources_meta}

    async def media_resource(self, source: str, resource_id: str) -> dict[str, Any]:
        """拉取任意来源的作品下载版本/集数列表，返回完全同构的选片模型。"""
        from ..media import resolution_name
        from ...plugins.web_sources import http_client as ws_http
        from ...plugins.web_sources.adapters.btbtla import BtbtlaAdapter

        src = (source or "").strip().lower()
        clean_id = (resource_id or "").strip()
        if not clean_id:
            raise ValueError("无效的资源编号")

        if src == "btbtla":
            if not clean_id.isdigit():
                raise ValueError("无效的 BT影视 作品编号")
            base_url, use_proxy, timeout = self._btbtla_options()
            adapter = BtbtlaAdapter()
            url = f"{base_url}/detail/{clean_id}.html"
            try:
                html_text = await asyncio.to_thread(
                    ws_http.fetch_html, url, timeout=timeout, use_proxy=use_proxy, cfg=self.pipeline.cfg
                )
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"读取 BT影视 详情失败：{exc}") from None
            return adapter.parse_work_downloads(html_text, clean_id, base_url)

        if src == "yysub":
            res = await self.yysub_resource(clean_id)
            detail = res.get("detail") or {}
            res_rank = {"2160p": 4, "1080p": 3, "720p": 2}
            items: list[dict[str, Any]] = []
            for raw_item in res.get("items") or []:
                fmt = str(raw_item.get("format") or "")
                name = str(raw_item.get("name") or "")
                norm_res = resolution_name(fmt) or resolution_name(name) or (fmt or "其他")
                items.append({
                    "item_id": str(raw_item.get("item_id") or ""),
                    "name": name,
                    "resolution": norm_res,
                    "raw_format": fmt,
                    "season": raw_item.get("season"),
                    "episode": raw_item.get("episode"),
                    "episodes": [raw_item["episode"]] if raw_item.get("episode") is not None else [],
                    "size": str(raw_item.get("size") or ""),
                    "has_magnet": bool(raw_item.get("has_magnet")),
                    "has_ed2k": bool(raw_item.get("has_ed2k")),
                    "has_watermark": False,
                })
            resolutions = sorted(
                {it["resolution"] for it in items if it["resolution"]},
                key=lambda r: (-res_rank.get(r, 0), r),
            )
            cat = str(res.get("category") or detail.get("category") or "")
            seasons = list(res.get("seasons") or [])
            return {
                "source": "yysub",
                "id": str(res.get("rid") or clean_id),
                "title": str(res.get("title") or detail.get("title") or ""),
                "original_title": str(detail.get("original_title") or ""),
                "year": detail.get("year"),
                "media_type": "movie" if "电影" in cat and not seasons else "tv",
                "status_text": str(res.get("status_text") or ""),
                "seasons": seasons,
                "resolutions": resolutions,
                "items": items,
            }

        raise ValueError("不支持的资源来源")

    async def media_submit(
        self,
        source: str,
        resource_id: str,
        item_ids: list[str],
        *,
        save_dir_alias: str | None = None,
        season: int | None = None,
    ) -> dict[str, Any]:
        """双源统一提交：解析选中条目的磁力/电驴并跳过审片直接进入 115 转存队列。"""
        from ...plugins.web_sources import http_client as ws_http
        from ...plugins.web_sources.adapters.btbtla import BtbtlaAdapter
        from ...plugins.web_sources.models import FeedEntry

        src = (source or "").strip().lower()
        if src == "yysub":
            return await self.yysub_submit(
                resource_id,
                item_ids,
                save_dir_alias=save_dir_alias,
                season=season,
            )

        if src != "btbtla":
            raise ValueError("不支持的资源来源")

        wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip().isdigit()))
        if not wanted:
            raise ValueError("请至少选择一条资源")
        if len(wanted) > 30:
            raise ValueError("单次最多选择 30 条 BT影视 种子")

        base_url, use_proxy, timeout = self._btbtla_options()
        adapter = BtbtlaAdapter()
        resolved_items = []
        for idx, tid in enumerate(wanted):
            if idx > 0:
                await asyncio.sleep(0.25)
            detail_url = f"{base_url}/tdown/{tid}.html"
            entry = FeedEntry(site="btbtla", entry_id=tid, detail_url=detail_url, raw_title="")
            try:
                html_text = await asyncio.to_thread(
                    ws_http.fetch_html, detail_url, timeout=timeout, use_proxy=use_proxy, cfg=self.pipeline.cfg
                )
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"读取 BT影视 下载页失败：{exc}") from None
            parsed_item = adapter.parse_detail(html_text, entry, base_url)
            if parsed_item and (parsed_item.magnet or parsed_item.ed2k):
                resolved_items.append(parsed_item)

        if not resolved_items:
            raise ValueError("未能从选中的 BT影视 条目中提取到有效磁力或电驴链接")

        first = resolved_items[0]
        title = first.show_title or first.release_title
        media_type = first.media_type
        year = first.year
        all_eps = sorted({ep for it in resolved_items for ep in (it.episodes or [])})
        seasons = sorted({it.season for it in resolved_items if it.season is not None})
        eff_season = season if season is not None else (seasons[0] if len(seasons) == 1 else first.season)

        header = f"《{title}》"
        if year:
            header += f" ({year})"
        if media_type == "movie":
            header += " [电影]"
        elif media_type == "tv":
            header += " [剧集]"
        if eff_season is not None and media_type != "movie":
            header += f" 第{eff_season}季"

        lines = [header, f"来源：BT影视 {base_url}/detail/{resource_id}.html"]
        urls: list[str] = []
        for it in resolved_items:
            link = it.magnet or it.ed2k
            if not link:
                continue
            size_part = f" ({it.size_text})" if it.size_text else ""
            lines.append(f"- {it.release_title}{size_part}")
            lines.append(link)
            urls.append(link)

        structured_media = {
            "title": title,
            "media_type": media_type,
            "year": year,
            "season": None if media_type == "movie" else eff_season,
            "episodes": [] if media_type == "movie" else all_eps,
            "resolution": first.resolution,
            "size": first.size_text if len(resolved_items) == 1 else None,
            "source_label": "BT影视",
        }
        return await self.submit_message(
            "\n".join(lines),
            urls=urls,
            save_dir_alias=save_dir_alias,
            source="btbtla",
            extra={
                "web_source": "btbtla",
                "btbtla_work_id": str(resource_id),
                "btbtla_item_ids": [it.entry_id for it in resolved_items],
                "structured_media": structured_media,
            },
            auto_approve=True,
        )
