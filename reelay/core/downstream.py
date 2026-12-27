"""入库后下游联动（MoviePilot P115StrmHelper 同步 + Jellyfin 媒体库刷新）。

设计要点：
- 入库整理完成（on_saved）时调用 ``enqueue_saved``，只写入带防抖截止时间（``debounce_sec``，默认 30 秒）的
  待触发记录，**绝不阻塞入库主流程**；
- 短时间内连续入库多集自动合并为一次触发，避免反复轰炸 MoviePilot 与 115；
- Worker 周期轮询 ``tick``：到期先调用 MoviePilot 同步接口（POST ``<base_url><sync_path>?token=<token>``），
  再按配置延迟（``jellyfin_refresh_delay_sec``，默认 60 秒）调用 Jellyfin ``POST /Library/Refresh``；
- 任何下游网络异常或接口报错只记日志和状态摘要，绝不影响任务 DONE 状态；所有日志与状态均对 token 脱敏。
"""
from __future__ import annotations

import asyncio
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import media_server, proxy as proxy_mod, secret_store
from .contracts import PipelineContext

log = logging.getLogger("reelay.downstream")

STATE_PLUGIN = "downstream"
PENDING_KEY = "pending_sync"
JELLYFIN_DUE_KEY = "jellyfin_due"
LAST_RUN_KEY = "last_run"

_TICK_LOCK = asyncio.Lock()


def _sanitize(text: str, token: str = "") -> str:
    out = str(text or "")
    if token:
        out = out.replace(token, "***")
        out = out.replace(urllib.parse.quote(token, safe=""), "***")
    return out[:300]


def _build_mp_url(base_url: str, sync_path: str, token: str) -> str:
    clean_base = base_url.strip().rstrip("/")
    clean_path = sync_path.strip() or "/api/v1/plugin/P115StrmHelper/full_sync"
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    raw = f"{clean_base}{clean_path}"
    parsed = urllib.parse.urlsplit(raw)
    qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if token:
        qs = [(k, v) for k, v in qs if k != "token"]
        qs.append(("token", token))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(qs), ""))


def _resolve_mp_proxy(cfg: dict[str, Any], *, use_proxy: bool | None = None) -> str | None:
    ds = cfg.get("downstream") or {}
    want = bool(ds.get("moviepilot_use_proxy", False)) if use_proxy is None else bool(use_proxy)
    if not want:
        return None
    raw = str((cfg.get("proxy") or {}).get("url") or "").strip()
    if not raw:
        return None
    return proxy_mod.with_password(raw, secret_store.get("proxy_password"))


def _post_mp_sync(url: str, *, token: str, proxy_url: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
    started = time.monotonic()
    headers = {"Accept": "application/json"}
    if proxy_url:
        client = proxy_mod.http_client(proxy_url)
        try:
            resp = client.post(url, headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"无法连接 MoviePilot：{_sanitize(str(exc), token)}") from None
        elapsed_ms = int((time.monotonic() - started) * 1000)
        body = _sanitize(resp.text, token)
        if resp.is_error:
            raise RuntimeError(f"MoviePilot 返回 HTTP {resp.status_code}：{body[:160]}")
        return {"ok": True, "status_code": resp.status_code, "elapsed_ms": elapsed_ms, "body": body[:200]}

    req = urllib.request.Request(url, data=b"", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read(4096).decode("utf-8", errors="replace")
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return {
                "ok": True,
                "status_code": getattr(resp, "status", 200),
                "elapsed_ms": elapsed_ms,
                "body": _sanitize(raw_body, token)[:200],
            }
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(1024).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"MoviePilot 返回 HTTP {exc.code}：{_sanitize(body, token)[:160]}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接 MoviePilot：{_sanitize(str(exc.reason), token)}") from None


async def trigger_moviepilot_sync(
    cfg: dict[str, Any],
    *,
    base_url: str | None = None,
    sync_path: str | None = None,
    api_token: str | None = None,
    use_proxy: bool | None = None,
) -> dict[str, Any]:
    """向 MoviePilot P115StrmHelper 同步接口发送一次 POST 触发请求。"""
    ds = cfg.get("downstream") or {}
    url_base = (base_url if base_url is not None else str(ds.get("moviepilot_base_url") or "")).strip()
    path = (sync_path if sync_path is not None else str(ds.get("moviepilot_sync_path") or "")).strip()
    token = (api_token.strip() if api_token and api_token.strip() else (secret_store.get("moviepilot_api_token") or "")).strip()
    if not url_base:
        raise ValueError("请先填写 MoviePilot 服务地址")
    if not token:
        raise ValueError("请先填写 MoviePilot API Token")
    full_url = _build_mp_url(url_base, path, token)
    via = _resolve_mp_proxy(cfg, use_proxy=use_proxy)
    return await asyncio.to_thread(_post_mp_sync, full_url, token=token, proxy_url=via)


def _mp_ready(cfg: dict[str, Any]) -> bool:
    ds = cfg.get("downstream") or {}
    return bool(
        ds.get("moviepilot_enabled")
        and str(ds.get("moviepilot_base_url") or "").strip()
        and (secret_store.get("moviepilot_api_token") or "").strip()
    )


def _jf_ready(cfg: dict[str, Any]) -> bool:
    ms = cfg.get("media_server") or {}
    return bool(
        ms.get("enabled")
        and str(ms.get("base_url") or "").strip()
        and (secret_store.get("media_server_api_key") or "").strip()
    )


def _describe_task(ctx: PipelineContext) -> str:
    p = ctx.parsed
    if not p or not p.title:
        return ctx.task_id
    if p.episodes:
        season = p.season if p.season is not None else 1
        ep_txt = f"E{p.episodes[0]:02d}" if len(p.episodes) == 1 else f"E{min(p.episodes):02d}-E{max(p.episodes):02d}"
        return f"《{p.title}》S{season:02d}{ep_txt}"
    return f"《{p.title}》"


def enqueue_saved(store: Any, cfg: dict[str, Any], ctx: PipelineContext, *, now: float | None = None) -> bool:
    """入库整理完成（on_saved）时调用：按 debounce_sec 防抖合并登记一次下游同步，绝不阻塞主流程。"""
    ds = cfg.get("downstream") or {}
    want_mp = _mp_ready(cfg)
    want_jf = bool(ds.get("jellyfin_refresh_after_save", True)) and _jf_ready(cfg)
    if not want_mp and not want_jf:
        return False

    now_ts = time.time() if now is None else now
    debounce = max(0, int(ds.get("debounce_sec", 30)))
    delay_jf = max(0, int(ds.get("jellyfin_refresh_delay_sec", 60)))

    cur = store.state_get(STATE_PLUGIN, PENDING_KEY) or {}
    items = list(cur.get("items") or [])
    label = _describe_task(ctx)
    if label not in items:
        items.append(label)
    items = items[-12:]
    payload = {
        "count": int(cur.get("count") or 0) + 1,
        "first_at": float(cur.get("first_at") or now_ts),
        "updated_at": now_ts,
        "due_at": now_ts + debounce,
        "items": items,
        "moviepilot": want_mp,
        "jellyfin": want_jf,
        "delay_jellyfin_sec": delay_jf if want_mp else 0,
    }
    store.state_set(STATE_PLUGIN, PENDING_KEY, payload)
    return True


async def tick(store: Any, cfg: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    """Worker 周期调用：到期执行合并后的 MoviePilot 同步与延迟 Jellyfin 刷新。"""
    if _TICK_LOCK.locked():
        return {"ran": False}
    async with _TICK_LOCK:
        now_ts = time.time() if now is None else now
        ran_mp = False
        ran_jf = False
        last_run = dict(store.state_get(STATE_PLUGIN, LAST_RUN_KEY) or {})

        pending = store.state_get(STATE_PLUGIN, PENDING_KEY)
        if isinstance(pending, dict) and now_ts >= float(pending.get("due_at") or 0):
            store.state_delete(STATE_PLUGIN, PENDING_KEY)
            items = list(pending.get("items") or [])
            count = int(pending.get("count") or len(items) or 1)
            want_mp = bool(pending.get("moviepilot")) and _mp_ready(cfg)
            want_jf = bool(pending.get("jellyfin")) and _jf_ready(cfg)
            delay_jf = max(0, int(pending.get("delay_jellyfin_sec", 60)))

            mp_res: dict[str, Any] | None = None
            if want_mp:
                ran_mp = True
                try:
                    mp_res = await trigger_moviepilot_sync(cfg)
                    log.info(
                        "下游同步：已触发 MoviePilot（合并 %d 项，HTTP %s，%dms）",
                        count, mp_res.get("status_code"), mp_res.get("elapsed_ms", 0),
                    )
                except Exception as exc:  # noqa: BLE001 - 失败只留痕，不影响主链路
                    mp_res = {"ok": False, "error": str(exc)}
                    log.warning("下游同步：触发 MoviePilot 失败（已忽略，不影响入库）：%s", exc)
                last_run.update({
                    "at": now_ts,
                    "count": count,
                    "items": items,
                    "moviepilot": {**mp_res, "at": now_ts},
                })
                store.state_set(STATE_PLUGIN, LAST_RUN_KEY, last_run)

            if want_jf:
                jf_due_at = now_ts + (delay_jf if want_mp else 0)
                store.state_set(STATE_PLUGIN, JELLYFIN_DUE_KEY, {
                    "due_at": jf_due_at,
                    "count": count,
                    "items": items,
                    "scheduled_at": now_ts,
                })

        jf_due = store.state_get(STATE_PLUGIN, JELLYFIN_DUE_KEY)
        if isinstance(jf_due, dict) and now_ts >= float(jf_due.get("due_at") or 0):
            store.state_delete(STATE_PLUGIN, JELLYFIN_DUE_KEY)
            if _jf_ready(cfg):
                ran_jf = True
                try:
                    jf_res = await media_server.trigger_library_refresh(cfg)
                    log.info(
                        "下游同步：已触发 Jellyfin/Emby 扫库（HTTP %s，%dms）",
                        jf_res.get("status_code"), jf_res.get("elapsed_ms", 0),
                    )
                except Exception as exc:  # noqa: BLE001
                    jf_res = {"ok": False, "error": str(exc)}
                    log.warning("下游同步：触发 Jellyfin/Emby 扫库失败（已忽略）：%s", exc)
                last_run.update({
                    "at": now_ts,
                    "jellyfin": {**jf_res, "at": now_ts},
                })
                store.state_set(STATE_PLUGIN, LAST_RUN_KEY, last_run)

        return {"ran": ran_mp or ran_jf, "moviepilot": ran_mp, "jellyfin": ran_jf}


async def trigger_now(
    store: Any,
    cfg: dict[str, Any],
    *,
    moviepilot: bool = True,
    jellyfin: bool = True,
    delay_jellyfin_sec: int | None = None,
) -> dict[str, Any]:
    """手动「一键触发同步」：立即触发 MoviePilot，再立即或延迟触发 Jellyfin 刷新。"""
    now_ts = time.time()
    ds = cfg.get("downstream") or {}
    last_run = dict(store.state_get(STATE_PLUGIN, LAST_RUN_KEY) or {})
    out: dict[str, Any] = {"ok": True, "moviepilot": None, "jellyfin": None, "jellyfin_scheduled_sec": None}

    triggered_mp = False
    if moviepilot and _mp_ready(cfg):
        try:
            mp_res = await trigger_moviepilot_sync(cfg)
            out["moviepilot"] = {**mp_res, "at": now_ts}
            triggered_mp = True
        except Exception as exc:  # noqa: BLE001
            out["moviepilot"] = {"ok": False, "error": str(exc), "at": now_ts}
            out["ok"] = False
        last_run["moviepilot"] = out["moviepilot"]
        last_run["at"] = now_ts

    if jellyfin and _jf_ready(cfg):
        eff_delay = (
            max(0, int(delay_jellyfin_sec))
            if delay_jellyfin_sec is not None
            else (max(0, int(ds.get("jellyfin_refresh_delay_sec", 60))) if triggered_mp else 0)
        )
        if eff_delay > 0:
            store.state_set(STATE_PLUGIN, JELLYFIN_DUE_KEY, {
                "due_at": now_ts + eff_delay,
                "count": 1,
                "items": ["手动触发同步"],
                "scheduled_at": now_ts,
            })
            out["jellyfin_scheduled_sec"] = eff_delay
        else:
            try:
                jf_res = await media_server.trigger_library_refresh(cfg)
                out["jellyfin"] = {**jf_res, "at": now_ts}
            except Exception as exc:  # noqa: BLE001
                out["jellyfin"] = {"ok": False, "error": str(exc), "at": now_ts}
                out["ok"] = False
            last_run["jellyfin"] = out["jellyfin"]
            last_run["at"] = now_ts

    if out["moviepilot"] is None and out["jellyfin"] is None and out["jellyfin_scheduled_sec"] is None:
        raise ValueError("尚未启用或配置 MoviePilot 与 Jellyfin / Emby，无法触发同步")

    store.state_set(STATE_PLUGIN, LAST_RUN_KEY, last_run)
    return out


def status(store: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    ds = cfg.get("downstream") or {}
    return {
        "moviepilot_ready": _mp_ready(cfg),
        "jellyfin_ready": _jf_ready(cfg),
        "config": ds,
        "pending": store.state_get(STATE_PLUGIN, PENDING_KEY),
        "jellyfin_due": store.state_get(STATE_PLUGIN, JELLYFIN_DUE_KEY),
        "last_run": store.state_get(STATE_PLUGIN, LAST_RUN_KEY),
    }
