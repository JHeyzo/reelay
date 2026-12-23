"""三层版本过滤与异步优选引擎。

1. **硬过滤**：水印、最低清晰度、排除/必含关键词、媒体类型、可选仅订阅预筛；
2. **同轮聚合优选**：同一次抓取中按「作品 + 季/集」分组，直接复用 Reelay 原生
   ``release.compare`` 按用户的版本偏好挑出本轮最优的 1 条；
3. **跨轮异步高配递进 + 可选延迟汇总窗口**：
   - 在持久化账本（``SelectionLedger``）里记住最近 7 天内每组推送过的最高版本快照；
   - 后续轮次来了同组更低/同级版本直接静默拦截，来了严格更优版本（如 1080p → 2160p HDR/DV）
     自动放行晋级；
   - 若配置了 ``hold_minutes > 0``，新组会先在本地暂存等待该时长，期间不断保留最优版本，
     到期后再推送给主管线。
"""
from __future__ import annotations

import re
import time
from typing import Any

from ...core import release, tmdb
from ...core.media import resolution_name, resolution_rank
from .models import FeedEntry, ResolvedItem

LEDGER_TTL_SEC = 7 * 86400
LEDGER_MAX_ENTRIES = 2000

_WATERMARK_HINT_RE = re.compile(r"有水印|带水印|含水印|抢先版|抢先|水印版", re.I)
_CLEAN_HINT_RE = re.compile(r"纯净版|无水印", re.I)
_ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _keyword_matches(text: str, keyword: str) -> bool:
    if not keyword or not text:
        return False
    if _ASCII_TOKEN_RE.match(keyword):
        pattern = rf"(?<![A-Za-z0-9]){re.escape(keyword)}(?![A-Za-z0-9])"
        return re.search(pattern, text, re.I) is not None
    return keyword.lower() in text.lower()


def _min_resolution_rank(min_res: str) -> int:
    if not min_res or min_res == "any":
        return 0
    return resolution_rank(min_res)


def listing_filter_reason(entry: FeedEntry, cfg: dict[str, Any]) -> str | None:
    """列表阶段快速过滤：在不请求详情页之前先挡掉明显不符合条件的条目。"""
    title = entry.raw_title or ""
    if cfg.get("exclude_watermark", True):
        if entry.has_watermark or (_WATERMARK_HINT_RE.search(title) and not _CLEAN_HINT_RE.search(title)):
            return "watermark"

    for kw in cfg.get("exclude_keywords") or ():
        if _keyword_matches(title, kw):
            return f"exclude_keyword:{kw}"

    min_rank = _min_resolution_rank(str(cfg.get("min_resolution") or "any"))
    if min_rank > 0:
        res = resolution_name(title)
        # 列表标题若明确写了低于门槛的分辨率则直接跳过；没写清晰度的留到详情页再判
        if res is not None and resolution_rank(res) < min_rank:
            return f"low_resolution:{res}"

    return None


def item_filter_reason(
    item: ResolvedItem,
    cfg: dict[str, Any],
    *,
    allowed_media_types: set[str] | None = None,
    subscribed_titles: set[str] | None = None,
) -> str | None:
    """详情解析完成后的完整硬过滤。"""
    combined = " ".join(part for part in (item.show_title, item.aliases, item.release_title) if part)
    if not item.magnet and not item.ed2k:
        return "no_link"

    if cfg.get("exclude_watermark", True):
        if item.has_watermark or (_WATERMARK_HINT_RE.search(combined) and not item.is_clean_edition and not _CLEAN_HINT_RE.search(combined)):
            return "watermark"

    for kw in cfg.get("exclude_keywords") or ():
        if _keyword_matches(combined, kw):
            return f"exclude_keyword:{kw}"

    include_kws = cfg.get("include_keywords") or ()
    if include_kws and not any(_keyword_matches(combined, kw) for kw in include_kws):
        return "missing_include_keyword"

    if allowed_media_types and item.media_type in ("movie", "tv") and item.media_type not in allowed_media_types:
        return f"media_type:{item.media_type}"

    min_rank = _min_resolution_rank(str(cfg.get("min_resolution") or "any"))
    if min_rank > 0:
        res = item.resolution or resolution_name(item.release_title)
        if res is None or resolution_rank(res) < min_rank:
            return f"low_resolution:{res or 'unknown'}"

    if cfg.get("subscriptions_only") and subscribed_titles is not None:
        candidates = [item.show_title, *(part.strip() for part in (item.aliases or "").split(",") if part.strip())]
        matched = False
        for name in candidates:
            norm = tmdb.normalize(name)
            if norm and norm in subscribed_titles:
                matched = True
                break
        if not matched:
            return "not_subscribed"

    return None


def group_key(item: ResolvedItem) -> str:
    """同一作品 + 季/集的稳定分组键（与 Reelay 收件箱版本分组语义一致）。"""
    base_name = item.show_title or item.release_title
    norm_title = tmdb.normalize(base_name) or base_name.strip().lower()
    is_tv = item.media_type == "tv" or item.season is not None or bool(item.episodes)
    if not is_tv:
        year = str(item.year) if item.year else ""
        return f"movie:{norm_title}:{year}"
    season = item.season if item.season is not None else 1
    if item.episodes:
        eps = ",".join(str(e) for e in sorted(set(item.episodes)))
        return f"tv:{norm_title}:s{season:02d}:e[{eps}]"
    # 没有明确集数时退化为整季/合集键，附带打包形式区分
    rel = release.from_text(item.release_title)
    pkg = rel.get("packaging") or "unknown"
    return f"tv:{norm_title}:s{season:02d}:pkg:{pkg}"


def build_candidate(item: ResolvedItem) -> dict[str, Any]:
    """构造可供 ``release.compare`` 比较的版本候选字典。"""
    text = f"{item.show_title} {item.release_title}".strip()
    rel = release.from_text(text)
    res = item.resolution or resolution_name(item.release_title)
    size = release.size_bytes(item.size_text)
    return {
        "resolution": res,
        "release": rel,
        "size": size,
        "clean": bool(item.is_clean_edition or _CLEAN_HINT_RE.search(text)),
        "watermarked": bool(item.has_watermark),
    }


def compare_candidates(new_cand: dict[str, Any], old_cand: dict[str, Any], release_prefs: dict[str, Any]) -> int:
    """比较新旧两个版本：> 0 表示新版本明确更优，0 表示同级，< 0 表示旧版本更好。"""
    # 无水印永远优先于带水印
    if bool(new_cand.get("watermarked")) != bool(old_cand.get("watermarked")):
        return -1 if new_cand.get("watermarked") else 1
    diff = release.compare(new_cand, old_cand, release_prefs)
    if diff != 0:
        return diff
    # 同分时「纯净版」优于未标注版本
    if bool(new_cand.get("clean")) != bool(old_cand.get("clean")):
        return 1 if new_cand.get("clean") else -1
    return 0


class SelectionLedger:
    """持久化版本优选账本：负责同轮聚合、跨轮高配递进与延迟汇总窗口。"""

    def __init__(self, raw: dict[str, Any] | None = None) -> None:
        data = raw if isinstance(raw, dict) else {}
        best_sent = data.get("best_sent")
        pending = data.get("pending")
        self.best_sent: dict[str, dict[str, Any]] = dict(best_sent) if isinstance(best_sent, dict) else {}
        self.pending: dict[str, dict[str, Any]] = dict(pending) if isinstance(pending, dict) else {}

    def to_dict(self) -> dict[str, Any]:
        return {"best_sent": self.best_sent, "pending": self.pending}

    def prune(self, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        cutoff = ts - LEDGER_TTL_SEC
        self.best_sent = {
            k: v for k, v in self.best_sent.items()
            if isinstance(v, dict) and float(v.get("sent_at") or 0) >= cutoff
        }
        if len(self.best_sent) > LEDGER_MAX_ENTRIES:
            ordered = sorted(self.best_sent.items(), key=lambda kv: float(kv[1].get("sent_at") or 0), reverse=True)
            self.best_sent = dict(ordered[:LEDGER_MAX_ENTRIES])
        self.pending = {
            k: v for k, v in self.pending.items()
            if isinstance(v, dict) and float(v.get("first_seen_at") or 0) >= cutoff
        }

    def select_batch(
        self,
        items: list[ResolvedItem],
        *,
        dedup_mode: str,
        hold_minutes: int,
        release_prefs: dict[str, Any],
        now: float | None = None,
    ) -> tuple[list[tuple[str, ResolvedItem]], int, int]:
        """对一批已通过硬过滤的条目执行三层优选。

        返回 ``(待立即推送的 [(gkey, item)], 被去重拦截条数, 进入暂存等待条数)``。
        """
        ts = time.time() if now is None else now
        self.prune(ts)
        if not items:
            return [], 0, 0

        if dedup_mode == "off":
            return [(group_key(item), item) for item in items], 0, 0

        # 第 2 层：同轮按 group_key 聚合，只保留本轮最优的 1 条
        grouped: dict[str, tuple[ResolvedItem, dict[str, Any]]] = {}
        dedup_skipped = 0
        for item in items:
            gkey = group_key(item)
            cand = build_candidate(item)
            existing = grouped.get(gkey)
            if existing is None:
                grouped[gkey] = (item, cand)
            else:
                _, prev_cand = existing
                if compare_candidates(cand, prev_cand, release_prefs) > 0:
                    grouped[gkey] = (item, cand)
                dedup_skipped += 1

        # 第 3 层：与跨轮历史最佳比对 + 可选延迟汇总窗口
        ready: list[tuple[str, ResolvedItem]] = []
        held_count = 0
        for gkey, (item, cand) in grouped.items():
            prev = self.best_sent.get(gkey)
            if prev is not None:
                if dedup_mode == "first":
                    dedup_skipped += 1
                    continue
                prev_cand = prev.get("candidate") or {}
                if compare_candidates(cand, prev_cand, release_prefs) <= 0:
                    dedup_skipped += 1
                    continue

            if hold_minutes > 0:
                cur_pending = self.pending.get(gkey)
                if cur_pending is None:
                    self.pending[gkey] = {
                        "item": item.to_dict(),
                        "candidate": cand,
                        "first_seen_at": ts,
                        "updated_at": ts,
                    }
                    held_count += 1
                else:
                    cur_cand = cur_pending.get("candidate") or {}
                    if compare_candidates(cand, cur_cand, release_prefs) > 0:
                        cur_pending["item"] = item.to_dict()
                        cur_pending["candidate"] = cand
                        cur_pending["updated_at"] = ts
                        held_count += 1
                    else:
                        dedup_skipped += 1
            else:
                ready.append((gkey, item))
                self.best_sent[gkey] = {
                    "candidate": cand,
                    "sent_at": ts,
                    "entry_id": item.entry_id,
                    "title": item.show_title or item.release_title,
                }

        return ready, dedup_skipped, held_count

    def flush_due_pending(
        self,
        *,
        dedup_mode: str,
        hold_minutes: int,
        release_prefs: dict[str, Any],
        now: float | None = None,
    ) -> list[tuple[str, ResolvedItem]]:
        """放出已到等待窗口时间的暂存条目（若用户把窗口调回 0，则立刻全部放出）。"""
        ts = time.time() if now is None else now
        self.prune(ts)
        window_sec = max(0, hold_minutes) * 60
        due_keys = [
            gkey for gkey, entry in self.pending.items()
            if ts - float(entry.get("first_seen_at") or 0) >= window_sec
        ]
        ready: list[tuple[str, ResolvedItem]] = []
        for gkey in due_keys:
            entry = self.pending.pop(gkey, None)
            if not isinstance(entry, dict):
                continue
            item_data = entry.get("item")
            cand = entry.get("candidate") or {}
            if not isinstance(item_data, dict):
                continue
            prev = self.best_sent.get(gkey)
            if prev is not None and dedup_mode != "off":
                if dedup_mode == "first":
                    continue
                if compare_candidates(cand, prev.get("candidate") or {}, release_prefs) <= 0:
                    continue
            item = ResolvedItem.from_dict(item_data)
            ready.append((gkey, item))
            if dedup_mode != "off":
                self.best_sent[gkey] = {
                    "candidate": cand,
                    "sent_at": ts,
                    "entry_id": item.entry_id,
                    "title": item.show_title or item.release_title,
                }
        return ready
