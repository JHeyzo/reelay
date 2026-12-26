"""YYSUB（www.yysub.cc）业务服务：测试登录态、搜剧、拉取剧集列表、换链入库与手动触发巡检。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from .. import secret_store, yysub_poller
from ..contracts import PipelineContext, RawMessage
from ..yysub import (
    DEFAULT_BASE_URL,
    LINK_WAY_MAGNET,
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

    async def _run_yysub(self, fn, *args: Any, **kwargs: Any) -> Any:
        """在带当前配置作用域的工作线程里调用 YYSUB 客户端，确保 proxy 等运行时配置能被读取。"""
        cfg = self.pipeline.cfg

        def _invoke():
            with self.pipeline.scope(cfg):
                return fn(*args, **kwargs)

        return await asyncio.to_thread(_invoke)

    async def yysub_test(
        self,
        *,
        cookie: str | None = None,
        base_url: str | None = None,
        use_proxy: bool | None = None,
    ) -> dict[str, Any]:
        client = self._yysub_client(cookie=cookie, base_url=base_url, use_proxy=use_proxy)
        try:
            info = await self._run_yysub(client.probe_auth)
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
                detail = await self._run_yysub(client.fetch_detail, rid)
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
            items = await self._run_yysub(client.search, q)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None
        return {"items": [item.to_dict() for item in items]}

    def _yysub_cache_bucket(self, attr: str) -> dict[Any, tuple[float, Any]]:
        bucket = getattr(self, attr, None)
        if bucket is None:
            bucket = {}
            setattr(self, attr, bucket)
        return bucket

    async def _yysub_fetch_bundle(self, client: YysubClient, clean_rid: str) -> tuple[Any, Any | None]:
        """并发拉取 YYSUB 资源列表与详情页（带 5 分钟缓存，避免点进详情和点提交重复抓两遍整页）。"""
        raw_cache = self._yysub_cache_bucket("_yysub_raw_cache")
        base_key = str(getattr(client, "base_url", DEFAULT_BASE_URL) or DEFAULT_BASE_URL)
        key = (base_key, clean_rid)
        now_mono = time.monotonic()
        cached = raw_cache.get(key)
        if cached and now_mono - cached[0] < 300.0:
            return cached[1]

        async def _safe_detail():
            try:
                return await asyncio.wait_for(self._run_yysub(client.fetch_detail, clean_rid), timeout=8.0)
            except Exception:  # noqa: BLE001 - 详情元数据补全失败不影响返回下载列表
                return None

        res_list, detail = await asyncio.gather(
            self._run_yysub(client.fetch_list, clean_rid),
            _safe_detail(),
        )
        if len(raw_cache) > 128:
            raw_cache.clear()
        raw_cache[key] = (now_mono, (res_list, detail))
        return res_list, detail

    async def yysub_resource(self, rid: str) -> dict[str, Any]:
        clean = extract_rid(rid)
        if not clean:
            raise ValueError("无效的 YYSUB 资源编号或链接")
        client = self._yysub_client()
        try:
            res_list, detail = await self._yysub_fetch_bundle(client, clean)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None
        detail_dict: dict[str, Any] = detail.to_dict() if detail is not None else {}
        return {**res_list.to_dict(), "detail": detail_dict}

    async def yysub_submit(
        self,
        rid: str,
        item_ids: list[str],
        *,
        save_dir_alias: str | None = None,
        season: int | None = None,
        replace_task_id: str | None = None,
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
            res_list, detail = await self._yysub_fetch_bundle(client, clean_rid)
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None

        by_id = {item.item_id: item for item in res_list.items}
        selected = [by_id[iid] for iid in wanted if iid in by_id]
        if not selected:
            raise ValueError("选中的条目已不存在，请刷新资源列表后重试")

        link_cache = self._yysub_cache_bucket("_yysub_link_cache")
        base_key = str(getattr(client, "base_url", DEFAULT_BASE_URL) or DEFAULT_BASE_URL)
        now_mono = time.monotonic()
        sem = asyncio.Semaphore(3)

        async def _resolve_one(item) -> tuple[Any, str | None]:
            ckey = (base_key, str(item.item_id))
            cached_link = link_cache.get(ckey)
            if cached_link and now_mono - cached_link[0] < 1800.0 and cached_link[1]:
                from ..yysub import inject_magnet_dn
                return item, inject_magnet_dn(str(cached_link[1]), item.name)
            async with sem:
                link = await self._run_yysub(yysub_poller._resolve_item_link, client, item, clean_rid)
                if link:
                    if len(link_cache) > 512:
                        link_cache.clear()
                    link_cache[ckey] = (time.monotonic(), link)
                return item, link

        try:
            pairs = await asyncio.gather(*(_resolve_one(item) for item in selected))
        except (YysubAuthError, YysubBlockedError, YysubError) as exc:
            raise ValueError(str(exc)) from None
        resolved = [(item, link) for item, link in pairs if link]
        if not resolved:
            raise ValueError("未能获取到任何有效的磁力或电驴链接")

        detail_orig = detail.original_title if detail is not None else ""
        detail_year: int | None = detail.year if detail is not None else None
        detail_imdb = detail.imdb_id if detail is not None else ""
        detail_poster = detail.poster if detail is not None else ""
        detail_overview = detail.overview if detail is not None else ""
        detail_genres: list[str] = list(detail.genres or []) if detail is not None else []
        detail_cast: list[str] = list(detail.cast or []) if detail is not None else []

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
            original_title=detail_orig,
            imdb_id=detail_imdb,
            poster=detail_poster,
            overview=detail_overview,
            genres=detail_genres,
            cast=detail_cast,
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
            replace_task_id=replace_task_id,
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

    async def _call_plugin_capability(self, capability: str, *args: Any, **kwargs: Any) -> Any:
        """通过扩展注册表的 provides 能力调用插件，保持核心层不直接 import 具体插件。"""
        seen: set[int] = set()
        for obj in self.pipeline.reg.instances():
            if id(obj) in seen:
                continue
            method_name = (getattr(obj, "provides", None) or {}).get(capability)
            if not method_name:
                continue
            seen.add(id(obj))
            fn = getattr(obj, method_name, None)
            if fn is None:
                continue

            def _invoke(f=fn):
                with self.pipeline.scope():
                    return f(*args, **kwargs)

            return await asyncio.to_thread(_invoke)
        raise ValueError("网页资源源扩展未就绪")

    async def _searchable_web_sites(self) -> list[dict[str, Any]]:
        try:
            raw = await self._call_plugin_capability("list_searchable_web_sources")
            return list(raw or [])
        except Exception:  # noqa: BLE001
            return []

    async def media_sources(self) -> list[dict[str, Any]]:
        """返回当前可用于聚合搜片的来源列表（已启用的内置/自定义 YAML 资源站 + 已配置或启用的 YYSUB）。"""
        web_sites = await self._searchable_web_sites()
        sources: list[dict[str, Any]] = [
            {
                "id": str(s["id"]),
                "label": str(s.get("label") or s["id"]),
                "custom": bool(s.get("custom")),
                "enabled": True,
            }
            for s in web_sites
            if s.get("enabled")
        ]
        yy_cfg = self._yysub_cfg()
        yy_ready = bool((secret_store.get("yysub_cookie") or "").strip()) or bool(yy_cfg.get("enabled"))
        if yy_ready or not sources:
            sources.append({"id": "yysub", "label": "YYSUB", "custom": False, "enabled": yy_ready})
        return sources

    async def media_search(self, query: str, *, source: str = "all") -> dict[str, Any]:
        """统一聚合搜片：支持全部 / 任意已注册可搜索网页资源站（含自定义 YAML）/ YYSUB。"""
        q = (query or "").strip()
        src = (source or "all").strip().lower()

        web_sites = await self._searchable_web_sites()
        web_by_id = {str(s["id"]).lower(): s for s in web_sites}
        if src != "all" and src != "yysub" and src not in web_by_id:
            raise ValueError(f"不支持的搜索来源：{src}")
        if not q:
            return {"items": [], "sources": {}}

        if src == "all":
            enabled_web = [str(s["id"]).lower() for s in web_sites if s.get("enabled")]
            yy_cfg = self._yysub_cfg()
            include_yy = bool((secret_store.get("yysub_cookie") or "").strip()) or bool(yy_cfg.get("enabled"))
            target_ids = list(enabled_web)
            if include_yy or not target_ids:
                target_ids.append("yysub")
        else:
            target_ids = [src]

        # 5 分钟短时缓存，避免返回/切换来源反复等待外网响应
        cache_dict = getattr(self, "_media_search_cache", None)
        if cache_dict is None:
            cache_dict = {}
            self._media_search_cache = cache_dict
        cache_key = (src, tuple(target_ids), q.lower())
        now_mono = time.monotonic()
        cached = cache_dict.get(cache_key)
        if cached and now_mono - cached[0] < 300.0:
            return cached[1]

        async def search_web(site_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            label = str((web_by_id.get(site_id) or {}).get("label") or site_id)
            try:
                found = await asyncio.wait_for(
                    self._call_plugin_capability("search_web_source", site_id, q),
                    timeout=9.0,
                )
                return list(found or []), {"ok": True, "count": len(found or []), "note": ""}
            except TimeoutError:
                return [], {"ok": False, "count": 0, "note": f"{label}响应超时"}
            except Exception as exc:  # noqa: BLE001
                return [], {"ok": False, "count": 0, "note": f"{label}查询失败：{exc}"}

        async def search_yy() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            if not (secret_store.get("yysub_cookie") or "").strip():
                return [], {"ok": False, "count": 0, "note": "尚未配置 YYSUB Cookie"}
            try:
                res = await asyncio.wait_for(self.yysub_search(q), timeout=9.0)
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
            except TimeoutError:
                return [], {"ok": False, "count": 0, "note": "YYSUB 响应超时"}
            except Exception as exc:  # noqa: BLE001
                return [], {"ok": False, "count": 0, "note": str(exc)}

        tasks = [
            (tid, search_yy() if tid == "yysub" else search_web(tid))
            for tid in target_ids
        ]
        results = await asyncio.gather(*(coro for _, coro in tasks))

        by_src: dict[str, list[dict[str, Any]]] = {}
        sources_meta: dict[str, dict[str, Any]] = {}
        for (name, _), (items, meta) in zip(tasks, results, strict=True):
            by_src[name] = items
            sources_meta[name] = meta

        # 全部模式下按来源轮流混排，兼顾每个启用的来源的首屏曝光
        merged: list[dict[str, Any]] = []
        if src == "all":
            lists = [by_src.get(tid) or [] for tid in target_ids]
            max_len = max((len(lst) for lst in lists), default=0)
            for i in range(max_len):
                for lst in lists:
                    if i < len(lst):
                        merged.append(lst[i])
        else:
            merged = by_src.get(src) or []

        payload = {"items": merged, "sources": sources_meta}
        if any(m.get("ok") for m in sources_meta.values()):
            if len(cache_dict) > 128:
                cache_dict.clear()
            cache_dict[cache_key] = (now_mono, payload)
        return payload

    async def media_resource(self, source: str, resource_id: str) -> dict[str, Any]:
        """拉取任意来源的作品下载版本/集数列表，返回完全同构的选片模型（带 5 分钟缓存）。"""
        from ..media import resolution_name

        src = (source or "").strip().lower()
        clean_id = (resource_id or "").strip()
        if not clean_id:
            raise ValueError("无效的资源编号")

        res_cache = getattr(self, "_media_resource_cache", None)
        if res_cache is None:
            res_cache = {}
            self._media_resource_cache = res_cache
        cache_key = (src, clean_id)
        now_mono = time.monotonic()
        cached = res_cache.get(cache_key)
        if cached and now_mono - cached[0] < 300.0:
            return cached[1]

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
            out = {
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
            if len(res_cache) > 128:
                res_cache.clear()
            res_cache[cache_key] = (now_mono, out)
            return out

        web_ids = {str(s["id"]).lower() for s in await self._searchable_web_sites()}
        if src in web_ids:
            out = dict(await self._call_plugin_capability("web_source_resource", src, clean_id))
            if len(res_cache) > 128:
                res_cache.clear()
            res_cache[cache_key] = (now_mono, out)
            return out

        raise ValueError(f"不支持的资源来源：{src}")

    async def media_submit(
        self,
        source: str,
        resource_id: str,
        item_ids: list[str],
        *,
        save_dir_alias: str | None = None,
        season: int | None = None,
        replace_task_id: str | None = None,
    ) -> dict[str, Any]:
        """多源统一提交：解析选中条目的磁力/电驴并跳过审片直接进入 115 转存队列。"""
        src = (source or "").strip().lower()
        if src == "yysub":
            return await self.yysub_submit(
                resource_id,
                item_ids,
                save_dir_alias=save_dir_alias,
                season=season,
                replace_task_id=replace_task_id,
            )

        web_ids = {str(s["id"]).lower() for s in await self._searchable_web_sites()}
        if src not in web_ids:
            raise ValueError(f"不支持的资源来源：{src}")

        payload = await self._call_plugin_capability(
            "resolve_web_source_items",
            src,
            resource_id,
            item_ids,
            season=season,
        )
        return await self.submit_message(
            payload["text"],
            urls=payload["urls"],
            save_dir_alias=save_dir_alias,
            source=payload["source"],
            extra=payload["extra"],
            auto_approve=True,
            replace_task_id=replace_task_id,
        )

    async def media_probe(
        self,
        source: str,
        resource_id: str,
        item_ids: list[str],
    ) -> dict[str, Any]:
        """通过公共 BT Tracker 批量检测候选磁力的公网做种数（不请求 115，零风控风险）。"""
        import concurrent.futures

        from .. import tracker_probe

        src = (source or "").strip().lower()
        wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))[:12]
        if not wanted:
            return {"results": {}, "trackers_ok": 0}

        item_to_hash: dict[str, str] = {}
        if src == "yysub":
            client = self._yysub_client()
            cfg = self.pipeline.cfg
            link_cache = self._yysub_cache_bucket("_yysub_link_cache")
            base_key = str(getattr(client, "base_url", DEFAULT_BASE_URL) or DEFAULT_BASE_URL)
            now_mono = time.monotonic()

            def _fetch_yy_one(tid: str) -> tuple[str, str, str]:
                ckey = (base_key, tid)
                cached_link = link_cache.get(ckey)
                if cached_link and now_mono - cached_link[0] < 1800.0 and cached_link[1]:
                    link = str(cached_link[1])
                    return tid, tracker_probe.extract_infohash(link) or "", link
                with self.pipeline.scope(cfg):
                    try:
                        link = client.fetch_link(tid, way=LINK_WAY_MAGNET, rid=resource_id or None)
                        return tid, tracker_probe.extract_infohash(link) or "", link
                    except Exception:  # noqa: BLE001
                        return tid, "", ""

            def _fetch_yy_hashes() -> dict[str, str]:
                found: dict[str, str] = {}
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(wanted))) as pool:
                    for tid, h, link in pool.map(_fetch_yy_one, wanted):
                        if link:
                            if len(link_cache) > 512:
                                link_cache.clear()
                            link_cache[(base_key, tid)] = (time.monotonic(), link)
                        if h:
                            found[tid] = h
                return found

            item_to_hash = await asyncio.to_thread(_fetch_yy_hashes)
        else:
            web_ids = {str(s["id"]).lower() for s in await self._searchable_web_sites()}
            if src not in web_ids:
                raise ValueError(f"不支持的资源来源：{src}")
            raw_map = await self._call_plugin_capability("probe_web_source_hashes", src, wanted)
            for tid, magnet in (raw_map or {}).items():
                h = tracker_probe.extract_infohash(str(magnet or ""))
                if h:
                    item_to_hash[str(tid)] = h

        if not item_to_hash:
            return {"results": {}, "trackers_ok": 0}

        by_hash, trackers_ok = await asyncio.to_thread(
            tracker_probe.probe_infohashes,
            list(item_to_hash.values()),
        )
        per_item: dict[str, dict[str, Any]] = {}
        for tid, h in item_to_hash.items():
            info = by_hash.get(h)
            if info:
                per_item[tid] = {
                    "seeders": int(info.get("seeders") or 0),
                    "leechers": int(info.get("leechers") or 0),
                    "status": str(info.get("status") or "unknown"),
                }
        return {"results": per_item, "trackers_ok": trackers_ok}
