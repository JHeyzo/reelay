"""收件箱的版本择优与审批建议。

- 同一集（或同一部电影）有多个待审批版本时，按 ``release`` 偏好用 ``release.compare`` 选出推荐版本；
- 每条待审批附一条建议：事实（已入库哪些集、是否有更好的版本、是否订阅、识别是否可靠）由代码查出，
  季集按（季, 集）计，消息没写集数时用读取分享的结果（见 ``media.planned_pairs``），跨多季的合集逐季核对；
  建议动作（批准 / 忽略 / 需要你看一下）也由规则决定；AI 只负责把这些事实写成一句通顺的理由，
  不可用时用模板句子。用户接受或推翻建议的记录随裁决样本保存。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from . import ai, confidence, release, tmdb, works
from .contracts import PipelineContext
from .media import RESOLUTION_LABELS, incoming_pair_rank, is_episodic, pairs_text, planned_pairs, seasons_of

ACTIONS = {"approve": "建议批准", "reject": "建议忽略", "review": "需要你看一下"}
# 每次请 AI 措辞的条数：输出随条数线性增长，太多会超时
PHRASE_BATCH = 8


def show_key(title: str | None, tmdbid: Any) -> tuple | None:
    """同一部作品的标识：有 TMDB 编号按编号，否则按规范化片名；版本比较只在同一作品内进行。"""
    if not title:
        return None
    return ("tmdb", tmdbid) if tmdbid else ("title", tmdb.normalize(title))


def version_key(ctx: PipelineContext) -> tuple | None:
    p = ctx.parsed
    show = show_key(p.title, p.raw_fields.get("tmdbid")) if p else None
    if show is None:
        return None
    pairs = tuple(sorted(set(planned_pairs(ctx))))
    if not is_episodic(p, ctx.meta.get("tmdb"), pairs=pairs):
        return (*show, "movie")
    return (*show, "tv", pairs or (p.season if p.season is not None else 1,))


def candidate(ctx: PipelineContext) -> dict:
    p = ctx.parsed
    return {"resolution": p.resolution, "release": p.release, "size": release.size_bytes(p.size)}


def _coverage(ctx: PipelineContext) -> set:
    """任务覆盖范围：已探测季集优先；整季包按季（S01-S03 展开），电影为单点。"""
    p = ctx.parsed
    pairs = set(planned_pairs(ctx))
    if pairs:
        return {("pair", s, e) for s, e in pairs}
    seasons = [s for s in ((p.raw_fields or {}).get("seasons") or []) if type(s) is int]
    if not seasons:
        seasons = seasons_of(ctx.raw.text or "")
    if seasons:
        return {("season", s) for s in seasons}
    if is_episodic(p, ctx.meta.get("tmdb")):
        return {("season", p.season if p.season is not None else 1)}
    return {("movie",)}


def _covers(a: set, b: set) -> bool:
    """a 是否覆盖 b 的任一部分：季覆盖该季全部集，集只覆盖同集。"""
    for item in b:
        if item in a:
            return True
        if item[0] == "pair" and ("season", item[1]) in a:
            return True
        if item[0] == "season" and any(x[0] == "pair" and x[1] == item[1] for x in a):
            return True
    return False


def _quality_key(ctx: PipelineContext, coverage: set) -> tuple:
    """每单位覆盖的质量：清晰度、非合并文件、每季体积。单季高码率包优于低码率全集包。"""
    p = ctx.parsed
    size = release.size_bytes(p.size) or 0
    units = max(1, len({x[1] for x in coverage if x[0] in ("season", "pair")}) or 1)
    note = str((ctx.meta.get("share") or {}).get("note") or "")
    multi_penalty = 0 if "单文件多集" in note else 1
    from .media import resolution_rank
    return (resolution_rank(p.resolution), multi_penalty, size / units)


def pick_versions(contexts: list[PipelineContext], prefs: dict) -> dict[str, dict]:
    """task_id → {count, best, best_task_id}；只有一个版本的不出现在结果里。

    同一作品覆盖重叠的任务归一组（单季包与全集包也算重复版本），按每季质量贪心选
    最优集合：三个单季高码率包可以同时是最优，全集低码率包被建议忽略；同集多版本
    则只选一个。已确认无法访问的分享不参与比较。
    """
    by_show: dict[tuple, list[PipelineContext]] = {}
    for ctx in contexts:
        if (ctx.meta.get("share") or {}).get("status") == "unavailable":
            continue
        p = ctx.parsed
        show = show_key(p.title, p.raw_fields.get("tmdbid")) if p else None
        if show:
            by_show.setdefault(show, []).append(ctx)
    result = {}
    for items in by_show.values():
        if len(items) < 2:
            continue
        coverage = {ctx.task_id: _coverage(ctx) for ctx in items}
        # 重叠连通分组：不重叠的同作品任务（如不同季单集）互不干扰
        groups: list[list[PipelineContext]] = []
        for ctx in sorted(items, key=lambda c: c.raw.received_at):
            hits = [group for group in groups
                    if any(_covers(coverage[ctx.task_id], coverage[other.task_id])
                           or _covers(coverage[other.task_id], coverage[ctx.task_id])
                           for other in group)]
            if not hits:
                groups.append([ctx])
            else:
                hits[0].append(ctx)
                for extra in hits[1:]:  # 全集包同时与多个单季组重叠时合并成一组
                    hits[0].extend(extra)
                    groups.remove(extra)
        for group in groups:
            if len(group) < 2:
                continue
            from functools import cmp_to_key

            def _cmp_ctx(a: PipelineContext, b: PipelineContext, _cov: dict = coverage) -> int:
                cov_a, cov_b = _cov[a.task_id], _cov[b.task_id]
                if cov_a == cov_b:
                    # 同一季集/同一电影：完全按用户偏好（字幕/清晰度/HDR/音轨/片源/体积）排序
                    diff = release.compare(candidate(b), candidate(a), prefs)
                    if diff:
                        return diff
                qa, qb = _quality_key(a, cov_a), _quality_key(b, cov_b)
                if qa != qb:
                    return -1 if qa > qb else 1
                return release.compare(candidate(b), candidate(a), prefs)

            ranked = sorted(group, key=cmp_to_key(_cmp_ctx))
            selected: list[PipelineContext] = []
            covered: set = set()
            for ctx in ranked:
                cov = coverage[ctx.task_id]
                # 已被更高质量集合完全覆盖的不选；有新增覆盖的选入最优集合
                if cov and all(_covers(covered, {item}) for item in cov):
                    continue
                selected.append(ctx)
                covered |= cov
            best_id = selected[0].task_id if selected else ranked[0].task_id
            for ctx in group:
                result[ctx.task_id] = {"count": len(group), "best": ctx in selected,
                                       "best_task_id": best_id,
                                       "selected": [c.task_id for c in selected]}
    return result


def version_label(p) -> str:
    parts = [p.resolution] if p.resolution else []
    parts += release.describe(p.release)[:3]
    return " · ".join(parts)


def facts(ctx: PipelineContext, *, stored: dict | list, versions: dict, subscribed: bool,
          movie_titles: set, external_movies: list[dict] | tuple[dict, ...] = ()) -> dict[str, Any]:
    """episodes / stored_episodes / new_episodes 都是 [季, 集] 列表。"""
    p = ctx.parsed
    meta = ctx.meta
    pairs = sorted(set(planned_pairs(ctx))) if p and p.title else []
    episodic = is_episodic(p, meta.get("tmdb"), pairs=pairs)
    eff_score, eff_caps, eff_fallback, eff_category = confidence.effective(ctx)
    out: dict[str, Any] = {
        "title": p.title, "media_type": p.media_type, "version": version_label(p),
        "confidence": eff_score, "caps": eff_caps,
        "fallback": eff_fallback, "parse_category": eff_category, "tmdb_matched": meta.get("tmdb", {}).get("matched"),
        "subscribed": subscribed,
    }
    share = meta.get("share") or {}
    if share.get("status") == "unavailable":
        out["share_unavailable"] = share.get("note") or "分享无法访问"
    ext_meta = meta.get("external_library") or {}
    if episodic:
        scope = (ctx.source_rule or {}).get("episodes_from", "share")
        if scope == "share" and share.get("status") not in ("ok", "unavailable"):
            out["share_unverified"] = True
        seasons = sorted({season for season, _ in pairs}) or [p.season if p.season is not None else 1]
        work = works.of(p, meta.get("tmdb"))
        have = sorted((season, ep) for season in seasons for ep in works.episodes(stored, work, season)) if p.title else []
        have_set = set(have)
        owned_pairs = [pair for pair in pairs if pair in have_set]
        out.update(seasons=seasons, episodes=[list(x) for x in pairs], stored_episodes=[list(x) for x in have],
                   new_episodes=[list(x) for x in pairs if x not in have_set])
        # 按逐集画质证据与最新外部库动态判断是否为更高画质洗版，避免修改清晰度或混集分享误报
        rank_fn = lambda s, ep: incoming_pair_rank(ctx, s, ep)  # noqa: E731
        upgrade_pairs, low_rank = (
            works.episode_upgrade_pairs(stored, work, owned_pairs, rank_fn)
            if p.title and owned_pairs
            else ([], None)
        )
        if upgrade_pairs:
            out["upgrade_candidate"] = True
            if low_rank:
                out["library_resolution"] = RESOLUTION_LABELS.get(low_rank) or str(low_rank)
    else:
        in_reelay = tmdb.normalize(p.title) in movie_titles if p.title else False
        matched_ext = works.match_movie(list(external_movies), works.of(p, meta.get("tmdb"))) if p.title and external_movies else None
        out["in_library"] = in_reelay or matched_ext is not None
        if matched_ext is not None:
            out["library_source"] = "local"
            if matched_ext.get("resolution"):
                out["library_resolution"] = matched_ext["resolution"]
        if ext_meta.get("movie_in_library") and ext_meta.get("upgrade_basis") == "mismatch_reconfirm":
            out["mismatch_reconfirm"] = True
            out["actual_resolution"] = ext_meta.get("actual_resolution") or "未知"
            if ext_meta.get("actual_file"):
                out["actual_file"] = ext_meta["actual_file"]
            if ext_meta.get("existing_resolution"):
                out["library_resolution"] = ext_meta["existing_resolution"]
            if ext_meta.get("mismatch_changed"):
                out["mismatch_changed"] = True
    if ext_meta.get("unavailable"):
        out["unavailable_reconfirm"] = True
    approval_round = int((meta.get("task") or {}).get("approval_round") or 0)
    if approval_round > 0:
        out["reconfirm_round"] = approval_round
    version = versions.get(ctx.task_id)
    if version:
        out["versions"] = {"count": version["count"], "best": version["best"]}
    return out


def action(f: dict, threshold: float) -> str:
    if f.get("share_unavailable"):
        return "reject"  # 过期或取消的分享转存时会被 115 拒绝
    if f.get("mismatch_reconfirm") or f.get("unavailable_reconfirm") or f.get("reconfirm_round"):
        return "review"
    if f["fallback"] or "no_title" in f["caps"] or "tmdb_unmatched" in f["caps"] or "tmdb_title_mismatch" in f["caps"] or f["confidence"] < threshold:
        return "review"
    if f.get("upgrade_candidate"):
        return "review"
    if f.get("episodes") and not f.get("new_episodes"):
        return "review" if f.get("share_unverified") else "reject"
    if f.get("versions") and not f["versions"]["best"]:
        return "reject"
    if f.get("in_library"):
        return "review"
    return "approve"


def rule_text(f: dict, act: str) -> str:
    """不调用 AI 时的建议理由，只陈述事实。"""
    if act == "review":
        if f.get("mismatch_reconfirm"):
            actual = f.get("actual_resolution") or "未知"
            old_res = f.get("library_resolution") or "库中版本"
            file_part = f"「{f['actual_file']}」" if f.get("actual_file") else ""
            if f.get("mismatch_changed"):
                return f"分享正片已变更为{file_part}（{actual}），与上次二次确认的文件不一致，请重新确认是否转存"
            return f"实际正片{file_part}为 {actual}，未高于库中版本（{old_res}），请确认是否仍要转存"
        if f.get("unavailable_reconfirm"):
            return "本地影视库当前索引不可用，无法核对库中是否已有相同或更高版本，请确认是否忽略核对仍要转存"
        if f["fallback"]:
            cat = str(f.get("parse_category") or "")
            if cat == "unavailable":
                return "未配置 AI 且 TMDB 暂未确认，片名与集数请核对"
            if cat:
                return f"AI 识别失败（{cat}），已降级规则识别，请核对片名与集数"
            return "AI 识别降级，片名与集数需要你核对"
        if "tmdb_title_mismatch" in f["caps"]:
            return "TMDB 匹配名与来源片名对不上，疑似误认，请核对"
        if "tmdb_error" in f["caps"]:
            return "TMDB 识别异常（非未匹配），将自动重试，请稍后再看"
        if "tmdb_unmatched" in f["caps"]:
            return "TMDB 没有可信匹配，片名可能不准"
        if "no_title" in f["caps"]:
            return "没有识别出片名"
        if f.get("upgrade_candidate"):
            old_res = f.get("library_resolution")
            prefix = f"本地影视库已有 {old_res} 版本" if old_res else "本地影视库已有这些集"
            return f"{prefix}，当前画质更高，看看是否洗版"
        if f.get("share_unverified") and f.get("episodes") and not f.get("new_episodes"):
            with_season = f.get("seasons", [1]) != [1]
            return f"消息提到的 {pairs_text(f['episodes'], with_season=with_season)} 已入库，但尚未读取分享完整清单，可能含未入库集数，请核对"
        if f.get("in_library"):
            if f.get("library_source") == "local":
                old_res = f.get("library_resolution")
                prefix = f"本地影视库已有这部电影（{old_res}）" if old_res else "本地影视库已有这部电影"
                return f"{prefix}，看看是否要换成这个版本"
            return "库里已有这部电影，看看是否要换成这个版本"
        return f"置信度 {f['confidence']:.0%}，低于阈值"
    if act == "reject" and f.get("share_unavailable"):
        return f"{f['share_unavailable']}，无法转存"
    parts = []
    # 只有第 1 季时沿用「E01-E03」，涉及其他季或多季时写明季号
    with_season = f.get("seasons", [1]) != [1]
    if f.get("stored_episodes"):
        parts.append(f"已入库 {pairs_text(f['stored_episodes'], with_season=with_season)}")
    if act == "reject":
        if f.get("episodes") and not f.get("new_episodes"):
            parts.append(f"{pairs_text(f['episodes'], with_season=with_season)} 都已入库")
        else:
            parts.append(f"覆盖重叠的还有 {f['versions']['count'] - 1} 个版本，推荐组合更符合偏好")
    else:
        version = f"（{f['version']}）" if f["version"] else ""
        if f.get("new_episodes"):
            parts.append(f"这是 {pairs_text(f['new_episodes'], with_season=with_season)}{version}")
        else:
            parts.append(f"库里还没有{version}")
        if f.get("versions"):
            parts.append(f"覆盖重叠的 {f['versions']['count']} 个版本中属于推荐组合")
        if f["subscribed"]:
            parts.append("在你的订阅里")
    return "；".join(parts)


def fingerprint(f: dict, act: str) -> str:
    return hashlib.sha256(json.dumps([f, act], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
        "required": ["id", "text"]}}},
    "required": ["items"],
}
_PROMPT = (
    "你在为影视资源的待审批列表写建议理由。每项给出了代码查出的事实（facts）和已经决定的建议动作（action："
    "approve 批准 / reject 忽略 / review 需要用户看一下）。用一句不超过 40 字的中文写出理由，只依据 facts，"
    "不要编造，不要改变或质疑 action，不要以「建议」开头。facts 里的 episodes、stored_episodes、new_episodes "
    "是 [季, 集] 列表：只有一季时集数写成 E01、E01-E03 的形式，跨多季时写成「S01–S03 共 30 集」。"
    "只输出 JSON：{\"items\": [{\"id\": 任务 ID, \"text\": 理由}]}。"
)


async def phrase(client, model: str, entries: list[dict]) -> dict[str, str]:
    """entries: [{id, facts, action}] → {id: 理由}；AI 只措辞，失败抛 AIError。"""
    ids = {entry["id"] for entry in entries}

    def validate(data):
        if not isinstance(data, dict) or set(data) != {"items"} or type(data["items"]) is not list:
            raise ValueError("格式无效")
        out = {}
        for item in data["items"]:
            if not isinstance(item, dict) or item.get("id") not in ids:
                raise ValueError("包含未知任务")
            out[item["id"]] = ai.text_field(item.get("text"), limit=80, label="理由")
        return out

    result, _ = await ai.complete_json(
        client, model=model, purpose="advice",
        messages=[{"role": "system", "content": _PROMPT},
                  {"role": "user", "content": json.dumps(entries, ensure_ascii=False)}],
        schema=_SCHEMA, name="inbox_advice", validate=validate, timeout=60)
    return result
