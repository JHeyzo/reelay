"""媒体服务器观看记录检测（Jellyfin / Emby 兼容协议）。

用于检测「已完结且全集已入库」的追剧订阅，在用户播完最后一集（支持片尾容错：原生 Played、
进度百分比阈值或剩余时长阈值）后自动结束订阅，并在「已完结」分组中标注「已看完」方便后续清理。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from . import proxy as proxy_mod
from . import release, secret_store, tmdb

log = logging.getLogger("reelay.media_server")

TICKS_PER_SEC = 10_000_000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class WatchCheckResult:
    watched: bool
    percent: float | None = None
    remaining_sec: int | None = None
    reason: str = ""
    last_played_date: str | None = None


def evaluate_episode_watched(
    episode: dict[str, Any],
    *,
    watched_percent: int = 85,
    remaining_minutes: int = 5,
) -> WatchCheckResult:
    """判断单集是否算「已看完」，兼容片尾未播完场景。

    命中任一条件即判已看完：
    1. Jellyfin/Emby 原生 UserData.Played 为 True；
    2. 播放进度 >= watched_percent（默认 85%）；
    3. 已播超过 50% 且剩余时长 <= remaining_minutes 分钟（默认 5 分钟，照顾长剧集片尾演职员表）。
    """
    user_data = episode.get("UserData") or {}
    runtime_ticks = int(episode.get("RunTimeTicks") or 0)
    pos_ticks = int(user_data.get("PlaybackPositionTicks") or 0)
    last_played = user_data.get("LastPlayedDate")
    last_played_date = str(last_played)[:10] if isinstance(last_played, str) and len(last_played) >= 10 else None

    raw_pct = user_data.get("PlayedPercentage")
    percent: float | None = None
    if isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool):
        percent = round(max(0.0, min(100.0, float(raw_pct))), 1)
    elif runtime_ticks > 0 and pos_ticks > 0:
        percent = round(max(0.0, min(100.0, pos_ticks / runtime_ticks * 100.0)), 1)

    remaining_sec: int | None = None
    if runtime_ticks > 0 and pos_ticks > 0:
        remaining_sec = max(0, round((runtime_ticks - pos_ticks) / TICKS_PER_SEC))

    if user_data.get("Played") is True:
        return WatchCheckResult(
            watched=True,
            percent=percent if percent is not None else 100.0,
            remaining_sec=0 if remaining_sec is None else remaining_sec,
            reason="played",
            last_played_date=last_played_date,
        )

    if percent is not None and percent >= float(watched_percent):
        return WatchCheckResult(
            watched=True,
            percent=percent,
            remaining_sec=remaining_sec,
            reason="percent",
            last_played_date=last_played_date,
        )

    if (
        remaining_minutes > 0
        and remaining_sec is not None
        and percent is not None
        and percent >= 50.0
        and remaining_sec <= remaining_minutes * 60
    ):
        return WatchCheckResult(
            watched=True,
            percent=percent,
            remaining_sec=remaining_sec,
            reason="remaining",
            last_played_date=last_played_date,
        )

    return WatchCheckResult(
        watched=False,
        percent=percent,
        remaining_sec=remaining_sec,
        reason="unwatched",
        last_played_date=last_played_date,
    )


def season_last_episode(
    sub: dict[str, Any],
    *,
    have: list[int],
    missing: list[int],
) -> int | None:
    """确认订阅是否满足「已完结且全集已入库」，满足则返回最后一集集号，否则返回 None。"""
    finished = sub.get("finished")
    if isinstance(finished, dict):
        ep_count = finished.get("episodes")
        if isinstance(ep_count, int) and ep_count > 0:
            return max([ep_count, *have]) if have else ep_count
        if have:
            return max(have)
        return None

    total = sub.get("total")
    if isinstance(total, int) and total > 0 and have and not missing:
        have_set = {ep for ep in have if ep >= 1}
        if all(ep in have_set for ep in range(1, total + 1)):
            return total
    return None


def _headers(api_key: str, *, server_type: str = "jellyfin") -> dict[str, str]:
    token = api_key.strip()
    escaped = token.replace("\\", "\\\\").replace('"', '\\"')
    headers = {
        "Authorization": f'MediaBrowser Token="{escaped}"',
        "Accept": "application/json",
    }
    # Jellyfin 12.x/新版仅接受 Authorization: MediaBrowser Token="..."，附带 X-Emby-Token 会被拒；
    # 仅 Emby 保留 X-Emby-Token 兼容头。
    if (server_type or "jellyfin").strip().lower() == "emby":
        headers["X-Emby-Token"] = token
    return headers


def _resolve_proxy(cfg: dict[str, Any], *, use_proxy: bool | None = None) -> str | None:
    ms_cfg = cfg.get("media_server") or {}
    want_proxy = ms_cfg.get("use_proxy", False) if use_proxy is None else use_proxy
    if not want_proxy:
        return None
    raw = str((cfg.get("proxy") or {}).get("url") or "").strip()
    if not raw:
        return None
    return proxy_mod.with_password(raw, secret_store.get("proxy_password"))


def _get_json_sync(
    url: str,
    *,
    api_key: str,
    server_type: str = "jellyfin",
    params: dict[str, Any] | None = None,
    proxy_url: str | None = None,
    timeout: float = 15.0,
) -> Any:
    full_url = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    headers = _headers(api_key, server_type=server_type)
    if proxy_url:
        client = proxy_mod.http_client(proxy_url)
        with client.stream("GET", full_url, headers=headers, timeout=timeout) as resp:
            if resp.status_code in (401, 403):
                raise ValueError("API Key 无效或权限不足，请在 Jellyfin/Emby 控制台重新生成")
            if resp.is_error:
                raise RuntimeError(f"媒体服务器返回 HTTP {resp.status_code}")
            chunks: list[bytes] = []
            total = 0
            for part in resp.iter_bytes():
                total += len(part)
                if total > MAX_RESPONSE_BYTES:
                    raise RuntimeError("媒体服务器返回内容过大")
                chunks.append(part)
            return json.loads(b"".join(chunks).decode("utf-8"))

    req = urllib.request.Request(full_url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise RuntimeError("媒体服务器返回内容过大")
            return json.loads(data.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError("API Key 无效或权限不足，请在 Jellyfin/Emby 控制台重新生成") from None
        raise RuntimeError(f"媒体服务器返回 HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接媒体服务器：{exc.reason}") from None


def _post_sync(
    url: str,
    *,
    api_key: str,
    server_type: str = "jellyfin",
    proxy_url: str | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    started = time.monotonic()
    headers = _headers(api_key, server_type=server_type)
    if proxy_url:
        client = proxy_mod.http_client(proxy_url)
        try:
            resp = client.post(url, headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"无法连接媒体服务器：{exc}") from None
        if resp.status_code in (401, 403):
            raise ValueError("API Key 无效或权限不足，请在 Jellyfin/Emby 控制台重新生成")
        if resp.is_error:
            raise RuntimeError(f"媒体服务器返回 HTTP {resp.status_code}")
        return {"ok": True, "status_code": resp.status_code, "elapsed_ms": int((time.monotonic() - started) * 1000)}

    req = urllib.request.Request(url, data=b"", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 204)
            return {"ok": True, "status_code": status_code, "elapsed_ms": int((time.monotonic() - started) * 1000)}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError("API Key 无效或权限不足，请在 Jellyfin/Emby 控制台重新生成") from None
        raise RuntimeError(f"媒体服务器返回 HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接媒体服务器：{exc.reason}") from None


async def _get_json(
    url: str,
    *,
    api_key: str,
    server_type: str = "jellyfin",
    params: dict[str, Any] | None = None,
    proxy_url: str | None = None,
    timeout: float = 15.0,
) -> Any:
    return await asyncio.to_thread(
        _get_json_sync,
        url,
        api_key=api_key,
        server_type=server_type,
        params=params,
        proxy_url=proxy_url,
        timeout=timeout,
    )


async def trigger_library_refresh(
    cfg: dict[str, Any],
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    server_type: str | None = None,
    use_proxy: bool | None = None,
) -> dict[str, Any]:
    """触发 Jellyfin / Emby 媒体库扫描（POST /Library/Refresh）。"""
    ms = cfg.get("media_server") or {}
    url = (base_url if base_url is not None else str(ms.get("base_url") or "")).strip().rstrip("/")
    token = (api_key if api_key is not None else (secret_store.get("media_server_api_key") or "")).strip()
    eff_type = (server_type or str(ms.get("type") or "jellyfin")).strip().lower()
    if not url:
        raise ValueError("尚未配置 Jellyfin / Emby 地址")
    if not token:
        raise ValueError("尚未配置 Jellyfin / Emby API Key")
    via = _resolve_proxy(cfg, use_proxy=use_proxy)
    return await asyncio.to_thread(
        _post_sync,
        f"{url}/Library/Refresh",
        api_key=token,
        server_type=eff_type,
        proxy_url=via,
    )


async def test_connection(
    *,
    base_url: str,
    api_key: str,
    cfg: dict[str, Any] | None = None,
    use_proxy: bool | None = None,
    server_type: str | None = None,
) -> dict[str, Any]:
    """测试 Jellyfin / Emby 连接并返回服务器信息与可用用户列表。"""
    url = base_url.strip().rstrip("/")
    token = api_key.strip()
    if not url:
        raise ValueError("请先填写 Jellyfin / Emby 服务器地址")
    if not token:
        raise ValueError("请先填写 API Key")

    eff_type = (server_type or str(((cfg or {}).get("media_server") or {}).get("type") or "jellyfin")).strip().lower()
    via = _resolve_proxy(cfg or {}, use_proxy=use_proxy)
    info = await _get_json(f"{url}/System/Info", api_key=token, server_type=eff_type, proxy_url=via)
    raw_users = await _get_json(f"{url}/Users", api_key=token, server_type=eff_type, proxy_url=via)

    users: list[dict[str, Any]] = []
    if isinstance(raw_users, list):
        for u in raw_users:
            if not isinstance(u, dict) or not u.get("Id"):
                continue
            policy = u.get("Policy") or {}
            users.append({
                "id": str(u["Id"]),
                "name": str(u.get("Name") or u["Id"]),
                "is_admin": bool(policy.get("IsAdministrator")),
            })
    return {
        "ok": True,
        "server_name": str((info or {}).get("ServerName") or ""),
        "product": str((info or {}).get("ProductName") or ""),
        "version": str((info or {}).get("Version") or ""),
        "users": users,
    }


def _match_series(sub: dict[str, Any], series_items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """优先按 TMDB ID 精准匹配 Series，缺失时回退规范化片名匹配。"""
    sub_tmdb = str(sub["tmdbid"]) if sub.get("tmdbid") else ""
    if sub_tmdb:
        for item in series_items:
            providers = item.get("ProviderIds") or {}
            for key, val in providers.items():
                if str(key).lower() == "tmdb" and str(val).strip() == sub_tmdb:
                    return item

    norm_title = tmdb.normalize(sub.get("title") or "")
    if not norm_title:
        return None
    for item in series_items:
        for field in ("Name", "OriginalTitle"):
            if tmdb.normalize(str(item.get(field) or "")) == norm_title:
                return item
    return None


def _find_episode(episodes: list[dict[str, Any]], season: int, episode_num: int) -> dict[str, Any] | None:
    """在剧集列表中定位指定季与集号（兼容合并集 IndexNumber..IndexNumberEnd）。"""
    for ep in episodes:
        if ep.get("ParentIndexNumber") != season:
            continue
        start = ep.get("IndexNumber")
        end = ep.get("IndexNumberEnd")
        if start == episode_num:
            return ep
        if isinstance(start, int) and isinstance(end, int) and start <= episode_num <= end:
            return ep
    return None


async def fetch_watched_matches(
    cfg: dict[str, Any],
    candidates: list[tuple[dict[str, Any], int]],
    *,
    api_key: str | None = None,
) -> dict[int, tuple[int, WatchCheckResult]]:
    """批量检查候选订阅（(sub, last_episode)）在 Jellyfin/Emby 中的最后一集观看状态。

    返回 {subscription_id: (last_episode, WatchCheckResult)}。
    """
    ms = cfg.get("media_server") or {}
    base_url = str(ms.get("base_url") or "").strip().rstrip("/")
    token = (api_key if api_key is not None else (secret_store.get("media_server_api_key") or "")).strip()
    if not base_url or not token or not candidates:
        return {}

    watched_percent = int(ms.get("watched_percent", 85))
    remaining_minutes = int(ms.get("remaining_minutes", 5))
    configured_uid = str(ms.get("user_id") or "").strip()
    server_type = str(ms.get("type") or "jellyfin").strip().lower()
    via = _resolve_proxy(cfg)

    user_id = configured_uid
    if not user_id:
        raw_users = await _get_json(f"{base_url}/Users", api_key=token, server_type=server_type, proxy_url=via)
        if not isinstance(raw_users, list) or not raw_users:
            raise ValueError("媒体服务器没有可用用户")
        admin = next((u for u in raw_users if (u.get("Policy") or {}).get("IsAdministrator")), raw_users[0])
        user_id = str(admin["Id"])

    series_payload = await _get_json(
        f"{base_url}/Users/{user_id}/Items",
        api_key=token,
        server_type=server_type,
        params={
            "IncludeItemTypes": "Series",
            "Recursive": "true",
            "Fields": "ProviderIds,OriginalTitle",
        },
        proxy_url=via,
    )
    series_items = (series_payload or {}).get("Items") or []

    series_cache: dict[str, list[dict[str, Any]]] = {}
    results: dict[int, tuple[int, WatchCheckResult]] = {}

    for sub, last_ep in candidates:
        series = _match_series(sub, series_items)
        if not series or not series.get("Id"):
            continue
        sid = str(series["Id"])
        if sid not in series_cache:
            ep_payload = await _get_json(
                f"{base_url}/Shows/{sid}/Episodes",
                api_key=token,
                server_type=server_type,
                params={"UserId": user_id, "Fields": "UserData,RunTimeTicks"},
                proxy_url=via,
            )
            series_cache[sid] = (ep_payload or {}).get("Items") or []

        ep_item = _find_episode(series_cache[sid], int(sub["season"]), last_ep)
        if not ep_item:
            continue
        check = evaluate_episode_watched(
            ep_item,
            watched_percent=watched_percent,
            remaining_minutes=remaining_minutes,
        )
        results[int(sub["id"])] = (last_ep, check)

    return results


def today_str() -> str:
    return time.strftime("%Y-%m-%d")


_SYNC_LOCK = asyncio.Lock()


def sync_lock() -> asyncio.Lock:
    return _SYNC_LOCK


async def sync_watched_with_store(
    cfg: dict[str, Any],
    store: Any,
    pipeline: Any,
    *,
    api_key: str | None = None,
) -> dict[str, Any]:
    """扫描已完结且全集已入库的订阅，检测 Jellyfin/Emby 最后一集观看状态。

    命中后自动结束订阅（若尚未置 finished）并写入 WATCHED 记录，供「已完结」分组标注「已看完」。
    """
    from . import subscriptions, works
    from .service.follow import aired_gaps

    ms = cfg.get("media_server") or {}
    base_url = str(ms.get("base_url") or "").strip()
    token = (api_key if api_key is not None else (secret_store.get("media_server_api_key") or "")).strip()
    if not base_url or not token:
        raise ValueError("尚未配置 Jellyfin / Emby 地址或 API Key")

    async with _SYNC_LOCK:
        subs = store.subscriptions()
        watched_map = dict(store.state_get(*subscriptions.WATCHED, {}) or {})
        stored = pipeline.known_series()
        report = (pipeline.query("episode_report") or {}).get("series", {})
        meta = store.subscription_metadata(
            [item["tmdbid"] for item in subs if item["tmdbid"]],
            [item["title"] for item in subs if not item["tmdbid"]],
        )

        candidates: list[tuple[dict[str, Any], int]] = []
        skipped_incomplete = 0
        for sub in subs:
            if sub.get("media_type") == "movie":
                continue
            sub_key = subscriptions.key(sub)
            if sub_key in watched_map:
                continue
            tmdb_info = meta["by_tmdbid"].get(int(sub["tmdbid"])) if sub["tmdbid"] else None
            titles = {sub["title"], *(tmdb_info["titles"] if tmdb_info else ())}
            have = sorted(works.episodes(stored, works.identity(sub["title"], tmdbid=sub["tmdbid"]), sub["season"]))
            entry = next((report[f"{title}|S{sub['season']:02d}"] for title in titles
                          if f"{title}|S{sub['season']:02d}" in report), {})
            aired = entry.get("aired")
            missing = aired_gaps(have, aired)
            last_ep = season_last_episode(sub, have=have, missing=missing)
            if last_ep is None:
                skipped_incomplete += 1
                continue
            candidates.append((sub, last_ep))

        if not candidates:
            store.heartbeat("media_server", status="ok", error=None)
            return {"checked": 0, "newly_watched": [], "skipped_incomplete": skipped_incomplete}

        try:
            matches = await fetch_watched_matches(cfg, candidates, api_key=token)
        except Exception as exc:
            store.heartbeat("media_server", status="error", error=str(exc))
            raise

        today = today_str()
        server_type = str(ms.get("type") or "jellyfin")
        newly_watched: list[dict[str, Any]] = []
        dirty = False

        for sub, _last_ep in candidates:
            found = matches.get(int(sub["id"]))
            if not found:
                continue
            ep_num, check = found
            if not check.watched:
                continue
            if not sub.get("finished"):
                store.set_subscription_finished(sub["id"], {"date": today, "episodes": ep_num})
            record = {
                "date": check.last_played_date or today,
                "episode": ep_num,
                "percent": check.percent,
                "remaining_sec": check.remaining_sec,
                "reason": check.reason,
                "source": server_type,
            }
            watched_map[subscriptions.key(sub)] = record
            dirty = True
            newly_watched.append({
                "id": sub["id"],
                "title": sub["title"],
                "season": sub["season"],
                "episode": ep_num,
                "percent": check.percent,
                "remaining_sec": check.remaining_sec,
                "reason": check.reason,
            })

        if dirty:
            store.state_set(*subscriptions.WATCHED, watched_map)
        store.heartbeat("media_server", status="ok", error=None)
        return {
            "checked": len(candidates),
            "newly_watched": newly_watched,
            "skipped_incomplete": skipped_incomplete,
        }



SUBTITLE_INVENTORY_KEY = ("media_server", "subtitle_inventory")
_SUBTITLE_SYNC_LOCK = asyncio.Lock()
_PATH_ROOTS = (
    "/media/strm/movies/", "/media/strm/tv/", "/media/strm/",
    "/media/local/anime-movies/", "/media/local/anime-tv/", "/media/local/",
)


def subtitle_path_key(path: str | None) -> str:
    """媒体服务器路径与 Reelay 落地路径的共同尾巴键（去库根、去扩展名、规范空白）。

    例：/media/strm/TV/分类/片名/Season 01/片名 - S01E01.strm 与
    分类/片名/Season 01/片名 - S01E01.mkv 得到同一键。只用于已入库文件对齐，
    不凭片名猜字幕；目录尾巴越长越可信，读时优先最长后缀匹配。
    """
    value = str(path or "").replace("\\", "/").strip().lower()
    for root in _PATH_ROOTS:
        if value.startswith(root):
            value = value[len(root):]
            break
    # ISO 原盘的 STRM 是 file.iso.strm，需连续剥两层扩展名才能与落地 file.iso 对齐。
    for _ in range(2):
        stripped = re.sub(r"\.(strm|mkv|mp4|avi|mov|wmv|flv|ts|m2ts|iso|rmvb|webm)$", "", value)
        if stripped == value:
            break
        value = stripped
    value = re.sub(r"\s+", " ", value).strip(" /")
    return value


def _subtitle_inventory_item(item: dict[str, Any]) -> dict[str, Any]:
    status = release.probed_subtitle_status(item.get("MediaStreams") or [])
    runtime = item.get("RunTimeTicks")
    return {
        "id": str(item.get("Id") or ""),
        "type": item.get("Type"),
        "path_key": subtitle_path_key(item.get("Path")),
        "tmdbid": _provider_tmdb_id(item) if "_provider_tmdb_id" in globals() else "",
        "season": item.get("ParentIndexNumber"),
        "episode": item.get("IndexNumber"),
        "episode_end": item.get("IndexNumberEnd"),
        "runtime_sec": round(int(runtime) / TICKS_PER_SEC) if isinstance(runtime, (int, float)) and runtime else None,
        **status,
    }


async def fetch_subtitle_inventory(cfg: dict[str, Any], *, api_key: str | None = None) -> dict[str, Any]:
    """低速只读拉取 Jellyfin/FastSTRM 已有探测结果；不触发 ffprobe、不扫 115。

    每页 500 条、页间让出事件循环。未探测项原样保留 unprobed，等 FastSTRM 后台
    预探测推进后下一轮自动补齐，绝不把未探测误报无字幕。
    """
    ms = cfg.get("media_server") or {}
    base_url = str(ms.get("base_url") or "").strip().rstrip("/")
    token = (api_key if api_key is not None else (secret_store.get("media_server_api_key") or "")).strip()
    if not base_url or not token:
        raise ValueError("尚未配置 Jellyfin / Emby 地址或 API Key")
    server_type = str(ms.get("type") or "jellyfin").strip().lower()
    via = _resolve_proxy(cfg)
    user_id = str(ms.get("user_id") or "").strip()
    if not user_id:
        users = await _get_json(f"{base_url}/Users", api_key=token, server_type=server_type, proxy_url=via)
        if not isinstance(users, list) or not users:
            raise ValueError("媒体服务器没有可用用户")
        admin = next((u for u in users if (u.get("Policy") or {}).get("IsAdministrator")), users[0])
        user_id = str(admin["Id"])
    items: list[dict[str, Any]] = []
    start = 0
    while True:
        payload = await _get_json(
            f"{base_url}/Users/{user_id}/Items", api_key=token, server_type=server_type, proxy_url=via,
            params={
                "IncludeItemTypes": "Movie,Episode", "Recursive": "true",
                "Fields": "MediaStreams,Path,ProviderIds,ParentIndexNumber,IndexNumber,IndexNumberEnd,RunTimeTicks",
                "StartIndex": str(start), "Limit": "500",
            },
        )
        batch = (payload or {}).get("Items") or []
        items.extend(_subtitle_inventory_item(item) for item in batch if isinstance(item, dict))
        total = int((payload or {}).get("TotalRecordCount") or len(items))
        start += len(batch)
        if not batch or start >= total:
            break
        await asyncio.sleep(0.2)
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {"updated_at": time.time(), "total": len(items), "counts": counts, "items": items}


async def sync_subtitle_inventory_with_store(cfg: dict[str, Any], store: Any, *, api_key: str | None = None) -> dict[str, Any]:
    async with _SUBTITLE_SYNC_LOCK:
        inventory = await fetch_subtitle_inventory(cfg, api_key=api_key)
        store.state_set(*SUBTITLE_INVENTORY_KEY, inventory)
        return {"total": inventory["total"], "counts": inventory["counts"], "updated_at": inventory["updated_at"]}


def get_subtitle_inventory(store: Any) -> dict[str, Any]:
    raw = store.state_get(*SUBTITLE_INVENTORY_KEY) or {}
    return raw if isinstance(raw, dict) else {}


def runtime_for_files(files: list[str] | None, inventory: dict[str, Any] | None) -> float | None:
    """按落地文件尾巴找 Jellyfin 实测时长（补字幕置信校验用）；无匹配返回 None。"""
    items = [i for i in (inventory or {}).get("items") or [] if isinstance(i, dict) and i.get("runtime_sec")]
    for file_path in files or []:
        key = subtitle_path_key(file_path)
        for item in items:
            ikey = str(item.get("path_key") or "")
            if ikey and (ikey == key or ikey.endswith("/" + key) or key.endswith("/" + ikey)):
                return float(item["runtime_sec"])
    return None


def subtitle_status_for_files(files: list[str] | None, inventory: dict[str, Any] | None) -> dict[str, Any] | None:
    """按落地文件尾巴把 Jellyfin 实测状态聚合到一部作品；无匹配返回 None（保持未知）。"""
    items = [item for item in (inventory or {}).get("items") or [] if isinstance(item, dict) and item.get("path_key")]
    if not files or not items:
        return None
    by_suffix: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        parts = str(item["path_key"]).split("/")
        for size in (1, 2, 3, 4):
            if len(parts) >= size:
                by_suffix.setdefault("/".join(parts[-size:]), []).append(item)
    matched: dict[str, dict[str, Any]] = {}
    for file_path in files:
        key = subtitle_path_key(file_path)
        parts = key.split("/")
        found: list[dict[str, Any]] = []
        for size in (4, 3, 2, 1):
            if len(parts) >= size:
                found = by_suffix.get("/".join(parts[-size:]), [])
                if found:
                    break
        # 同尾巴多版本时全部计入，避免只挑一份把缺字幕版本藏掉。
        for item in found:
            matched[str(item.get("id") or item["path_key"])] = item
    if not matched:
        return None
    counts: dict[str, int] = {}
    langs: list[str] = []
    codecs: list[str] = []
    external_count = 0
    for item in matched.values():
        counts[item["status"]] = counts.get(item["status"], 0) + 1
        external_count += int(item.get("external_count") or 0)
        for lang in item.get("langs") or []:
            if lang not in langs:
                langs.append(lang)
        for codec in item.get("codecs") or []:
            if codec not in codecs:
                codecs.append(codec)
    total = len(matched)
    zh = counts.get("zh", 0)
    unprobed = counts.get("unprobed", 0)
    foreign = counts.get("foreign", 0)
    none = counts.get("none", 0)
    zh_audio = counts.get("zh_audio", 0)
    if zh == total:
        status, label = "zh", f"中字 {zh}/{total}"
    elif zh:
        status, label = "partial_zh", f"中字 {zh}/{total}" + (f"·未探测 {unprobed}" if unprobed else "")
    elif unprobed == total:
        status, label = "unprobed", f"字幕未探测 {total}"
    elif foreign:
        status, label = "foreign", f"只有外语字幕 {foreign}/{total}" + (f"·未探测 {unprobed}" if unprobed else "")
    elif zh_audio and not none:
        status, label = "zh_audio", "中文音轨·无字幕轨"
    elif none or zh_audio:
        status, label = "none", f"实测无中字 {none + zh_audio}/{total}" + (f"·未探测 {unprobed}" if unprobed else "")
    else:
        status, label = "unknown", "字幕未知"
    return {"status": status, "label": label, "langs": langs, "codecs": codecs,
            "external_count": external_count, "matched_files": total, "counts": counts,
            "source": "media_server", "updated_at": (inventory or {}).get("updated_at")}


LANDING_STATE_KEY = ("media_server", "landing_verify")
LANDING_LOOKBACK_SEC = 7 * 86400
_VERIFY_LOCK = asyncio.Lock()


def _provider_tmdb_id(item: dict[str, Any]) -> str:
    providers = item.get("ProviderIds") or {}
    for key, val in providers.items():
        if str(key).lower() == "tmdb" and val is not None and str(val).strip():
            return str(val).strip()
    return ""


def get_landing_state(store: Any) -> dict[str, Any]:
    raw = store.state_get(*LANDING_STATE_KEY) or {}
    return {
        "checked_at": raw.get("checked_at"),
        "missing": list(raw.get("missing") or []),
        "verified_count": len(raw.get("verified_ids") or []),
        "scanning": bool(raw.get("scanning")),
        "scan_progress": raw.get("scan_progress"),
        "scan_checked_at": raw.get("scan_checked_at"),
        "error": raw.get("error"),
    }


def dismiss_landing_alerts(store: Any, task_ids: list[str] | None = None) -> dict[str, Any]:
    """手动忽略指定（或全部）Jellyfin 落地告警，写入 verified_ids 不再重复标红。"""
    raw = store.state_get(*LANDING_STATE_KEY) or {}
    verified_ids: list[str] = list(raw.get("verified_ids") or [])
    verified_set = set(verified_ids)
    current_missing: list[dict[str, Any]] = list(raw.get("missing") or [])

    if task_ids is None:
        dismiss_set: set[str] = set()
        for item in current_missing:
            for tid in item.get("task_ids") or [item.get("task_id")]:
                if tid:
                    dismiss_set.add(str(tid))
        next_missing: list[dict[str, Any]] = []
    else:
        dismiss_set = {str(tid).strip() for tid in task_ids if str(tid).strip()}
        next_missing = []
        for item in current_missing:
            item_ids = [str(t) for t in (item.get("task_ids") or [item.get("task_id")]) if t]
            remaining = [t for t in item_ids if t not in dismiss_set]
            if remaining:
                next_missing.append({**item, "task_id": remaining[0], "task_ids": remaining})

    for tid in dismiss_set:
        if tid not in verified_set:
            verified_ids.append(tid)
            verified_set.add(tid)

    state = {
        "checked_at": raw.get("checked_at"),
        "scanning": bool(raw.get("scanning")),
        "scan_progress": raw.get("scan_progress"),
        "scan_checked_at": raw.get("scan_checked_at"),
        "verified_ids": verified_ids[-500:],
        "missing": next_missing,
        "error": None,
    }
    store.state_set(*LANDING_STATE_KEY, state)
    return {"ok": True, "dismissed": len(dismiss_set), "remaining": len(next_missing)}


def _is_entry_dir(entry: dict[str, Any]) -> bool:
    return bool(entry.get("is_dir") or entry.get("is_directory"))


def _check_missing_against_storage_sync(
    pending: list[dict[str, Any]],
    drive_resolver: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    """仅对 Jellyfin 未见的候选项，精准核对 115 目标目录当前实际文件。

    - 同目录内缓存列举结果，避免重复调 115；
    - 仅在 115 明确确认文件/目录已不存在时，将其归入 ``absent_task_ids`` 消警；
    - 若 115 暂时不可达或报错，保守保留该告警不误消。
    """
    from . import media

    drive_cache: dict[str, Any] = {}
    dir_entries_cache: dict[tuple[int, str], list[dict[str, Any]] | None] = {}
    path_cid_cache: dict[tuple[int, str, str], str | None] = {}

    def resolve_drive(ctx: Any) -> Any:
        sname = str(ctx.meta.get("storage_name") or "default")
        if sname not in drive_cache:
            try:
                drive_cache[sname] = drive_resolver(ctx)
            except Exception as exc:  # noqa: BLE001
                log.debug("落地核验：获取存储驱动失败（保守保留告警）：%s", exc)
                drive_cache[sname] = None
        return drive_cache[sname]

    def list_cid(drive: Any, cid: str) -> list[dict[str, Any]] | None:
        key = (id(drive), str(cid))
        if key not in dir_entries_cache:
            try:
                arg: Any = int(cid) if str(cid).isdigit() else cid
                dir_entries_cache[key] = list(drive.iterdir(arg))
            except FileNotFoundError:
                dir_entries_cache[key] = None
        return dir_entries_cache[key]

    def resolve_rel_dir(drive: Any, base_cid: str, rel_dir: str) -> str | None:
        clean_rel = rel_dir.strip().strip("/")
        key = (id(drive), str(base_cid), clean_rel)
        if key in path_cid_cache:
            return path_cid_cache[key]
        cur_cid = str(base_cid)
        if clean_rel:
            for seg in clean_rel.split("/"):
                if not seg:
                    continue
                entries = list_cid(drive, cur_cid)
                if entries is None:
                    path_cid_cache[key] = None
                    return None
                child = next(
                    (e for e in entries if _is_entry_dir(e) and str(e.get("name") or "") == seg),
                    None,
                )
                if not child or child.get("id") is None:
                    path_cid_cache[key] = None
                    return None
                cur_cid = str(child["id"])
        path_cid_cache[key] = cur_cid
        return cur_cid

    def _filename_episodes(name: str) -> set[int]:
        pairs, _ = media.parse_episodes_in_filename(name)
        return {int(ep) for _, ep in pairs}

    def dir_snapshot(drive: Any, base_cid: str, rel_dir: str) -> tuple[set[str], set[str], list[str], set[int]] | None:
        tcid = resolve_rel_dir(drive, base_cid, rel_dir)
        if tcid is None:
            return set(), set(), [], set()
        entries = list_cid(drive, tcid)
        if entries is None:
            return set(), set(), [], set()
        files = [e for e in entries if not _is_entry_dir(e)]
        live_ids = {str(e.get("id")) for e in files if e.get("id") is not None}
        live_names = {str(e.get("name") or "") for e in files if e.get("name")}
        live_videos = [n for n in live_names if media.is_video(n)]
        live_eps: set[int] = set()
        for vn in live_videos:
            live_eps.update(_filename_episodes(vn))
        return live_ids, live_names, live_videos, live_eps

    kept: list[dict[str, Any]] = []
    absent_task_ids: list[str] = []

    for item in pending:
        ctx = item["ctx"]
        drive = resolve_drive(ctx)
        if drive is None:
            kept.append(item)
            continue

        org = ctx.meta.get("organize") or {}
        plan = org.get("plan") if isinstance(org.get("plan"), list) else []
        base_cid = org.get("base_cid") if org.get("base_cid") is not None else ctx.save_dir_cid

        try:
            if plan and base_cid is not None:
                if item["media_type"] == "movie":
                    exists_any = False
                    for pitem in plan:
                        if not isinstance(pitem, dict):
                            continue
                        rel = str(pitem.get("target_dir") or "")
                        snap = dir_snapshot(drive, str(base_cid), rel)
                        if snap is None:
                            exists_any = True
                            break
                        live_ids, live_names, live_videos, _ = snap
                        src_id = str(pitem.get("src_id") or "")
                        tname = str(pitem.get("target_name") or "")
                        if (src_id and src_id in live_ids) or (tname and tname in live_names) or (rel.strip("/") and live_videos):
                            exists_any = True
                            break
                    if exists_any:
                        kept.append(item)
                    else:
                        absent_task_ids.append(item["task_id"])
                    continue

                # TV：逐集核对目标季目录里文件是否仍在 115
                unseen_pairs: list[tuple[int, int]] = list(item.get("unseen_pairs") or [])
                if not unseen_pairs:
                    # 无具体集号时只要任一整理目录还有视频即保留
                    exists_any = False
                    for pitem in plan:
                        if not isinstance(pitem, dict):
                            continue
                        snap = dir_snapshot(drive, str(base_cid), str(pitem.get("target_dir") or ""))
                        if snap is None or snap[2]:
                            exists_any = True
                            break
                    if exists_any:
                        kept.append(item)
                    else:
                        absent_task_ids.append(item["task_id"])
                    continue

                still_present: list[tuple[int, int]] = []
                for season, ep in unseen_pairs:
                    matched_plans = [
                        pitem for pitem in plan
                        if isinstance(pitem, dict) and (
                            ep in _filename_episodes(str(pitem.get("target_name") or ""))
                            or ep in _filename_episodes(str(pitem.get("src_name") or ""))
                        )
                    ]
                    check_plans = matched_plans or [pitem for pitem in plan if isinstance(pitem, dict)]
                    ep_exists = False
                    for pitem in check_plans:
                        snap = dir_snapshot(drive, str(base_cid), str(pitem.get("target_dir") or ""))
                        if snap is None:
                            ep_exists = True
                            break
                        live_ids, live_names, _, live_eps = snap
                        src_id = str(pitem.get("src_id") or "")
                        tname = str(pitem.get("target_name") or "")
                        if (src_id and src_id in live_ids) or (tname and tname in live_names) or (ep in live_eps):
                            ep_exists = True
                            break
                    if ep_exists:
                        still_present.append((season, ep))

                if still_present:
                    seasons = sorted({s for s, _ in still_present})
                    kept.append({
                        **item,
                        "season": seasons[0] if len(seasons) == 1 else None,
                        "unseen_pairs": still_present,
                        "missing_episodes": [ep for _, ep in still_present],
                        "missing_pairs": [list(p) for p in still_present],
                    })
                else:
                    absent_task_ids.append(item["task_id"])
                continue

            # 未整理任务回退：按 storage.landed 文件 ID 用 get_attr 确认文件是否仍在 115
            landed = (ctx.meta.get("storage") or {}).get("landed") or []
            fids = [str(f.get("id")) for f in landed if isinstance(f, dict) and f.get("id") is not None]
            if not fids or not hasattr(drive, "get_attr"):
                kept.append(item)
                continue
            any_alive = False
            for fid in fids:
                try:
                    arg_id: Any = int(fid) if fid.isdigit() else fid
                    drive.get_attr(arg_id)
                    any_alive = True
                    break
                except FileNotFoundError:
                    continue
            if any_alive:
                kept.append(item)
            else:
                absent_task_ids.append(item["task_id"])
        except Exception as exc:  # noqa: BLE001 - 115 网络/风控异常时保守保留告警，不误消
            log.debug("落地核验：检查 115 存在性异常（任务 %s，保守保留）：%s", item["task_id"], exc)
            kept.append(item)

    return kept, absent_task_ids


_SEASON_SEG_RE = re.compile(r"^(?:season\s*\d+|s\d{1,2}|specials|第\s*\d+\s*季)$", re.I)


def _path_segments(path: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"[\\/]+", str(path or "").strip()) if seg.strip()]


def _work_folder_from_dir(rel_or_abs_dir: str) -> str:
    """从整理目标目录或 115 路径中提取作品级目录名（自动剥离末尾 Season XX / Specials）。"""
    segs = _path_segments(rel_or_abs_dir)
    while segs and _SEASON_SEG_RE.match(segs[-1]):
        segs.pop()
    return segs[-1] if segs else ""


def _candidate_work_folders(ctx: Any, pan_dirs: list[str]) -> set[str]:
    """收集任务对应的精确作品目录名（小写），用于 Jellyfin Path 精确兜底匹配与误扫诊断。"""
    folders: set[str] = set()
    plan = (ctx.meta.get("organize") or {}).get("plan") or []
    if isinstance(plan, list):
        for item in plan:
            if not isinstance(item, dict):
                continue
            folder = _work_folder_from_dir(str(item.get("target_dir") or ""))
            if len(folder) >= 2:
                folders.add(folder.lower())
    for pdir in pan_dirs or []:
        folder = _work_folder_from_dir(str(pdir or ""))
        if len(folder) >= 2:
            folders.add(folder.lower())
    return folders


def _item_folder_keys(item: dict[str, Any], *, is_series: bool) -> set[str]:
    """从 Jellyfin 条目的 Path 中提取可供精确比对的目录名（小写）。"""
    segs = _path_segments(str(item.get("Path") or ""))
    if not segs:
        return set()
    keys: set[str] = set()
    if is_series:
        # Series 的 Path 通常直接指向作品目录（如 /data/strm/动漫/西游记 (1999) [tmdbid=123]）
        last = segs[-1]
        if _SEASON_SEG_RE.match(last) and len(segs) >= 2:
            keys.add(segs[-2].lower())
        else:
            keys.add(last.lower())
        return keys
    # Movie / Video 的 Path 通常是文件路径（如 .../西游记 (1999)/Season 01/西游记 - S01E52.strm）
    dir_segs = segs[:-1] if "." in segs[-1] else segs
    while dir_segs and _SEASON_SEG_RE.match(dir_segs[-1]):
        dir_segs.pop()
    if dir_segs:
        keys.add(dir_segs[-1].lower())
    return keys


SCAN_DEFER_RECHECK_SEC = 30


async def get_library_scan_status(
    base_url: str,
    *,
    api_key: str,
    server_type: str = "jellyfin",
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """查询 Jellyfin / Emby 是否正在执行「扫描媒体库」后台任务（GET /ScheduledTasks）。

    无权限或接口不可用时保守返回 scanning=False，绝不阻断正常核验。
    """
    try:
        tasks = await _get_json(
            f"{base_url}/ScheduledTasks",
            api_key=api_key,
            server_type=server_type,
            proxy_url=proxy_url,
            timeout=10.0,
        )
    except Exception as exc:  # noqa: BLE001 - 部分受限 API Key 可能无权读 ScheduledTasks，静默回退
        log.debug("查询媒体服务器扫库状态失败（已忽略，继续核验）：%s", exc)
        return {"scanning": False, "progress": None, "task_name": None}

    if not isinstance(tasks, list):
        return {"scanning": False, "progress": None, "task_name": None}

    for task in tasks:
        if not isinstance(task, dict):
            continue
        state = str(task.get("State") or "").strip().lower()
        if state not in ("running", "cancelling"):
            continue
        key = str(task.get("Key") or "").strip().lower()
        name = str(task.get("Name") or "").strip()
        name_low = name.lower()
        if (
            key == "refreshlibrary"
            or "refreshlibrary" in key
            or "scan media library" in name_low
            or "扫描媒体库" in name
        ):
            raw_pct = task.get("CurrentProgressPercentage")
            pct = round(max(0.0, min(100.0, float(raw_pct))), 1) if isinstance(raw_pct, (int, float)) else None
            return {"scanning": True, "progress": pct, "task_name": name or "扫描媒体库"}

    return {"scanning": False, "progress": None, "task_name": None}


def _aggregate_missing_alerts(items: list[dict[str, Any]], *, checked_at: float | None = None) -> list[dict[str, Any]]:
    """按 (tmdbid, media_type, season) 聚合告警，同剧同季多集缺口合并为一条，避免刷屏。"""
    grouped: dict[tuple[int, str, int | None], dict[str, Any]] = {}
    for item in items:
        key = (int(item["tmdbid"]), str(item["media_type"]), item.get("season"))
        cur = grouped.get(key)
        task_ids = list(dict.fromkeys([*(cur["task_ids"] if cur else []), item["task_id"]]))
        pan_dirs = list(dict.fromkeys([*(cur["pan_dirs"] if cur else []), *(item.get("pan_dirs") or [])]))
        raw_pairs = [*(cur["missing_pairs"] if cur else []), *(item.get("missing_pairs") or [])]
        unique_pairs = sorted({(int(p[0]), int(p[1])) for p in raw_pairs if len(p) == 2})
        unique_eps = [ep for _, ep in unique_pairs] if unique_pairs else sorted(
            set([*(cur["missing_episodes"] if cur else []), *(item.get("missing_episodes") or [])])
        )
        reason = item.get("reason") or (cur.get("reason") if cur else None)
        reason_detail = item.get("reason_detail") if item.get("reason") == "misclassified_as_movie" else None
        if cur is None:
            grouped[key] = {
                "task_id": item["task_id"],
                "task_ids": task_ids,
                "title": item["title"],
                "tmdbid": int(item["tmdbid"]),
                "media_type": item["media_type"],
                "season": item.get("season"),
                "missing_episodes": unique_eps,
                "missing_pairs": [list(p) for p in unique_pairs],
                "pan_dirs": pan_dirs,
                "saved_at": item["saved_at"],
                "elapsed_min": item["elapsed_min"],
                **({"checked_at": checked_at} if checked_at is not None else {}),
                **({"reason": reason} if reason else {}),
                **({"reason_detail": reason_detail} if reason_detail else {}),
            }
        else:
            cur["task_ids"] = task_ids
            cur["pan_dirs"] = pan_dirs
            cur["missing_episodes"] = unique_eps
            cur["missing_pairs"] = [list(p) for p in unique_pairs]
            cur["saved_at"] = min(cur["saved_at"], item["saved_at"])
            cur["elapsed_min"] = max(cur["elapsed_min"], item["elapsed_min"])
            if checked_at is not None:
                cur["checked_at"] = checked_at
            if reason == "misclassified_as_movie":
                cur["reason"] = reason
                if reason_detail:
                    cur["reason_detail"] = reason_detail
            elif reason and not cur.get("reason"):
                cur["reason"] = reason
                cur.pop("reason_detail", None)
    out = list(grouped.values())
    out.sort(key=lambda x: -x["elapsed_min"])
    return out


async def verify_landing_with_store(
    cfg: dict[str, Any],
    store: Any,
    *,
    api_key: str | None = None,
    now: float | None = None,
    drive_resolver: Any = None,
) -> dict[str, Any]:
    """按 tmdbid + 精确作品目录路径 + 季集号核验近期 115 已入库任务是否已出现在 Jellyfin / Emby 中。

    核验原则：
    - 核验前先查 Jellyfin / Emby 扫库状态：若正在扫描媒体库则直接延后（30 秒后自动复核），绝不在扫描中途误报缺集；
    - 优先按 ProviderIds.Tmdb 精准匹配；未命中时按 115 整理目录名精确比对 Jellyfin Path（防刮削 ID 偏差误报，
      绝不做标题模糊匹配）；
    - 若剧集在 Series 中未见、但在 Movie/Video 中按作品目录路径命中，精准标注为「误扫为电影/散装视频」便于定位媒体库配置问题；
    - 仅对 Jellyfin 未见的候选项，若提供了 ``drive_resolver``，再核对 115 目标目录当前实际文件：
      只有「115 里实际仍在 + Jellyfin 里未见」才报缺；115 里已删除/移走的旧文件自动消警；
    - 同一部剧同一季的多条任务告警自动聚合成一条，并附带精确 115 目录与最新核验时间。
    """
    from . import downstream
    from .contracts import TaskState

    ms = cfg.get("media_server") or {}
    ds = cfg.get("downstream") or {}
    base_url = str(ms.get("base_url") or "").strip().rstrip("/")
    token = (api_key if api_key is not None else (secret_store.get("media_server_api_key") or "")).strip()
    if not base_url or not token:
        raise ValueError("尚未配置 Jellyfin / Emby 地址或 API Key")

    server_type = str(ms.get("type") or "jellyfin").strip().lower()
    grace_min = max(5, int(ds.get("verify_grace_min", 30)))
    grace_sec = grace_min * 60
    now_ts = time.time() if now is None else now
    cutoff = now_ts - LANDING_LOOKBACK_SEC

    async with _VERIFY_LOCK:
        prev = store.state_get(*LANDING_STATE_KEY) or {}
        verified_ids: list[str] = list(prev.get("verified_ids") or [])
        verified_set = set(verified_ids)

        done_rows = store.list_task_contexts([TaskState.DONE], 300)
        candidates: list[dict[str, Any]] = []
        for row, ctx in done_rows:
            tid = str(ctx.task_id)
            if tid in verified_set:
                continue
            saved_at = float(row.get("updated_at") or 0)
            if saved_at < cutoff or (now_ts - saved_at) < grace_sec:
                continue
            p = ctx.parsed
            if not p or not p.title:
                continue
            tmdb_id = (ctx.meta.get("tmdb") or {}).get("tmdbid") or p.raw_fields.get("tmdbid")
            if not tmdb_id:
                continue
            pairs = sorted(set(ctx.episode_pairs()))
            is_tv = bool(pairs) or p.media_type == "tv" or (p.media_type == "anime" and p.season is not None)
            pan_dirs = downstream.extract_pan_dirs(store, ctx)
            candidates.append({
                "ctx": ctx,
                "task_id": tid,
                "title": p.title,
                "tmdbid": str(int(tmdb_id)),
                "media_type": "tv" if is_tv else "movie",
                "pairs": pairs,
                "pan_dirs": pan_dirs,
                "work_folders": _candidate_work_folders(ctx, pan_dirs),
                "saved_at": saved_at,
                "elapsed_min": max(1, int((now_ts - saved_at) // 60)),
            })

        if not candidates:
            state = {
                "checked_at": now_ts,
                "scanning": False,
                "scan_progress": None,
                "scan_checked_at": now_ts,
                "verified_ids": verified_ids[-500:],
                "missing": [],
                "error": None,
            }
            store.state_set(*LANDING_STATE_KEY, state)
            return {
                "checked": 0,
                "verified": 0,
                "absent_in_storage": 0,
                "missing": [],
                "checked_at": now_ts,
                "scanning": False,
                "scan_progress": None,
                "deferred": False,
            }

        via = _resolve_proxy(cfg)
        scan_status = await get_library_scan_status(
            base_url, api_key=token, server_type=server_type, proxy_url=via,
        )
        if scan_status.get("scanning"):
            prev_missing = list(prev.get("missing") or [])
            state = {
                "checked_at": prev.get("checked_at"),
                "scanning": True,
                "scan_progress": scan_status.get("progress"),
                "scan_checked_at": now_ts,
                "verified_ids": verified_ids[-500:],
                "missing": prev_missing,
                "error": None,
            }
            store.state_set(*LANDING_STATE_KEY, state)
            store.state_set(downstream.STATE_PLUGIN, downstream.VERIFY_DUE_KEY, now_ts + SCAN_DEFER_RECHECK_SEC)
            log.info(
                "Jellyfin 正在扫描媒体库（进度 %s），本次落地核验延后 %d 秒自动复核",
                f"{scan_status['progress']}%" if scan_status.get("progress") is not None else "未知",
                SCAN_DEFER_RECHECK_SEC,
            )
            return {
                "checked": 0,
                "verified": 0,
                "absent_in_storage": 0,
                "missing": prev_missing,
                "checked_at": prev.get("checked_at"),
                "scanning": True,
                "scan_progress": scan_status.get("progress"),
                "deferred": True,
            }

        user_id = str(ms.get("user_id") or "").strip()
        if not user_id:
            raw_users = await _get_json(f"{base_url}/Users", api_key=token, server_type=server_type, proxy_url=via)
            if not isinstance(raw_users, list) or not raw_users:
                raise ValueError("媒体服务器没有可用用户")
            admin = next((u for u in raw_users if (u.get("Policy") or {}).get("IsAdministrator")), raw_users[0])
            user_id = str(admin["Id"])

        need_tv = any(c["media_type"] == "tv" for c in candidates)
        need_movie = any(c["media_type"] == "movie" for c in candidates)

        series_by_tmdb: dict[str, list[str]] = {}
        series_by_folder: dict[str, list[str]] = {}
        if need_tv:
            series_payload = await _get_json(
                f"{base_url}/Users/{user_id}/Items",
                api_key=token,
                server_type=server_type,
                params={"IncludeItemTypes": "Series", "Recursive": "true", "Fields": "ProviderIds,Path"},
                proxy_url=via,
            )
            for item in (series_payload or {}).get("Items") or []:
                sid = str(item.get("Id") or "").strip()
                if not sid:
                    continue
                tmdb_key = _provider_tmdb_id(item)
                if tmdb_key:
                    series_by_tmdb.setdefault(tmdb_key, []).append(sid)
                for fkey in _item_folder_keys(item, is_series=True):
                    if sid not in series_by_folder.setdefault(fkey, []):
                        series_by_folder[fkey].append(sid)

        movie_tmdbs: set[str] = set()
        movie_folders: set[str] = set()
        movies_loaded = False
        if need_movie:
            movie_payload = await _get_json(
                f"{base_url}/Users/{user_id}/Items",
                api_key=token,
                server_type=server_type,
                params={"IncludeItemTypes": "Movie", "Recursive": "true", "Fields": "ProviderIds,Path"},
                proxy_url=via,
            )
            movies_loaded = True
            for item in (movie_payload or {}).get("Items") or []:
                tmdb_key = _provider_tmdb_id(item)
                if tmdb_key:
                    movie_tmdbs.add(tmdb_key)
                movie_folders.update(_item_folder_keys(item, is_series=False))

        episodes_cache: dict[str, list[dict[str, Any]]] = {}
        raw_missing: list[dict[str, Any]] = []
        newly_verified = 0

        for cand in candidates:
            if cand["media_type"] == "movie":
                folder_hit = bool(cand["work_folders"] and (cand["work_folders"] & movie_folders))
                if cand["tmdbid"] in movie_tmdbs or folder_hit:
                    verified_ids.append(cand["task_id"])
                    verified_set.add(cand["task_id"])
                    newly_verified += 1
                else:
                    raw_missing.append({
                        "ctx": cand["ctx"],
                        "task_id": cand["task_id"],
                        "title": cand["title"],
                        "tmdbid": int(cand["tmdbid"]),
                        "media_type": "movie",
                        "season": None,
                        "unseen_pairs": [],
                        "missing_episodes": [],
                        "missing_pairs": [],
                        "pan_dirs": cand["pan_dirs"],
                        "work_folders": cand["work_folders"],
                        "saved_at": cand["saved_at"],
                        "elapsed_min": cand["elapsed_min"],
                        "reason": "not_found",
                    })
                continue

            sids = list(series_by_tmdb.get(cand["tmdbid"]) or [])
            if not sids and cand["work_folders"]:
                for fkey in cand["work_folders"]:
                    for sid in series_by_folder.get(fkey) or []:
                        if sid not in sids:
                            sids.append(sid)

            if not sids:
                seasons = sorted({s for s, _ in cand["pairs"]})
                raw_missing.append({
                    "ctx": cand["ctx"],
                    "task_id": cand["task_id"],
                    "title": cand["title"],
                    "tmdbid": int(cand["tmdbid"]),
                    "media_type": "tv",
                    "season": seasons[0] if len(seasons) == 1 else None,
                    "unseen_pairs": list(cand["pairs"]),
                    "missing_episodes": [ep for _, ep in cand["pairs"]],
                    "missing_pairs": [list(p) for p in cand["pairs"]],
                    "pan_dirs": cand["pan_dirs"],
                    "work_folders": cand["work_folders"],
                    "saved_at": cand["saved_at"],
                    "elapsed_min": cand["elapsed_min"],
                    "reason": "not_found",
                })
                continue

            all_eps: list[dict[str, Any]] = []
            for sid in sids:
                if sid not in episodes_cache:
                    ep_payload = await _get_json(
                        f"{base_url}/Shows/{sid}/Episodes",
                        api_key=token,
                        server_type=server_type,
                        params={"UserId": user_id},
                        proxy_url=via,
                    )
                    episodes_cache[sid] = (ep_payload or {}).get("Items") or []
                all_eps.extend(episodes_cache[sid])

            if not cand["pairs"]:
                verified_ids.append(cand["task_id"])
                verified_set.add(cand["task_id"])
                newly_verified += 1
                continue

            unseen_pairs = [
                (s, ep) for s, ep in cand["pairs"]
                if _find_episode(all_eps, int(s), int(ep)) is None
            ]
            if not unseen_pairs:
                verified_ids.append(cand["task_id"])
                verified_set.add(cand["task_id"])
                newly_verified += 1
            else:
                seasons = sorted({s for s, _ in unseen_pairs})
                raw_missing.append({
                    "ctx": cand["ctx"],
                    "task_id": cand["task_id"],
                    "title": cand["title"],
                    "tmdbid": int(cand["tmdbid"]),
                    "media_type": "tv",
                    "season": seasons[0] if len(seasons) == 1 else None,
                    "unseen_pairs": unseen_pairs,
                    "missing_episodes": [ep for _, ep in unseen_pairs],
                    "missing_pairs": [list(p) for p in unseen_pairs],
                    "pan_dirs": cand["pan_dirs"],
                    "work_folders": cand["work_folders"],
                    "saved_at": cand["saved_at"],
                    "elapsed_min": cand["elapsed_min"],
                    "reason": "missing_episodes",
                })

        # 针对 Series 里完全未见的剧集，探测是否被 Jellyfin 误扫成了 Movie/Video（如剧集放进电影库或二级分类层级过深）
        unmatched_tv = [
            item for item in raw_missing
            if item["media_type"] == "tv" and item.get("reason") == "not_found" and item.get("work_folders")
        ]
        if unmatched_tv:
            video_folders = set(movie_folders)
            try:
                probe_types = "Video" if movies_loaded else "Movie,Video"
                extra_payload = await _get_json(
                    f"{base_url}/Users/{user_id}/Items",
                    api_key=token,
                    server_type=server_type,
                    params={"IncludeItemTypes": probe_types, "Recursive": "true", "Fields": "Path"},
                    proxy_url=via,
                )
                for item in (extra_payload or {}).get("Items") or []:
                    video_folders.update(_item_folder_keys(item, is_series=False))
            except Exception as exc:  # noqa: BLE001 - 诊断探测失败不影响主核验结果
                log.debug("落地核验：探测误扫为电影/视频条目失败（已忽略）：%s", exc)
            for item in unmatched_tv:
                if item["work_folders"] & video_folders:
                    item["reason"] = "misclassified_as_movie"
                    item["reason_detail"] = "Jellyfin 误扫为电影/散装视频，请检查媒体库类型或目录层级"

        absent_ids: list[str] = []
        if raw_missing and drive_resolver is not None:
            raw_missing, absent_ids = await asyncio.to_thread(
                _check_missing_against_storage_sync,
                raw_missing,
                drive_resolver,
            )
            for tid in absent_ids:
                if tid not in verified_set:
                    verified_ids.append(tid)
                    verified_set.add(tid)

        missing_alerts = _aggregate_missing_alerts(raw_missing, checked_at=now_ts)
        state = {
            "checked_at": now_ts,
            "scanning": False,
            "scan_progress": None,
            "scan_checked_at": now_ts,
            "verified_ids": verified_ids[-500:],
            "missing": missing_alerts[:50],
            "error": None,
        }
        store.state_set(*LANDING_STATE_KEY, state)
        return {
            "checked": len(candidates),
            "verified": newly_verified,
            "absent_in_storage": len(absent_ids),
            "missing": missing_alerts[:50],
            "checked_at": now_ts,
            "scanning": False,
            "scan_progress": None,
            "deferred": False,
        }


