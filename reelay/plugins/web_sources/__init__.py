"""网页资源源自动抓取插件（``plugins.web_sources``）。

- 主仓零硬编码站点，所有资源站由用户通过 ``data/sites/*.yaml`` 按需导入（支持管理台上传或从仓库链接一键导入）；
- 支持站点级用途解耦（``poll_enabled`` 定时抓取 / ``search_enabled`` 聚合搜片）与站点级代理模式（``inherit`` / ``proxy`` / ``direct``）；
- 提供单站 Dry-Run ``test_site`` 诊断能力，不写水位线、不向审片队列写入脏数据；
- 内置水位线增量抓取、三层异步版本优选（硬过滤 → 同轮聚合 → 跨轮高配递进 + 可选延迟汇总窗口），
  复用 Reelay 原生 ``release.compare`` 偏好设置与完整识别/订阅/审批/入库链路。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.parse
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


def _resolve_proxy(plugin_cfg: dict[str, Any], site_cfg: dict[str, Any], adapter: Any = None) -> bool:
    """按站点 proxy_mode（inherit / proxy / direct）解析本次抓取是否走代理。"""
    mode = str(site_cfg.get("proxy_mode") or "").strip().lower()
    if not mode and adapter is not None:
        mode = str(getattr(adapter, "default_proxy_mode", "inherit") or "inherit").strip().lower()
    if mode == "proxy":
        return True
    if mode == "direct":
        return False
    return bool(plugin_cfg.get("use_proxy", False))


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
        "定时抓取或聚合搜索自定义 YAML 模板（data/sites/*.yaml）配置的 RSS / HTML 影视资源站，"
        "提取磁力链接并按版本偏好自动优选，与 Telegram 监听并行进入同一套审批与入库链路。"
    )
    ui_config_type = "web_sources"
    ui_actions = (
        "status",
        "fetch_now",
        "test_site",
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
        "broadcast_sources": "broadcast_source_ids",
        "site_summary": "site_summary",
        "save_web_site_yaml": "save_yaml_template",
        "reload_web_sites": "reload_sites",
    }

    def reload_sites(self) -> None:
        reload_yaml_adapters()

    def __init__(self) -> None:
        self._poll_lock = asyncio.Lock()
        self._next_poll_at: float = 0.0
        self._detail_spacing_sec: float = DETAIL_SPACING_SEC
        self._fetcher = http_client.fetch_html
        self._bytes_fetcher = http_client.fetch_bytes
        self._meta_cache: dict[tuple[str, int | None], tuple[float, dict[str, Any] | None]] = {}
        self._hash_cache: dict[tuple[str, str], tuple[float, str]] = {}
        self._resolved_cache: dict[tuple[str, str], tuple[float, ResolvedItem]] = {}

    def _effective_config(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        root = cfg if cfg is not None else runtime.get_config()
        section = dict(settings.DEFAULTS)
        adapters = all_adapters()
        merged_sites: dict[str, dict[str, Any]] = {
            sid: dict(sdef, media_types=list(sdef["media_types"]))
            for sid, sdef in settings.SITE_DEFAULTS.items()
        }
        for sid, adapter in adapters.items():
            if sid not in merged_sites:
                default_enabled = bool(getattr(adapter, "default_enabled", True))
                merged_sites[sid] = {
                    "enabled": default_enabled,
                    "poll_enabled": bool(getattr(adapter, "default_poll_enabled", default_enabled)),
                    "search_enabled": bool(getattr(adapter, "default_search_enabled", True)),
                    "proxy_mode": str(getattr(adapter, "default_proxy_mode", "inherit") or "inherit"),
                    "base_url": adapter.default_base_url,
                    "media_types": list(getattr(adapter, "default_media_types", ["movie", "tv"])),
                }
        section["sites"] = merged_sites

        raw = runtime.plugin_config(self.name, root)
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

    def broadcast_source_ids(self) -> set[str]:
        """所有已加载网页资源站均视作广播源（未单独配置 approval_mode 时默认人工确认）。"""
        return set(all_adapters().keys())

    def site_summary(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        """供设置首页快速展示真实站点数量（不依赖 config.yaml 里是否已写入 sites 字段）。"""
        plugin_cfg = self._effective_config(cfg)
        sites_cfg = plugin_cfg.get("sites") or {}
        adapters = list_adapters()
        total = len(adapters)
        enabled = 0
        poll_enabled = 0
        search_enabled = 0
        for adapter in adapters:
            scfg = sites_cfg.get(adapter.site_id) or {}
            if not scfg.get("enabled", False):
                continue
            enabled += 1
            if scfg.get("poll_enabled", True):
                poll_enabled += 1
            supports_search = (
                adapter.supports_search
                if isinstance(adapter, YamlSiteAdapter)
                else getattr(adapter, "parse_search", None) is not None
            )
            if supports_search and scfg.get("search_enabled", True):
                search_enabled += 1
        return {
            "total": total,
            "enabled": enabled,
            "poll_enabled": poll_enabled,
            "search_enabled": search_enabled,
        }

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
            await self._flush_pending_locked(services, plugin_cfg, now_wall)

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
            if site_filter is None:
                if not scfg.get("enabled", False) or not scfg.get("poll_enabled", True):
                    continue

            site_use_proxy = _resolve_proxy(plugin_cfg, scfg, adapter)
            extra_headers = adapter.build_headers() if hasattr(adapter, "build_headers") else None

            def _fetch_html(
                url: str,
                _headers: dict[str, str] | None = extra_headers,
                _use_proxy: bool = site_use_proxy,
            ) -> str:
                if _headers:
                    try:
                        return self._fetcher(url, timeout=15.0, use_proxy=_use_proxy, cfg=root_cfg, extra_headers=_headers)
                    except TypeError:
                        pass
                return self._fetcher(url, timeout=15.0, use_proxy=_use_proxy, cfg=root_cfg)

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
                        if isinstance(adapter, YamlSiteAdapter):
                            def _fetch_bytes(
                                url: str,
                                _a: Any = adapter,
                                _p: bool = site_use_proxy,
                            ) -> bytes:
                                return self._fetch_bytes_for_adapter(
                                    _a, url, timeout=15.0, use_proxy=_p, root_cfg=root_cfg,
                                )

                            item = await asyncio.to_thread(
                                adapter.resolve_entry,
                                entry,
                                base_url,
                                _fetch_html,
                                fetch_bytes=_fetch_bytes,
                            )
                        else:
                            item = await asyncio.to_thread(adapter.resolve_entry, entry, base_url, _fetch_html)
                    except Exception as exc:  # noqa: BLE001 - 单条详情失败不阻塞整轮
                        log.warning(
                            "网页资源源 %s 解析详情失败 (%s): %s",
                            site_id,
                            entry.detail_url,
                            http_client.format_fetch_error(exc, used_proxy=site_use_proxy),
                        )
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
                err_msg = http_client.format_fetch_error(exc, used_proxy=site_use_proxy)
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
        """通用页面链接识别：当粘贴的链接匹配任意已加载资源站域名时，自动抓取详情页提取磁力。"""
        plugin_cfg = self._effective_config()
        root_cfg = runtime.get_config() or {}
        sites_cfg = plugin_cfg.get("sites") or {}
        blob = "\n".join([text or "", *(urls or [])])
        found_urls = re.findall(r"https?://[^\s<>\"'）)]+", blob, re.I)
        if not found_urls:
            return None

        adapters = all_adapters()
        for url in found_urls:
            parsed_url = urllib.parse.urlsplit(url)
            host = (parsed_url.hostname or "").lower()
            if not host:
                continue
            for sid, adapter in adapters.items():
                scfg = sites_cfg.get(sid) or {}
                configured_base = str(scfg.get("base_url") or adapter.default_base_url).rstrip("/")
                base_host = (urllib.parse.urlsplit(configured_base).hostname or "").lower()
                default_host = (urllib.parse.urlsplit(adapter.default_base_url).hostname or "").lower()
                candidates = {h for h in (base_host, default_host) if h}
                if host not in candidates and not any(
                    host.endswith("." + h.removeprefix("www.")) for h in candidates if h.removeprefix("www.")
                ):
                    continue
                use_proxy = _resolve_proxy(plugin_cfg, scfg, adapter)
                entry_id = re.search(r"(\d{4,})", parsed_url.path)
                entry = FeedEntry(
                    site=sid,
                    entry_id=entry_id.group(1) if entry_id else "manual",
                    detail_url=url,
                    raw_title="",
                )
                base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
                try:
                    if isinstance(adapter, YamlSiteAdapter):
                        item = adapter.resolve_entry(
                            entry,
                            base_url,
                            lambda u, _a=adapter, _p=use_proxy: self._fetch_for_adapter(
                                _a, u, timeout=15.0, use_proxy=_p, root_cfg=root_cfg
                            ),
                            fetch_bytes=lambda u, _a=adapter, _p=use_proxy: self._fetch_bytes_for_adapter(
                                _a, u, timeout=15.0, use_proxy=_p, root_cfg=root_cfg
                            ),
                        )
                    else:
                        item = adapter.resolve_entry(
                            entry,
                            base_url,
                            lambda u, _a=adapter, _p=use_proxy: self._fetch_for_adapter(
                                _a, u, timeout=15.0, use_proxy=_p, root_cfg=root_cfg
                            ),
                        )
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(
                        f"解析「{adapter.label}」页面失败：{http_client.format_fetch_error(exc, used_proxy=use_proxy)}"
                    ) from None
                if item is None or (not item.magnet and not item.ed2k):
                    raise ValueError(f"未在「{adapter.label}」页面中找到有效的磁力或电驴链接")
                raw = adapter.format_raw_message(item, group_key=selector.group_key(item))
                return raw.text, raw.urls
        return None

    def _site_fetch_params(self, site_id: str) -> tuple[Any, str, bool, float, dict[str, Any]]:
        adapter = all_adapters().get(site_id)
        if adapter is None:
            raise ValueError(f"不支持的资源站点：{site_id}")
        plugin_cfg = self._effective_config()
        root_cfg = runtime.get_config() or {}
        site_cfg = (plugin_cfg.get("sites") or {}).get(site_id) or {}
        use_proxy = _resolve_proxy(plugin_cfg, site_cfg, adapter)
        timeout = float(plugin_cfg.get("timeout", 15.0) or 15.0)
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
            kwargs.pop("extra_headers", None)
            if req_method == "GET" and body is None:
                kwargs.pop("method", None)
                kwargs.pop("body", None)
            return self._fetcher(url, **kwargs)

    def _fetch_bytes_for_adapter(
        self,
        adapter: Any,
        url: str,
        *,
        timeout: float,
        use_proxy: bool,
        root_cfg: dict[str, Any],
        max_bytes: int = 2 * 1024 * 1024,
    ) -> bytes:
        """复用站点代理模式、自定义 headers 与 cookie_env 下载二进制附件（如 .torrent），限制最大体积。"""
        extra_headers = adapter.build_headers() if hasattr(adapter, "build_headers") else None
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "use_proxy": use_proxy,
            "cfg": root_cfg,
            "max_bytes": max_bytes,
        }
        if extra_headers:
            kwargs["extra_headers"] = extra_headers
        try:
            res = self._bytes_fetcher(url, **kwargs)
        except TypeError:
            kwargs.pop("extra_headers", None)
            kwargs.pop("max_bytes", None)
            res = self._bytes_fetcher(url, **kwargs)
        if isinstance(res, tuple):
            return bytes(res[0])
        return bytes(res)

    def list_searchable_sites(self) -> list[dict[str, Any]]:
        """列出所有支持站内搜索的网页资源站（自定义 YAML 模板）。"""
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
            is_enabled = bool(scfg.get("enabled", False)) and bool(scfg.get("search_enabled", True))
            out.append({
                "id": adapter.site_id,
                "label": adapter.label,
                "enabled": is_enabled,
                "custom": bool(getattr(adapter, "is_custom_yaml", False)),
            })
        return out

    def search_site(self, site_id: str, query: str) -> list[dict[str, Any]]:
        """通过指定站点适配器执行站内搜索，返回统一影视卡片列表。"""
        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        if isinstance(adapter, YamlSiteAdapter):
            if not adapter.supports_search:
                raise ValueError(f"站点「{adapter.label}」未配置 search.path，暂不支持站内搜索")
            method, url, body = adapter.build_search_request(base_url, query)
            try:
                html_text = self._fetch_for_adapter(
                    adapter,
                    url,
                    timeout=min(timeout, 10.0),
                    use_proxy=use_proxy,
                    root_cfg=root_cfg,
                    method=method,
                    body=body,
                )
            except Exception as exc:  # noqa: BLE001
                raise ValueError(http_client.format_fetch_error(exc, used_proxy=use_proxy)) from None
            return list(adapter.parse_search(html_text, base_url))

        parse_search = getattr(adapter, "parse_search", None)
        if parse_search is None:
            raise ValueError(f"站点 {site_id} 暂不支持站内搜索")
        url = f"{base_url}/search/{urllib.parse.quote(query)}"
        try:
            html_text = self._fetch_for_adapter(adapter, url, timeout=min(timeout, 10.0), use_proxy=use_proxy, root_cfg=root_cfg)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(http_client.format_fetch_error(exc, used_proxy=use_proxy)) from None
        return list(parse_search(html_text, base_url))

    def fetch_site_resource(self, site_id: str, resource_id: str) -> dict[str, Any]:
        """拉取指定站点作品页的可选种子版本列表（单层与二层 YAML 站点统一支持）。"""
        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        if isinstance(adapter, YamlSiteAdapter):
            entry = adapter.get_cached_search_entry(resource_id)
            if entry is None:
                fallback_url = adapter.build_work_url(base_url, resource_id)
                if fallback_url:
                    entry = FeedEntry(site=site_id, entry_id=resource_id, detail_url=fallback_url, raw_title="")
                else:
                    raise ValueError(f"未找到「{adapter.label}」该搜索结果的缓存上下文，请重新搜索后再点击")
            detail_html: str | None = None
            pre_has_link = bool(entry.extra.get("magnet") or entry.extra.get("ed2k"))
            if adapter.has_sub_items or not (adapter.search_mode == "rss" and adapter.magnet_in_feed and pre_has_link):
                if entry.detail_url and not entry.detail_url.startswith(("magnet:", "ed2k:")):
                    try:
                        detail_html = self._fetch_for_adapter(
                            adapter, entry.detail_url, timeout=min(timeout, 12.0), use_proxy=use_proxy, root_cfg=root_cfg,
                        )
                    except Exception as exc:  # noqa: BLE001
                        raise ValueError(
                            f"读取「{adapter.label}」详情页失败：{http_client.format_fetch_error(exc, used_proxy=use_proxy)}"
                        ) from None
            resource, resolved_map = adapter.extract_work_downloads(
                entry,
                detail_html,
                base_url,
                fetch_bytes=lambda u, _a=adapter, _p=use_proxy: self._fetch_bytes_for_adapter(
                    _a, u, timeout=min(timeout, 12.0), use_proxy=_p, root_cfg=root_cfg,
                ),
            )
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
        url = f"{base_url}/detail/{resource_id}.html"
        try:
            html_text = self._fetch_for_adapter(adapter, url, timeout=min(timeout, 10.0), use_proxy=use_proxy, root_cfg=root_cfg)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"读取 {adapter.label} 详情失败：{http_client.format_fetch_error(exc, used_proxy=use_proxy)}") from None
        return dict(parse_work(html_text, resource_id, base_url))

    def probe_site_hashes(self, site_id: str, item_ids: list[str]) -> dict[str, str]:
        """并发提取候选条目的磁力链接/infohash（最多 12 条，带 5 分钟缓存）供 Tracker 测活。"""
        import concurrent.futures

        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))[:12]
        if not wanted:
            return {}

        now = time.monotonic()
        out: dict[str, str] = {}
        missing: list[tuple[str, FeedEntry]] = []
        for tid in wanted:
            cached = self._hash_cache.get((site_id, tid))
            if cached and now - cached[0] < 300.0:
                out[tid] = cached[1]
                continue
            res_cached = self._resolved_cache.get((site_id, tid))
            if res_cached and now - res_cached[0] < 300.0 and res_cached[1].magnet:
                out[tid] = res_cached[1].magnet
                continue
            if isinstance(adapter, YamlSiteAdapter):
                sub = adapter.get_cached_sub_entry(tid)
                if sub is not None and sub.detail_url:
                    missing.append((tid, sub))

        if not missing:
            return out

        def _fetch_one(pair: tuple[str, FeedEntry]) -> tuple[str, str, ResolvedItem | None]:
            tid, entry = pair
            try:
                html_text = self._fetch_for_adapter(
                    adapter, entry.detail_url, timeout=min(max(timeout, 8.0), 10.0), use_proxy=use_proxy, root_cfg=root_cfg,
                )
                parsed_item = adapter.parse_detail(
                    html_text,
                    entry,
                    base_url,
                    fetch_bytes=lambda u, _a=adapter, _p=use_proxy: self._fetch_bytes_for_adapter(
                        _a, u, timeout=min(max(timeout, 8.0), 10.0), use_proxy=_p, root_cfg=root_cfg,
                    ),
                )
                if parsed_item and (parsed_item.magnet or parsed_item.ed2k):
                    return tid, parsed_item.magnet or "", parsed_item
            except Exception:  # noqa: BLE001
                pass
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
        """批量并发解析选中下载页的磁力/电驴并组装结构化投递载荷。"""
        import concurrent.futures

        adapter, base_url, use_proxy, timeout, root_cfg = self._site_fetch_params(site_id)
        wanted = list(dict.fromkeys(str(v).strip() for v in (item_ids or []) if str(v).strip()))
        if not wanted:
            raise ValueError("请至少选择一条资源")
        if len(wanted) > 30:
            raise ValueError(f"单次最多选择 30 条 {adapter.label} 资源")

        now = time.monotonic()

        def _fetch_item(tid: str) -> ResolvedItem | None:
            cached = self._resolved_cache.get((site_id, tid))
            if cached and now - cached[0] < 300.0:
                return cached[1]
            if not isinstance(adapter, YamlSiteAdapter):
                return None
            sub = adapter.get_cached_sub_entry(tid)
            if sub is None or not sub.detail_url:
                return None
            html_text = self._fetch_for_adapter(
                adapter, sub.detail_url, timeout=max(timeout, 12.0), use_proxy=use_proxy, root_cfg=root_cfg,
            )
            parsed_item = adapter.parse_detail(
                html_text,
                sub,
                base_url,
                fetch_bytes=lambda u, _a=adapter, _p=use_proxy: self._fetch_bytes_for_adapter(
                    _a, u, timeout=max(timeout, 12.0), use_proxy=_p, root_cfg=root_cfg,
                ),
            )
            if parsed_item and (parsed_item.magnet or parsed_item.ed2k):
                if not parsed_item.show_title and sub.extra.get("show_title"):
                    parsed_item.show_title = str(sub.extra["show_title"])
                if parsed_item.year is None and sub.extra.get("year"):
                    parsed_item.year = int(sub.extra["year"])
                if len(self._resolved_cache) > 400:
                    self._resolved_cache.clear()
                self._resolved_cache[(site_id, tid)] = (time.monotonic(), parsed_item)
                if parsed_item.magnet:
                    self._hash_cache[(site_id, tid)] = (time.monotonic(), parsed_item.magnet)
                return parsed_item
            return None

        resolved_items: list[ResolvedItem] = []
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(wanted))) as pool:
                for item in pool.map(_fetch_item, wanted):
                    if item is not None:
                        resolved_items.append(item)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                f"读取「{adapter.label}」下载页失败：{http_client.format_fetch_error(exc, used_proxy=use_proxy)}"
            ) from None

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

        source_url = first.detail_url or base_url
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
                "structured_source": True,
                "web_source_work_id": str(resource_id),
                "web_source_item_ids": [it.entry_id for it in resolved_items],
                "structured_media": {
                    "title": title,
                    "title_candidates": [title, *(part.strip() for part in (first.aliases or "").split("/") if part.strip())],
                    # 英文原名/别名/海报等详情页元数据不能在这条路径丢掉：中文译名与
                    # TMDB 名对不上时，英文原名是唯一身份信号（与 adapters/base 同口径）
                    "original_title": (first.aliases.split("/")[0].strip() if first.aliases else "") or None,
                    "aliases": first.aliases or None,
                    "media_type": media_type,
                    "year": year,
                    "season": None if media_type == "movie" else eff_season,
                    "episodes": [] if media_type == "movie" else all_eps,
                    "resolution": first.resolution,
                    "size": first.size_text if len(resolved_items) == 1 else None,
                    "source_label": adapter.label,
                    **({"poster": first.extra["poster"]} if first.extra.get("poster") else {}),
                    **({"overview": first.extra["overview"]} if first.extra.get("overview") else {}),
                    **({"genres": first.extra["genres"]} if first.extra.get("genres") else {}),
                    **({"cast": first.extra["cast"]} if first.extra.get("cast") else {}),
                    **({"imdb_id": first.extra["imdb_id"]} if first.extra.get("imdb_id") else {}),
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
        """TMDB 未命中时的免登录兜底：遍历已启用且支持搜索的资源站反查海报与简介。"""
        from difflib import SequenceMatcher

        clean_title = (title or "").strip()
        if not clean_title:
            return None

        cache_key = (tmdb.normalize(clean_title), year)
        now = time.monotonic()
        cached = self._meta_cache.get(cache_key)
        if cached and now - cached[0] < 24 * 3600:
            return dict(cached[1]) if cached[1] is not None else None

        searchable = [s for s in self.list_searchable_sites() if s.get("enabled")]
        if not searchable:
            return None

        wanted_norms = [tmdb.normalize(q) for q in (clean_title, original_title) if q and tmdb.normalize(q)]
        best: tuple[float, str, dict[str, Any]] | None = None
        for s_info in searchable[:2]:
            sid = str(s_info["id"])
            label = str(s_info.get("label") or sid)
            for query_text in dict.fromkeys(q.strip() for q in (clean_title, original_title) if q and q.strip()):
                try:
                    candidates = self.search_site(sid, query_text)
                except Exception:  # noqa: BLE001
                    continue
                for item in candidates:
                    if not item.get("poster") and not item.get("overview"):
                        continue
                    cand_title = str(item.get("title") or "").strip()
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
                        best = (score, label, item)
                if best and best[0] >= 1.0:
                    break
            if best and best[0] >= 1.0:
                break

        result: dict[str, Any] | None = None
        if best is not None:
            _, label, hit = best
            raw_cat = str(hit.get("category") or "")
            genres = [g.strip() for g in re.split(r"[,，/、]+", raw_cat) if g.strip()][:6]
            result = {
                "source": label,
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
            supports_search = (
                adapter.supports_search
                if isinstance(adapter, YamlSiteAdapter)
                else getattr(adapter, "parse_search", None) is not None
            )
            proxy_mode = str(scfg.get("proxy_mode") or getattr(adapter, "default_proxy_mode", "inherit") or "inherit")
            enabled = bool(scfg.get("enabled", False))
            poll_enabled = bool(scfg.get("poll_enabled", True))
            # 仅用于搜片（未开启定时抓取）或已停用的站点不再展示过期的历史轮询报错
            show_poll_error = enabled and poll_enabled
            sites_info.append({
                "site_id": adapter.site_id,
                "label": adapter.label,
                "description": adapter.description,
                "mode": getattr(adapter, "mode", "html"),
                "supports_search": supports_search,
                "enabled": enabled,
                "poll_enabled": poll_enabled,
                "search_enabled": bool(scfg.get("search_enabled", True)),
                "proxy_mode": proxy_mode,
                "effective_proxy": _resolve_proxy(plugin_cfg, scfg, adapter),
                "media_types": list(scfg.get("media_types") or getattr(adapter, "default_media_types", ["movie", "tv"])),
                "custom": bool(getattr(adapter, "is_custom_yaml", False)),
                "base_url": scfg.get("base_url") or adapter.default_base_url,
                "default_base_url": adapter.default_base_url,
                "watermark_id": sstate.get("watermark_id"),
                "last_run_at": sstate.get("last_run_at"),
                "last_ok_at": sstate.get("last_ok_at"),
                "last_error": (sstate.get("last_error") or "") if show_poll_error else "",
                "consecutive_errors": int(sstate.get("consecutive_errors") or 0) if show_poll_error else 0,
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

    def _clear_site_error(self, site_id: str, *, ok_at: float | None = None) -> None:
        """清除单个站点的历史轮询报错（在站点配置更新或 Dry-Run 测通后调用）。"""
        if not site_id:
            return
        try:
            state = runtime.services().state(self.name)
        except Exception:  # noqa: BLE001
            return
        sstate = dict(state.get(f"site:{site_id}") or {})
        if not sstate and ok_at is None:
            return
        changed = bool(sstate.get("last_error") or sstate.get("consecutive_errors"))
        sstate["last_error"] = ""
        sstate["consecutive_errors"] = 0
        if ok_at is not None:
            sstate["last_ok_at"] = ok_at
            changed = True
        if changed:
            state.set(f"site:{site_id}", sstate)

    async def test_site(self, payload: dict[str, Any]) -> dict[str, Any]:
        """单站 Dry-Run 测试（仅抓取列表 + 可选测试站内搜索与首条详情提取，不写水位线、不推审片）。"""
        site_id = str(payload.get("site_id") or "").strip().lower()
        yaml_content = payload.get("yaml_content")
        query = str(payload.get("query") or "").strip()
        proxy_override = payload.get("proxy_mode")
        base_url_override = str(payload.get("base_url") or "").strip().rstrip("/")

        plugin_cfg = self._effective_config()
        root_cfg = runtime.get_config() or {}
        if isinstance(yaml_content, str) and yaml_content.strip():
            raw = self._parse_yaml_payload(yaml_content)
            adapter: Any = YamlSiteAdapter(raw)
            site_id = adapter.site_id
            scfg = dict((plugin_cfg.get("sites") or {}).get(site_id) or {})
        else:
            if not site_id:
                raise ValueError("请指定要测试的站点 ID 或提供 YAML 内容")
            adapter = all_adapters().get(site_id)
            if adapter is None:
                raise ValueError(f"未找到站点：{site_id}")
            scfg = dict((plugin_cfg.get("sites") or {}).get(site_id) or {})

        if isinstance(proxy_override, str) and proxy_override.strip().lower() in settings.PROXY_MODES:
            scfg["proxy_mode"] = proxy_override.strip().lower()
        use_proxy = _resolve_proxy(plugin_cfg, scfg, adapter)
        base_url = base_url_override or str(scfg.get("base_url") or adapter.default_base_url).rstrip("/")

        def _fetch(url: str, *, method: str = "GET", body: str | None = None) -> str:
            return self._fetch_for_adapter(
                adapter,
                url,
                timeout=12.0,
                use_proxy=use_proxy,
                root_cfg=root_cfg,
                method=method,
                body=body,
            )

        def _fetch_bytes(url: str) -> bytes:
            return self._fetch_bytes_for_adapter(
                adapter,
                url,
                timeout=12.0,
                use_proxy=use_proxy,
                root_cfg=root_cfg,
            )

        started = time.monotonic()
        listing_ok = False
        listing_error = ""
        listing_count = 0
        samples: list[dict[str, Any]] = []
        detail_checked = False
        detail_magnet_ok = False
        detail_error = ""

        try:
            entries = await asyncio.to_thread(adapter.fetch_listing, base_url, lambda u: _fetch(u))
            listing_ok = True
            listing_count = len(entries)
            for idx, entry in enumerate(entries[:5]):
                has_mag = bool(entry.extra.get("magnet") or entry.extra.get("ed2k"))
                if idx == 0 and not has_mag and entry.detail_url:
                    detail_checked = True
                    try:
                        if isinstance(adapter, YamlSiteAdapter):
                            resolved = await asyncio.to_thread(
                                adapter.resolve_entry,
                                entry,
                                base_url,
                                lambda u: _fetch(u),
                                fetch_bytes=_fetch_bytes,
                            )
                        else:
                            resolved = await asyncio.to_thread(adapter.resolve_entry, entry, base_url, lambda u: _fetch(u))
                        if resolved and (resolved.magnet or resolved.ed2k):
                            has_mag = True
                            detail_magnet_ok = True
                    except Exception as exc:  # noqa: BLE001
                        detail_error = http_client.format_fetch_error(exc, used_proxy=use_proxy)
                elif idx == 0 and has_mag:
                    detail_checked = True
                    detail_magnet_ok = True
                samples.append({
                    "id": entry.entry_id,
                    "title": entry.raw_title,
                    "size": entry.size_text,
                    "published_at": entry.published_at,
                    "has_link": has_mag,
                })
        except Exception as exc:  # noqa: BLE001
            listing_error = http_client.format_fetch_error(exc, used_proxy=use_proxy)

        search_result: dict[str, Any] | None = None
        if query:
            if isinstance(adapter, YamlSiteAdapter) and adapter.supports_search:
                s_started = time.monotonic()
                try:
                    method, s_url, s_body = adapter.build_search_request(base_url, query)
                    html_text = await asyncio.to_thread(_fetch, s_url, method=method, body=s_body)
                    found = adapter.parse_search(html_text, base_url)
                    search_result = {
                        "ok": True,
                        "count": len(found),
                        "ms": int((time.monotonic() - s_started) * 1000),
                        "samples": [
                            {"title": str(it.get("title") or ""), "subtitle": str(it.get("subtitle") or "")}
                            for it in found[:5]
                        ],
                        "error": "",
                    }
                except Exception as exc:  # noqa: BLE001
                    search_result = {
                        "ok": False,
                        "count": 0,
                        "ms": int((time.monotonic() - s_started) * 1000),
                        "samples": [],
                        "error": http_client.format_fetch_error(exc, used_proxy=use_proxy),
                    }
            else:
                search_result = {"ok": False, "count": 0, "ms": 0, "samples": [], "error": "该站点未配置站内搜索规则"}

        elapsed_ms = int((time.monotonic() - started) * 1000)
        overall_ok = listing_ok and (search_result is None or search_result["ok"])
        if listing_ok and site_id in all_adapters():
            self._clear_site_error(site_id, ok_at=time.time())
        return {
            "ok": overall_ok,
            "site_id": site_id,
            "label": adapter.label,
            "base_url": base_url,
            "used_proxy": use_proxy,
            "ms": elapsed_ms,
            "listing_ok": listing_ok,
            "listing_count": listing_count,
            "listing_error": listing_error,
            "detail_checked": detail_checked,
            "detail_magnet_ok": detail_magnet_ok,
            "detail_error": detail_error,
            "samples": samples,
            "search": search_result,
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

        example_path = paths.PROJECT_ROOT / "sites" / "site.yaml.example"
        example_text = example_path.read_text(encoding="utf-8", errors="replace") if example_path.is_file() else ""

        return {
            "sites_dir": str(directory),
            "templates": templates,
            "examples": {
                "default": example_text,
            },
            "yaml_errors": yaml_load_errors(),
        }

    @staticmethod
    def _parse_yaml_payload(content: str) -> dict[str, Any]:
        import yaml

        if not isinstance(content, str) or not content.strip():
            raise ValueError("请粘贴或上传有效的 YAML 配置内容")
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
        return raw

    def save_yaml_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验并保存用户自定义 YAML 资源站模板到 data/sites/<id>.yaml（立即生效）。"""
        content = payload.get("content")
        if not isinstance(content, str):
            raise ValueError("请粘贴或上传有效的 YAML 配置内容")
        cleaned = content.lstrip("\ufeff").strip()
        fence_match = re.match(r"^```(?:ya?ml)?\s*\r?\n(.*?)\r?\n```\s*$", cleaned, re.S | re.I)
        if fence_match:
            cleaned = fence_match.group(1).strip()
        raw = self._parse_yaml_payload(cleaned)
        adapter = YamlSiteAdapter(raw)

        # 若同时传入站点运行参数（代理模式 / 定时抓取 / 搜片 / 站点覆盖地址 / 类型），先严格校验再落盘
        normalized_settings: dict[str, Any] | None = None
        raw_settings = payload.get("site_settings")
        if raw_settings is not None:
            if not isinstance(raw_settings, dict):
                raise ValueError("site_settings 必须是对象")
            base_defaults = {
                "enabled": bool(getattr(adapter, "default_enabled", True)),
                "poll_enabled": bool(getattr(adapter, "default_poll_enabled", True)),
                "search_enabled": bool(getattr(adapter, "default_search_enabled", True)),
                "proxy_mode": str(getattr(adapter, "default_proxy_mode", "inherit") or "inherit"),
                "base_url": adapter.default_base_url,
                "media_types": list(getattr(adapter, "default_media_types", ["movie", "tv"])),
            }
            candidate = dict(raw_settings)
            if isinstance(candidate.get("base_url"), str) and not candidate["base_url"].strip():
                candidate["base_url"] = adapter.default_base_url
            normalized_settings = settings._normalize_site_entry(adapter.site_id, candidate, base_defaults)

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
            self._clear_site_error(prev_id)

        reload_yaml_adapters()
        self._clear_site_error(adapter.site_id)
        result: dict[str, Any] = {
            "ok": True,
            "site_id": adapter.site_id,
            "label": adapter.label,
            "file": target.name,
        }
        if prev_id and prev_id != adapter.site_id:
            result["previous_id"] = prev_id
        if normalized_settings is not None:
            result["site_settings"] = normalized_settings
        return result

    def delete_yaml_template(self, payload: dict[str, Any]) -> dict[str, Any]:
        """删除用户自定义的 YAML 资源站模板。"""
        site_id = str(payload.get("site_id") or "").strip().lower()
        if not site_id or "/" in site_id or "\\" in site_id or ".." in site_id:
            raise ValueError("无效的站点 ID")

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
        self._clear_site_error(site_id)
        return {"ok": True, "site_id": site_id, "removed": removed}
