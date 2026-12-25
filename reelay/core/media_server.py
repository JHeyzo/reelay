"""媒体服务器观看记录检测（Jellyfin / Emby 兼容协议）。

用于检测「已完结且全集已入库」的追剧订阅，在用户播完最后一集（支持片尾容错：原生 Played、
进度百分比阈值或剩余时长阈值）后自动结束订阅，并在「已完结」分组中标注「已看完」方便后续清理。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from . import proxy as proxy_mod
from . import secret_store, tmdb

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


def _headers(api_key: str) -> dict[str, str]:
    token = api_key.strip()
    escaped = token.replace("\\", "\\\\").replace('"', '\\"')
    return {
        "X-Emby-Token": token,
        "Authorization": f'MediaBrowser Token="{escaped}"',
        "Accept": "application/json",
    }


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
    params: dict[str, Any] | None = None,
    proxy_url: str | None = None,
    timeout: float = 15.0,
) -> Any:
    full_url = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    headers = _headers(api_key)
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


async def _get_json(
    url: str,
    *,
    api_key: str,
    params: dict[str, Any] | None = None,
    proxy_url: str | None = None,
    timeout: float = 15.0,
) -> Any:
    return await asyncio.to_thread(
        _get_json_sync,
        url,
        api_key=api_key,
        params=params,
        proxy_url=proxy_url,
        timeout=timeout,
    )


async def test_connection(
    *,
    base_url: str,
    api_key: str,
    cfg: dict[str, Any] | None = None,
    use_proxy: bool | None = None,
) -> dict[str, Any]:
    """测试 Jellyfin / Emby 连接并返回服务器信息与可用用户列表。"""
    url = base_url.strip().rstrip("/")
    token = api_key.strip()
    if not url:
        raise ValueError("请先填写 Jellyfin / Emby 服务器地址")
    if not token:
        raise ValueError("请先填写 API Key")

    via = _resolve_proxy(cfg or {}, use_proxy=use_proxy)
    info = await _get_json(f"{url}/System/Info", api_key=token, proxy_url=via)
    raw_users = await _get_json(f"{url}/Users", api_key=token, proxy_url=via)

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
    via = _resolve_proxy(cfg)

    user_id = configured_uid
    if not user_id:
        raw_users = await _get_json(f"{base_url}/Users", api_key=token, proxy_url=via)
        if not isinstance(raw_users, list) or not raw_users:
            raise ValueError("媒体服务器没有可用用户")
        admin = next((u for u in raw_users if (u.get("Policy") or {}).get("IsAdministrator")), raw_users[0])
        user_id = str(admin["Id"])

    series_payload = await _get_json(
        f"{base_url}/Users/{user_id}/Items",
        api_key=token,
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

