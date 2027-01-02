"""入库补字幕：ASSRT/SubDL 下载、置信分层、挂载到 STRM 旁。

SubHD 无公开 API 且下载需人工验证，只作人工对照（原名+直达链接，见 original_names）。
自动挂载仅限置信 auto 档；manual 档只记录候选对照信息，不写文件；reject 不挂。
"""
from __future__ import annotations

import io
import json
import re
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from . import original_names, release, secret_store

_TIMEOUT = 15
_MAX_BYTES = 20 * 1024 * 1024
_SUB_EXT = (".srt", ".ass", ".ssa", ".vtt")
_VIDEO_EXT = re.compile(r"\.(mkv|mp4|avi|ts|m2ts|mov|wmv|flv|webm|iso)$", re.I)
_SE = re.compile(r"S(\d{1,2})E(\d{1,3})", re.I)


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Reelay/1.0"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        data = resp.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("字幕包过大")
    return data


def _get_json(url: str) -> dict:
    return json.loads(_get(url).decode("utf-8", "replace"))


def _season_episode(text: str) -> tuple[int | None, int | None]:
    m = _SE.search(text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def candidates(ctx: Any) -> list[dict[str, Any]]:
    """三源中的可下载两源候选（SubHD 人工档不在此列）。无 key 返回空。"""
    names = original_names.for_ctx(ctx)
    p = ctx.parsed
    queries = [q for q in (names["release_filename"], names["original_title"],
                           names["release_title"]) if q]
    out: list[dict[str, Any]] = []
    token = secret_store.get("assrt_token")
    if token:
        for q in queries[:2]:
            url = "https://api.assrt.net/v1/sub/search?" + urllib.parse.urlencode(
                {"token": token, "q": q, "is_file": 1 if _VIDEO_EXT.search(q) else 0})
            subs = ((_get_json(url).get("sub") or {}).get("subs")) or []
            for s in subs[:10]:
                label = str(s.get("native_name") or s.get("videoname") or "")
                season, episode = _season_episode(label + " " + str(s.get("videoname") or ""))
                out.append({"source": "assrt", "id": s.get("id"), "label": label[:160],
                            "release_name": str(s.get("videoname") or label),
                            "language": "zh", "season": season, "episode": episode})
            if subs:
                break
    key = secret_store.get("subdl_api_key")
    if key:
        params: dict[str, Any] = {"api_key": key, "languages": "ZH,ZH_BG"}
        tmdbid = (p.raw_fields or {}).get("tmdbid") if p else None
        if tmdbid:
            params.update(tmdb_id=tmdbid, type="movie" if p.media_type == "movie" else "tv")
        elif queries:
            params["film_name"] = queries[0]
        if p and p.season:
            params["season_number"] = p.season
        if p and p.episodes:
            params["episode_number"] = p.episodes[0]
        subs = _get_json("https://api.subdl.com/api/v1/subtitles?"
                         + urllib.parse.urlencode(params)).get("subtitles") or []
        for s in subs[:10]:
            label = str(s.get("release_name") or s.get("name") or "")
            season, episode = _season_episode(label)
            out.append({"source": "subdl", "label": label[:160], "release_name": label,
                        "language": "zh", "season": s.get("season") or season,
                        "episode": s.get("episode") or episode,
                        "tmdbid": tmdbid, "download_url": s.get("url") or s.get("download_url") or ""})
    return out


def _download_url(cand: dict) -> str:
    if cand["source"] == "subdl":
        url = str(cand.get("download_url") or "")
        return urllib.parse.urljoin("https://dl.subdl.com", url) if url else ""
    token = secret_store.get("assrt_token")
    if not token or not cand.get("id"):
        return ""
    data = _get_json("https://api.assrt.net/v1/sub/detail?" + urllib.parse.urlencode(
        {"token": token, "id": cand["id"]}))
    subs = ((data.get("sub") or {}).get("subs")) or []
    for s in subs:
        for f in s.get("filelist") or []:
            if f.get("url"):
                cand["file_name"] = f.get("f") or f.get("filename") or ""
                return str(f["url"])
        if s.get("url"):
            return str(s["url"])
    return ""


def extract_subtitles(data: bytes, hint_name: str = "") -> list[tuple[str, bytes]]:
    """zip 包或直链字幕 -> [(文件名, 内容)]；防 zip-slip/超大。"""
    if data[:2] == b"PK":
        out = []
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name
                if name.lower().endswith(_SUB_EXT) and info.file_size <= _MAX_BYTES:
                    out.append((name, zf.read(info)))
        return out
    if hint_name.lower().endswith(_SUB_EXT):
        return [(Path(hint_name).name, data)]
    text = data[:2000].decode("utf-8", "replace")
    if "-->" in text:
        return [("subtitle.srt", data)]
    if "[Script Info]" in text or "Dialogue:" in text:
        return [("subtitle.ass", data)]
    return []


def last_cue_sec(name: str, data: bytes) -> float | None:
    text = data.decode("utf-8", "replace")
    times: list[float] = []
    for h, m, s, ms in re.findall(r"(\d+):(\d{2}):(\d{2})[,.](\d{2,3})", text):
        times.append(int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000)
    return max(times) if times else None


def strm_targets(ctx: Any, strm_dir: str) -> list[Path]:
    """整理计划 target_dir/target_name -> STRM 旁挂路径（.strm 同名）。"""
    plan = (ctx.meta.get("organize") or {}).get("plan") or []
    out = []
    for item in plan:
        if not isinstance(item, dict) or not item.get("target_name"):
            continue
        rel = Path(str(item.get("target_dir") or "")) / str(item["target_name"])
        out.append(Path(strm_dir) / rel.with_suffix(".strm"))
    return out


def fetch_for_task(ctx: Any, *, strm_dir: str = "/media", runtime_sec: float | None = None,
                   download: bool = True) -> dict[str, Any]:
    """查候选、下载校验、auto 挂载/manual 记录。结果写 meta.subtitle.fetch。"""
    names = original_names.stamp(ctx)
    p = ctx.parsed
    result: dict[str, Any] = {"at": time.time(), "original_names": names,
                              "subhd_url": names["subhd_url"], "mounted": [], "candidates": []}
    try:
        cands = candidates(ctx)
    except Exception as exc:  # 网络/限速不阻塞主链路
        result.update(status="error", error=f"{type(exc).__name__}: {exc}"[:200])
        ctx.meta.setdefault("subtitle", {})["fetch"] = result
        return result
    if not cands:
        result["status"] = "no_key" if not (secret_store.get("assrt_token")
                                            or secret_store.get("subdl_api_key")) else "none"
        ctx.meta.setdefault("subtitle", {})["fetch"] = result
        return result
    target = {"tmdbid": (p.raw_fields or {}).get("tmdbid") if p else None,
              "season": p.season if p else None,
              "episode": p.episodes[0] if p and p.episodes else None,
              "release_name": names["release_filename"], "runtime_sec": runtime_sec}
    best: tuple[dict, dict, list] | None = None
    for cand in cands[:5]:
        entry = {k: cand.get(k) for k in ("source", "label", "release_name", "season", "episode")}
        files: list[tuple[str, bytes]] = []
        if download:
            try:
                url = _download_url(cand)
                if url:
                    files = extract_subtitles(_get(url), str(cand.get("file_name") or cand.get("label") or ""))
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}"[:80]
        cue = last_cue_sec(*files[0]) if files else None
        verdict = release.subtitle_match_assessment(
            {**cand, "last_cue_sec": cue, "runtime_sec": cand.get("runtime_sec") or cue}, target)
        entry.update(score=verdict["score"], tier=verdict["tier"], action=verdict["action"],
                     reasons=verdict["reasons"], last_cue_sec=cue,
                     files=[name for name, _ in files])
        result["candidates"].append(entry)
        if files and (best is None or verdict["score"] > best[1]["score"]):
            best = (entry, verdict, files)
    result["candidates"].sort(key=lambda e: -e["score"])
    if best and best[1]["action"] == "auto":
        targets = strm_targets(ctx, strm_dir)
        mounted = []
        for strm in targets:
            if not strm.parent.is_dir():
                continue
            for name, data in best[2][:1]:
                dest = strm.with_suffix("").with_suffix(
                    ".zh.default" + Path(name).suffix.lower())
                # with_suffix 链对 file.iso.strm 等多点名不稳，改字符串拼
                dest = Path(str(strm)[:-len(".strm")] + ".zh.default" + Path(name).suffix.lower())
                try:
                    dest.write_bytes(data)
                    mounted.append(str(dest))
                except OSError as exc:
                    result["mount_error"] = f"{type(exc).__name__}: {exc}"[:200]
        result["mounted"] = mounted
        result["status"] = "mounted" if mounted else "auto_no_strm"
    elif result["candidates"] and result["candidates"][0]["action"] == "manual":
        result["status"] = "manual"
    else:
        result["status"] = "reject"
    ctx.meta.setdefault("subtitle", {})["fetch"] = result
    return result
