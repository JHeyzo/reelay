"""入库后下游联动（MoviePilot P115StrmHelper 按目录精准同步 / 全量冷却回退 + Jellyfin 扫库刷新）。

设计要点：
- 入库整理完成（on_saved）时调用 ``enqueue_saved``，提取本次整理落盘的精确 115 文件夹路径，写入带防抖截止时间
  （``debounce_sec``，默认 30 秒）的待触发记录，**绝不阻塞入库主流程**；
- 短时间内连续入库多集自动合并去重为一次请求，避免反复轰炸 MoviePilot 与 115；
- 默认走 **按目录精准生成 STRM**（``POST /api/v1/plugin/P115StrmHelper/api_strm_sync_create_by_path``）：
  只扫描本次新增文件所在的 1~N 个 115 文件夹（1~2 次 115 请求、秒级完成、同步拉取外挂字幕），库再大也不拖慢、不刷爆 115；
- 当缺少精确路径、或 P115StrmHelper 尚未配置「API 生成 STRM」路径映射（如返回 10601）时，若开启自动回退全量，
  则在全量同步冷却间隔（``moviepilot_full_sync_cooldown_min``，默认 15 分钟）保护下自动回退 ``full_sync``；
- 精准模式同步完成后（已同步生成 STRM）最多延迟 15 秒即触发 Jellyfin ``POST /Library/Refresh``；全量模式按配置延迟
  （默认 60 秒）触发；任何下游失败只记日志与状态，绝不影响任务 DONE 状态；所有日志与状态均对 token 脱敏。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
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
LAST_FULL_SYNC_KEY = "last_full_sync_at"
VERIFY_DUE_KEY = "verify_due"

DEFAULT_BY_PATH_ENDPOINT = "/api/v1/plugin/P115StrmHelper/api_strm_sync_create_by_path"
DEFAULT_FULL_SYNC_ENDPOINT = "/api/v1/plugin/P115StrmHelper/full_sync"
BY_PATH_JELLYFIN_MAX_DELAY_SEC = 15
POST_REFRESH_VERIFY_DELAY_SEC = 20

_TICK_LOCK = asyncio.Lock()


def _sanitize(text: str, token: str = "") -> str:
    out = str(text or "")
    if token:
        out = out.replace(token, "***")
        out = out.replace(urllib.parse.quote(token, safe=""), "***")
    return out[:300]


def _build_mp_url(
    base_url: str,
    sync_path: str,
    token: str,
    *,
    default_path: str = DEFAULT_FULL_SYNC_ENDPOINT,
    query_param: str | None = "token",
) -> str:
    clean_base = base_url.strip().rstrip("/")
    clean_path = sync_path.strip() or default_path
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    raw = f"{clean_base}{clean_path}"
    parsed = urllib.parse.urlsplit(raw)
    qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if token and query_param:
        qs = [(k, v) for k, v in qs if k != query_param]
        qs.append((query_param, token))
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


def _post_mp_sync(
    url: str,
    *,
    token: str,
    json_body: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    proxy_url: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    started = time.monotonic()
    headers = {"Accept": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    raw_data = b""
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        raw_data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")

    if proxy_url:
        client = proxy_mod.http_client(proxy_url)
        try:
            resp = client.post(url, content=raw_data, headers=headers, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"无法连接 MoviePilot：{_sanitize(str(exc), token)}") from None
        elapsed_ms = int((time.monotonic() - started) * 1000)
        body = _sanitize(resp.text, token)
        if resp.is_error:
            raise RuntimeError(f"MoviePilot 返回 HTTP {resp.status_code}：{body[:160]}")
        parsed_json = None
        try:
            parsed_json = resp.json()
        except Exception:  # noqa: BLE001
            parsed_json = None
        return {
            "ok": True,
            "status_code": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "body": body[:200],
            "json": parsed_json,
        }

    req = urllib.request.Request(url, data=raw_data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read(16384).decode("utf-8", errors="replace")
            elapsed_ms = int((time.monotonic() - started) * 1000)
            parsed_json = None
            try:
                parsed_json = json.loads(raw_body)
            except Exception:  # noqa: BLE001
                parsed_json = None
            return {
                "ok": True,
                "status_code": getattr(resp, "status", 200),
                "elapsed_ms": elapsed_ms,
                "body": _sanitize(raw_body, token)[:200],
                "json": parsed_json,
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
    """向 MoviePilot P115StrmHelper 全量同步接口发送一次 POST 触发请求。"""
    ds = cfg.get("downstream") or {}
    url_base = (base_url if base_url is not None else str(ds.get("moviepilot_base_url") or "")).strip()
    path = (sync_path if sync_path is not None else str(ds.get("moviepilot_sync_path") or "")).strip()
    token = (api_token.strip() if api_token and api_token.strip() else (secret_store.get("moviepilot_api_token") or "")).strip()
    if not url_base:
        raise ValueError("请先填写 MoviePilot 服务地址")
    if not token:
        raise ValueError("请先填写 MoviePilot API Token")
    full_url = _build_mp_url(url_base, path, token, default_path=DEFAULT_FULL_SYNC_ENDPOINT)
    via = _resolve_mp_proxy(cfg, use_proxy=use_proxy)
    res = await asyncio.to_thread(_post_mp_sync, full_url, token=token, proxy_url=via)
    return {
        "ok": True,
        "mode": "full_sync",
        "status_code": res["status_code"],
        "elapsed_ms": res["elapsed_ms"],
        "body": res["body"],
    }


async def trigger_moviepilot_by_path(
    cfg: dict[str, Any],
    paths: list[str],
    *,
    base_url: str | None = None,
    by_path_endpoint: str | None = None,
    api_token: str | None = None,
    use_proxy: bool | None = None,
) -> dict[str, Any]:
    """向 MoviePilot P115StrmHelper 发送按目录精准生成 STRM 请求（只扫变动文件夹，不扫全盘）。"""
    clean_paths = list(dict.fromkeys("/" + p.strip("/") for p in paths if str(p or "").strip().strip("/")))
    if not clean_paths:
        raise ValueError("缺少可同步的 115 目录路径")
    ds = cfg.get("downstream") or {}
    url_base = (base_url if base_url is not None else str(ds.get("moviepilot_base_url") or "")).strip()
    endpoint = (
        by_path_endpoint
        if by_path_endpoint is not None
        else str(ds.get("moviepilot_by_path_endpoint") or DEFAULT_BY_PATH_ENDPOINT)
    ).strip()
    token = (api_token.strip() if api_token and api_token.strip() else (secret_store.get("moviepilot_api_token") or "")).strip()
    if not url_base:
        raise ValueError("请先填写 MoviePilot 服务地址")
    if not token:
        raise ValueError("请先填写 MoviePilot API Token")

    # P115StrmHelper 的 api_strm_sync_create_by_path 走 MoviePilot 默认 apikey 鉴权，认 X-API-KEY 请求头（不认 ?token=）
    full_url = _build_mp_url(url_base, endpoint, token, default_path=DEFAULT_BY_PATH_ENDPOINT, query_param=None)
    via = _resolve_mp_proxy(cfg, use_proxy=use_proxy)
    payload = {
        "data": [{"pan_media_path": p} for p in clean_paths],
        "media_server_refresh": False,
        "auto_download_mediainfo": True,
    }
    res = await asyncio.to_thread(
        _post_mp_sync,
        full_url,
        token=token,
        json_body=payload,
        extra_headers={"X-API-KEY": token},
        proxy_url=via,
        timeout=60.0,
    )
    parsed = res.get("json")
    success_count = 0
    fail_count = 0
    if isinstance(parsed, dict):
        code = parsed.get("code")
        msg = str(parsed.get("msg") or "")
        data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
        success_count = int(data.get("success_count") or 0)
        fail_count = int(data.get("fail_count") or 0)
        if code is not None and code not in (0, 10200):
            raise RuntimeError(f"MoviePilot 精准同步返回异常（code={code}）：{msg or res['body'][:120]}")
        if fail_count > 0 and success_count == 0:
            fails = data.get("fail") if isinstance(data.get("fail"), list) else []
            first = fails[0] if fails and isinstance(fails[0], dict) else {}
            reason = str(first.get("reason") or msg or "目录映射失败")
            fcode = first.get("code")
            hint = "（请在 MoviePilot P115StrmHelper 插件中配置「API 生成 STRM」路径映射）" if fcode in (10601, 10602) else ""
            raise RuntimeError(f"精准按目录生成失败：{reason}{hint}")
    return {
        "ok": True,
        "mode": "by_path",
        "status_code": res["status_code"],
        "elapsed_ms": res["elapsed_ms"],
        "paths": clean_paths,
        "success_count": success_count,
        "fail_count": fail_count,
        "body": res["body"],
    }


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


def extract_pan_dirs(store: Any, ctx: PipelineContext) -> list[str]:
    """根据已缓存的 115 保存目录真实路径与整理计划，算出本次入库落盘的精确 115 文件夹列表。"""
    dir_paths = store.state_get("kernel", "save_dir_paths") or {}
    if not isinstance(dir_paths, dict) or not dir_paths:
        return []
    base_path = ""
    if ctx.save_dir_alias and isinstance(dir_paths.get(ctx.save_dir_alias), dict):
        base_path = str(dir_paths[ctx.save_dir_alias].get("path") or "")
    if not base_path and ctx.save_dir_cid is not None:
        cid_str = str(ctx.save_dir_cid)
        for info in dir_paths.values():
            if isinstance(info, dict) and str(info.get("cid") or "") == cid_str and info.get("path"):
                base_path = str(info["path"])
                break
    clean_base = base_path.strip().strip("/")
    if not clean_base:
        return []
    plan = (ctx.meta.get("organize") or {}).get("plan") or []
    if not isinstance(plan, list) or not plan:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in plan:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("target_dir") or "").strip().strip("/")
        full = "/" + "/".join(seg for seg in (clean_base, rel) if seg)
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def enqueue_saved(store: Any, cfg: dict[str, Any], ctx: PipelineContext, *, now: float | None = None) -> bool:
    """入库整理完成（on_saved）时调用：按 debounce_sec 防抖合并登记一次下游同步，收集精确 115 目录，绝不阻塞主流程。"""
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

    paths = list(cur.get("paths") or [])
    new_paths = extract_pan_dirs(store, ctx)
    for p in new_paths:
        if p not in paths:
            paths.append(p)
    paths = paths[-30:]
    # 若本批里有任一条任务未能算出精确路径，标记 had_unmapped 以便在必要时触发全量回退
    had_unmapped = bool(cur.get("had_unmapped")) or (not new_paths)

    payload = {
        "count": int(cur.get("count") or 0) + 1,
        "first_at": float(cur.get("first_at") or now_ts),
        "updated_at": now_ts,
        "due_at": now_ts + debounce,
        "items": items,
        "paths": paths,
        "had_unmapped": had_unmapped,
        "moviepilot": want_mp,
        "jellyfin": want_jf,
        "delay_jellyfin_sec": delay_jf if want_mp else 0,
    }
    store.state_set(STATE_PLUGIN, PENDING_KEY, payload)
    return True


async def _execute_mp_sync(
    store: Any,
    cfg: dict[str, Any],
    *,
    paths: list[str],
    had_unmapped: bool,
    now_ts: float,
    force_full: bool = False,
    respect_cooldown: bool = True,
) -> tuple[dict[str, Any], bool]:
    """执行一次 MoviePilot 同步，返回 ``(结果字典, 是否走精准按目录模式)``。"""
    ds = cfg.get("downstream") or {}
    mode = str(ds.get("moviepilot_sync_mode") or "by_path").strip().lower()
    fallback_full = bool(ds.get("moviepilot_fallback_full_sync", True))
    cooldown_min = max(0, int(ds.get("moviepilot_full_sync_cooldown_min", 15)))

    by_path_err: str | None = None
    by_path_ok = False
    if not force_full and mode == "by_path" and paths:
        try:
            res = await trigger_moviepilot_by_path(cfg, paths)
            by_path_ok = True
            if not had_unmapped:
                return res, True
            # 若同一批里既有精确路径又有未映射路径，精准路径已同步完，有需要再走冷却保护的全量兜底
            if not fallback_full:
                return res, True
            log.info("下游同步：精准按目录已同步 %d 个目录，本批另含未映射路径，检查全量兜底", len(paths))
        except Exception as exc:  # noqa: BLE001
            by_path_err = str(exc)
            log.warning("下游同步：MoviePilot 精准按目录触发失败：%s", by_path_err)
            if not fallback_full:
                return {"ok": False, "mode": "by_path", "paths": paths, "error": by_path_err}, True

    # 回退全量同步 或 配置了 full_sync 模式
    if respect_cooldown and cooldown_min > 0:
        last_full = store.state_get(STATE_PLUGIN, LAST_FULL_SYNC_KEY)
        if isinstance(last_full, (int, float)) and (now_ts - float(last_full)) < cooldown_min * 60:
            rem_min = max(1, math.ceil((cooldown_min * 60 - (now_ts - float(last_full))) / 60))
            note = f"全量同步冷却中（剩余约 {rem_min} 分钟），本次跳过全量扫盘以避免频繁调用 115"
            if by_path_err:
                note = f"{by_path_err}；{note}"
            log.info("下游同步：%s", note)
            return {
                "ok": by_path_ok or by_path_err is None,
                "mode": "by_path" if by_path_ok else "full_sync",
                "skipped_cooldown": True,
                "by_path_ok": by_path_ok,
                "remaining_min": rem_min,
                "error": by_path_err,
                "note": note,
            }, by_path_ok

    try:
        res = await trigger_moviepilot_sync(cfg)
        store.state_set(STATE_PLUGIN, LAST_FULL_SYNC_KEY, now_ts)
        if by_path_err:
            res["fallback_from"] = by_path_err
        return res, False
    except Exception as exc:  # noqa: BLE001
        err_msg = str(exc) if not by_path_err else f"精准模式失败（{by_path_err}），回退全量亦失败（{exc}）"
        return {"ok": False, "mode": "full_sync", "error": err_msg}, False


async def tick(store: Any, cfg: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    """Worker 周期调用：到期执行合并后的 MoviePilot 同步（优先按目录精准）与延迟 Jellyfin 刷新。"""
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
            paths = list(pending.get("paths") or [])
            had_unmapped = bool(pending.get("had_unmapped"))
            count = int(pending.get("count") or len(items) or 1)
            want_mp = bool(pending.get("moviepilot")) and _mp_ready(cfg)
            want_jf = bool(pending.get("jellyfin")) and _jf_ready(cfg)
            delay_jf = max(0, int(pending.get("delay_jellyfin_sec", 60)))

            mp_res: dict[str, Any] | None = None
            used_by_path = False
            if want_mp:
                ran_mp = True
                mp_res, used_by_path = await _execute_mp_sync(
                    store,
                    cfg,
                    paths=paths,
                    had_unmapped=had_unmapped,
                    now_ts=now_ts,
                    force_full=False,
                    respect_cooldown=True,
                )
                if mp_res.get("ok") and not mp_res.get("skipped_cooldown"):
                    log.info(
                        "下游同步：已触发 MoviePilot [%s]（合并 %d 项，%d 个目录，HTTP %s，%dms）",
                        mp_res.get("mode"), count, len(paths), mp_res.get("status_code"), mp_res.get("elapsed_ms", 0),
                    )
                elif not mp_res.get("ok"):
                    log.warning("下游同步：触发 MoviePilot 失败（已忽略，不影响入库）：%s", mp_res.get("error"))
                last_run.update({
                    "at": now_ts,
                    "count": count,
                    "items": items,
                    "paths": paths,
                    "moviepilot": {**mp_res, "at": now_ts},
                })
                store.state_set(STATE_PLUGIN, LAST_RUN_KEY, last_run)

            if want_jf:
                if want_mp and mp_res and mp_res.get("skipped_cooldown") and not used_by_path:
                    # 全量冷却跳过且精准未跑时不再盲目额外扫库
                    pass
                else:
                    if not want_mp:
                        eff_delay = 0
                    elif used_by_path and mp_res and mp_res.get("ok"):
                        eff_delay = min(delay_jf, BY_PATH_JELLYFIN_MAX_DELAY_SEC)
                    else:
                        eff_delay = delay_jf
                    store.state_set(STATE_PLUGIN, JELLYFIN_DUE_KEY, {
                        "due_at": now_ts + eff_delay,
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
                    store.state_set(STATE_PLUGIN, VERIFY_DUE_KEY, now_ts + POST_REFRESH_VERIFY_DELAY_SEC)
                except Exception as exc:  # noqa: BLE001
                    jf_res = {"ok": False, "error": str(exc)}
                    log.warning("下游同步：触发 Jellyfin/Emby 扫库失败（已忽略）：%s", exc)
                last_run.update({
                    "at": now_ts,
                    "jellyfin": {**jf_res, "at": now_ts},
                })
                store.state_set(STATE_PLUGIN, LAST_RUN_KEY, last_run)

        verify_due_hit = False
        verify_due = store.state_get(STATE_PLUGIN, VERIFY_DUE_KEY)
        if isinstance(verify_due, (int, float)) and now_ts >= float(verify_due):
            store.state_delete(STATE_PLUGIN, VERIFY_DUE_KEY)
            verify_due_hit = True

        return {"ran": ran_mp or ran_jf, "moviepilot": ran_mp, "jellyfin": ran_jf, "verify_due": verify_due_hit}


async def trigger_now(
    store: Any,
    cfg: dict[str, Any],
    *,
    moviepilot: bool = True,
    jellyfin: bool = True,
    delay_jellyfin_sec: int | None = None,
    paths: list[str] | None = None,
) -> dict[str, Any]:
    """手动「一键触发同步」：有指定目录时走精准目录，否则触发全量同步（手动触发不受全量冷却限制）。"""
    now_ts = time.time()
    ds = cfg.get("downstream") or {}
    last_run = dict(store.state_get(STATE_PLUGIN, LAST_RUN_KEY) or {})
    out: dict[str, Any] = {"ok": True, "moviepilot": None, "jellyfin": None, "jellyfin_scheduled_sec": None}

    triggered_mp = False
    used_by_path = False
    if moviepilot and _mp_ready(cfg):
        mp_res, used_by_path = await _execute_mp_sync(
            store,
            cfg,
            paths=list(paths or []),
            had_unmapped=False,
            now_ts=now_ts,
            force_full=not bool(paths),
            respect_cooldown=False,
        )
        out["moviepilot"] = {**mp_res, "at": now_ts}
        if mp_res.get("ok"):
            triggered_mp = True
        else:
            out["ok"] = False
        last_run["moviepilot"] = out["moviepilot"]
        last_run["at"] = now_ts

    if jellyfin and _jf_ready(cfg):
        if delay_jellyfin_sec is not None:
            eff_delay = max(0, int(delay_jellyfin_sec))
        elif triggered_mp:
            base_delay = max(0, int(ds.get("jellyfin_refresh_delay_sec", 60)))
            eff_delay = min(base_delay, BY_PATH_JELLYFIN_MAX_DELAY_SEC) if used_by_path else base_delay
        else:
            eff_delay = 0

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
                store.state_set(STATE_PLUGIN, VERIFY_DUE_KEY, now_ts + POST_REFRESH_VERIFY_DELAY_SEC)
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
        "last_full_sync_at": store.state_get(STATE_PLUGIN, LAST_FULL_SYNC_KEY),
    }
