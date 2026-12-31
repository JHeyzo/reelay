"""统一聚合搜片与外部资源源导入服务（零特定站点硬编码）。

聚合两类来源：
1. ``web_sources`` 插件中支持站内搜索的自定义 YAML 资源站；
2. 任意通过 ``data/plugins/`` 安装并声明 ``list_media_sources`` / ``search_media_source`` /
   ``fetch_media_resource`` / ``resolve_media_items`` / ``probe_media_hashes`` 能力的外部资源渠道插件。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .. import source_importer, tracker_probe
from .base import ServiceBase

log = logging.getLogger("reelay.media_search")

MAX_WANTED_EPISODE = 5000


def _normalize_wanted(
    wanted_episodes: list[int] | None,
    wanted_pairs: list[Any] | None,
    season: int | None,
) -> tuple[list[int], list[list[int]]]:
    """归一化用户勾选的想要集数：返回 (集号列表, [[季, 集], ...])。

    ``wanted_pairs`` 优先（可跨季）；只有集号时用 ``season`` 补季号，季号未知则
    pairs 为空、只保留集号，执行端按集号匹配。
    """
    pairs: list[list[int]] = []
    seen: set[tuple[int, int]] = set()
    for raw in wanted_pairs or []:
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            continue
        s, ep = raw
        if isinstance(s, bool) or isinstance(ep, bool):
            continue
        try:
            s_int, ep_int = int(s), int(ep)
        except (TypeError, ValueError):
            continue
        if 0 <= s_int <= 100 and 1 <= ep_int <= MAX_WANTED_EPISODE and (s_int, ep_int) not in seen:
            seen.add((s_int, ep_int))
            pairs.append([s_int, ep_int])
    pairs.sort()
    eps = sorted({
        int(ep) for ep in (wanted_episodes or [])
        if isinstance(ep, int) and not isinstance(ep, bool) and 1 <= ep <= MAX_WANTED_EPISODE
    })
    if pairs:
        eps = sorted(set(eps) | {ep for _, ep in pairs})
    elif eps and isinstance(season, int) and not isinstance(season, bool) and 0 <= season <= 100:
        pairs = [[season, ep] for ep in eps]
    return eps, pairs


class MediaSearchMixin(ServiceBase):
    """通用聚合搜片、选片入库、公网测活与外部源包导入。"""

    async def _invoke_plugin_method(self, obj: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
        fn = getattr(obj, method_name, None)
        if fn is None:
            raise ValueError(f"扩展缺少能力方法 {method_name}")
        cfg = self.pipeline.cfg

        def _run():
            with self.pipeline.scope(cfg):
                return fn(*args, **kwargs)

        return await asyncio.to_thread(_run)

    async def _call_plugin_capability(self, capability: str, *args: Any, **kwargs: Any) -> Any:
        seen: set[int] = set()
        for obj in self.pipeline.reg.instances():
            if id(obj) in seen:
                continue
            method_name = (getattr(obj, "provides", None) or {}).get(capability)
            if not method_name:
                continue
            seen.add(id(obj))
            return await self._invoke_plugin_method(obj, method_name, *args, **kwargs)
        raise ValueError("网页资源源扩展未就绪")

    def _external_media_providers(self) -> list[Any]:
        """返回所有声明了外部资源渠道能力的已加载插件实例。"""
        out: list[Any] = []
        seen: set[int] = set()
        for obj in self.pipeline.reg.instances():
            if id(obj) in seen:
                continue
            provides = getattr(obj, "provides", None) or {}
            if "list_media_sources" in provides:
                seen.add(id(obj))
                out.append(obj)
        return out

    async def _all_searchable_descriptors(self) -> tuple[list[dict[str, Any]], dict[str, tuple[str, Any]]]:
        """收集全部可搜索来源及其路由归属 ``source_id -> ("web" | "plugin", plugin_obj | None)``。"""
        sync_fn = getattr(self.pipeline.reg, "sync_external_plugins", None)
        if callable(sync_fn):
            sync_fn()
        self.pipeline.reload_config()

        descriptors: list[dict[str, Any]] = []
        owners: dict[str, tuple[str, Any]] = {}

        # 1. YAML 网页资源站
        try:
            web_sites = list(await self._call_plugin_capability("list_searchable_web_sources") or [])
        except Exception:  # noqa: BLE001
            web_sites = []
        for s in web_sites:
            sid = str(s.get("id") or "").strip().lower()
            if not sid:
                continue
            descriptors.append({
                "id": sid,
                "label": str(s.get("label") or sid),
                "custom": bool(s.get("custom", True)),
                "enabled": bool(s.get("enabled")),
                "kind": "web_source",
            })
            owners[sid] = ("web", None)

        # 2. 外部资源渠道插件（如 data/plugins/yysub/）
        for plugin_obj in self._external_media_providers():
            method_name = (getattr(plugin_obj, "provides", None) or {}).get("list_media_sources")
            if not method_name:
                continue
            try:
                items = list(await self._invoke_plugin_method(plugin_obj, method_name) or [])
            except Exception:  # noqa: BLE001
                continue
            for s in items:
                sid = str(s.get("id") or "").strip().lower()
                if not sid or sid in owners:
                    continue
                descriptors.append({
                    "id": sid,
                    "label": str(s.get("label") or sid),
                    "custom": True,
                    "enabled": bool(s.get("enabled")),
                    "kind": "plugin",
                })
                owners[sid] = ("plugin", plugin_obj)

        return descriptors, owners

    async def media_sources(self) -> list[dict[str, Any]]:
        """返回当前可用于聚合搜片的来源列表（已启用的 YAML 站点 + 已加载且就绪的外部资源插件）。"""
        descriptors, _ = await self._all_searchable_descriptors()
        return [
            {
                "id": d["id"],
                "label": d["label"],
                "custom": d["custom"],
                "enabled": True,
            }
            for d in descriptors
            if d.get("enabled")
        ]

    async def media_search(self, query: str, *, source: str = "all") -> dict[str, Any]:
        """统一聚合搜片：支持全部 / 任意已注册可搜索 YAML 资源站或外部资源插件。"""
        q = (query or "").strip()
        src = (source or "all").strip().lower()

        descriptors, owners = await self._all_searchable_descriptors()
        by_id = {d["id"]: d for d in descriptors}
        if src != "all" and src not in owners:
            raise ValueError(f"不支持的搜索来源：{src}")
        if not q:
            return {"items": [], "sources": {}}

        if src == "all":
            target_ids = [d["id"] for d in descriptors if d.get("enabled")]
        else:
            target_ids = [src]

        if not target_ids:
            return {"items": [], "sources": {}}

        cache_dict = getattr(self, "_media_search_cache", None)
        if cache_dict is None:
            cache_dict = {}
            self._media_search_cache = cache_dict
        cache_key = (src, tuple(target_ids), q.lower())
        now_mono = time.monotonic()
        cached = cache_dict.get(cache_key)
        if cached and now_mono - cached[0] < 300.0:
            return cached[1]

        async def search_one(site_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            label = str((by_id.get(site_id) or {}).get("label") or site_id)
            kind, plugin_obj = owners[site_id]
            try:
                if kind == "web":
                    found = await asyncio.wait_for(
                        self._call_plugin_capability("search_web_source", site_id, q),
                        timeout=10.0,
                    )
                else:
                    method_name = (getattr(plugin_obj, "provides", None) or {}).get("search_media_source")
                    if not method_name:
                        return [], {"ok": False, "count": 0, "note": f"{label}未提供搜索能力"}
                    found = await asyncio.wait_for(
                        self._invoke_plugin_method(plugin_obj, method_name, site_id, q),
                        timeout=10.0,
                    )
                items_list = list(found or [])
                return items_list, {"ok": True, "count": len(items_list), "note": ""}
            except TimeoutError:
                return [], {"ok": False, "count": 0, "note": f"{label}响应超时"}
            except Exception as exc:  # noqa: BLE001
                return [], {"ok": False, "count": 0, "note": f"{label}查询失败：{exc}"}

        tasks = [(tid, search_one(tid)) for tid in target_ids]
        results = await asyncio.gather(*(coro for _, coro in tasks))

        by_src: dict[str, list[dict[str, Any]]] = {}
        sources_meta: dict[str, dict[str, Any]] = {}
        for (name, _), (items, meta) in zip(tasks, results, strict=True):
            by_src[name] = items
            sources_meta[name] = meta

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

        _, owners = await self._all_searchable_descriptors()
        owner = owners.get(src)
        if owner is None:
            raise ValueError(f"不支持的资源来源：{src}")

        kind, plugin_obj = owner
        if kind == "web":
            out = dict(await self._call_plugin_capability("web_source_resource", src, clean_id))
        else:
            method_name = (getattr(plugin_obj, "provides", None) or {}).get("fetch_media_resource")
            if not method_name:
                raise ValueError(f"来源 {src} 未提供资源列表能力")
            out = dict(await self._invoke_plugin_method(plugin_obj, method_name, src, clean_id))

        if len(res_cache) > 128:
            res_cache.clear()
        res_cache[cache_key] = (now_mono, out)
        return out

    async def media_submit(
        self,
        source: str,
        resource_id: str,
        item_ids: list[str],
        *,
        save_dir_alias: str | None = None,
        season: int | None = None,
        replace_task_id: str | None = None,
        wanted_episodes: list[int] | None = None,
        wanted_pairs: list[Any] | None = None,
    ) -> dict[str, Any]:
        """多源统一提交：解析选中条目的磁力/电驴并跳过审片直接进入 115 转存队列。

        ``wanted_episodes`` / ``wanted_pairs`` 为用户（或补集逻辑）明确只要的集数：
        多集包只转存这些集。选择上下文双写持久化——``extra.structured_media``
        随原始消息落库，任务创建后再回写 ``storage.selection_hints``
        （``{wanted_pairs, wanted_episodes, user_selected: True}``），执行/重试
        时选集逻辑据此过滤，不再整包重复转存已入库集。
        """
        src = (source or "").strip().lower()
        _, owners = await self._all_searchable_descriptors()
        owner = owners.get(src)
        if owner is None:
            raise ValueError(f"不支持的资源来源：{src}")

        kind, plugin_obj = owner
        if kind == "web":
            payload = await self._call_plugin_capability(
                "resolve_web_source_items",
                src,
                resource_id,
                item_ids,
                season=season,
            )
        else:
            method_name = (getattr(plugin_obj, "provides", None) or {}).get("resolve_media_items")
            if not method_name:
                raise ValueError(f"来源 {src} 未提供提交解析能力")
            payload = await self._invoke_plugin_method(
                plugin_obj,
                method_name,
                src,
                resource_id,
                item_ids,
                season=season,
            )

        extra = dict(payload.get("extra") or {})
        structured = extra.get("structured_media")
        eff_season = season
        if eff_season is None and isinstance(structured, dict):
            raw_season = structured.get("season")
            if isinstance(raw_season, int) and not isinstance(raw_season, bool):
                eff_season = raw_season
        wanted_eps, wanted_prs = _normalize_wanted(wanted_episodes, wanted_pairs, eff_season)
        hints: dict[str, Any] = {}
        if wanted_eps or wanted_prs:
            hints = {
                "wanted_pairs": wanted_prs,
                "wanted_episodes": wanted_eps,
                "user_selected": True,
            }
            if isinstance(structured, dict):
                extra["structured_media"] = {
                    **structured,
                    "wanted_episodes": wanted_eps,
                    "wanted_pairs": wanted_prs,
                }
            extra["selection_hints"] = hints

        task = await self.submit_message(
            payload["text"],
            urls=payload["urls"],
            save_dir_alias=save_dir_alias,
            source=payload["source"],
            extra=extra,
            auto_approve=True,
            replace_task_id=replace_task_id,
        )
        if hints:
            self._persist_wanted_hints(str(task.get("task_id") or ""), hints)
            try:
                return self.get_task(str(task.get("task_id") or ""))
            except Exception:  # noqa: BLE001 - 回读失败不影响已入队任务
                return task
        return task

    def _persist_wanted_hints(self, task_id: str, hints: dict[str, Any]) -> None:
        """把 wanted 选择回写进任务 ``storage.selection_hints`` 并落库。

        任务此时已入队、可能正被 Worker 领取，用乐观并发 ``update_task_context``
        写入，版本冲突时重读重试；最终失败也不抛错——``extra.selection_hints``
        已随原始消息持久化，可作兜底来源。
        """
        if not task_id:
            return
        for _ in range(3):
            try:
                ctx = self.store.get_task(task_id)
                if ctx is None:
                    return
                storage = ctx.ns("storage")
                existing = storage.get("selection_hints")
                merged = {**(existing if isinstance(existing, dict) else {}), **hints}
                if existing == merged:
                    return
                storage["selection_hints"] = merged
                self.store.update_task_context(ctx)
                return
            except ValueError:
                continue  # 版本冲突：重读后重试
            except Exception as exc:  # noqa: BLE001
                log.warning("回写 wanted selection_hints 失败（任务 %s）：%s", task_id, exc)
                return
        log.warning("回写 wanted selection_hints 多次版本冲突（任务 %s），保留 extra 兜底", task_id)

    async def media_probe(
        self,
        source: str,
        resource_id: str,
        item_ids: list[str],
    ) -> dict[str, Any]:
        """通过公共 BT Tracker 批量检测候选磁力的公网做种数（不请求 115，零风控风险）。"""
        src = (source or "").strip().lower()
        wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))[:12]
        if not wanted:
            return {"results": {}, "trackers_ok": 0}

        _, owners = await self._all_searchable_descriptors()
        owner = owners.get(src)
        if owner is None:
            raise ValueError(f"不支持的资源来源：{src}")

        kind, plugin_obj = owner
        if kind == "web":
            raw_map = await self._call_plugin_capability("probe_web_source_hashes", src, wanted)
        else:
            method_name = (getattr(plugin_obj, "provides", None) or {}).get("probe_media_hashes")
            if not method_name:
                return {"results": {}, "trackers_ok": 0}
            raw_map = await self._invoke_plugin_method(plugin_obj, method_name, src, resource_id, wanted)

        item_to_hash: dict[str, str] = {}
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

    # ------------------------------------------------------------------ #
    # 外部资源源包导入（链接导入 + 本地上传 + 插件管理）
    # ------------------------------------------------------------------ #
    async def import_sources_from_url(
        self,
        url: str,
        *,
        token: str | None = None,
        use_proxy: bool = True,
        remember: bool = False,
    ) -> dict[str, Any]:
        """从 GitHub 仓库链接 / ZIP 链接 / Raw 链接拉取并导入站点 YAML 与外部插件。"""
        self.pipeline.reload_config()
        cfg = self.pipeline.cfg
        clean_url = (url or "").strip()
        clean_token = (token or "").strip()

        def _do():
            with self.pipeline.scope(cfg):
                return source_importer.import_from_url(
                    clean_url,
                    token=clean_token or None,
                    use_proxy=use_proxy,
                    cfg=cfg,
                    registry=self.pipeline.reg,
                )

        result = await asyncio.to_thread(_do)
        # 清空搜索缓存，保证新导入的来源立即可搜
        if hasattr(self, "_media_search_cache"):
            self._media_search_cache.clear()
        if hasattr(self, "_media_resource_cache"):
            self._media_resource_cache.clear()

        if remember:
            if clean_token:
                try:
                    self.update_secrets({"source_repo_token": clean_token})
                except Exception:  # noqa: BLE001
                    pass
            try:
                cur_cfg = self.get_config()
                plugins = dict(cur_cfg.get("plugins") or {})
                ws = dict(plugins.get("web_sources") or {})
                ws["source_repo_url"] = clean_url
                ws["source_repo_use_proxy"] = bool(use_proxy)
                plugins["web_sources"] = ws
                await self.save_config({**cur_cfg, "plugins": plugins})
            except Exception:  # noqa: BLE001
                pass
        return result

    async def import_sources_bytes(self, filename: str, data: bytes) -> dict[str, Any]:
        """从管理台上传的 .yaml / .yml / .zip / .py 文件导入资源站或外部插件。"""
        cfg = self.pipeline.cfg

        def _do():
            with self.pipeline.scope(cfg):
                return source_importer.import_bytes(filename, data, registry=self.pipeline.reg)

        result = await asyncio.to_thread(_do)
        if hasattr(self, "_media_search_cache"):
            self._media_search_cache.clear()
        if hasattr(self, "_media_resource_cache"):
            self._media_resource_cache.clear()
        return result

    def list_external_plugins(self) -> list[dict[str, Any]]:
        self.pipeline.reg.sync_external_plugins()
        return source_importer.list_external_plugins(registry=self.pipeline.reg)

    def delete_external_plugin(self, name: str) -> dict[str, Any]:
        result = source_importer.delete_external_plugin(name, registry=self.pipeline.reg)
        if hasattr(self, "_media_search_cache"):
            self._media_search_cache.clear()
        if hasattr(self, "_media_resource_cache"):
            self._media_resource_cache.clear()
        return result
