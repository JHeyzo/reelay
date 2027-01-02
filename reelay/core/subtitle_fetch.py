"""入库补字幕：内置 ASSRT + 外部插件字幕源下载、置信分层、挂载到 STRM 旁。

外部源走通用接口（见 subtitle_sources 模块说明），私有源放 data/plugins 不进仓库。
自动挂载仅限置信 auto 档；manual 档只记录候选对照信息，不写文件；reject 不挂。
未配任何源时直接跳过，不报错。
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import tempfile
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


def candidates(ctx: Any, providers: list | None = None) -> list[dict[str, Any]]:
    """内置 ASSRT + 外部插件源候选。无可用源返回空。"""
    names = original_names.for_ctx(ctx)
    queries = [q for q in (names["release_filename"], names["original_title"],
                           names["release_title"]) if q]
    out: list[dict[str, Any]] = []
    token = secret_store.get("assrt_token")
    if token:
        for q in queries[:2]:
            try:
                url = "https://api.assrt.net/v1/sub/search?" + urllib.parse.urlencode(
                    {"token": token, "q": q, "is_file": 1 if _VIDEO_EXT.search(q) else 0})
                subs = ((_get_json(url).get("sub") or {}).get("subs")) or []
            except Exception:
                continue  # ASSRT 临时故障不阻塞外部字幕源
            for s in subs[:10]:
                label = str(s.get("native_name") or s.get("videoname") or "")
                season, episode = _season_episode(label + " " + str(s.get("videoname") or ""))
                out.append({"source": "assrt", "id": s.get("id"), "label": label[:160],
                            "release_name": str(s.get("videoname") or label),
                            "language": "zh", "season": season, "episode": episode})
            if subs:
                break
    for provider in providers or []:
        try:
            for cand in provider.subtitle_candidates(ctx) or []:
                if isinstance(cand, dict):
                    out.append({"source": getattr(provider, "source_name", "external"),
                                "language": "zh", **cand})
        except Exception:
            continue  # 单个外部源故障不拖垮其他源
    return out


def _download_url(cand: dict) -> str:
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


def has_download_source(providers: list | None = None) -> bool:
    return bool(secret_store.get("assrt_token") or providers)


def download_files(cand: dict, providers: list | None = None) -> list[tuple[str, bytes]]:
    """候选 -> [(文件名, 内容)]；外部源由插件下载，失败抛错由调用方降级 manual。"""
    for provider in providers or []:
        if getattr(provider, "source_name", None) == cand.get("source"):
            return list(provider.subtitle_download(cand) or [])
    url = _download_url(cand)
    if not url:
        return []
    return extract_subtitles(_get(url), str(cand.get("file_name") or cand.get("label") or ""))


def extract_subtitles(data: bytes, hint_name: str = "") -> list[tuple[str, bytes]]:
    """zip/rar 包或直链字幕 -> [(文件名, 内容)]；防路径穿越/超大。rar 需系统 7z。"""
    if data[:2] == b"PK":
        out = []
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in zf.infolist():
                name = Path(info.filename).name
                if name.lower().endswith(_SUB_EXT) and info.file_size <= _MAX_BYTES:
                    out.append((name, zf.read(info)))
                if len(out) >= 40:
                    break
        return out
    if data[:4] == b"Rar!" and shutil.which("7z"):
        out = []
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / "sub.rar"
            archive.write_bytes(data)
            listing = subprocess.run(["7z", "l", "-slt", "--", str(archive)],
                                     capture_output=True, timeout=30)
            names = [line.split("=", 1)[1].strip() for line in
                     listing.stdout.decode("utf-8", "replace").splitlines()
                     if line.startswith("Path = ")][1:]
            for name in names:
                if not name.lower().endswith(_SUB_EXT):
                    continue
                proc = subprocess.run(["7z", "e", "-so", str(archive), "--", name],
                                      capture_output=True, timeout=60)
                if proc.returncode == 0 and 0 < len(proc.stdout) <= _MAX_BYTES:
                    out.append((Path(name).name, proc.stdout))
                if len(out) >= 40:
                    break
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
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", "replace")
    else:
        text = data.decode("utf-8-sig", "replace")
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
                   download: bool = True, providers: list | None = None) -> dict[str, Any]:
    """查候选、下载校验、auto 挂载/manual 记录。结果写 meta.subtitle.fetch。"""
    names = original_names.stamp(ctx)
    p = ctx.parsed
    result: dict[str, Any] = {"at": time.time(), "original_names": names,
                              "manual_query": names.get("manual_query", ""), "mounted": [], "candidates": []}
    try:
        cands = candidates(ctx, providers)
    except Exception as exc:  # 网络/限速不阻塞主链路
        result.update(status="error", error=f"{type(exc).__name__}: {exc}"[:200])
        ctx.meta.setdefault("subtitle", {})["fetch"] = result
        return result
    if not cands:
        result["status"] = "no_key" if not has_download_source(providers) else "none"
        ctx.meta.setdefault("subtitle", {})["fetch"] = result
        return result
    target = {"tmdbid": (p.raw_fields or {}).get("tmdbid") if p else None,
              "season": p.season if p else None,
              "episode": p.episodes[0] if p and p.episodes else None,
              "release_name": names["release_filename"], "runtime_sec": runtime_sec}
    best: tuple[dict, dict, list] | None = None
    for cand in cands[:5]:
        entry = {k: cand.get(k) for k in ("source", "label", "release_name", "season", "episode", "manual_url")}
        files: list[tuple[str, bytes]] = []
        if download:
            try:
                files = download_files(cand, providers)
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
