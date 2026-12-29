"""网页资源源自动抓取插件（``plugins.web_sources``）。

- 默认关闭，在管理台「插件」页开启后由 Worker 的 ``periodic_tick`` 定时轮询，与 Telegram 监听完全并行；
- 采用通用底座 + 站点适配器架构（首批内置 BT影视 ``btbtla.com``，后续可直接扩展其他站点或 RSS）；
- 内置水位线增量抓取、三层异步版本优选（硬过滤 → 同轮聚合 → 跨轮高配递进 + 可选延迟汇总窗口），
  复用 Reelay 原生 ``release.compare`` 偏好设置与完整识别/订阅/审批/入库链路。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ...core import runtime, tmdb
from ...core.contracts import PipelineContext
from ...core.registry import register
from . import http_client, selector, settings
from .adapters import YamlSiteAdapter, all_adapters, list_adapters, reload_yaml_adapters, sites_dir, yaml_load_errors
from .models import FeedEntry, ResolvedItem

log = logging.getLogger("reelay.plugin.web_sources")

NAME = "web_sources"
MAX_SEEN_IDS = 500
MAX_RECENT_ITEMS = 20
DETAIL_SPACING_SEC = 0.25
MAX_BACKOFF_SEC = 3600.0


def _numeric_id(entry_id: str) -> int | None:
    return int(entry_id) if entry_id and entry_id.isdigit() else None


def _subscribed_title_set(services: runtime.Services) -> set[str]:
    names: set[str] = set()
    for sub in services.subscriptions():
        if sub.get("finished"):
            continue
        for key in ("title", "name", "original_title"):
            val = sub.get(key)
            if isinstance(val, str) and val.strip():
                norm = tmdb.normalize(val)
                if norm:
                    names.add(norm)
        for alias in sub.get("aliases") or ():
            if isinstance(alias, str) and alias.strip():
                norm = tmdb.normalize(alias)
                if norm:
                    names.add(norm)
    return names


def _select_new_entries(
    entries: list[FeedEntry],
    *,
    watermark_id: str | None,
    seen_ids: set[str],
    limit: int,
) -> list[FeedEntry]:
    """从按时间倒序的列表中选出尚未处理的新条目（按从旧到新返回，最多 limit 条）。"""
    wm_num = _numeric_id(watermark_id or "")
    fresh: list[FeedEntry] = []
    for entry in entries:
        if entry.entry_id in seen_ids:
            continue
        cur_num = _numeric_id(entry.entry_id)
        if wm_num is not None and cur_num is not None and cur_num <= wm_num:
            continue
        fresh.append(entry)
        if len(fresh) >= limit:
            break
    # 翻转为由旧到新，确保同轮推进水位线与任务时间顺序自然
    fresh.reverse()
    return fresh


@register(kind="event", event="on_daily")
class WebSourcesPlugin:
    name = NAME
    default_enabled = False
    event = "on_daily"
    ui_label = "网页资源站"
    ui_description = (
        "定时抓取内置或自定义 YAML 模板（data/sites/*.yaml）配置的 RSS / HTML 影视资源站，"
        "提取磁力链接并按版本偏好自动优选，与 Telegram 监听并行进入同一套审批与入库链路。"
    )
    ui_config_type = "web_sources"
    ui_actions = (
        "status",
        "fetch_now",
        "reset_state",
        "list_yaml_templates",
        "save_yaml_template",
        "delete_yaml_template",
    )
    provides = {
        "periodic_tick": "tick",
        "resolve_web_url": "resolve_web_url",
        "list_searchable_web_sources": "list_searchable_sites",
        "search_web_source": "search_site",
        "web_source_resource": "fetch_site_resource",
        "resolve_web_source_items": "resolve_site_items",
        "probe_web_source_hashes": "probe_site_hashes",
        "lookup_web_metadata": "lookup_metadata",
    }

    def __init__(self) -> None:
        self._poll_lock = asyncio.Lock()
        self._next_poll_at: float = 0.0
        self._detail_spacing_sec: float = DETAIL_SPACING_SEC
        self._fetcher = http_client.fetch_html
        self._meta_cache: dict[tuple[str, int | None], tuple[float, dict[str, Any] | None]] = {}
        self._hash_cache: dict[tuple[str, str], tuple[float, str]] = {}
        self._resolved_cache: dict[tuple[str, str], tuple[float, ResolvedItem]] = {}

    def _effective_config(self) -> dict[str, Any]:
        cfg = runtime.get_config()
        section = dict(settings.DEFAULTS)
        adapters = all_adapters()
        merged_sites: dict[str, dict[str, Any]] = {
            sid: dict(sdef, media_types=list(sdef["media_types"]))
            for sid, sdef in settings.SITE_DEFAULTS.items()
        }
        for sid, adapter in adapters.items():
            if sid not in merged_sites:
                merged_sites[sid] = {
                    "enabled": bool(getattr(adapter, "default_enabled", True)),
                    "base_url": adapter.default_base_url,
                    "media_types": list(getattr(adapter, "default_media_types", ["movie", "tv"])),
                }
        section["sites"] = merged_sites

        raw = runtime.plugin_config(self.name, cfg)
        if raw:
            for key, val in raw.items():
                if key == "sites" and isinstance(val, dict):
                    for sid, sval in val.items():
                        if sid in merged_sites and isinstance(sval, dict):
                            merged_sites[sid].update(
                                {k: v for k, v in sval.items() if k != "base_url" or (isinstance(v, str) and v.strip())}
                            )
                else:
                    section[key] = val
        return section

    async def handle(self, ctx: PipelineContext) -> None:
        """每日事件：顺手清理超过 7 天的优选账本记录。"""
        services = runtime.services()
        state = services.state(self.name)
        ledger = selector.SelectionLedger(state.get("ledger"))
        ledger.prune()
        state.set("ledger", ledger.to_dict())

    async def tick(self) -> None:
        """由 Worker 定期调用：始终检查到期暂存条目，到点则执行新一轮站点轮询。"""
        if self._poll_lock.locked():
            return
        async with self._poll_lock:
            services = runtime.services()
            plugin_cfg = self._effective_config()
            now_wall = time.time()
            # 1. 先放出已到延迟窗口的暂存条目（即使还没到下一次站点抓取间隔）
            await self._flush_pending_locked(services, plugin_cfg, now_wall)

            # 2. 检查是否到达定时抓取间隔（0 表示仅手动抓取）
            interval_min = int(plugin_cfg.get("poll_interval_minutes") or 0)
            if interval_min <= 0:
                return
            now_mono = time.monotonic()
            if now_mono < self._next_poll_at:
                return

            result = await self._poll_all_locked(services, plugin_cfg, site_filter=None, now_wall=now_wall)
            errors = result.get("errors") or {}
            base_sec = interval_min * 60
            if errors:
                # 全部启用的站点都出错时指数退避，部分成功保持正常间隔
                enabled_count = len(result.get("sites") or {})
                if enabled_count and len(errors) >= enabled_count:
                    state = services.state(self.name)
                    fail_streak = max(
                        (int((state.get(f"site:{sid}") or {}).get("consecutive_errors") or 1) for sid in errors),
                        default=1,
                    )
                    delay = min(base_sec * (2 ** min(fail_streak - 1, 4)), MAX_BACKOFF_SEC)
                    self._next_poll_at = time.monotonic() + delay
                    return
            self._next_poll_at = time.monotonic() + base_sec

    async def _flush_pending_locked(
        self,
        services: runtime.Services,
        plugin_cfg: dict[str, Any],
        now_wall: float,
    ) -> int:
        state = services.state(self.name)
        ledger = selector.SelectionLedger(state.get("ledger"))
        if not ledger.pending:
            return 0
        release_prefs = (runtime.get_config() or {}).get("release") or {}
        ready = ledger.flush_due_pending(
            dedup_mode=str(plugin_cfg.get("dedup_mode") or "upgrade"),
            hold_minutes=int(plugin_cfg.get("hold_minutes") or 0),
            release_prefs=release_prefs,
            now=now_wall,
        )
        if not ready:
            return 0
        submitted = 0
        recent = list(state.get("recent_items") or [])
        adapters = all_adapters()
        for gkey, item in ready:
            adapter = adapters.get(item.site)
            if adapter is None:
                continue
            raw = adapter.format_raw_message(item, group_key=gkey)
            ctx = await services.accept_message(raw)
            if ctx is not None:
                submitted += 1
                recent.insert(0, self._recent_record(item, ctx.task_id, now_wall))
        state.set("ledger", ledger.to_dict())
        state.set("recent_items", recent[:MAX_RECENT_ITEMS])
        if submitted:
            log.info("网页资源源延迟窗口到期，已推送 %d 条优选资源", submitted)
        return submitted

    @staticmethod
    def _recent_record(item: ResolvedItem, task_id: str, ts: float) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "site": item.site,
            "entry_id": item.entry_id,
            "title": item.show_title or item.release_title,
            "release_title": item.release_title,
            "resolution": item.resolution,
            "size": item.size_text,
            "media_type": item.media_type,
            "detail_url": item.detail_url,
            "submitted_at": ts,
        }

    async def _poll_all_locked(
        self,
        services: runtime.Services,
        plugin_cfg: dict[str, Any],
        *,
        site_filter: str | None,
        now_wall: float,
    ) -> dict[str, Any]:
        root_cfg = runtime.get_config() or {}
        release_prefs = root_cfg.get("release") or {}
        use_proxy = bool(plugin_cfg.get("use_proxy", False))
        dedup_mode = str(plugin_cfg.get("dedup_mode") or "upgrade")
        hold_minutes = int(plugin_cfg.get("hold_minutes") or 0)
        max_items = int(plugin_cfg.get("max_items_per_poll") or 20)
        subscribed_titles = _subscribed_title_set(services) if plugin_cfg.get("subscriptions_only") else None

        state = services.state(self.name)
        ledger = selector.SelectionLedger(state.get("ledger"))
        recent = list(state.get("recent_items") or [])

        adapters = all_adapters()
        sites_cfg = plugin_cfg.get("sites") or {}
        target_ids = [site_filter] if site_filter else list(adapters.keys())
        site_results: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}

        total_scanned = 0
        total_fetched = 0
        total_filtered = 0
        total_dedup_skipped = 0
        total_held = 0
        total_submitted = 0
        total_duplicate_tasks = 0

        for site_id in target_ids:
            adapter = adapters.get(site_id)
            if adapter is None:
                raise ValueError(f"不支持的站点：{site_id}")
            scfg = sites_cfg.get(site_id) or {}
            if site_filter is None and not scfg.get("enabled", False):
                continue

            extra_headers = adapter.build_headers() if hasattr(adapter, "build_headers") else None

            def _fetch_html(url: str, _headers: dict[str, str] | None = extra_headers) -> str:
                if _headers:
                    try:
                        return self._fetcher(url, timeout=15.0, use_proxy=use_proxy, cfg=root_cfg, extra_headers=_headers)
                    except TypeError:
                        pass
                return self._fetcher(url, timeout=15.0, use_proxy=use_proxy, cfg=root_cfg)

            base_url = str(scfg.get("base_url") or adapter.default_base_url).rstrip("/")
            allowed_types = set(scfg.get("media_types") or ["movie", "tv"])
            site_state = dict(state.get(f"site:{site_id}") or {})
            seen_list = list(site_state.get("seen_ids") or [])
            seen_set = set(seen_list)
            watermark_id = site_state.get("watermark_id")

            summary = {
                "site": site_id,
                "label": adapter.label,
                "scanned": 0,
                "new_entries": 0,
                "fetched": 0,
                "filtered": 0,
                "dedup_skipped": 0,
                "held": 0,
                "submitted": 0,
                "duplicate_tasks": 0,
                "error": "",
            }

            try:
                entries = await asyncio.to_thread(adapter.fetch_listing, base_url, _fetch_html)
                summary["scanned"] = len(entries)
                total_scanned += len(entries)

                fresh = _select_new_entries(
                    entries,
                    watermark_id=watermark_id,
                    seen_ids=seen_set,
                    limit=max_items,
                )
                summary["new_entries"] = len(fresh)

                resolved_items: list[ResolvedItem] = []
                for idx, entry in enumerate(fresh):
                    reason = selector.listing_filter_reason(entry, plugin_cfg)
                    if reason is not None:
                        summary["filtered"] += 1
                        total_filtered += 1
                        seen_list.append(entry.entry_id)
                        seen_set.add(entry.entry_id)
                        continue

                    if idx > 0 and self._detail_spacing_sec > 0:
                        await asyncio.sleep(self._detail_spacing_sec)

                    try:
                        item = await asyncio.to_thread(adapter.resolve_entry, entry, base_url, _fetch_html)
                    except Exception as exc:  # noqa: BLE001 - 单条详情失败不阻塞整轮
                        log.warning("网页资源源 %s 解析详情失败 (%s): %s", site_id, entry.detail_url, exc)
                        continue

                    summary["fetched"] += 1
                    total_fetched += 1
                    seen_list.append(entry.entry_id)
                    seen_set.add(entry.entry_id)

                    if item is None:
                        summary["filtered"] += 1
                        total_filtered += 1
                        continue

                    item_reason = selector.item_filter_reason(
                        item,
                        plugin_cfg,
                        allowed_media_types=allowed_types,
                        subscribed_titles=subscribed_titles,
                    )
                    if item_reason is not None:
                        summary["filtered"] += 1
                        total_filtered += 1
                        continue
                    resolved_items.append(item)

                ready, dedup_skipped, held = ledger.select_batch(
                    resolved_items,
                    dedup_mode=dedup_mode,
                    hold_minutes=hold_minutes,
                    release_prefs=release_prefs,
                    now=now_wall,
                )
                summary["dedup_skipped"] = dedup_skipped
                summary["held"] = held
                total_dedup_skipped += dedup_skipped
                total_held += held

                for gkey, item in ready:
                    raw = adapter.format_raw_message(item, group_key=gkey)
                    ctx = await services.accept_message(raw)
                    if ctx is not None:
                        summary["submitted"] += 1
                        total_submitted += 1
                        recent.insert(0, self._recent_record(item, ctx.task_id, now_wall))
                    else:
                        summary["duplicate_tasks"] += 1
                        total_duplicate_tasks += 1

                # 更新水位线：取本次抓取条目与历史水位线中的最大数值 ID
                new_wm = watermark_id
                new_wm_num = _numeric_id(new_wm or "")
                for entry in fresh:
                    cur_num = _numeric_id(entry.entry_id)
                    if cur_num is not None and (new_wm_num is None or cur_num > new_wm_num):
                        new_wm_num = cur_num
                        new_wm = entry.entry_id
                if new_wm is None and entries:
                    new_wm = entries[0].entry_id

                totals = dict(site_state.get("totals") or {})
                totals["submitted"] = int(totals.get("submitted") or 0) + summary["submitted"]
                totals["filtered"] = int(totals.get("filtered") or 0) + summary["filtered"]
                totals["dedup_skipped"] = int(totals.get("dedup_skipped") or 0) + summary["dedup_skipped"]

                site_state.update({
                    "watermark_id": new_wm,
                    "seen_ids": seen_list[-MAX_SEEN_IDS:],
                    "last_run_at": now_wall,
                    "last_ok_at": now_wall,
                    "last_error": "",
                    "consecutive_errors": 0,
                    "last_summary": summary,
                    "totals": totals,
                })
                state.set(f"site:{site_id}", site_state)
            except Exception as exc:  # noqa: BLE001 - 单站点网络或结构异常隔离
                err_msg = str(exc)[:240] or type(exc).__name__
                log.warning("网页资源源 %s 抓取失败：%s", site_id, err_msg)
                summary["error"] = err_msg
                errors[site_id] = err_msg
                site_state.update({
                    "last_run_at": now_wall,
                    "last_error": err_msg,
                    "consecutive_errors": int(site_state.get("consecutive_errors") or 0) + 1,
                    "last_summary": summary,
                })
                state.set(f"site:{site_id}", site_state)

            site_results[site_id] = summary

        state.set("ledger", ledger.to_dict())
        state.set("recent_items", recent[:MAX_RECENT_ITEMS])
        state.set("last_poll_at", now_wall)

        # 顺手检查是否有到期的暂存条目（在保存当前批次账本之后，避免相互覆盖）
        flushed = await self._flush_pending_locked(services, plugin_cfg, now_wall)
        total_submitted += flushed
        final_ledger = selector.SelectionLedger(state.get("ledger"))

        if errors:
            first_err = next(iter(errors.values()))
            services.heartbeat("web_sources", status="error", event_driven=True, error=first_err, last_poll_at=now_wall)
        else:
            services.heartbeat(
                "web_sources",
                status="connected",
                event_driven=True,
                error="",
                last_poll_at=now_wall,
                last_submitted=total_submitted,
            )

        return {
            "ok": not errors,
            "polled_at": now_wall,
            "sites": site_results,
            "scanned": total_scanned,
            "fetched": total_fetched,
            "filtered": total_filtered,
            "dedup_skipped": total_dedup_skipped,
            "held": total_held,
            "submitted": total_submitted,
            "duplicate_tasks": total_duplicate_tasks,
            "pending_count": len(final_ledger.pending),
            "errors": errors,
        }

    def resolve_web_url(self, text: str, urls: list[str]) -> tuple[str, list[str]] | None:
        """支持网页端手动粘贴 btbtla.com/tdown/<id>.html 下载页链接直接提取磁力并入待确认。"""
        import re
        import urllib.parse

        plugin_cfg = self._effective_config()
        root_cfg = runtime.get_config() or {}
        use_proxy = bool(plugin_cfg.get("use_proxy", False))
        bt_cfg = (plugin_cfg.get("sites") or {}).get("btbtla") or {}
        configured_base = str(bt_cfg.get("base_url") or "https://www.btbtla.com").rstrip("/")
        configured_host = (urllib.parse.urlsplit(configured_base).hostname or "").lower()
        allowed_hosts = {"btbtla.com", "www.btbtla.com"}
        if configured_host:
            allowed_hosts.add(configured_host)

        blob = "\n".join([text or "", *(urls or [])])
        m = re.search(r"https?://([^\s/]+)/tdown/(\d+)\.html", blob, re.I)
        if not m:
            return None
        host = m.group(1).split(":", 1)[0].lower()
        if host not in allowed_hosts and not host.endswith(".btbtla.com"):
            return None

        adapter = all_adapters()["btbtla"]
        url = m.group(0)
        entry = FeedEntry(site="btbtla", entry_id=m.group(2), detail_url=url, raw_title="")
        base_url = f"{urllib.parse.urlsplit(url).scheme}://{urllib.parse.urlsplit(url).netloc}"
        try:
            item = adapter.resolve_entry(
                entry,
                base_url,
                lambda u: self._fetcher(u, timeout=15.0, use_proxy=use_proxy, cfg=root_cfg),
            )
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"解析 BT影视 页面失败：{exc}") from None
        if item is None or (not item.magnet and not item.ed2k):
            raise ValueError("未在 BT影视 页面中找到有效的磁力或电驴链接")
        raw = adapter.format_raw_message(item, group_key=selector.group_key(item))
        return raw.text, raw.urls

    def _site_fetch_params(self, site_id: str) -> tuple[Any, str, bool, float, dict[str, Any]]:
        adapter = all_adapters().get(site_id)
        if adapter is None:
            raise ValueError(f"不支持的资源站点：{site_id}")
        plugin_cfg = self._effective_config()
        root_cfg = runtime.get_config() or {}
        use_proxy = bool(plugin_cfg.get("use_proxy", False))
        timeout = float(plugin_cfg.get("timeout", 15.0) or 15.0)
        site_cfg = (plugin_cfg.get("sites") or {}).get(site_id) or {}
        base_url = str(site_cfg.get("base_url") or adapter.default_base_url).strip().rstrip("/")
        return adapter, base_url, use_proxy, timeout, root_cfg

    def _fetch_for_adapter(
        self,
        adapter: Any,
        url: str,
        *,
        timeout: float,
        use_proxy: bool,
        root_cfg: dict[str, Any],
        method: str = "GET",
        body: str | None = None,
    ) -> str:
        extra_headers = adapter.build_headers() if hasattr(adapter, "build_headers") else None
        req_method = (method or "GET").strip().upper()
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "use_proxy": use_proxy,
            "cfg": root_cfg,
        }
        if extra_headers:
            kwargs["extra_headers"] = extra_headers
        if req_method != "GET" or body is not None:
            kwargs["method"] = req_method
            kwargs["body"] = body
        try:
            return self._fetcher(url, **kwargs)
        except TypeError:
            # 兼容测试替身 fetcher 不接受 extra_headers / method / body
            kwargs.pop("extra_headers", None)
            if req_method == "GET" and body is None:
                kwargs.pop("method", None)
                kwargs.pop("body", None)
            return self._fetcher(url, **kwargs)

    def list_searchable_sites(self) -> list[dict[str, Any]]:
        """列出所有支持站内搜索的网页资源站（内置 + 配有 search.path 的自定义 YAML 模板）。"""
        plugin_cfg = self._effective_config()
        sites_cfg = plugin_cfg.get("sites") or {}
        out: list[dict[str, Any]] = []
        for adapter in list_adapters():
            if isinstance(adapter, YamlSiteAdapter):
                if not adapter.supports_search:
                    continue
            elif getattr(adapter, "parse_search", None) is None:
                continue
            scfg = sites_cfg.get(adapter.site_id) or {}
            out.append({
                "id": adapter.site_id,
                "label": adapter.label,
                "enabled": bool(scfg.get("enabled", False)),
                "custom": bool(getattr(adapter, "is_custom_yaml", False)),
            })
        return out

    def search_site(self, site_id: str, query: str) -> list[dict[str, Any]]:
        """通过指定站点适配器执行站内搜索，返回统一影视卡片列表（快速 8s 超时不拖慢界面）。"""
        import urllib.parse

        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        if isinstance(adapter, YamlSiteAdapter):
            if not adapter.supports_search:
                raise ValueError(f"站点「{adapter.label}」未配置 search.path，暂不支持站内搜索")
            method, url, body = adapter.build_search_request(base_url, query)
            html_text = self._fetch_for_adapter(
                adapter,
                url,
                timeout=min(timeout, 8.0),
                use_proxy=use_proxy,
                root_cfg=root_cfg,
                method=method,
                body=body,
            )
            return list(adapter.parse_search(html_text, base_url))

        parse_search = getattr(adapter, "parse_search", None)
        if parse_search is None:
            raise ValueError(f"站点 {site_id} 暂不支持站内搜索")
        url = f"{base_url}/search/{urllib.parse.quote(query)}"
        html_text = self._fetch_for_adapter(adapter, url, timeout=min(timeout, 8.0), use_proxy=use_proxy, root_cfg=root_cfg)
        return list(parse_search(html_text, base_url))

    def fetch_site_resource(self, site_id: str, resource_id: str) -> dict[str, Any]:
        """拉取指定站点作品页的可选种子版本列表（内置站点与自定义 YAML 站点统一支持）。"""
        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        if isinstance(adapter, YamlSiteAdapter):
            entry = adapter.get_cached_search_entry(resource_id)
            if entry is None:
                raise ValueError(f"未找到「{adapter.label}」该搜索结果的缓存上下文，请重新搜索后再点击")
            detail_html: str | None = None
            pre_has_link = bool(entry.extra.get("magnet") or entry.extra.get("ed2k"))
            if not (adapter.search_mode == "rss" and adapter.magnet_in_feed and pre_has_link):
                if entry.detail_url and not entry.detail_url.startswith(("magnet:", "ed2k:")):
                    try:
                        detail_html = self._fetch_for_adapter(
                            adapter, entry.detail_url, timeout=min(timeout, 12.0), use_proxy=use_proxy, root_cfg=root_cfg,
                        )
                    except Exception as exc:  # noqa: BLE001
                        raise ValueError(f"读取「{adapter.label}」详情页失败：{exc}") from None
            resource, resolved_map = adapter.extract_work_downloads(entry, detail_html, base_url)
            now = time.monotonic()
            for item_id, parsed_item in resolved_map.items():
                if len(self._resolved_cache) > 400:
                    self._resolved_cache.clear()
                self._resolved_cache[(site_id, item_id)] = (now, parsed_item)
                if parsed_item.magnet:
                    if len(self._hash_cache) > 400:
                        self._hash_cache.clear()
                    self._hash_cache[(site_id, item_id)] = (now, parsed_item.magnet)
            return resource

        parse_work = getattr(adapter, "parse_work_downloads", None)
        if parse_work is None:
            raise ValueError(f"站点 {site_id} 暂不支持读取作品种子列表")
        if not resource_id.isdigit():
            raise ValueError(f"无效的 {adapter.label} 作品编号")
        url = f"{base_url}/detail/{resource_id}.html"
        try:
            html_text = self._fetch_for_adapter(adapter, url, timeout=min(timeout, 10.0), use_proxy=use_proxy, root_cfg=root_cfg)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"读取 {adapter.label} 详情失败：{exc}") from None
        return dict(parse_work(html_text, resource_id, base_url))

    def probe_site_hashes(self, site_id: str, item_ids: list[str]) -> dict[str, str]:
        """并发提取候选条目的磁力链接/infohash（最多 12 条，带 5 分钟缓存）供 Tracker 测活，并同步缓存详情解析结果。"""
        import concurrent.futures

        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        is_yaml = isinstance(adapter, YamlSiteAdapter)
        if is_yaml:
            wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))[:12]
        else:
            wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip().isdigit()))[:12]
        if not wanted:
            return {}

        now = time.monotonic()
        out: dict[str, str] = {}
        missing: list[str] = []
        for tid in wanted:
            cached = self._hash_cache.get((site_id, tid))
            if cached and now - cached[0] < 300.0:
                out[tid] = cached[1]
            else:
                res_cached = self._resolved_cache.get((site_id, tid))
                if res_cached and now - res_cached[0] < 300.0 and res_cached[1].magnet:
                    out[tid] = res_cached[1].magnet
                elif not is_yaml:
                    missing.append(tid)

        if not missing:
            return out

        def _fetch_one(tid: str) -> tuple[str, str, ResolvedItem | None]:
            detail_url = f"{base_url}/tdown/{tid}.html"
            entry = FeedEntry(site=site_id, entry_id=tid, detail_url=detail_url, raw_title="")
            for attempt in range(2):
                try:
                    html_text = self._fetch_for_adapter(
                        adapter, detail_url, timeout=min(max(timeout, 8.0), 10.0), use_proxy=use_proxy, root_cfg=root_cfg,
                    )
                    parsed_item = adapter.parse_detail(html_text, entry, base_url)
                    if parsed_item and (parsed_item.magnet or parsed_item.ed2k):
                        return tid, parsed_item.magnet or "", parsed_item
                    return tid, "", None
                except Exception:  # noqa: BLE001
                    if attempt == 0:
                        time.sleep(0.25)
            return tid, "", None

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(missing))) as pool:
            for tid, magnet, parsed_item in pool.map(_fetch_one, missing):
                if parsed_item is not None:
                    if len(self._resolved_cache) > 400:
                        self._resolved_cache.clear()
                    self._resolved_cache[(site_id, tid)] = (now, parsed_item)
                if magnet:
                    out[tid] = magnet
                    if len(self._hash_cache) > 400:
                        self._hash_cache.clear()
                    self._hash_cache[(site_id, tid)] = (now, magnet)
        return out

    def resolve_site_items(
        self,
        site_id: str,
        resource_id: str,
        item_ids: list[str],
        *,
        season: int | None = None,
    ) -> dict[str, Any]:
        """批量并发解析选中下载页的磁力/电驴并组装结构化投递载荷（复用测活缓存 + 瞬断自动重试）。"""
        import concurrent.futures

        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        is_yaml = isinstance(adapter, YamlSiteAdapter)
        if is_yaml:
            wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))
        else:
            wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip().isdigit()))
        if not wanted:
            raise ValueError("请至少选择一条资源")
        if len(wanted) > 30:
            raise ValueError(f"单次最多选择 30 条 {adapter.label} 种子")

        now = time.monotonic()

        def _fetch_item(tid: str) -> ResolvedItem | None:
            cached = self._resolved_cache.get((site_id, tid))
            if cached and now - cached[0] < 300.0:
                return cached[1]
            if is_yaml:
                return None
            detail_url = f"{base_url}/tdown/{tid}.html"
            entry = FeedEntry(site=site_id, entry_id=tid, detail_url=detail_url, raw_title="")
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    html_text = self._fetch_for_adapter(
                        adapter, detail_url, timeout=max(timeout, 12.0), use_proxy=use_proxy, root_cfg=root_cfg,
                    )
                    parsed_item = adapter.parse_detail(html_text, entry, base_url)
                    if parsed_item and (parsed_item.magnet or parsed_item.ed2k):
                        if len(self._resolved_cache) > 400:
                            self._resolved_cache.clear()
                        self._resolved_cache[(site_id, tid)] = (time.monotonic(), parsed_item)
                        if parsed_item.magnet:
                            self._hash_cache[(site_id, tid)] = (time.monotonic(), parsed_item.magnet)
                        return parsed_item
                    return None
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if attempt == 0:
                        time.sleep(0.4)
            if last_exc is not None:
                raise last_exc
            return None

        resolved_items: list[ResolvedItem] = []
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(wanted))) as pool:
                for item in pool.map(_fetch_item, wanted):
                    if item is not None:
                        resolved_items.append(item)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"读取 {adapter.label} 下载页失败：{exc}") from None

        if not resolved_items:
            raise ValueError(f"未能从选中的 {adapter.label} 条目中提取到有效磁力或电驴链接（如缓存已过期请重新点开资源页）")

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

        source_url = first.detail_url or (f"{base_url}/detail/{resource_id}.html" if not is_yaml else base_url)
        lines = [header, f"来源：{adapter.label} {source_url}"]
        urls: list[str] = []
        for it in resolved_items:
            link = it.magnet or it.ed2k
            if not link:
                continue
            size_part = f" ({it.size_text})" if it.size_text else ""
            lines.append(f"- {it.release_title}{size_part}")
            lines.append(link)
            urls.append(link)

        return {
            "text": "\n".join(lines),
            "urls": urls,
            "source": site_id,
            "extra": {
                "web_source": site_id,
                "web_source_work_id": str(resource_id),
                "web_source_item_ids": [it.entry_id for it in resolved_items],
                "structured_media": {
                    "title": title,
                    "media_type": media_type,
                    "year": year,
                    "season": None if media_type == "movie" else eff_season,
                    "episodes": [] if media_type == "movie" else all_eps,
                    "resolution": first.resolution,
                    "size": first.size_text if len(resolved_items) == 1 else None,
                    "source_label": adapter.label,
                },
            },
        }

    def lookup_metadata(
        self,
        title: str,
        *,
        year: int | None = None,
        original_title: str = "",
    ) -> dict[str, Any] | None:
        """TMDB 未命中时的免登录兜底：仅当 btbtla 站点启用时反查补全海报、剧情简介与类型。"""
        import re
        import urllib.parse
        from difflib import SequenceMatcher

        clean_title = (title or "").strip()
        if not clean_title:
            return None

        plugin_cfg = self._effective_config()
        bt_cfg = (plugin_cfg.get("sites") or {}).get("btbtla") or {}
        if not bt_cfg.get("enabled", False):
            return None

        cache_key = (tmdb.normalize(clean_title), year)
        now = time.monotonic()
        cached = self._meta_cache.get(cache_key)
        if cached and now - cached[0] < 24 * 3600:
            return dict(cached[1]) if cached[1] is not None else None

        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params("btbtla")
        parse_search = getattr(adapter, "parse_search", None)
        if parse_search is None:
            return None

        wanted_norms = [tmdb.normalize(q) for q in (clean_title, original_title) if q and tmdb.normalize(q)]
        best: tuple[float, dict[str, Any]] | None = None
        for query_text in dict.fromkeys(q.strip() for q in (clean_title, original_title) if q and q.strip()):
            try:
                url = f"{base_url}/search/{urllib.parse.quote(query_text)}"
                html_text = self._fetch_for_adapter(adapter, url, timeout=min(timeout, 8.0), use_proxy=use_proxy, root_cfg=root_cfg)
                candidates = parse_search(html_text, base_url)
            except Exception as exc:  # noqa: BLE001
                log.debug("BT影视 元数据兜底查询「%s」失败：%s", query_text, exc)
                continue
            for item in candidates:
                cand_title = str(item.get("title") or "").strip()
                # 去掉「第一季」「第2季」后缀比对作品主名
                cand_base = re.sub(r"\s*第[一二三四五六七八九十\d]+季\s*$", "", cand_title).strip()
                cand_norm = tmdb.normalize(cand_base or cand_title)
                if not cand_norm:
                    continue
                sim = max((SequenceMatcher(None, w, cand_norm).ratio() for w in wanted_norms), default=0.0)
                if cand_norm in wanted_norms:
                    sim = 1.0
                item_year = item.get("year")
                if year and item_year and abs(int(year) - int(item_year)) > 1:
                    continue
                if sim < 0.88:
                    continue
                score = sim + (0.05 if year and item_year == year else 0.0)
                if best is None or score > best[0]:
                    best = (score, item)
            if best and best[0] >= 1.0:
                break

        result: dict[str, Any] | None = None
        if best is not None:
            hit = best[1]
            raw_cat = str(hit.get("category") or "")
            genres = [g.strip() for g in re.split(r"[,，/、]+", raw_cat) if g.strip()][:6]
            result = {
                "source": "BT影视",
                "poster": str(hit.get("poster") or "").strip(),
                "overview": str(hit.get("overview") or "").strip()[:500],
                "genres": genres,
                "original_title": str(hit.get("original_title") or "").strip(),
                "year": hit.get("year"),
            }
            if not result["poster"] and not result["overview"]:
                result = None

        if len(self._meta_cache) > 512:
            self._meta_cache.clear()
        self._meta_cache[cache_key] = (now, result)
        return dict(result) if result is not None else None

    # ------------------------------------------------------------------ #
    # 管理台动作（ui_actions）
    # ------------------------------------------------------------------ #
    def status(self, payload: dict[str, Any]) -> dict[str, Any]:
        services = runtime.services()
        state = services.state(self.name)
        plugin_cfg = self._effective_config()
        ledger = selector.SelectionLedger(state.get("ledger"))
        sites_cfg = plugin_cfg.get("sites") or {}

        sites_info: list[dict[str, Any]] = []
        for adapter in list_adapters():
            sstate = state.get(f"site:{adapter.site_id}") or {}
            scfg = sites_cfg.get(adapter.site_id) or {}
            sites_info.append({
                "site_id": adapter.site_id,
                "label": adapter.label,
                "description": adapter.description,
                "enabled": bool(scfg.get("enabled", False)),
                "custom": bool(getattr(adapter, "is_custom_yaml", False)),
                "base_url": scfg.get("base_url") or adapter.default_base_url,
                "watermark_id": sstate.get("watermark_id"),
                "last_run_at": sstate.get("last_run_at"),
                "last_ok_at": sstate.get("last_ok_at"),
                "last_error": sstate.get("last_error") or "",
                "consecutive_errors": int(sstate.get("consecutive_errors") or 0),
                "last_summary": sstate.get("last_summary"),
                "totals": sstate.get("totals") or {"submitted": 0, "filtered": 0, "dedup_skipped": 0},
            })

        return {
            "last_poll_at": state.get("last_poll_at"),
            "pending_count": len(ledger.pending),
            "tracked_groups": len(ledger.best_sent),
            "sites": sites_info,
            "yaml_errors": yaml_load_errors(),
            "recent_items": list(state.get("recent_items") or [])[:10],
        }

    async def fetch_now(self, payload: dict[str, Any]) -> dict[str, Any]:
        site_filter = payload.get("site")
        adapters = all_adapters()
        if site_filter is not None and (type(site_filter) is not str or site_filter not in adapters):
            raise ValueError("site 参数必须是已支持的站点标识")
        async with self._poll_lock:
            services = runtime.services()
            plugin_cfg = self._effective_config()
            now_wall = time.time()
            result = await self._poll_all_locked(services, plugin_cfg, site_filter=site_filter, now_wall=now_wall)
            interval_min = int(plugin_cfg.get("poll_interval_minutes") or 0)
            if interval_min > 0:
                self._next_poll_at = time.monotonic() + interval_min * 60
            return result

    def reset_state(self, payload: dict[str, Any]) -> dict[str, Any]:
        """重置水位线与优选账本（可按站点或全部清除）。"""
        site_filter = payload.get("site")
        adapters = all_adapters()
        if site_filter is not None and (type(site_filter) is not str or site_filter not in adapters):
            raise ValueError("site 参数必须是已支持的站点标识")
        services = runtime.services()
        state = services.state(self.name)
        targets = [site_filter] if site_filter else list(adapters.keys())
        for sid in targets:
            state.delete(f"site:{sid}")
        if site_filter is None:
            state.delete("ledger")
            state.delete("recent_items")
            state.delete("last_poll_at")
        self._next_poll_at = 0.0
        return {"ok": True, "cleared_sites": targets}

    def list_yaml_templates(self, payload: dict[str, Any]) -> dict[str, Any]:
        """列举用户 data/sites/*.yaml 自定义模板及仓库内置示例。"""
        from ...core import paths

        directory = sites_dir()
        templates: list[dict[str, Any]] = []
        if directory.is_dir():
            import yaml

            for p in sorted(directory.iterdir()):
                if (
                    not p.is_file()
                    or p.suffix.lower() not in (".yaml", ".yml")
                    or p.name.startswith("_")
                    or p.name.endswith(".example")
                ):
                    continue
                content = p.read_text(encoding="utf-8", errors="replace")
                site_id = p.stem
                label = site_id
                try:
                    raw = yaml.safe_load(content)
                    if isinstance(raw, dict):
                        site_id = str(raw.get("id") or site_id).strip().lower()
                        label = str(raw.get("label") or site_id).strip()
                except Exception:  # noqa: BLE001
                    pass
                templates.append({
                    "site_id": site_id,
                    "label": label,
                    "file": p.name,
                    "content": content,
                })

        examples_dir = paths.PROJECT_ROOT / "sites"
        html_example = ""
        rss_example = ""
        for fname, key in (("custom_site.yaml.example", "html"), ("rss_site.yaml.example", "rss")):
            fpath = examples_dir / fname
            if fpath.is_file():
                text = fpath.read_text(encoding="utf-8", errors="replace")
                if key == "html":
                    html_example = text
                else:
                    rss_example = text

        return {
            "sites_dir": str(directory),
            "templates": templates,
            "examples": {
                "html": html_example,
                "rss": rss_example,
            },
            "yaml_errors": yaml_load_errors(),
        }

    def save_yaml_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验并保存用户自定义 YAML 资源站模板到 data/sites/<id>.yaml（立即生效）。"""
        import re
        import yaml

        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("请粘贴或上传有效的 YAML 配置内容")
        # 兼容 Windows UTF-8 BOM 与 AI 输出自带的 ```yaml ... ``` 代码块围栏
        cleaned = content.lstrip("\ufeff").strip()
        fence_match = re.match(r"^```(?:ya?ml)?\s*\r?\n(.*?)\r?\n```\s*$", cleaned, re.S | re.I)
        if fence_match:
            cleaned = fence_match.group(1).strip()
        if not cleaned:
            raise ValueError("请粘贴或上传有效的 YAML 配置内容")
        if len(cleaned.encode("utf-8")) > 64_000:
            raise ValueError("YAML 内容过长（最多 64 KB）")
        try:
            raw = yaml.safe_load(cleaned)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            hint = (
                "（提示：包含 \\d、\\s、\\. 等正则反斜杠时，请用单引号 '...' 包裹，不要用双引号 \"...\"）"
                if "unknown escape character" in msg.lower()
                else ""
            )
            raise ValueError(f"YAML 语法解析失败：{msg}{hint}") from None
        if not isinstance(raw, dict):
            raise ValueError("YAML 顶层必须是键值对对象")

        adapter = YamlSiteAdapter(raw)
        if adapter.site_id == "btbtla":
            raise ValueError("站点 ID 不能与内置站点 btbtla 重名，请更换一个新的 id")

        directory = sites_dir()
        directory.mkdir(parents=True, exist_ok=True)
        prev_id = str(payload.get("previous_id") or "").strip().lower()
        target = directory / f"{adapter.site_id}.yaml"
        target.write_text(cleaned.rstrip() + "\n", encoding="utf-8")

        if prev_id and prev_id != adapter.site_id:
            for ext in (".yaml", ".yml"):
                old = directory / f"{prev_id}{ext}"
                if old.is_file():
                    old.unlink(missing_ok=True)

        reload_yaml_adapters()
        return {
            "ok": True,
            "site_id": adapter.site_id,
            "label": adapter.label,
            "file": target.name,
        }

    def delete_yaml_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        """删除用户自定义的 YAML 资源站模板（不影响内置站点）。"""
        site_id = str(payload.get("site_id") or "").strip().lower()
        if not site_id or "/" in site_id or "\\" in site_id or ".." in site_id:
            raise ValueError("无效的站点 ID")
        if site_id == "btbtla":
            raise ValueError("内置站点无法删除，如需停用请关闭开关")

        directory = sites_dir()
        removed = False
        if directory.is_dir():
            import yaml

            for p in list(directory.iterdir()):
                if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml"):
                    continue
                matched = p.stem.lower() == site_id
                if not matched:
                    try:
                        raw = yaml.safe_load(p.read_text(encoding="utf-8", errors="replace"))
                        if isinstance(raw, dict) and str(raw.get("id") or "").strip().lower() == site_id:
                            matched = True
                    except Exception:  # noqa: BLE001
                        pass
                if matched:
                    p.unlink(missing_ok=True)
                    removed = True

        reload_yaml_adapters()
        return {"ok": True, "site_id": site_id, "removed": removed}
