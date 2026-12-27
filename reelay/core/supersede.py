"""磁力僵死自动放行分享链接顶替护栏。

护栏约束（缺一不可）：
1. 被顶替的旧任务必须处于 NEED_MANUAL、为磁力云下载（manifest.cloud_kind == 'magnet'）、尚未进入放弃流程，
   且已判定为僵死/慢种（auto_recheck.notified / gave_up 或卡住超过阈值，默认 30 分钟）；
2. 新任务必须是 115 分享链接（parsed.share_code 非空），绝不用另一条磁力互相顶替；
3. 同一作品（优先 TMDB ID 一致；缺 TMDB ID 时规范化片名与年份一致）且同类型：
   - 电影：同一部电影；
   - 剧集：新分享覆盖旧僵死任务的全部目标 (season, episode)；
4. 画质不低于原任务：
   - 原任务画质明确时，新分享画质也必须明确且 rank >= old_rank；
   - 原任务画质未知时，新分享需有明确高清画质（>= 720p）才允许自动顶替；
5. 顶替过程中绝不提前删除旧任务；仅当新分享完整转存、整理并读回核验通过（DONE）后，才自动放弃并清理旧僵死任务。
"""
from __future__ import annotations

import time
from typing import Any

from . import works
from .contracts import PipelineContext, TaskState
from .media import (
    RESOLUTION_LABELS,
    incoming_movie_rank,
    incoming_pair_rank,
    is_episodic,
    planned_pairs,
    resolution_rank,
)

DEFAULT_STALLED_MIN = 30


def is_stalled_magnet(
    row: dict[str, Any],
    ctx: PipelineContext,
    *,
    now: float | None = None,
    min_stuck_min: int = DEFAULT_STALLED_MIN,
) -> bool:
    """判断任务是否为符合顶替条件的僵死磁力任务。"""
    if ctx.state != TaskState.NEED_MANUAL:
        return False
    storage = ctx.meta.get("storage") or {}
    if storage.get("phase") != "receiving" or storage.get("abandon"):
        return False
    manifest = storage.get("manifest") or {}
    if manifest.get("cloud_kind") != "magnet":
        return False
    recheck = storage.get("auto_recheck") or {}
    if recheck.get("notified") or recheck.get("gave_up"):
        return True
    now_ts = time.time() if now is None else now
    since = float(recheck.get("since") or row.get("updated_at") or now_ts)
    return (now_ts - since) >= max(1, int(min_stuck_min)) * 60


def task_quality_rank(ctx: PipelineContext, *, pairs: list[tuple[int, int]] | None = None) -> int:
    """提取任务的分辨率等级（2160 / 1080 / 720 / 480 / 0）；剧集取目标集里的最低明确画质，保守护栏。"""
    p = ctx.parsed
    if not p:
        return 0
    if pairs:
        ranks = [incoming_pair_rank(ctx, s, ep) for s, ep in pairs]
        if ranks and all(r > 0 for r in ranks):
            return min(ranks)
        # 若单集探测没带画质，回退消息解析画质
        if p.resolution:
            return resolution_rank(p.resolution)
        return 0
    rank = incoming_movie_rank(ctx)
    if rank > 0:
        return rank
    if p.resolution:
        return resolution_rank(p.resolution)
    manifest = (ctx.meta.get("storage") or {}).get("manifest") or {}
    for item in manifest.get("cloud_tasks") or manifest.get("files") or []:
        r = resolution_rank(str(item.get("name") or ""))
        if r > 0:
            return r
    return 0


def find_stalled_magnet_match(
    store: Any,
    ctx: PipelineContext,
    *,
    now: float | None = None,
    min_stuck_min: int = DEFAULT_STALLED_MIN,
) -> dict[str, Any] | None:
    """若当前 115 分享任务满足全部护栏可顶替某条僵死磁力任务，返回顶替记录，否则返回 None。"""
    p = ctx.parsed
    if not p or not p.title or not p.share_code:
        return None
    incoming_work = works.of(p, ctx.meta.get("tmdb"))
    incoming_pairs = sorted(set(planned_pairs(ctx)))
    incoming_tv = bool(incoming_pairs) or is_episodic(p, ctx.meta.get("tmdb"))

    rows = store.list_task_contexts([TaskState.NEED_MANUAL], 100)
    for row, old_ctx in rows:
        if old_ctx.task_id == ctx.task_id:
            continue
        if not is_stalled_magnet(row, old_ctx, now=now, min_stuck_min=min_stuck_min):
            continue
        old_p = old_ctx.parsed
        if not old_p or not old_p.title:
            continue
        old_work = works.of(old_p, old_ctx.meta.get("tmdb"))
        if not works.same(incoming_work, old_work):
            continue

        old_pairs = sorted(set(planned_pairs(old_ctx)))
        old_tv = bool(old_pairs) or is_episodic(old_p, old_ctx.meta.get("tmdb"))
        if incoming_tv != old_tv:
            continue

        if old_tv:
            if not old_pairs or not incoming_pairs:
                continue
            if not set(old_pairs).issubset(set(incoming_pairs)):
                continue
            old_rank = task_quality_rank(old_ctx, pairs=old_pairs)
            new_rank = task_quality_rank(ctx, pairs=old_pairs)
        else:
            old_rank = task_quality_rank(old_ctx)
            new_rank = task_quality_rank(ctx)

        # 画质护栏：严禁越换越差
        if old_rank > 0:
            if new_rank <= 0 or new_rank < old_rank:
                continue
        else:
            # 原磁力画质未知时，要求新分享至少有明确 720p 以上画质，避免换成低清枪版
            if new_rank < resolution_rank("720p"):
                continue

        return {
            "target_task_id": old_ctx.task_id,
            "old_title": old_p.title,
            "old_rank": old_rank,
            "new_rank": new_rank,
            "old_resolution": RESOLUTION_LABELS.get(old_rank) or old_p.resolution or "未知",
            "new_resolution": RESOLUTION_LABELS.get(new_rank) or p.resolution or "未知",
            "old_pairs": [list(pair) for pair in old_pairs],
        }
    return None
