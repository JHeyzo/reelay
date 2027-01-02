"""确定性置信度：用可核对的信号打分，不采信 LLM 自报的 confidence。

实测 LLM 对绝大多数资源都自报 1.0，起不到把关作用。这里按以下信号计算：

- 标题、媒体类型、年份是否齐全，类型与集数是否自洽；
- TMDB 已启用时是否匹配到条目（启用但未匹配 → 封顶，转人工）；
- 解析降级到 regex 时封顶（降级结果本就强制人工）。

解析器原始值保留在 ``parsed.raw_fields["parser_confidence"]`` 供回查。
"""
from __future__ import annotations

from typing import Any

from .contracts import PipelineContext

WEIGHTS = {"title": 0.4, "type": 0.3, "year": 0.3}
TMDB_UNMATCHED_CAP = 0.45
TMDB_TITLE_MISMATCH_CAP = 0.45
FALLBACK_CAP = 0.4
NO_TITLE_CAP = 0.3


def is_fallback_penalized(ctx: PipelineContext) -> bool:
    """判断本次解析降级是否应按不可靠处理（封顶 40% 并提示 AI 识别降级）。

    仅在真正发生 AI 异常，或未配置 AI 且 TMDB 尚未确认匹配时惩罚；
    若只是未配置 AI Key（category=unavailable）但正则结果已完整通过 TMDB 核验，
    或属于结构化资源站（带 structured_source / structured_media / web_source 标记）的条目，则不再误报为 AI 识别失败。
    """
    parse_meta = ctx.meta.get("parse", {})
    if not parse_meta.get("fallback"):
        return False
    p = ctx.parsed
    if not p:
        return True
    category = str(parse_meta.get("category") or "")
    tmdb = ctx.meta.get("tmdb", {})
    tmdb_confirmed = (
        bool(tmdb.get("matched"))
        and not tmdb.get("note")
        and not tmdb.get("error")
    )
    has_core = bool(p.title and p.title.strip()) and p.media_type in ("movie", "tv", "anime")
    extra = ctx.raw.extra or {}
    is_structured = bool(extra.get("structured_source") or extra.get("structured_media") or extra.get("web_source"))
    if category == "unavailable" and has_core and (tmdb_confirmed or is_structured):
        return False
    return True


def effective(ctx: PipelineContext) -> tuple[float, list[str], bool, str]:
    """返回供展示层使用的最新 (score, caps, fallback_penalized, parse_category)。

    若存量老任务在数据库中保留了旧版误标 ``parse_fallback``，则按当前规则实时重算，
    免去用户升级后逐条手动点「重新识别」。
    """
    p = ctx.parsed
    parse_meta = ctx.meta.get("parse", {}) or {}
    category = str(parse_meta.get("category") or "")
    penalized = is_fallback_penalized(ctx)
    stored_caps = list((ctx.meta.get("confidence") or {}).get("caps") or [])
    if p is None:
        return 0.0, stored_caps, penalized, category
    if not penalized and "parse_fallback" in stored_caps:
        score, detail = assess(ctx)
        return score, list(detail.get("caps") or []), False, category
    return float(p.confidence), stored_caps, penalized, category


def _title_tokens(title: str | None) -> set[str]:
    """标题词元：拉丁词整词、CJK 逐字；年份与季后缀不算（防靠年份/「季」字蒙混过关）。"""
    import re
    import unicodedata

    from .tmdb import strip_season_suffix

    text = unicodedata.normalize("NFKC", strip_season_suffix(title or "")).lower()
    text = re.sub(r"(?:19|20)\d{2}", " ", text)
    tokens = set(re.findall(r"[a-z][a-z0-9]*", text))
    tokens.update(ch for ch in text if "\u4e00" <= ch <= "\u9fff")
    return tokens


def _tmdb_title_mismatch(tmdb: dict) -> bool:
    """TMDB 规范名与来源标题（中文名/英文原名）无任何共同字词：大概率误认（如黄蜂→学校2021、
    Vampire Princess Miyu→唐纳1988），降级转人工。任一对有共同词元即放行，译名差异靠原名对齐。"""
    if tmdb.get("matched_alias"):
        return False  # 别名命中已过相似度接受线，规范名与译名无共同字是这类作品的常态
    sources = [_title_tokens(tmdb.get("source_title")), _title_tokens(tmdb.get("alt_title"))]
    canonicals = [_title_tokens(tmdb.get("canonical_title")), _title_tokens(tmdb.get("canonical_original"))]
    sources = [t for t in sources if t]
    canonicals = [t for t in canonicals if t]
    if not sources or not canonicals:
        return False
    return not any(src & can for src in sources for can in canonicals)


def assess(ctx: PipelineContext) -> tuple[float, dict[str, Any]]:
    p = ctx.parsed
    if not p or not p.is_media or p.is_ad or not p.has_link():
        return 0.0, {"checks": {}, "note": "非影视、广告或缺可用分享链接"}
    episodic = p.media_type in ("tv", "anime")
    checks = {
        "title": bool(p.title and p.title.strip()),
        # 电影不应带集数；剧集集数允许为空，转存时以分享内文件名为准。
        "type": p.media_type in ("movie", "tv", "anime") and (episodic or not p.episodes),
        "year": p.year is not None,
    }
    score = sum(weight for key, weight in WEIGHTS.items() if checks[key])
    caps = []
    tmdb = ctx.meta.get("tmdb", {})
    if tmdb.get("error"):
        # 识别异常与真未匹配分开：异常单独封顶并提示重试，不伪装成「没有可信匹配」
        checks["tmdb"] = False
        caps.append(("tmdb_error", TMDB_UNMATCHED_CAP))
    # 只有真实查询过 TMDB 才把匹配结果当信号；未配置保持中立。
    elif "matched" in tmdb and not tmdb.get("note"):
        checks["tmdb"] = bool(tmdb["matched"])
        if not checks["tmdb"]:
            caps.append(("tmdb_unmatched", TMDB_UNMATCHED_CAP))
        elif _tmdb_title_mismatch(tmdb):
            checks["tmdb_title"] = False
            caps.append(("tmdb_title_mismatch", TMDB_TITLE_MISMATCH_CAP))
    if is_fallback_penalized(ctx):
        caps.append(("parse_fallback", FALLBACK_CAP))
    if not checks["title"]:
        caps.append(("no_title", NO_TITLE_CAP))
    for _, cap in caps:
        score = min(score, cap)
    return round(score, 2), {"checks": checks, "caps": [name for name, _ in caps]}


def apply(ctx: PipelineContext) -> None:
    """把确定性分数写回 parsed.confidence，并记录各项信号。"""
    if not ctx.parsed:
        return
    ctx.parsed.raw_fields.setdefault("parser_confidence", ctx.parsed.confidence)
    score, detail = assess(ctx)
    ctx.parsed.confidence = score
    ctx.ns("confidence").update(score=score, **detail)
