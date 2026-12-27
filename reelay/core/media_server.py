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
        "error": raw.get("error"),
    }


async def verify_landing_with_store(
    cfg: dict[str, Any],
    store: Any,
    *,
    api_key: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """按 tmdbid + 季集号精准核验近期 115 已入库任务是否已出现在 Jellyfin / Emby 中。

    严格只按 ProviderIds.Tmdb 匹配，绝不做标题模糊匹配，避免误报；未绑定 tmdbid 的任务自动跳过。
    入库超过 verify_grace_min（默认 30 分钟）仍未出现在媒体服务器中的条目记入 missing 列表供前端标红提醒。
    """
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
            is_tv = bool(pairs) or p.media_type in ("tv", "anime")
            candidates.append({
                "task_id": tid,
                "title": p.title,
                "tmdbid": str(int(tmdb_id)),
                "media_type": "tv" if is_tv else "movie",
                "pairs": pairs,
                "saved_at": saved_at,
                "elapsed_min": max(1, int((now_ts - saved_at) // 60)),
            })

        if not candidates:
            state = {
                "checked_at": now_ts,
                "verified_ids": verified_ids[-500:],
                "missing": [],
                "error": None,
            }
            store.state_set(*LANDING_STATE_KEY, state)
            return {"checked": 0, "verified": 0, "missing": [], "checked_at": now_ts}

        via = _resolve_proxy(cfg)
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
        if need_tv:
            series_payload = await _get_json(
                f"{base_url}/Users/{user_id}/Items",
                api_key=token,
                server_type=server_type,
                params={"IncludeItemTypes": "Series", "Recursive": "true", "Fields": "ProviderIds"},
                proxy_url=via,
            )
            for item in (series_payload or {}).get("Items") or []:
                tmdb_key = _provider_tmdb_id(item)
                if tmdb_key and item.get("Id"):
                    series_by_tmdb.setdefault(tmdb_key, []).append(str(item["Id"]))

        movie_tmdbs: set[str] = set()
        if need_movie:
            movie_payload = await _get_json(
                f"{base_url}/Users/{user_id}/Items",
                api_key=token,
                server_type=server_type,
                params={"IncludeItemTypes": "Movie", "Recursive": "true", "Fields": "ProviderIds"},
                proxy_url=via,
            )
            for item in (movie_payload or {}).get("Items") or []:
                tmdb_key = _provider_tmdb_id(item)
                if tmdb_key:
                    movie_tmdbs.add(tmdb_key)

        episodes_cache: dict[str, list[dict[str, Any]]] = {}
        missing_alerts: list[dict[str, Any]] = []
        newly_verified = 0

        for cand in candidates:
            if cand["media_type"] == "movie":
                if cand["tmdbid"] in movie_tmdbs:
                    verified_ids.append(cand["task_id"])
                    verified_set.add(cand["task_id"])
                    newly_verified += 1
                else:
                    missing_alerts.append({
                        "task_id": cand["task_id"],
                        "title": cand["title"],
                        "tmdbid": int(cand["tmdbid"]),
                        "media_type": "movie",
                        "season": None,
                        "missing_episodes": [],
                        "saved_at": cand["saved_at"],
                        "elapsed_min": cand["elapsed_min"],
                    })
                continue

            sids = series_by_tmdb.get(cand["tmdbid"]) or []
            if not sids:
                seasons = sorted({s for s, _ in cand["pairs"]})
                missing_alerts.append({
                    "task_id": cand["task_id"],
                    "title": cand["title"],
                    "tmdbid": int(cand["tmdbid"]),
                    "media_type": "tv",
                    "season": seasons[0] if len(seasons) == 1 else None,
                    "missing_episodes": [ep for _, ep in cand["pairs"]],
                    "missing_pairs": [list(p) for p in cand["pairs"]],
                    "saved_at": cand["saved_at"],
                    "elapsed_min": cand["elapsed_min"],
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
                missing_alerts.append({
                    "task_id": cand["task_id"],
                    "title": cand["title"],
                    "tmdbid": int(cand["tmdbid"]),
                    "media_type": "tv",
                    "season": seasons[0] if len(seasons) == 1 else None,
                    "missing_episodes": [ep for _, ep in unseen_pairs],
                    "missing_pairs": [list(p) for p in unseen_pairs],
                    "saved_at": cand["saved_at"],
                    "elapsed_min": cand["elapsed_min"],
                })

        missing_alerts.sort(key=lambda x: -x["elapsed_min"])
        state = {
            "checked_at": now_ts,
            "verified_ids": verified_ids[-500:],
            "missing": missing_alerts[:50],
            "error": None,
        }
        store.state_set(*LANDING_STATE_KEY, state)
        return {
            "checked": len(candidates),
            "verified": newly_verified,
            "missing": missing_alerts[:50],
            "checked_at": now_ts,
        }


