"""电影合集大包单文件解析与 TMDB 识别。

当一个磁力/分享合集包含多部独立电影（如哈利波特 8 部全集、指环王三部曲）时，
对暂存目录中的每个视频文件单独清洗片名/年份并查询 TMDB，供网页端预览确认与一键拆分入库。
"""
from __future__ import annotations

import logging
import re
from typing import Any

from . import ai_identify, release, tmdb
from .media import is_extra, resolution_name, strip_ext

log = logging.getLogger("reelay.collection_split")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 开头序号：1. / 01. / 01 - / [1] / [01] / (1) / 第1部 / 第01辑 / Part 1
# 仅匹配 1~2 位数字（或带方括号/中文序词），避免误剥「2001太空漫游」「1917」「300勇士」这类数字片名。
_LEADING_INDEX_RE = re.compile(
    r"^\s*(?:"
    r"(?:[\[【(（]\s*\d{1,2}\s*[\]】)）]\s*[._\-\s]*)"
    r"|(?:第\s*[0-9一二三四五六七八九十百]{1,3}\s*[部辑弹集季]\s*[.：:·_\-\s]*)"
    r"|(?:(?:part|pt|disc|cd)\s*\d{1,2}\s*[._:\-\s]+)"
    r"|(?:\d{1,2}(?:\s*[.\-_、:：]\s*|\s+)(?=[A-Za-z\u4e00-\u9fff「《【(]))"
    r")",
    re.I,
)

# 开头字幕组/来源方括号标签：[DreamHD] / 【蓝光4K】
_LEADING_GROUP_RE = re.compile(r"^\s*[\[【]([^\]】]{1,40})[\]】]\s*")

# 年份匹配（排除紧跟在分辨率如 1080p/2160p 或数字串里的误判）
_YEAR_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])((?:19|20)\d{2})(?![A-Za-z0-9])")

# 技术标签截断点（当文件名无年份时，在这些画质/片源/编码/音轨词前截断片名）
_TECH_CUT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:"
    r"2160p|1080p|1080i|720p|480p|4k|8k|uhd|fhd|hd"
    r"|[48]k\d{2,3}|\d{3,4}p\d{2,3}"  # 分辨率+编码粘连码形态（4K265 等），通用形态非词表
    r"|blu[._-]?ray|bdrip|bdremux|remux|web[._-]?dl|webrip|hdtv|dvdrip|hdrip|imax|open[._-]?matte"
    r"|hdr(?:10\+?)?|dv|dovi|dolby|sdr|10bit|8bit|hq|hi10p"
    r"|x265|x264|h[._-]?265|h[._-]?264|hevc|avc|av1|vc-?1"
    r"|dts(?:[._-]?(?:hd|x|ma))?|truehd|atmos|ddp?\d(?:\.\d)?|ac3|aac|flac|lpcm|2audio|3audio|multi"
    r"|国英双语|国语|粤语|中英双字|中文字幕|双语|特效字幕|简繁|蓝光|原盘|高码|重制版|导演剪辑版|加长版|未删减"
    r")(?![A-Za-z0-9])"
)


def _clean_title_segment(raw: str) -> str:
    text = re.sub(r"[._]+", " ", raw or "")
    # 去掉末尾未闭合括号或纯符号
    text = re.sub(r"[\s\-–—·•:：/|｜(\[【（]+$", "", text)
    text = re.sub(r"^[\s\-–—·•:：/|｜)\]}】）]+", "", text)
    # 清理成对空括号
    text = re.sub(r"\(\s*\)|（\s*）|\[\s*\]|【\s*】", "", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def _split_bilingual(title: str) -> tuple[str, str]:
    """若片名同时含中文与英文（如「哈利波特与魔法石 Harry Potter...」），拆出主标题与英文备选名。"""
    if not title or not _CJK_RE.search(title):
        return title, ""
    m = re.match(r"^([^\x00-\x7f][^A-Za-z]*?)\s+([A-Za-z][A-Za-z0-9 :'’&!,.\-]{2,})$", title)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m2 = re.match(r"^([A-Za-z][A-Za-z0-9 :'’&!,.\-]{2,})\s+([^\x00-\x7f].+)$", title)
    if m2:
        return m2.group(2).strip(), m2.group(1).strip()
    return title, ""


def parse_movie_filename(filename: str) -> dict[str, Any]:
    """从单个电影文件名解析出候选片名、英文备选名、年份、清晰度与版本特征。"""
    stem = strip_ext(filename or "").strip()
    resolution = resolution_name(filename or "")
    rel_info = release.from_text(filename or "")
    extra_flag = is_extra(filename or "")

    work = stem
    # 1. 先剥离常见开头序号（如 1.Harry.Potter... 或 第1部.哈利波特...）
    work = _LEADING_INDEX_RE.sub("", work, count=1).strip()

    # 2. 处理开头方括号：如果是 [字幕组] 后面有真实片名则剥离，否则方括号里本身就是中文片名
    bracket = _LEADING_GROUP_RE.match(work)
    if bracket:
        inside = bracket.group(1).strip()
        rest = work[bracket.end():].strip()
        if rest and not (_CJK_RE.search(inside) and not _CJK_RE.search(rest)):
            work = rest
        elif inside and not rest:
            work = inside

    # 3. 找最合适的年份截断点：优先取片名后方、技术标签前的最后一个年份
    #    这样可正确处理「Blade.Runner.2049.2017.2160p」与「2001.A.Space.Odyssey.1968.1080p」
    tech_match = _TECH_CUT_RE.search(work)
    search_limit = tech_match.start() if tech_match else len(work)
    year_candidates = [
        m for m in _YEAR_TOKEN_RE.finditer(work)
        if m.start() <= search_limit and 1900 <= int(m.group(1)) <= 2099
    ]
    year: int | None = None
    cut_pos = search_limit
    # 过滤掉位于字符串最开头（位置 0）的年份，除非没有别的年份且后面紧跟技术标签（如 1917.2019 会取 2019）
    non_leading_years = [m for m in year_candidates if m.start() > 0]
    chosen_year_match = non_leading_years[-1] if non_leading_years else None
    if chosen_year_match is not None:
        year = int(chosen_year_match.group(1))
        cut_pos = min(cut_pos, chosen_year_match.start())
    elif year_candidates:
        # 只有位置 0 的年份（极少见），不截断片名
        year = None

    raw_title = work[:cut_pos]
    # 去掉紧贴年份左侧的开括号，例如「哈利波特 (2001)」→「哈利波特」
    cleaned = _clean_title_segment(raw_title)
    if not cleaned:
        cleaned = _clean_title_segment(work)

    primary_title, alt_title = _split_bilingual(cleaned)
    return {
        "title": primary_title,
        "alt_title": alt_title,
        "dirty": ai_identify.is_dirty_title(primary_title, year),
        "year": year,
        "resolution": resolution,
        "release": rel_info,
        "is_extra": extra_flag,
    }


def _tmdb_movie_lookup(
    query: str,
    year: int | None,
    *,
    alt_query: str = "",
    language: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """用片名 + 年份在 TMDB 电影库中查最佳匹配，兼容纯英文文件名在中文语言下反查。"""
    queries = list(dict.fromkeys(
        q.strip() for q in (query, *(alt_query or "").split("|")) if q and q.strip()))
    best_candidates: list[dict[str, Any]] = []
    for q in queries:
        hit, cands = tmdb.best_match("movie", q, year, language=language, timeout=timeout)
        if cands and not best_candidates:
            best_candidates = cands
        if hit:
            return hit, cands
        # 英文片名在 zh-CN 下可能因译名差异相似度偏低，改用 en-US 精准定位 tmdbid
        if not _CJK_RE.search(q) and not language.lower().startswith("en"):
            en_hit, en_cands = tmdb.best_match("movie", q, year, language="en-US", timeout=timeout)
            if en_cands and not best_candidates:
                best_candidates = en_cands
            if en_hit:
                return en_hit, en_cands
    return None, best_candidates


_GENERIC_STREAM_RE = re.compile(r"^(?:\d{3,6}|disc\s*\d+|cd\s*\d+|track\s*\d+|title\s*\d+|movie|main)$", re.I)


def identify_movie_file(
    filename: str,
    *,
    title_override: str | None = None,
    year_override: int | None = None,
    tmdbid_override: int | None = None,
    hint_name: str | None = None,
    skip_tmdb: bool = False,
    language: str = "zh-CN",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """解析单个视频文件并补全 TMDB 电影元数据（纯同步函数，供线程池并发调用）。"""
    parsed = parse_movie_filename(filename)
    # 蓝光原盘 STREAM/00001.m2ts 或纯数字文件名时，自动借用父目录名（hint_name）解析片名与年份
    if hint_name and (not parsed["title"] or _GENERIC_STREAM_RE.match(parsed["title"].strip())):
        hint_parsed = parse_movie_filename(hint_name)
        if hint_parsed.get("title"):
            parsed = {
                **parsed,
                "title": hint_parsed["title"],
                "alt_title": hint_parsed.get("alt_title") or parsed.get("alt_title") or "",
                "year": parsed.get("year") or hint_parsed.get("year"),
                "resolution": parsed.get("resolution") or hint_parsed.get("resolution"),
            }
    query_title = (title_override or "").strip() or parsed["title"]
    query_year = year_override if type(year_override) is int and 1900 <= year_override <= 2100 else parsed["year"]
    alt_query = "" if (title_override or "").strip() else parsed["alt_title"]
    if not (title_override or "").strip() and _CJK_RE.search(query_title):
        # 通用护栏候选（非词表）：脏标题空格/括号前的首段多半是片名本体，
        # AI 不可用或未命中时靠它查 TMDB；AI 命中时走 override，不受影响。
        prefix = re.split(r"[\s（(【\[]", query_title, maxsplit=1)[0].strip()
        if prefix and prefix != query_title and len(prefix) >= 2:
            alt_query = "|".join(q for q in (alt_query, prefix) if q)
    has_manual_override = bool((title_override or "").strip() or (type(tmdbid_override) is int and tmdbid_override > 0))

    result: dict[str, Any] = {
        "file_name": filename,
        "guessed_title": parsed["title"],
        "dirty": bool(parsed.get("dirty")),
        "guessed_year": parsed["year"],
        "resolution": parsed["resolution"],
        "release": parsed["release"],
        "is_extra": parsed["is_extra"],
        "matched": False,
        "title": query_title,
        "original_title": alt_query,
        "year": query_year,
        "tmdbid": None,
        "poster_path": None,
        "backdrop_path": None,
        "overview": "",
        "rating": None,
        "genre_ids": [],
        "origin_country": [],
        "languages": [],
        "cast": [],
        "collection_id": None,
        "collection_name": "",
        "candidates": [],
        "note": "",
        "error": None,
    }

    if skip_tmdb:
        if parsed["is_extra"]:
            result["note"] = "疑似花絮/预告，已跳过自动匹配"
        return result

    if parsed["is_extra"] and not has_manual_override:
        result["note"] = "疑似花絮/预告，默认不查 TMDB（如需入库可点右侧重查）"
        return result

    if not tmdb.api_key():
        result["note"] = "未配置 TMDB Key，沿用文件名解析结果"
        return result

    try:
        hit_id: int | None = int(tmdbid_override) if type(tmdbid_override) is int and tmdbid_override > 0 else None
        hit_score: float | None = 1.0 if hit_id else None
        if hit_id is None and query_title:
            hit, candidates = _tmdb_movie_lookup(
                query_title,
                query_year,
                alt_query=alt_query,
                language=language,
                timeout=timeout,
            )
            if not hit and query_year:
                # AI/文件名年份可能是错的（幻觉或本季年份），无年份再查一轮护栏
                hit, candidates = _tmdb_movie_lookup(
                    query_title, None, alt_query=alt_query, language=language, timeout=timeout)
            result["candidates"] = candidates
            if hit and type(hit.get("id")) is int:
                hit_id = int(hit["id"])
                hit_score = float(hit.get("_score") or 0.0)
        if hit_id is None:
            result["note"] = "TMDB 暂未匹配，可手动修改片名或年份后重查"
            return result

        snap = tmdb.movie_snapshot(hit_id, language=language, timeout=timeout)
        canonical = snap.get("title") or query_title
        result.update(
            matched=True,
            title=canonical,
            original_title=snap.get("original_title") if snap.get("original_title") != canonical else "",
            year=snap.get("year") or query_year,
            tmdbid=snap["id"],
            poster_path=snap.get("poster_path"),
            backdrop_path=snap.get("backdrop_path"),
            overview=snap.get("overview") or "",
            rating=snap.get("rating"),
            genre_ids=list(snap.get("genre_ids") or []),
            origin_country=list(snap.get("origin_country") or []),
            languages=list(snap.get("languages") or []),
            cast=list(snap.get("cast") or []),
            collection_id=snap.get("collection_id"),
            collection_name=snap.get("collection_name") or "",
            score=hit_score,
        )
    except Exception as exc:  # noqa: BLE001 - 单条查询失败不阻断整批预览
        log.warning("合集文件 TMDB 识别失败（%s）：%s", filename, exc)
        result["error"] = f"TMDB 查询失败：{type(exc).__name__}"
        result["note"] = "TMDB 查询异常，可稍后重试或直接按当前片名入库"
    return result
