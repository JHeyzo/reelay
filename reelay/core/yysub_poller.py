"""YYSUB（www.yysub.cc）后台轮询器：与 Telegram 监听并行运行。

工作方式：
1. 自动盯更新（``watch_home``）：低频巡检首页「今日播出」「最後更新」与播出表 ``/tv/schedule``，
   自动取得近期更新的 ``rid``，拉取最新一季按清晰度筛选后的新增集；
2. 追剧订阅反查（``watch_subscriptions``）：对 Reelay「追剧订阅」里未完结的剧集自动站内搜索并按
   年份/IMDb 绑定 ``rid``（结果缓存到 ``plugin_state``），定时检查对应季是否出了新集；
3. 换取磁力/电驴链接并补齐 ``dn=`` 文件名后，投递成标准 ``RawMessage(source=yysub.source_name, ...)``，
   完整走 Reelay 的识别、TMDB、过滤、订阅自动放行 / 待确认、115 云下载与自动整理流程；
4. 遇到 Cookie 失效或 403/CF 拦截时立即停止本轮并推送告警，不盲目重试。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import Any, Awaitable, Callable

from . import secret_store, tmdb
from .contracts import RawMessage
from .yysub import (
    DEFAULT_BASE_URL,
    LINK_WAY_ED2K,
    LINK_WAY_MAGNET,
    YysubAuthError,
    YysubBlockedError,
    YysubClient,
    YysubError,
    YysubItem,
    YysubResourceList,
    inject_magnet_dn,
    select_preferred_items,
)

log = logging.getLogger("reelay.yysub")

STATE_PLUGIN = "yysub"
MAX_SEEN_ITEMS = 5000
MISS_RETRY_SEC = 24 * 3600
MAX_RESOURCES_PER_POLL = 20
MAX_LINKS_PER_POLL = 20
POLL_LEASE_SEC = 180.0
DEFAULT_PACE_SEC = 1.5
WAKE_TICK_SEC = 2.0

_POLL_LOCK = asyncio.Lock()

EmitFn = Callable[[RawMessage], Awaitable[None]]


def build_resource_message(
    res_list: YysubResourceList,
    resolved: list[tuple[YysubItem, str]],
    *,
    season: int | None = None,
    original_title: str = "",
    year: int | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> tuple[str, list[str]]:
    """把已换链的 YYSUB 条目拼成 Reelay 易识别的正文与链接列表。"""
    title_part = f"《{res_list.title}》" if res_list.title else f"YYSUB #{res_list.rid}"
    if original_title:
        title_part += f" ({original_title})"
    if year:
        title_part += f" {year}"
    if season is not None:
        title_part += f" 第{season}季"

    formats = list(dict.fromkeys(item.format for item, _ in resolved if item.format))
    lines = [
        title_part,
        f"来源：YYeTs 人人影视 {base_url.rstrip('/')}/resource/{res_list.rid}",
    ]
    if formats:
        lines.append(f"画质：{' / '.join(formats)}")

    urls: list[str] = []
    for item, link in resolved:
        size_hint = f" ({item.size})" if item.size else ""
        lines.append(f"- {item.name}{size_hint}")
        lines.append(link)
        urls.append(link)
    return "\n".join(lines), urls


def build_structured_media(
    res_list: YysubResourceList,
    resolved: list[tuple[YysubItem, str]],
    *,
    season: int | None = None,
    year: int | None = None,
    original_title: str = "",
    imdb_id: str = "",
    poster: str = "",
    overview: str = "",
    genres: list[str] | None = None,
    cast: list[str] | None = None,
) -> dict[str, Any]:
    """构建 YYSUB 结构化元数据，供解析器与 TMDB/站点兜底补全使用。"""
    from .media import resolution_name

    cat = (res_list.category or "").strip()
    episodes = sorted({item.episode for item, _ in resolved if item.episode is not None and item.episode > 0})
    inferred_seasons = sorted({item.season for item, _ in resolved if item.season is not None})
    eff_season = season if season is not None else (inferred_seasons[0] if len(inferred_seasons) == 1 else None)
    # YYSUB 中 season=0 且无正片集数（如 S00 电影/单集特别篇）按电影处理，避免 TMDB 只查剧集库漏匹配
    is_movie_like = ("电影" in cat) or (eff_season == 0 and not episodes)
    if is_movie_like and not episodes:
        media_type = "movie"
        eff_season = None
    elif "动画" in cat or "动漫" in cat:
        media_type = "anime"
    elif episodes or (eff_season is not None and eff_season > 0) or any(k in cat for k in ("剧", "TV", "tv")):
        media_type = "tv"
    else:
        media_type = "tv"

    resolution = None
    for item, _ in resolved:
        resolution = resolution_name(item.format or "") or resolution_name(item.name or "")
        if resolution:
            break
    size = resolved[0][0].size if len(resolved) == 1 and resolved[0][0].size else None
    out: dict[str, Any] = {
        "title": (res_list.title or "").strip() or None,
        "media_type": media_type,
        "year": year,
        "season": eff_season,
        "episodes": episodes,
        "resolution": resolution,
        "size": size,
        "source_label": "YYSUB",
    }
    if original_title.strip():
        out["original_title"] = original_title.strip()
    if imdb_id.strip():
        out["imdb_id"] = imdb_id.strip()
    if poster.strip():
        out["poster"] = poster.strip()
    if overview.strip():
        out["overview"] = overview.strip()[:500]
    if genres:
        out["genres"] = [g for g in genres if isinstance(g, str) and g.strip()][:6]
    if cast:
        out["cast"] = [c for c in cast if isinstance(c, str) and c.strip()][:6]
    return out


def _resolve_item_link(client: YysubClient, item: YysubItem, rid: str) -> str | None:
    """优先换磁力（way=2），失败且存在电驴时回退电驴（way=1）；磁力缺 dn= 时自动补齐文件名。"""
    ways: list[int] = []
    if item.has_magnet:
        ways.append(LINK_WAY_MAGNET)
    if item.has_ed2k:
        ways.append(LINK_WAY_ED2K)
    last_err: Exception | None = None
    for way in ways:
        try:
            link = client.fetch_link(item.item_id, way=way, rid=rid)
            if link.lower().startswith("magnet:?"):
                link = inject_magnet_dn(link, item.name)
            return link
        except (YysubAuthError, YysubBlockedError):
            raise
        except YysubError as exc:
            last_err = exc
    if last_err:
        log.warning("YYSUB 条目 %s（%s）换链失败：%s", item.item_id, item.name, last_err)
    return None


def _tmdb_hint_for_sub(sub: dict[str, Any]) -> tuple[str, int | None, str]:
    """若订阅绑定了 TMDB ID 且本机配了 TMDB Key，补取原名、年份与 IMDb ID 提高站内搜索命中率。"""
    tmdbid = sub.get("tmdbid")
    if not tmdbid:
        return "", None, ""
    try:
        info = tmdb.tv_details(int(tmdbid))
    except Exception:  # noqa: BLE001
        return "", None, ""
    if not isinstance(info, dict):
        return "", None, ""
    orig = str(info.get("original_name") or "").strip()
    first_air = str(info.get("first_air_date") or "")
    year = int(first_air[:4]) if len(first_air) >= 4 and first_air[:4].isdecimal() else None
    imdb_id = str((info.get("external_ids") or {}).get("imdb_id") or "").strip()
    return orig, year, imdb_id


async def poll_once(
    pipeline: Any,
    emit: EmitFn,
    *,
    client: YysubClient | None = None,
    pace_sec: float = DEFAULT_PACE_SEC,
    force: bool = False,
) -> dict[str, Any]:
    """执行一轮 YYSUB 巡检（首页更新 + 播出表 + 追剧订阅反查），带进程内互斥与跨进程防重入保护。"""
    if _POLL_LOCK.locked():
        return {"status": "busy", "checked": 0, "emitted": 0, "error": "YYSUB 巡检正在执行中，请稍后再试"}
    async with _POLL_LOCK:
        store = pipeline.store
        now_lease = time.time()
        inflight = store.state_get(STATE_PLUGIN, "poll_inflight")
        if isinstance(inflight, (int, float)) and now_lease - float(inflight) < POLL_LEASE_SEC:
            return {"status": "busy", "checked": 0, "emitted": 0, "error": "另一进程正在执行 YYSUB 巡检，请稍后再试"}
        store.state_set(STATE_PLUGIN, "poll_inflight", now_lease)
        try:
            return await _poll_once_locked(pipeline, emit, client=client, pace_sec=pace_sec, force=force)
        finally:
            store.state_delete(STATE_PLUGIN, "poll_inflight")


async def _poll_once_locked(
    pipeline: Any,
    emit: EmitFn,
    *,
    client: YysubClient | None = None,
    pace_sec: float = DEFAULT_PACE_SEC,
    force: bool = False,
) -> dict[str, Any]:
    """在互斥锁保护下执行一轮 YYSUB 巡检。"""
    pipeline.reload_config()
    cfg = pipeline.cfg.get("yysub") or {}
    store = pipeline.store
    if not force and not cfg.get("enabled"):
        return {"status": "disabled", "checked": 0, "emitted": 0}

    cookie = (client.cookie if client is not None else secret_store.get("yysub_cookie")) or ""
    if not cookie.strip():
        msg = "已启用 YYSUB 自动巡检，但尚未在「设置 → 资源渠道 → YYSUB」保存登录 Cookie"
        store.heartbeat("yysub", status="not_configured", error=msg)
        return {"status": "not_configured", "checked": 0, "emitted": 0, "error": msg}

    base_url = str(cfg.get("base_url") or DEFAULT_BASE_URL)
    preferred = list(cfg.get("preferred_formats") or [])
    source_name = str(cfg.get("source_name") or "yysub")
    watch_home = bool(cfg.get("watch_home", True))
    watch_subs = bool(cfg.get("watch_subscriptions", True))

    if client is None:
        client = YysubClient(
            base_url=base_url,
            cookie=cookie,
            use_proxy=bool(cfg.get("use_proxy", False)),
        )

    # 先校验登录态，避免带着失效 Cookie 逐个请求资源页
    try:
        account = await asyncio.to_thread(client.probe_auth)
    except YysubAuthError as exc:
        err = str(exc)
        store.heartbeat("yysub", status="auth_failed", error=err)
        store.raise_alert("yysub", f"YYSUB 登录态已失效：{err}（请在「设置 → YYSUB」重新保存 Cookie）",
                          pipeline.notify_targets())
        return {"status": "auth_failed", "checked": 0, "emitted": 0, "error": err}
    except YysubBlockedError as exc:
        err = str(exc)
        store.heartbeat("yysub", status="blocked", error=err)
        store.raise_alert("yysub", f"YYSUB 巡检被安全验证拦截：{err}", pipeline.notify_targets())
        return {"status": "blocked", "checked": 0, "emitted": 0, "error": err}
    except YysubError as exc:
        err = str(exc)
        store.heartbeat("yysub", status="error", error=err)
        return {"status": "error", "checked": 0, "emitted": 0, "error": err}

    seen_list: list[str] = list(store.state_get(STATE_PLUGIN, "seen_items", []) or [])
    seen_set = set(seen_list)
    sub_map: dict[str, dict[str, Any]] = dict(store.state_get(STATE_PLUGIN, "sub_rid_map", {}) or {})

    # 收集待检查目标：[(rid, target_season, hint_meta)]
    targets: list[tuple[str, int | None, dict[str, Any]]] = []
    seen_targets: set[tuple[str, int | None]] = set()

    def add_target(rid: str, season: int | None, meta: dict[str, Any]) -> None:
        key = (rid, season)
        if key not in seen_targets and len(targets) < MAX_RESOURCES_PER_POLL:
            seen_targets.add(key)
            targets.append((rid, season, meta))

    # 1. 按追剧订阅自动反查（优先级最高）
    if watch_subs:
        now = time.time()
        sub_map_dirty = False
        for sub in store.subscriptions():
            if sub.get("finished"):
                continue
            sub_key = f"tmdb:{sub['tmdbid']}" if sub.get("tmdbid") else f"title:{sub['title']}"
            cached = sub_map.get(sub_key)
            rid: str | None = None
            meta: dict[str, Any] = {}
            if cached and cached.get("rid"):
                rid = str(cached["rid"])
                meta = {"original_title": cached.get("original_title", ""), "year": cached.get("year")}
            elif not cached or now - float(cached.get("checked_at", 0)) >= MISS_RETRY_SEC:
                orig, year, imdb_id = await asyncio.to_thread(_tmdb_hint_for_sub, sub)
                try:
                    found_rid = await asyncio.to_thread(
                        client.resolve_subscription_rid,
                        title=str(sub.get("title") or ""),
                        original_title=orig,
                        year=year,
                        imdb_id=imdb_id,
                    )
                except (YysubAuthError, YysubBlockedError):
                    raise
                except YysubError as exc:
                    log.warning("YYSUB 搜索订阅《%s》失败：%s", sub.get("title"), exc)
                    continue
                sub_map[sub_key] = {
                    "rid": found_rid or "",
                    "title": sub.get("title") or "",
                    "original_title": orig,
                    "year": year,
                    "checked_at": now,
                }
                sub_map_dirty = True
                rid = found_rid
                meta = {"original_title": orig, "year": year}
                if pace_sec > 0:
                    await asyncio.sleep(pace_sec)
            if rid:
                add_target(rid, sub.get("season"), meta)
        if sub_map_dirty:
            store.state_set(STATE_PLUGIN, "sub_rid_map", sub_map)

    # 2. 首页「最后更新」「今日播出」与播出表
    if watch_home:
        try:
            home_items = await asyncio.to_thread(client.fetch_home)
            for summary in home_items:
                add_target(summary.rid, None, {"original_title": summary.original_title, "year": summary.year})
        except YysubBlockedError as exc:
            err = str(exc)
            store.heartbeat("yysub", status="blocked", error=err)
            store.raise_alert("yysub", f"YYSUB 首页巡检被拦截：{err}", pipeline.notify_targets())
            return {"status": "blocked", "checked": 0, "emitted": 0, "error": err}
        except YysubError as exc:
            log.warning("YYSUB 读取首页更新失败：%s", exc)

        if pace_sec > 0:
            await asyncio.sleep(pace_sec)
        try:
            sched_items = await asyncio.to_thread(client.fetch_schedule_today)
            for summary in sched_items:
                add_target(summary.rid, None, {"original_title": summary.original_title, "year": summary.year})
        except YysubError as exc:
            log.warning("YYSUB 读取播出表失败：%s", exc)

    checked = 0
    emitted = 0
    links_resolved = 0
    max_per_res = 5
    for rid, target_season, meta in targets:
        if links_resolved >= MAX_LINKS_PER_POLL:
            log.info("YYSUB 本轮换链数已达上限 %d，其余资源顺延到下一轮巡检", MAX_LINKS_PER_POLL)
            break
        if pace_sec > 0 and checked > 0:
            await asyncio.sleep(pace_sec)
        try:
            res_list = await asyncio.to_thread(client.fetch_list, rid)
        except YysubAuthError as exc:
            err = str(exc)
            store.heartbeat("yysub", status="auth_failed", error=err)
            store.raise_alert("yysub", f"YYSUB 登录态失效：{err}", pipeline.notify_targets())
            return {"status": "auth_failed", "checked": checked, "emitted": emitted, "error": err}
        except YysubBlockedError as exc:
            err = str(exc)
            store.heartbeat("yysub", status="blocked", error=err)
            store.raise_alert("yysub", f"YYSUB 资源页触发安全验证：{err}", pipeline.notify_targets())
            return {"status": "blocked", "checked": checked, "emitted": emitted, "error": err}
        except YysubError as exc:
            log.warning("YYSUB 读取资源 %s 失败：%s", rid, exc)
            continue

        checked += 1
        if not res_list.items:
            continue

        effective_season = target_season if target_season is not None else (
            res_list.seasons[0] if res_list.seasons else None
        )
        chosen = select_preferred_items(res_list.items, preferred, season=effective_season)
        unseen = [item for item in chosen if item.item_id not in seen_set]
        if not unseen:
            continue
        remaining_budget = max(1, MAX_LINKS_PER_POLL - links_resolved)
        batch_cap = min(max_per_res, remaining_budget)
        if len(unseen) > batch_cap:
            # 首次巡检或整季一次放出时，仅换链最新几集，避免一次性爆刷频控与待确认列表；
            # 订阅目标（target_season 非空）绝不把旧集写死进 seen_set，避免后续无法补齐已播缺集。
            skipped_old = unseen[:-batch_cap]
            unseen = unseen[-batch_cap:]
            if not seen_set and target_season is None:
                for old in skipped_old:
                    seen_set.add(old.item_id)
                    seen_list.append(old.item_id)

        resolved: list[tuple[YysubItem, str]] = []
        for item in unseen:
            if pace_sec > 0 and resolved:
                await asyncio.sleep(min(pace_sec, 1.0))
            try:
                link = await asyncio.to_thread(_resolve_item_link, client, item, rid)
            except YysubAuthError as exc:
                err = str(exc)
                store.heartbeat("yysub", status="auth_failed", error=err)
                store.raise_alert("yysub", f"YYSUB 获取链接时登录态失效：{err}", pipeline.notify_targets())
                return {"status": "auth_failed", "checked": checked, "emitted": emitted, "error": err}
            except YysubBlockedError as exc:
                err = str(exc)
                store.heartbeat("yysub", status="blocked", error=err)
                store.raise_alert("yysub", f"YYSUB 获取链接被拦截：{err}", pipeline.notify_targets())
                return {"status": "blocked", "checked": checked, "emitted": emitted, "error": err}
            links_resolved += 1
            if link:
                resolved.append((item, link))

        if not resolved:
            continue

        # 同一 rid 只拉一次详情页并持久化缓存，拿到英文原名、IMDb ID、海报与中文简介，既能救回 TMDB 匹配也能作站点兜底
        detail_cache = store.state_get(STATE_PLUGIN, "detail_cache", {})
        if not isinstance(detail_cache, dict):
            detail_cache = {}
        cached_detail = detail_cache.get(rid)
        if not isinstance(cached_detail, dict):
            try:
                fetched = await asyncio.to_thread(client.fetch_detail, rid)
                cached_detail = fetched.to_dict()
                detail_cache[rid] = cached_detail
                if len(detail_cache) > 500:
                    for old_k in list(detail_cache.keys())[:-500]:
                        detail_cache.pop(old_k, None)
                store.state_set(STATE_PLUGIN, "detail_cache", detail_cache)
            except Exception as exc:  # noqa: BLE001
                log.debug("YYSUB 补拉详情 %s 跳过：%s", rid, exc)
                cached_detail = {}

        eff_original = str(cached_detail.get("original_title") or meta.get("original_title") or "")
        eff_year = cached_detail.get("year") or meta.get("year")
        text, urls = build_resource_message(
            res_list,
            resolved,
            season=effective_season,
            original_title=eff_original,
            year=eff_year,
            base_url=base_url,
        )
        ids_sig = ",".join(sorted(item.item_id for item, _ in resolved))
        digest = hashlib.sha1(ids_sig.encode()).hexdigest()[:12]
        structured_media = build_structured_media(
            res_list,
            resolved,
            season=effective_season,
            year=eff_year,
            original_title=eff_original,
            imdb_id=str(cached_detail.get("imdb_id") or ""),
            poster=str(cached_detail.get("poster") or ""),
            overview=str(cached_detail.get("overview") or ""),
            genres=list(cached_detail.get("genres") or []),
            cast=list(cached_detail.get("cast") or []),
        )
        raw = RawMessage(
            source=source_name,
            msg_id=f"yysub-{rid}-s{effective_season or 0}-{digest}",
            text=text,
            urls=urls,
            extra={
                "yysub_rid": rid,
                "yysub_item_ids": [item.item_id for item, _ in resolved],
                "structured_media": structured_media,
            },
        )
        await emit(raw)
        emitted += 1

        for item, _ in resolved:
            seen_set.add(item.item_id)
            seen_list.append(item.item_id)
        if len(seen_list) > MAX_SEEN_ITEMS:
            seen_list = seen_list[-MAX_SEEN_ITEMS:]
            seen_set = set(seen_list)
        store.state_set(STATE_PLUGIN, "seen_items", seen_list)

    now_ts = time.time()
    store.heartbeat(
        "yysub",
        status="connected",
        event_driven=True,
        uid=account.get("uid", ""),
        nickname=account.get("nickname", ""),
        group_name=account.get("group_name", ""),
        last_poll_at=now_ts,
        last_checked=checked,
        last_emitted=emitted,
    )
    store.clear_alert("yysub", f"YYSUB 巡检已恢复正常（{account.get('nickname') or account.get('uid')}）",
                      pipeline.notify_targets())
    return {
        "status": "ok",
        "checked": checked,
        "emitted": emitted,
        "account": account,
        "last_poll_at": now_ts,
    }


async def run_loop(pipeline: Any, emit: EmitFn) -> None:
    """主进程常驻协程：按配置间隔定时巡检，并响应管理台的手动立即巡检请求与配置热更新。"""
    last_run = 0.0
    last_cookie_sig = ""
    while True:
        try:
            pipeline.reload_config()
            cfg = pipeline.cfg.get("yysub") or {}
            enabled = bool(cfg.get("enabled"))
            interval_sec = max(600, int(cfg.get("poll_interval_min", 30)) * 60)
            cookie = secret_store.get("yysub_cookie") or ""
            cookie_sig = hashlib.sha1(cookie.encode()).hexdigest()[:12] if cookie else ""
            manual_req = pipeline.store.state_get(STATE_PLUGIN, "poll_requested")

            if not enabled and not manual_req:
                pipeline.store.heartbeat("yysub", status="disabled")
                last_cookie_sig = cookie_sig
                await asyncio.sleep(WAKE_TICK_SEC)
                continue

            now = time.monotonic()
            cookie_changed = bool(cookie_sig and cookie_sig != last_cookie_sig)
            due = bool(manual_req) or last_run == 0.0 or cookie_changed or (now - last_run >= interval_sec)
            if due:
                if manual_req:
                    pipeline.store.state_delete(STATE_PLUGIN, "poll_requested")
                last_cookie_sig = cookie_sig
                result = await poll_once(pipeline, emit, force=bool(manual_req))
                last_run = time.monotonic()
                log.info(
                    "YYSUB 巡检完成：status=%s checked=%d emitted=%d",
                    result.get("status"), result.get("checked", 0), result.get("emitted", 0),
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 单轮异常绝不拖垮主进程
            log.warning("YYSUB 后台巡检异常：%s", exc)
            pipeline.store.heartbeat("yysub", status="error", error=str(exc)[:200])
            last_run = time.monotonic()
        await asyncio.sleep(WAKE_TICK_SEC)
