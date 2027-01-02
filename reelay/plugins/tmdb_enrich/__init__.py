"""TMDB 元数据匹配 —— after_parse Hook。

从 AI 解析出的候选标题去 TMDB 搜规范条目，按标题相似度与年份挑选候选，回填规范标题、
年份、tmdbid、类型 ID 与国家/地区，让下游分类和整理入库建出能被 Jellyfin/Emby 正确刮削的
目录（默认命名模板写入 ``[tmdbid=xxx]``）。最佳候选不可信时标记 ``matched=False`` 并保留 AI
标题，不硬改；置信度计算会据此转人工。

AI 判为影视资源又判为广告时，带分享或电驴链接且 TMDB 匹配到条目就按资源继续：资源帖常附带推广链接，
是否算广告因模型而异，不能让它直接过滤掉真实资源。人工标记的广告不受影响。

- 配了 TMDB API Key（管理台「设置」）：走真实搜索（标准库 urllib，无需额外依赖）。
- 未配：降级放行（沿用 AI 标题），不阻断主流程。
- 带季/集的一律只按剧集搜、动漫默认只按剧集搜，禁止配到电影条目（同名电影误认是
  存量误配主因）；只有明说「剧场版/动画电影」的动漫才允许搜电影。
- 识别逻辑升级时 bump ``IDENTIFY_VERSION``：存量里未匹配、或动漫/带季集却配了电影的
  任务会在启动补跑时自动重识别（见 ``needs_refresh``），不用逐条手动点重新识别。
"""

from __future__ import annotations

import asyncio
import logging
import re

from ...core import ai_identify, link_text, parse_rules, tmdb
from ...core.contracts import PipelineContext, TaskState
from ...core.registry import register

log = logging.getLogger("reelay.plugin.tmdb")

# 识别逻辑版本：bump 后存量 suspect 任务（未匹配 / 动漫或带季集配了电影 / 候选名带集号）
# 在启动补跑时自动重识别一次。2 = 纯数字候选过滤 + 集数段解析 + 动漫禁配电影 + 别名比对；
# 3 = 别名精确命中压过年份冲突（存量年份常错）+ 清理存量集号候选；
# 4 = 存量整串发布名重切字幕组候选 + 多译名最具体候选优先（系列通称精确命中不压本作）；
# 5 = 年份放宽须真实片名重叠（防脏标题靠年份误认），低分已匹配存量自动重识别；
# 6 = 文件名英文原名候选 + 别名串拆分 + 本地别名学习 + 动漫电影兜底，未匹配存量补跑；
# 7 = 字幕组无括号/全括号标题修复后存量补跑；
# 8 = 合集标记标题（BOX1/DISC2/Vol.1）回退文件名方括号段提取真名，存量未匹配补跑。
# 9 = 补跑范围纳入 skipped 未匹配存量且按当前配置执行（旧快照 AI 未配置曾致兜底认证失败），
#     被误标 v8 的存量一并重跑。
# 10 = 多路并行候选统一打分 + 未识别原因码（合集非单作剔除分母）+ 末尾数字季后缀候选 + 纯数字片名精确保护。
IDENTIFY_VERSION = 10

IDENTIFY_REASONS = (
    "meaningless_title",
    "collection_pack",
    "type_mismatch",
    "low_score",
    "tmdb_no_hit",
    "error_retryable",
)

_MOVIE_HINT_RE = None  # 延迟编译，见 _movie_hint
_COLLECTION_PACK_RE = re.compile(
    r"(?:全系列|系列合集|电影合集|影片合集|多部合集|精选合集|作品合集|导演合集|大合集"
    r"|\d+\s*部(?:合集|全集|打包)|合集\s*\d+\s*部|\bcollection\s+pack\b|\bmovie\s+pack\b)",
    re.I,
)
_TRAILING_SEASON_NUM_RE = re.compile(r"^(.+?[\u4e00-\u9fff])\s*(?:([2-9])|([ⅡⅢⅣⅤⅥⅦⅧⅨ]))\s*$")


def _is_collection_pack(ctx: PipelineContext, title: str) -> bool:
    """判断是否为多部独立影片打包的合集（非单作），这类任务不应计入单作识别失败分母。"""
    p = ctx.parsed
    if p and (p.episodes or (p.season is not None and p.season > 0)):
        return False
    if (ctx.meta.get("collection_split") or {}).get("is_collection"):
        return True
    first_line = (ctx.raw.text or "").splitlines()[0] if (ctx.raw.text or "").strip() else ""
    probe = f"{title} {first_line}"
    return bool(_COLLECTION_PACK_RE.search(probe))


def _trailing_season_variants(query: str) -> list[str]:
    """为《魔法禁书目录3》《魔法禁书目录Ⅲ》等中文续作季号生成去后缀候选（不替换原候选，并行打分）。"""
    out: list[str] = []
    stripped = tmdb.strip_season_suffix(query)
    if stripped and stripped != query:
        out.append(stripped)
    m = _TRAILING_SEASON_NUM_RE.match((query or "").strip())
    if m:
        base = m.group(1).strip()
        if len(base) >= 2 and base != query:
            out.append(base)
    return out


def _movie_hint(ctx: PipelineContext) -> bool:
    """明说剧场版/动画电影才允许动漫搜电影；普通番剧（含无集数合集）禁配 movie。"""
    global _MOVIE_HINT_RE
    if _MOVIE_HINT_RE is None:
        _MOVIE_HINT_RE = re.compile(r"剧场版|劇場版|電影版|电影版|动画电影|動畫電影|the\s+movie|movie\s*版", re.I)
    p = ctx.parsed
    texts = [ctx.raw.text or "", (p.title if p else "") or ""]
    texts += [str(c) for c in ((p.raw_fields or {}).get("title_candidates") or []) if p]
    return any(_MOVIE_HINT_RE.search(text) for text in texts)


def search_kinds(media_type: str | None, episodic: bool, movie_hint: bool = False) -> list[str]:
    if episodic:
        return ["tv"]  # 带季/集禁止配电影，哪怕 AI 判成了电影/动漫
    if media_type == "anime":
        return ["movie", "tv"] if movie_hint else ["tv"]
    if media_type is None:
        return ["tv", "movie"]  # 识别不出类型（如 AI 降级）：两边都搜，取更像的
    if media_type == "tv":
        return ["tv"]
    # 判为电影但没写集数：电影搜不到时再搜剧集。消息只写片名的剧集合集常被当成电影
    return ["movie", "tv"]


def _valid_alt_title(value: str) -> str:
    """英文原名候选必须含字母：纯数字/年份（如《黄蜂 第一季》(2021) 括号里的年份）不是原名，
    拿它搜 TMDB 会靠年份子串误认《学校2021》这类条目。"""
    text = (value or "").strip()
    return text if any(ch.isalpha() for ch in text) else ""


def _extract_alt_title(ctx: PipelineContext) -> str:
    """提取英文原名候选（优先站点结构化字段，其次正文中 《中文名》 (English Title) 括号写法）。"""
    import re

    p = ctx.parsed
    if p:
        for key in ("source_original_title", "original_title"):
            val = _valid_alt_title(str((p.raw_fields or {}).get(key) or ""))
            if val:
                return val
    structured = (ctx.raw.extra or {}).get("structured_media") or {}
    if isinstance(structured, dict):
        val = _valid_alt_title(str(structured.get("original_title") or ""))
        if val:
            return val
    first_line = (ctx.raw.text or "").splitlines()[0] if (ctx.raw.text or "").strip() else ""
    m = re.search(r"《[^》]+》\s*[（(]([A-Za-z0-9][^()（）]{1,80})[)）]", first_line)
    return _valid_alt_title(m.group(1)) if m else ""


def _extra_query_candidates(ctx: PipelineContext) -> list[str]:
    """文件名英文原名 + 别名串拆分候选。

    两类此前完全没进查询的身份信号：
    - 磁力/电驴文件名里的 scene 英文名（its.florida.man.s01e01…）；
    - 源站 original_title/aliases 字段里逗号/斜杠拼的别名表，整串搜必然无果。
    """
    p = ctx.parsed
    out: list[str] = []
    creds = link_text.task_credentials(ctx)
    clean_text = link_text.mask_credentials(link_text.metadata_text(ctx.raw.text or ""), creds, mask="")
    if p:
        names = [str(m.get("name") or "") for m in (p.magnet or []) if isinstance(m, dict)]
        names += [str(m.get("name") or "") for m in (p.ed2k or []) if isinstance(m, dict)]
        # 正文里的发布行（- 文件名 (大小)）同样带 scene 名；先脱敏再提取，防止短链/提取码进 TMDB 查询
        for line in clean_text.splitlines():
            line = line.strip().lstrip("- ").strip()
            if re.search(r"(?i)s\d{1,2}e\d{1,4}|\d{3,4}p", line) and "." in line:
                names.append(re.sub(r"\s*\([\d.]+\s*[KMGT]B\)\s*$", "", line))
        out += parse_rules.scene_title_candidates(names)
        # 文件名/发布行方括号段里的中英日真名：结构化标题是 BOX1 类合集标记或
        # 译名对不上时，这是唯一身份信号（此前只取 scene 英文名，中文名没进查询）
        for line in [*clean_text.splitlines(), *names]:
            line = line.strip().lstrip("- ").strip()
            if "[" not in line and "【" not in line:
                continue
            fansub = parse_rules.fansub_fields(line, source=ctx.raw.source)
            if fansub:
                out += fansub["title_candidates"]
        rf = p.raw_fields or {}
        for key in ("source_original_title", "original_title", "aliases"):
            out += parse_rules.alias_candidates(str(rf.get(key) or ""))
    structured = (ctx.raw.extra or {}).get("structured_media") or {}
    if isinstance(structured, dict):
        for key in ("original_title", "aliases"):
            out += parse_rules.alias_candidates(str(structured.get(key) or ""))
    sanitized = [
        link_text.mask_credentials(link_text.metadata_text(q), creds, mask="").strip()
        for q in out
    ]
    return list(dict.fromkeys(q for q in sanitized if q))


# 本地别名学习：识别成功（含人工纠错后重识别成功）就把「来源标题/源站作品 ID → TMDB 条目」
# 记下来，下次同源同作（新季/新集/换译名）直接命中，不再靠译名猜。只存条目元数据，无凭据。
_ALIAS_PLUGIN = "tmdb_alias"


def _alias_keys(ctx: PipelineContext, source_title: str) -> list[str]:
    keys = []
    extra = ctx.raw.extra or {}
    for key in ("source_work_id", "web_source_work_id", "resource_id", "rid"):
        if extra.get(key):
            keys.append(f"work:{ctx.raw.source}:{extra[key]}")
    norm = tmdb.normalize(source_title)
    if norm:
        keys.append(f"title:{norm}")
    return keys


def _alias_lookup(ctx: PipelineContext, source_title: str) -> dict | None:
    try:
        from ...core import runtime
        state = runtime.PluginState(runtime.services().store, _ALIAS_PLUGIN)
        for key in _alias_keys(ctx, source_title):
            record = state.get(key)
            if isinstance(record, dict) and record.get("id") and record.get("kind"):
                return {**record, "_kind": record["kind"], "_score": 1.0,
                        "_matched_alias": "本地别名库"}
    except Exception as exc:  # noqa: BLE001 - 别名库只是补强
        log.debug("本地别名库查询跳过：%s", exc)
    return None


def _alias_record(ctx: PipelineContext, source_title: str, hit: dict) -> None:
    try:
        from ...core import runtime
        state = runtime.PluginState(runtime.services().store, _ALIAS_PLUGIN)
        record = {
            "id": hit.get("id"), "kind": hit.get("_kind"),
            "title": hit.get("title"), "name": hit.get("name"),
            "original_title": hit.get("original_title"),
            "original_name": hit.get("original_name"),
            "release_date": hit.get("release_date"),
            "first_air_date": hit.get("first_air_date"),
            "poster_path": hit.get("poster_path"),
            "backdrop_path": hit.get("backdrop_path"),
            "overview": hit.get("overview"),
            "vote_average": hit.get("vote_average"),
            "genre_ids": hit.get("genre_ids") or [],
            "origin_country": hit.get("origin_country") or [],
        }
        for key in _alias_keys(ctx, source_title):
            state.set(key, record)
    except Exception as exc:  # noqa: BLE001
        log.debug("本地别名库写入跳过：%s", exc)


def _apply_site_fallback(ctx: PipelineContext, *, alt_title: str) -> None:
    """TMDB 无数据时的兜底：先回填来源站点自带数据，仍缺时尝试已启用的可搜索网页资源站。"""
    from ...core import runtime

    p = ctx.parsed
    if not p:
        return
    rf = p.raw_fields
    source_label = str(rf.get("source_metadata_label") or "").strip()
    applied_from = ""

    # 1. 同源自带元数据（结构化资源站详情页）
    if not rf.get("poster_path") and rf.get("source_poster"):
        rf["poster_path"] = rf["source_poster"]
        applied_from = source_label or applied_from
    if not rf.get("overview") and rf.get("source_overview"):
        rf["overview"] = str(rf["source_overview"]).strip()[:500]
        applied_from = source_label or applied_from
    if not rf.get("original_title") and rf.get("source_original_title"):
        rf["original_title"] = rf["source_original_title"]
    if not rf.get("cast") and isinstance(rf.get("source_cast"), list) and rf["source_cast"]:
        rf["cast"] = list(rf["source_cast"])[:6]
        applied_from = source_label or applied_from
    if not p.genres and isinstance(rf.get("source_genres"), list) and rf["source_genres"]:
        p.genres = list(rf["source_genres"])[:6]
        applied_from = source_label or applied_from

    # 2. 仍缺简介或海报时，通过注册表能力免登录兜底反查已启用的可搜索资源站
    if (not rf.get("overview") or not rf.get("poster_path")) and p.title:
        try:
            fallback = runtime.services().query_any(
                "lookup_web_metadata",
                p.title,
                year=p.year,
                original_title=alt_title,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("站点元数据兜底跳过：%s", exc)
            fallback = None
        if isinstance(fallback, dict):
            fb_src = str(fallback.get("source") or "网页资源站")
            used = False
            if not rf.get("poster_path") and fallback.get("poster"):
                rf["poster_path"] = fallback["poster"]
                used = True
            if not rf.get("overview") and fallback.get("overview"):
                rf["overview"] = str(fallback["overview"]).strip()[:500]
                used = True
            if not p.genres and isinstance(fallback.get("genres"), list) and fallback["genres"]:
                p.genres = list(fallback["genres"])[:6]
                used = True
            if not rf.get("original_title") and fallback.get("original_title"):
                rf["original_title"] = fallback["original_title"]
            if used and not applied_from:
                applied_from = fb_src

    if applied_from:
        rf["metadata_source"] = applied_from
        ctx.log(f"TMDB 未命中，已使用 {applied_from} 站点基础数据补全展示信息")


@register(kind="hook", stage="after_parse", order=50)
class TmdbEnrich:
    name = "tmdb_enrich"
    ui_label = "TMDB 元数据补全"
    ui_description = ("按标题相似度与年份匹配 TMDB 条目，补充规范标题、年份、类型与国家；未配置凭证时保留原标题。"
                      "TMDB 的 key、地址与语言在「设置 → AI 与 TMDB」中配置。")
    stage = "after_parse"
    order = 50

    @property
    def _key(self) -> str | None:
        """用到时读取密钥：管理台填好 TMDB key 后不用重启。"""
        return tmdb.api_key()

    def needs_refresh(self, ctx: PipelineContext) -> bool:
        """启动时补跑：配置 key 之前识别、上次查询出错，或识别逻辑已升级且存量结果可疑的任务。

        可疑 = 未匹配上、动漫/带季集却配了电影条目、候选名里混着集号（01 / 01-12）。
        已用当前版本识别过的不重复跑（人工修正会先清掉 tmdb meta，照常补跑）。
        """
        p, ns = ctx.parsed, ctx.meta.get("tmdb")
        if not (self._key and p and p.is_media and p.title
                and not ctx.meta.get("parse", {}).get("prefilter")):
            return False
        if ctx.state == TaskState.SKIPPED and ns and ns.get("matched"):
            return False  # 已忽略且已匹配：不重跑，不烧 AI/TMDB 额度（存量只救未匹配）
        if ns is None or ns.get("note") or ns.get("error"):
            return True
        if int(ns.get("identify_version") or 0) >= IDENTIFY_VERSION:
            return False
        episodic = bool(p.episodes) or (p.season is not None and p.season > 0)
        candidates = [str(c) for c in (p.raw_fields or {}).get("title_candidates") or []]
        low_score = bool(ns.get("matched") and ns.get("score") is not None and float(ns["score"]) < 0.85)
        return bool(not ns.get("matched") or low_score
                    or (ns.get("kind") == "movie" and (p.media_type == "anime" or episodic))
                    or any(parse_rules.is_dirty_candidate(c) for c in candidates)
                    or parse_rules.looks_like_release_title(p.title)
                    or parse_rules.is_meaningless_title(p.title)
                    or any(parse_rules.looks_like_release_title(c) for c in candidates))

    async def run(self, ctx: PipelineContext) -> bool:
        p = ctx.parsed
        if not p or not p.is_media or not p.title or ctx.meta.get("parse", {}).get("prefilter"):
            return True

        old_ns = dict(ctx.meta.get("tmdb") or {})
        ns = ctx.ns("tmdb")
        ns.clear()
        ns["identify_version"] = IDENTIFY_VERSION
        alt_title = _extract_alt_title(ctx)
        if not self._key:
            ns["matched"] = False
            ns["reason"] = "error_retryable"
            ns["note"] = "未配 TMDB key，沿用识别出的标题"
            await asyncio.to_thread(_apply_site_fallback, ctx, alt_title=alt_title)
            return True

        # 历史识别结果或人工输入也可能误把分享凭证填进标题，不能用原值发起外部查询。
        title = link_text.mask_credentials(link_text.metadata_text(p.title), link_text.task_credentials(ctx),
                                           mask="").strip()
        if not title:
            ns["matched"] = False
            ns["reason"] = "meaningless_title"
            return True

        from ...core import runtime
        language = runtime.get("tmdb.language", "zh-CN")
        timeout = runtime.get("tmdb.timeout", 10)
        hit, candidates = None, []
        unknown = p.media_type is None
        # S00 且无正片集数（如电影/特别篇条目）按非分集处理
        has_positive_ep = bool(p.episodes) or (p.season is not None and p.season > 0)
        kinds = search_kinds(p.media_type, has_positive_ep, _movie_hint(ctx))
        # 存量重识别：旧结果可疑（未匹配 / 动漫或带季集配了电影）时 p.title 可能已被
        # 误配的规范名覆盖，用旧记录的来源标题重新查，别拿错名再查一遍
        suspect = bool(old_ns) and (not old_ns.get("matched")
                                     or (old_ns.get("score") is not None and float(old_ns["score"]) < 0.85)
                                     or (old_ns.get("kind") == "movie"
                                         and (p.media_type == "anime" or has_positive_ep)))
        source_title = str(old_ns.get("source_title") or "").strip()
        if suspect and source_title and source_title != title \
                and not parse_rules.is_dirty_candidate(source_title):
            title = link_text.mask_credentials(
                link_text.metadata_text(source_title), link_text.task_credentials(ctx), mask="").strip() or title
        imdb_id = str(
            (p.raw_fields or {}).get("imdb_id")
            or ((ctx.raw.extra or {}).get("structured_media") or {}).get("imdb_id")
            or ""
        ).strip()

        def _pick_best_hit(pool: list[tuple[str, dict, list]]) -> tuple[dict, list]:
            """统一打分挑选最优命中：分数接近时优先更具体的长候选（防止短系列通称压过本作）。"""
            best_score = max(h[1]["_score"] for h in pool)
            top_pool = [h for h in pool if h[1]["_score"] >= max(0.8, best_score - 0.15)]
            _, chosen_hit, chosen_cands = max(
                top_pool,
                key=lambda item: (len(tmdb.normalize(item[0])), item[1]["_score"]),
            )
            return chosen_hit, chosen_cands

        queries: list[str] = [title]
        query_year = p.year
        had_non_empty_named_query = False
        try:
            # 1) 优先 IMDb ID 直查（最准，彻底绕开中文字幕组译名差异）
            if imdb_id:
                hit = await asyncio.to_thread(tmdb.find_by_imdb, imdb_id, language=language, timeout=timeout)

            # 2) 多路候选并集收集：标题字段 + 去季后缀 + 字幕组方括号段(中/英/日) + 英文原名 + 文件名 scene + 别名串拆分
            if not hit:
                fresh: list[str] = []
                structured = (ctx.raw.extra or {}).get("structured_media") or {}
                lines = (ctx.raw.text or "").splitlines()
                probe = [lines[0] if lines else "", title,
                         str(structured.get("title") or "") if isinstance(structured, dict) else ""]
                if parse_rules.is_meaningless_title(title):
                    # 合集标记标题：真名在后面某行发布名里，逐行扫方括号段
                    probe += [ln for ln in lines[1:] if "[" in ln or "【" in ln]
                for text in probe:
                    fansub = parse_rules.fansub_fields(text, source=ctx.raw.source) if text else None
                    if fansub:
                        fresh = fansub["title_candidates"]
                        if parse_rules.looks_like_release_title(title) \
                                or parse_rules.is_meaningless_title(title):
                            title = fansub["title"]
                            if not p.episodes and fansub["episodes"]:
                                p.episodes = fansub["episodes"]
                        break
                raw_queries: list[str] = [title, *_trailing_season_variants(title), *fresh]
                for cand in (p.raw_fields or {}).get("title_candidates") or []:
                    if isinstance(cand, str) and cand.strip() \
                            and not parse_rules.looks_like_release_title(cand):
                        raw_queries.append(cand.strip())
                if alt_title:
                    raw_queries.append(alt_title)
                # 文件名英文原名 + 别名串拆分：译名对不上时的身份信号，不能漏
                raw_queries += _extra_query_candidates(ctx)
                expanded: list[str] = []
                for q in raw_queries:
                    if not tmdb.normalize(q):
                        continue
                    expanded.append(q)
                    for variant in _trailing_season_variants(q):
                        if tmdb.normalize(variant):
                            expanded.append(variant)
                queries = list(dict.fromkeys(expanded))
                # 纯数字真片名（如《86》《1917》）若本身就是主标题，不按集号脏候选过滤掉
                pure_numeric_main = title.strip().isdigit() and not parse_rules.is_meaningless_title(title)
                named = [
                    q for q in queries
                    if (not parse_rules.is_dirty_candidate(q) or (pure_numeric_main and q.strip() == title.strip()))
                    and not parse_rules.is_meaningless_title(q)
                ]
                had_non_empty_named_query = bool(named)
                queries = (named or ([title] if pure_numeric_main else []))[:8]
                if fresh:
                    p.raw_fields["title_candidates"] = fresh[:6]
                elif named and isinstance((p.raw_fields or {}).get("title_candidates"), list):
                    p.raw_fields["title_candidates"] = [
                        c for c in p.raw_fields["title_candidates"]
                        if isinstance(c, str) and not parse_rules.is_dirty_candidate(c)]
                query_kinds = kinds
                # 第二季起的年份是本季年份、长篇集数年份是播出年份，都不是 TMDB 首播年，带年份会误杀
                query_year = None if (p.season or 0) >= 2 or (p.episodes and max(p.episodes) > 100) else p.year

                # 多路并行查询 TMDB（限流 4 并发），所有候选统一进池打分，不串行单点早停误信短通称
                if queries:
                    queries.sort(key=lambda q: -len(tmdb.normalize(q)))
                    sem = asyncio.Semaphore(4)

                    async def _query_one(q: str, k: str) -> tuple[str, dict | None, list]:
                        async with sem:
                            found, found_cands = await asyncio.to_thread(
                                tmdb.best_match, k, q, query_year, language=language, timeout=timeout)
                            return q, found, found_cands

                    pairs = [(q, k) for q in queries for k in query_kinds]
                    batch_results = await asyncio.gather(*(_query_one(q, k) for q, k in pairs))
                    hits: list[tuple[str, dict, list]] = []
                    for q, found, found_cands in batch_results:
                        if found:
                            hits.append((q, found, found_cands))
                        elif not candidates and found_cands:
                            candidates = found_cands
                    if hits:
                        hit, candidates = _pick_best_hit(hits)
        except Exception as exc:
            # 识别异常 ≠ 真未匹配：不标记识别版本完成，启动补跑会自动重试
            log.warning("TMDB 识别异常（非未匹配）：%s", exc)
            ns["matched"] = False
            ns["reason"] = "error_retryable"
            ns["error"] = type(exc).__name__
            ns.pop("identify_version", None)
            runtime.observe("tmdb", "failed", type(exc).__name__)
            await asyncio.to_thread(_apply_site_fallback, ctx, alt_title=alt_title)
            return True  # 失败不阻断

        # 本地别名学习命中：同源同作此前识别成功过（或人工纠错过），直接复用
        if not hit:
            hit = _alias_lookup(ctx, title)
            if hit:
                ctx.log(f"本地别名库命中「{title}」→ {hit.get('title') or hit.get('name')}")

        # 动漫无季集且剧集搜不到：可能是动画电影（如《长安三万里》被判 anime），
        # 电影侧只接受高分命中，防系列通称误配剧场版
        if not hit and p.media_type == "anime" and not has_positive_ep and kinds == ["tv"] and queries:
            try:
                for query in queries:
                    found, found_candidates = await asyncio.to_thread(
                        tmdb.best_match, "movie", query, query_year,
                        language=language, timeout=timeout)
                    if found and found["_score"] >= 0.9:
                        hit, candidates = found, found_candidates
                        ctx.log(f"动漫电影兜底命中「{query}」")
                        break
            except Exception as exc:  # noqa: BLE001
                log.debug("动漫电影兜底跳过：%s", exc)

        # 规则/候选名 TMDB 未命中：AI 解析脏标题兜底（字幕组/大包命名），AI 只出候选名，仍经 TMDB 校验打分
        if not hit:
            try:
                from ...core import runtime as _rt
                state = _rt.PluginState(_rt.services().store, ai_identify.CACHE_PLUGIN)
                raw_for_ai = title
                first_line = (ctx.raw.text or "").splitlines()[0].strip() if (ctx.raw.text or "").strip() else ""
                if first_line and len(first_line) > len(title):
                    raw_for_ai = first_line[:300]
                if parse_rules.is_meaningless_title(title):
                    # 标题是合集标记：把带方括号的发布行整行给 AI，别只给 BOX1
                    bracket_line = next(
                        (ln.strip() for ln in (ctx.raw.text or "").splitlines()
                         if ("[" in ln or "【" in ln) and len(ln.strip()) > len(title)), "")
                    if bracket_line:
                        raw_for_ai = bracket_line[:300]
                # 文件名带英文原名时一并给 AI：只给中文译名它也猜不出 TMDB 名
                file_names = [str(m.get("name") or "") for m in (p.magnet or [])
                              if isinstance(m, dict) and m.get("name")]
                if file_names and file_names[0].lower() not in raw_for_ai.lower():
                    raw_for_ai = f"{raw_for_ai} | {file_names[0][:160]}"
                hints = await ai_identify.identify_titles(
                    [raw_for_ai], state=state, task_id=ctx.task_id,
                    context=f"单任务识别未命中，类型={p.media_type or 'unknown'}")
                hint = hints.get(raw_for_ai) or {}
                if hint.get("title") and float(hint.get("confidence") or 0) >= ai_identify.MIN_CONFIDENCE:
                    ai_raw = [str(hint["title"]), *_trailing_season_variants(str(hint["title"]))]
                    if hint.get("original_title"):
                        ai_raw.append(str(hint["original_title"]))
                    ai_queries = list(dict.fromkeys(
                        q for q in ai_raw
                        if q.strip() and not parse_rules.is_meaningless_title(q)
                        and (not parse_rules.is_dirty_candidate(q) or q.strip().isdigit())
                    ))
                    ai_year = hint.get("year") if type(hint.get("year")) is int else query_year
                    ai_kinds = search_kinds(
                        hint.get("media_type") if hint.get("media_type") in ("movie", "tv", "anime") else p.media_type,
                        has_positive_ep or bool(hint.get("episodes")) or type(hint.get("season")) is int,
                        _movie_hint(ctx))
                    if ai_queries:
                        ai_batch = await asyncio.gather(*(
                            asyncio.to_thread(tmdb.best_match, k, q, ai_year, language=language, timeout=timeout)
                            for q in ai_queries for k in ai_kinds
                        ))
                        ai_hits: list[tuple[str, dict, list]] = []
                        for (q, _k), (found, found_cands) in zip(
                            [(q, k) for q in ai_queries for k in ai_kinds], ai_batch, strict=True
                        ):
                            if found:
                                ai_hits.append((q, found, found_cands))
                            elif not candidates and found_cands:
                                candidates = found_cands
                        if ai_hits:
                            hit, candidates = _pick_best_hit(ai_hits)
                    if hit:
                        ns["ai_assisted"] = True
                        ctx.log(f"AI 兜底解析「{hint['title']}」后 TMDB 命中")
                        if hint.get("media_type") == "anime" and p.media_type != "anime":
                            p.media_type = "anime"
                        if p.season is None and type(hint.get("season")) is int:
                            p.season = hint["season"]
                        if not p.episodes and hint.get("episodes"):
                            p.episodes = list(hint["episodes"])
            except Exception as exc:  # noqa: BLE001 - AI 兜底失败不阻断
                log.warning("AI 兜底识别失败：%s", exc)

        runtime.observe("tmdb", "connected")
        ns["candidates"] = candidates
        if not hit:
            ns["matched"] = False
            # 判定结构化未识别原因码，便于管理台聚合与剔除合集分母
            if _is_collection_pack(ctx, title):
                reason = "collection_pack"
            elif not had_non_empty_named_query and parse_rules.is_meaningless_title(title):
                reason = "meaningless_title"
            elif candidates:
                reason = "low_score"
            else:
                reason = "tmdb_no_hit"
                if len(kinds) == 1 and queries and (
                    not has_positive_ep or _movie_hint(ctx) or p.episodes == [1]
                ):
                    other_kind = "movie" if kinds[0] == "tv" else "tv"
                    try:
                        other_hit, _ = await asyncio.to_thread(
                            tmdb.best_match, other_kind, queries[0], query_year,
                            language=language, timeout=timeout)
                        if other_hit:
                            reason = "type_mismatch"
                    except Exception:  # noqa: BLE001
                        pass
            ns["reason"] = reason
            if suspect:
                p.title = title  # 旧规范名是误配产物，重识别仍未命中时还原来源标题
                p.raw_fields.pop("tmdbid", None)
            ctx.log(f"TMDB 无可信匹配「{title}」（原因：{reason}），保留原标题")
            await asyncio.to_thread(_apply_site_fallback, ctx, alt_title=alt_title)
            return True

        # 回填规范元数据
        canonical = hit.get("title") or hit.get("name")
        year = tmdb.candidate_year(hit) or p.year
        if canonical:
            p.title = canonical
        if year:
            p.year = year
        ns.update(matched=True, tmdbid=hit.get("id"), kind=hit["_kind"], score=hit["_score"],
                  source_title=title, alt_title=alt_title or None,
                  canonical_title=canonical,
                  canonical_original=hit.get("original_title") or hit.get("original_name"),
                  matched_alias=hit.get("_matched_alias"))
        _alias_record(ctx, title, hit)  # 本地别名学习：下次同源同作直接命中
        if unknown or (p.media_type == "movie" and hit["_kind"] == "tv") or (
            p.media_type == "tv" and hit["_kind"] == "movie" and not has_positive_ep
        ):
            p.media_type = hit["_kind"]  # 类型以 TMDB 条目为准；动画由类型 ID（16）分类
            if hit["_kind"] == "movie":
                p.season = None
                p.episodes = []
            ctx.log(f"类型按 TMDB 条目定为{'剧集' if hit['_kind'] == 'tv' else '电影'}"
                    + ("，转存时以分享里的文件为准" if hit["_kind"] == "tv" else ""))
        p.raw_fields["tmdbid"] = hit.get("id")
        p.raw_fields["metadata_source"] = "TMDB"
        if hit.get("poster_path"):
            p.raw_fields["poster_path"] = hit["poster_path"]  # 管理台卡片展示海报
        if hit.get("backdrop_path"):
            p.raw_fields["backdrop_path"] = hit["backdrop_path"]  # Telegram 通知用横图，卡片宽度一致
        # 通知里展示：原名、简介、评分、语言与主演
        original = hit.get("original_title") or hit.get("original_name")
        if original and original != canonical:
            p.raw_fields["original_title"] = original
        if (hit.get("overview") or "").strip():
            p.raw_fields["overview"] = hit["overview"].strip()[:500]
        elif p.raw_fields.get("source_overview"):
            # TMDB 命中但中文简介为空时，用站点中文简介兜底展示
            p.raw_fields["overview"] = str(p.raw_fields["source_overview"]).strip()[:500]
        if type(hit.get("vote_average")) in (int, float) and hit["vote_average"] > 0:
            p.raw_fields["rating"] = round(float(hit["vote_average"]), 1)
        try:
            extra = await asyncio.to_thread(tmdb.details, hit["_kind"], hit["id"], language=language, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 语言与主演只用于展示，拿不到不影响识别
            log.warning("TMDB 条目详情查询失败：%s", exc)
            extra = {}
        for key in ("languages", "cast", "rating", "season_totals", "total_episodes", "collection_id", "collection_name"):
            if extra.get(key):
                p.raw_fields[key] = extra[key]
        p.genre_ids = [int(value) for value in hit.get("genre_ids") or []
                       if type(value) is int and value > 0]
        countries = hit.get("origin_country") or []
        if isinstance(countries, str):
            countries = [countries]
        countries = [str(value).upper() for value in countries if isinstance(value, str) and len(value) == 2]
        # 电影搜索结果没有 origin_country：保留 AI 从正文「地区」得到的值，不能清空。
        if countries:
            p.origin_country = countries
        ctx.log(f"TMDB 匹配：{canonical} ({year}) tmdbid={hit.get('id')} 相似度 {hit['_score']}"
                + (f"（别名「{hit['_matched_alias']}」命中）" if hit.get("_matched_alias") else ""))
        if p.is_ad and p.has_link() and not ctx.meta.get("parse", {}).get("ad_by_user"):
            p.is_ad = False
            ctx.log("AI 判为广告，但消息带资源链接且 TMDB 已匹配，按影视资源继续")
        return True
