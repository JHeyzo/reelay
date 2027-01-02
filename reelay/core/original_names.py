"""原片名记录：原始发布名、发行文件名、TMDB 原名。

入库规范化会丢发行组/原发布名，补字幕（尤其 SubHD 人工档）时无从匹配，
故接收/识别时落库 meta.original_names；存量任务读时从快照回填派生。
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any

_VIDEO_EXT = re.compile(r"\.(mkv|mp4|avi|ts|m2ts|mov|wmv|flv|webm|iso)$", re.I)
_LINK = re.compile(r"(?:https?|ed2k)://\S+|magnet:\?\S+", re.I)
_LABEL_LINE = re.compile(r"^(类型|简介|剧情|主演|导演|年份|地区|语言|字幕|大小|格式|来源|链接|下载)[:：]")
_SCENE = re.compile(r"[A-Za-z][\w'’.-]*(?:[ ._-][A-Za-z0-9'’]+){1,}")


def _clean(value: Any, cap: int = 240) -> str:
    text = _LINK.sub("", str(value or "")).strip(" \t\r\n*_`#>-")
    return re.sub(r"\s+", " ", text)[:cap].strip()


def _release_title(raw_text: str) -> str:
    for line in (raw_text or "").splitlines():
        text = _clean(line)
        if len(text) >= 2 and not _LABEL_LINE.match(text):
            return text
    return ""


def _release_filename(raw_text: str, parsed: dict, meta: dict) -> str:
    names: list[str] = []
    for key in ("magnet", "ed2k"):
        items = parsed.get(key)
        if isinstance(items, list):
            names += [str(i.get("name") or "") for i in items if isinstance(i, dict)]
    share = meta.get("share") if isinstance(meta.get("share"), dict) else {}
    videos = share.get("videos")
    if isinstance(videos, list):
        names += [str(v.get("name") or "") for v in videos if isinstance(v, dict)]
    names += [line.strip() for line in (raw_text or "").splitlines()]
    cands = [n.strip() for n in names if _VIDEO_EXT.search(n.strip())]
    if cands:
        return max(cands, key=len)[:300]
    scene = [m.group(0) for n in names for m in _SCENE.finditer(n)
             if re.search(r"S\d{1,2}E\d{1,3}|\b(19|20)\d{2}\b", m.group(0), re.I)]
    return max(scene, key=len).strip()[:300] if scene else ""


def build(raw_text: str = "", parsed: dict | None = None, meta: dict | None = None) -> dict[str, str]:
    parsed = parsed or {}
    meta = meta or {}
    stored = meta.get("original_names") if isinstance(meta.get("original_names"), dict) else {}
    subtitle = meta.get("subtitle") if isinstance(meta.get("subtitle"), dict) else {}
    raw_fields = parsed.get("raw_fields") if isinstance(parsed.get("raw_fields"), dict) else {}
    release_title = _clean(stored.get("release_title")) or _release_title(raw_text)
    release_filename = (_release_filename(raw_text, parsed, meta)
                        or _clean(stored.get("release_filename"), 300)
                        or _clean(subtitle.get("release_filename"), 300))
    original_title = (_clean(raw_fields.get("original_title"))
                      or _clean(stored.get("original_title"))
                      or _clean(subtitle.get("original_title")))
    query = _VIDEO_EXT.sub("", release_filename) or original_title or release_title
    return {
        "release_title": release_title,
        "release_filename": release_filename,
        "original_title": original_title,
        "subhd_query": query,
        "subhd_url": "https://subhd.tv/search/" + urllib.parse.quote(query) if query else "",
    }


def _parsed_dict(parsed: Any) -> dict:
    if parsed is None:
        return {}
    if isinstance(parsed, dict):
        return parsed
    return {key: getattr(parsed, key, None)
            for key in ("title", "magnet", "ed2k", "raw_fields")}


def for_ctx(ctx: Any) -> dict[str, str]:
    return build(getattr(ctx.raw, "text", "") or "", _parsed_dict(ctx.parsed), ctx.meta or {})


def for_snapshot(snap: dict) -> dict[str, str]:
    raw = snap.get("raw") or {}
    return build(raw.get("text") or snap.get("raw_text") or "",
                 snap.get("parsed") or {}, snap.get("meta") or {})


def stamp(ctx: Any) -> dict[str, str]:
    """落库原名三件套；已有非空值不被空值覆盖（识别后原名才出现时补齐）。"""
    names = for_ctx(ctx)
    ctx.meta["original_names"] = names
    return names
