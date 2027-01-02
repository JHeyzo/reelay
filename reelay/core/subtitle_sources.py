"""字幕源预查：审片阶段用原名/发行文件名查 ASSRT、SubDL 是否有中文外挂字幕。

只查可用性不下载。key 在 secrets.json（assrt_token / subdl_api_key），未配时明确降级，
不猜。发行文件名在审片时最完整，预查结果与文件名一并落库，入库后匹配复用。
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
            return {"source": "assrt", "count": len(subs), "query": q,
                    "samples": [str(s.get("native_name") or s.get("videoname") or "")[:80] for s in subs[:3]]}
    return {"source": "assrt", "count": 0}


def _subdl(ctx: Any, qs: list[str], key: str) -> dict[str, Any]:
    p = ctx.parsed
    params: dict[str, Any] = {"api_key": key, "languages": "ZH,ZH_BG"}
    tmdbid = p.raw_fields.get("tmdbid") if p else None
    if tmdbid:
        params["tmdb_id"] = tmdbid
        params["type"] = "movie" if (p.media_type == "movie") else "tv"
    elif qs:
        params["film_name"] = qs[0]
    if p and p.season:
        params["season_number"] = p.season
    if p and p.episodes:
        params["episode_number"] = p.episodes[0]
    data = _get_json("https://api.subdl.com/api/v1/subtitles?" + urllib.parse.urlencode(params))
    subs = data.get("subtitles") or []
    return {"source": "subdl", "count": len(subs),
            "samples": [str(s.get("release_name") or s.get("name") or "")[:80] for s in subs[:3]]}


def _subhd(qs: list[str]) -> dict[str, Any]:
    """SubHD 无公开 API、下载需人工验证；预查只搜搜索页计数（/d/ 详情链接）。"""
    for q in qs:
        title = re.sub(r"\.(mkv|mp4|avi|ts|m2ts|mov|wmv|flv|webm|iso)$", "", q, flags=re.I)
        url = "https://subhd.tv/search/" + urllib.parse.quote(title)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            html = resp.read(2 * 1024 * 1024).decode("utf-8", "replace")
        ids = set(re.findall(r'href="/d/(\d+)"', html))
        if ids:
            return {"source": "subhd", "count": len(ids), "query": q, "download": "manual_verify"}
    return {"source": "subhd", "count": 0, "download": "manual_verify"}


def precheck(ctx: Any) -> dict[str, Any]:
    """返回 {status: available|none|no_key|error, label, sources:[...], queries, release_filename}。"""
    qs = queries(ctx)
    base = {"queries": qs, "release_filename": release_filename(ctx)}
    assrt_key, subdl_key = secret_store.get("assrt_token"), secret_store.get("subdl_api_key")
    sources, errors = [], []
    try:
        sources.append(_subhd(qs))
    except Exception as exc:
        errors.append(f"subhd: {type(exc).__name__}")
    for name, key, fn in (("assrt", assrt_key, lambda: _assrt(qs, assrt_key)),
                          ("subdl", subdl_key, lambda: _subdl(ctx, qs, subdl_key))):
        if not key:
            continue
        try:
            sources.append(fn())
        except Exception as exc:  # 网络/限速不阻塞审片
            errors.append(f"{name}: {type(exc).__name__}")
    total = sum(s["count"] for s in sources)
    if not assrt_key and not subdl_key and not total:
        return {**base, "status": "no_key", "label": "字幕源未配 key（SubHD 未找到）",
                "sources": sources, "errors": errors}
    if total:
        return {**base, "status": "available", "label": f"外挂中字可补 · {total} 条",
                "sources": sources, "errors": errors}
    if errors and not sources:
        return {**base, "status": "error", "label": "字幕预查失败", "sources": [], "errors": errors}
    return {**base, "status": "none", "label": "外挂中字未找到", "sources": sources, "errors": errors}
