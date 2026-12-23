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
        task = await self.submit_message(text, urls=urls, save_dir_alias=save_dir_alias)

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
