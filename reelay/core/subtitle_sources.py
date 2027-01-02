"""字幕源预查：审片阶段用原名/发行文件名查中文外挂字幕可用性。

内置源只有 ASSRT（key 在 secrets.json 的 assrt_token，可选）。
其他字幕源走通用接口口子：外部插件在 ``provides`` 里声明
``subtitle_source`` 能力，实现 ``subtitle_precheck(ctx) -> dict``、
``subtitle_candidates(ctx) -> list``、``subtitle_download(cand) -> list[(name, bytes)]``
即可接入（私有源放 data/plugins，不进仓库）。未配 key/未装插件时明确降级，不报错。
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any

from . import secret_store

_TIMEOUT = 8
_VIDEO_EXT = re.compile(r"\.(mkv|mp4|avi|ts|m2ts|mov|wmv|flv|webm|iso)$", re.I)
_SCENE = re.compile(r"[A-Za-z][\w'’.-]*(?:[ ._-][A-Za-z0-9'’]+){1,}")


def release_filename(ctx: Any) -> str:
    """从磁力/电驴/分享清单/正文里取最完整的发行文件名（入库后规范化会丢发行组）。"""
    p = ctx.parsed
    names: list[str] = []
    if p:
        names += [i.get("name") or "" for i in (p.magnet or []) + (p.ed2k or [])]
    share = ctx.meta.get("share") or {}
    names += [v.get("name") or "" for v in (share.get("videos") or []) if isinstance(v, dict)]
    names += [line.strip() for line in (ctx.raw.text or "").splitlines()]
    cands = [n for n in names if _VIDEO_EXT.search(n.strip())]
    if cands:
        return max(cands, key=len).strip()
    scene = [m.group(0) for n in names for m in _SCENE.finditer(n)
             if re.search(r"S\d{1,2}E\d{1,3}|\b(19|20)\d{2}\b", m.group(0), re.I)]
    return max(scene, key=len).strip() if scene else ""


def queries(ctx: Any) -> list[str]:
    p = ctx.parsed
    out: list[str] = []
    for q in (release_filename(ctx), (p.raw_fields.get("original_title") if p else ""),
              p.title if p else ""):
        q = (q or "").strip()
        if q and q not in out:
            out.append(q)
    return out


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Reelay/1.0"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace"))


def _assrt(qs: list[str], token: str) -> dict[str, Any]:
    for q in qs:
        url = "https://api.assrt.net/v1/sub/search?" + urllib.parse.urlencode(
            {"token": token, "q": q, "is_file": 1 if _VIDEO_EXT.search(q) else 0})
        data = _get_json(url)
        subs = ((data.get("sub") or {}).get("subs")) or []
        if subs:
            return {"source": "assrt", "count": len(subs), "query": q, "download": "auto",
                    "samples": [str(s.get("native_name") or s.get("videoname") or "")[:80] for s in subs[:3]]}
    return {"source": "assrt", "count": 0, "download": "auto"}


def configured_sources(providers: list | None = None) -> list[str]:
    """已可用字幕源名：内置 ASSRT（配了 token）+ 外部插件源。"""
    out = ["assrt"] if secret_store.get("assrt_token") else []
    out += [getattr(p, "source_name", "external") for p in (providers or [])]
    return out


def precheck(ctx: Any, providers: list | None = None) -> dict[str, Any]:
    """返回 {status: available|manual_only|none|no_key|error, label, sources, queries, release_filename}。

    providers 为外部插件字幕源实例列表（通用接口，见模块 docstring）。
    """
    qs = queries(ctx)
    base = {"queries": qs, "release_filename": release_filename(ctx)}
    sources, errors = [], []
    token = secret_store.get("assrt_token")
    if token:
        try:
            sources.append(_assrt(qs, token))
        except Exception as exc:  # 网络/限速不阻塞审片
            errors.append(f"assrt: {type(exc).__name__}")
    for provider in providers or []:
        name = getattr(provider, "source_name", "external")
        try:
            result = provider.subtitle_precheck(ctx)
            if isinstance(result, dict):
                sources.append({"source": name, "count": 0, **result})
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}")
    auto = sum(s["count"] for s in sources if s.get("download") == "auto")
    manual = sum(s["count"] for s in sources if s.get("download") != "auto")
    if auto:
        return {**base, "status": "available", "label": f"外挂中字可补 · {auto + manual} 条",
                "sources": sources, "errors": errors}
    if manual:
        return {**base, "status": "manual_only", "label": f"外挂中字待人工核对 · {manual} 条",
                "sources": sources, "errors": errors}
    if not configured_sources(providers):
        return {**base, "status": "no_key", "label": "字幕源未配置",
                "sources": sources, "errors": errors}
    if errors and not sources:
        return {**base, "status": "error", "label": "字幕预查失败", "sources": [], "errors": errors}
    return {**base, "status": "none", "label": "外挂中字未找到", "sources": sources, "errors": errors}
