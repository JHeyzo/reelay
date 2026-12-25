"""轻量级公共 BitTorrent Tracker 活跃度探测（BEP-15 UDP Scrape + HTTP Scrape 兜底）。

仅用于给选片列表的候选磁力标注公网做种数（Seeders / Leechers），帮助区分活跃种子与冷门种子：
- 纯 Python 标准库实现，零额外依赖，总耗时严格控制在 2.5 秒以内；
- 绝不请求 115 离线接口，零风控风险；
- 仅用于标注与排序参考，不隐藏 0 做种条目（因 115 全网秒传缓存仍可能瞬间完成）。
"""
from __future__ import annotations

import base64
import concurrent.futures
import os
import re
import socket
import struct
import time
import urllib.parse
import urllib.request
from typing import Any

_BTIH_RE = re.compile(r"(?:xt=urn:btih:|^)([0-9a-fA-F]{40}|[A-Za-z2-7]{32})(?:&|$|\s)", re.I)

# 常用稳定开放公共 UDP Tracker（BEP-15 Scrape）
UDP_TRACKERS: tuple[tuple[str, int], ...] = (
    ("tracker.opentrackr.org", 1337),
    ("open.stealth.si", 80),
    ("tracker.torrent.eu.org", 451),
    ("exodus.desync.com", 6969),
    ("tracker.moeking.me", 6969),
)

# UDP 受限时的 HTTP Scrape 兜底
HTTP_TRACKERS: tuple[str, ...] = (
    "http://tracker.opentrackr.org:1337/scrape",
    "http://open.acgnxtracker.com:80/scrape",
)

_UDP_MAGIC = 0x41727101980
_CACHE_TTL_SEC = 300.0
_probe_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def extract_infohash(magnet_or_hash: str) -> str | None:
    """从 magnet 链接或裸 hash 中提取规范化的 40 位小写十六进制 infohash。"""
    text = (magnet_or_hash or "").strip()
    if not text:
        return None
    m = _BTIH_RE.search(text)
    if not m:
        return None
    raw = m.group(1)
    if len(raw) == 40:
        return raw.lower()
    if len(raw) == 32:
        try:
            return base64.b32decode(raw.upper()).hex()
        except Exception:  # noqa: BLE001
            return None
    return None


def _udp_scrape(host: str, port: int, hashes_hex: list[str], timeout: float) -> dict[str, tuple[int, int]] | None:
    """按 BEP-15 向单个 UDP Tracker 批量 Scrape 最多 25 个 infohash。"""
    batch = hashes_hex[:25]
    if not batch:
        return {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        tx_id = int.from_bytes(os.urandom(4), "big")
        connect_req = struct.pack(">QII", _UDP_MAGIC, 0, tx_id)
        sock.sendto(connect_req, (host, port))
        data, _ = sock.recvfrom(1024)
        if len(data) < 16:
            return None
        action, resp_tx, conn_id = struct.unpack(">IIQ", data[:16])
        if action != 0 or resp_tx != tx_id:
            return None

        tx_id2 = int.from_bytes(os.urandom(4), "big")
        payload = struct.pack(">QII", conn_id, 2, tx_id2) + b"".join(bytes.fromhex(h) for h in batch)
        sock.sendto(payload, (host, port))
        resp, _ = sock.recvfrom(4096)
        if len(resp) < 8:
            return None
        action2, resp_tx2 = struct.unpack(">II", resp[:8])
        if action2 != 2 or resp_tx2 != tx_id2:
            return None

        out: dict[str, tuple[int, int]] = {}
        body = resp[8:]
        for idx, h in enumerate(batch):
            offset = idx * 12
            if offset + 12 > len(body):
                break
            seeders, _completed, leechers = struct.unpack(">III", body[offset: offset + 12])
            out[h] = (seeders, leechers)
        return out
    except OSError:
        return None
    finally:
        sock.close()


def _bdecode(data: bytes, idx: int = 0) -> tuple[Any, int]:
    """极简 bencode 解析器，仅用于解析 HTTP Tracker /scrape 响应。"""
    ch = data[idx: idx + 1]
    if ch == b"i":
        end = data.index(b"e", idx + 1)
        return int(data[idx + 1: end]), end + 1
    if ch == b"l":
        idx += 1
        arr = []
        while data[idx: idx + 1] != b"e":
            val, idx = _bdecode(data, idx)
            arr.append(val)
        return arr, idx + 1
    if ch == b"d":
        idx += 1
        obj: dict[bytes, Any] = {}
        while data[idx: idx + 1] != b"e":
            key, idx = _bdecode(data, idx)
            val, idx = _bdecode(data, idx)
            obj[key] = val
        return obj, idx + 1
    colon = data.index(b":", idx)
    length = int(data[idx: colon])
    start = colon + 1
    return data[start: start + length], start + length


def _http_scrape(url: str, hashes_hex: list[str], timeout: float) -> dict[str, tuple[int, int]] | None:
    """向单个 HTTP Tracker 批量 Scrape。"""
    batch = hashes_hex[:20]
    if not batch:
        return {}
    qs = "&".join(f"info_hash={urllib.parse.quote_from_bytes(bytes.fromhex(h), safe='')}" for h in batch)
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(f"{url}{sep}{qs}", headers={"User-Agent": "Reelay/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(256 * 1024)
        decoded, _ = _bdecode(raw, 0)
        if not isinstance(decoded, dict):
            return None
        files = decoded.get(b"files")
        if not isinstance(files, dict):
            return None
        out: dict[str, tuple[int, int]] = {}
        for h in batch:
            entry = files.get(bytes.fromhex(h))
            if isinstance(entry, dict):
                seeders = int(entry.get(b"complete") or 0)
                leechers = int(entry.get(b"incomplete") or 0)
                out[h] = (seeders, leechers)
        return out
    except Exception:  # noqa: BLE001
        return None


def classify_liveness(seeders: int, trackers_ok: int) -> str:
    if trackers_ok <= 0:
        return "unknown"
    if seeders >= 10:
        return "hot"
    if seeders >= 1:
        return "warm"
    return "cold"


def probe_infohashes(hashes: list[str], *, timeout: float = 2.2) -> tuple[dict[str, dict[str, Any]], int]:
    """并发向多个开放 Tracker 查询一批 infohash 的做种活跃度（带 5 分钟缓存）。"""
    now = time.monotonic()
    clean: list[str] = []
    seen: set[str] = set()
    for raw in hashes:
        h = extract_infohash(raw)
        if h and h not in seen:
            seen.add(h)
            clean.append(h)
    if not clean:
        return {}, 0

    results: dict[str, dict[str, Any]] = {}
    uncached: list[str] = []
    for h in clean:
        cached = _probe_cache.get(h)
        if cached and now - cached[0] < _CACHE_TTL_SEC:
            results[h] = dict(cached[1])
        else:
            uncached.append(h)

    if not uncached:
        max_ok = max((int(r.get("trackers_ok") or 0) for r in results.values()), default=0)
        return results, max_ok

    best: dict[str, tuple[int, int]] = {h: (0, 0) for h in uncached}
    trackers_ok = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(UDP_TRACKERS) + len(HTTP_TRACKERS)) as pool:
        futs = [
            pool.submit(_udp_scrape, host, port, uncached, timeout)
            for host, port in UDP_TRACKERS
        ] + [
            pool.submit(_http_scrape, url, uncached, timeout)
            for url in HTTP_TRACKERS
        ]
        done, _ = concurrent.futures.wait(futs, timeout=timeout + 0.5)
        for fut in done:
            try:
                res = fut.result()
            except Exception:  # noqa: BLE001
                continue
            if res is None:
                continue
            trackers_ok += 1
            for h, (seeders, leechers) in res.items():
                prev_s, prev_l = best.get(h, (0, 0))
                if seeders > prev_s or (seeders == prev_s and leechers > prev_l):
                    best[h] = (seeders, leechers)

    # 避免缓存无限增长
    if len(_probe_cache) > 500:
        _probe_cache.clear()

    for h in uncached:
        seeders, leechers = best.get(h, (0, 0))
        entry = {
            "seeders": seeders,
            "leechers": leechers,
            "status": classify_liveness(seeders, trackers_ok),
            "trackers_ok": trackers_ok,
        }
        results[h] = entry
        if trackers_ok > 0:
            _probe_cache[h] = (now, entry)

    return results, trackers_ok
