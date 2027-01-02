"""TMDB 只读客户端与候选打分（标准库实现，无额外依赖）。

搜索结果不再直接取第一条：按标题相似度（含原名）和年份打分，低于阈值视为未匹配，
保留 AI 标题而不是写入错误的规范名。结果（含未命中）进程内缓存一天。

TMDB 密钥同时支持 v3 API Key 与 v4 Read Access Token（``eyJ`` 开头）。
开了网络代理时改用 httpx2 请求（标准库不支持 SOCKS 代理），见 core/proxy.py。
"""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from difflib import SequenceMatcher
from typing import Any

from . import proxy, runtime, secret_store
from .io import read_capped

DEFAULT_BASE = "https://api.themoviedb.org/3"
ACCEPT_SCORE = 0.8          # 年份无冲突时的最低标题相似度
ACCEPT_SCORE_YEAR = 0.6     # 年份精确一致时放宽的标题相似度
# TMDB 响应体上限（海报/详情 JSON 远小于此），防止异常或超大响应全量入内存。
MAX_RESPONSE_BYTES = 2_000_000
_CACHE: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()
_CACHE_LOCK = threading.Lock()  # 查询在工作线程里并发执行（asyncio.to_thread）
_CACHE_TTL = 24 * 3600
_CACHE_SIZE = 512


def api_key() -> str | None:
    return secret_store.get("tmdb_api_key")


def base_url() -> str:
    """系统配置 tmdb.base_url，留空用官方地址；请求时读取，管理台改了立即生效。"""
    return str(runtime.get("tmdb.base_url") or "") or DEFAULT_BASE


def _request(path: str, params: dict[str, Any], *, timeout: float) -> dict:
    key = api_key()
    if not key:
        raise RuntimeError("未配置 TMDB API Key")
    headers = {"Accept": "application/json"}
    query = dict(params)
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    else:
        query["api_key"] = key
    url = f"{base_url()}{path}?" + urllib.parse.urlencode(query)
    via = proxy.url_for("tmdb")
    if via:
        client = proxy.http_client(via)
        with client.stream("GET", url, headers=headers, timeout=timeout) as response:
            if response.is_error:  # 与标准库同样的异常；不用 raise_for_status，它的说明里有带 api_key 的完整地址
                raise urllib.error.HTTPError(path, response.status_code, response.reason_phrase, None, None)
            body = read_capped(response.iter_bytes(), MAX_RESPONSE_BYTES)
        return json.loads(body.decode("utf-8"))
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        body = read_capped(iter(lambda: resp.read(65536), b""), MAX_RESPONSE_BYTES)
    return json.loads(body.decode("utf-8"))


def _cached(key: tuple, loader):
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if item and time.monotonic() - item[0] < _CACHE_TTL:
            _CACHE.move_to_end(key)
            return item[1]
    value = loader()  # 请求不持锁：并发查不同的片名互不等待
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), value)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    return value


def normalize(title: str | None) -> str:
    text = unicodedata.normalize("NFKC", title or "").lower()
    return re.sub(r"[\W_]+", "", text)


_SEASON_SUFFIX = re.compile(
    r"[\s\-_:：·]*(?:第[一二三四五六七八九十百\d]+季|season\s*\d+|s\d{1,2})\s*$", re.I)
_YEAR_TOKEN = re.compile(r"(?:19|20)\d{2}")


def strip_season_suffix(title: str | None) -> str:
    """剥离标题末尾的季后缀（第一季 / Season 1 / S01）：TMDB 条目名不带季，带季查相似度会被拉低漏命中
    （实证「黄蜂第一季」对「黄蜂」约 0.57 未过线，剥掉后 1.0）。剥完为空时保留原标题。"""
    text = (title or "").strip()
    stripped = _SEASON_SUFFIX.sub("", text).strip()
    return stripped or text


def _without_year_tokens(normalized: str) -> str:
    """剔除年份 token 再比标题：年份只作一致性判断，不能靠「2021」子串给《学校2021》刷相似度。"""
    return _YEAR_TOKEN.sub("", normalized)


def title_similarity(query: str, candidate: dict) -> float:
    raw_wanted = normalize(strip_season_suffix(query))
    if not raw_wanted:
        return 0.0
    wanted = _without_year_tokens(raw_wanted)
    best = 0.0
    names: list[str] = []
    for name in (candidate.get("title"), candidate.get("name"),
                 candidate.get("original_title"), candidate.get("original_name")):
        if not name:
            continue
        names.append(name)
        # TMDB 条目名有时是斜杠拼的别名表（「第二个信号/ 信号2 / 信号 第二季」），
        # 整串比对相似度被稀释到 0.5 以下，拆段逐个比
        names += [seg.strip() for seg in re.split(r"[/|、]", str(name)) if seg.strip()]
    for name in names:
        raw_other = normalize(strip_season_suffix(name))
        if not raw_other:
            continue
        # 精确一致直接 1.0：保证纯数字真片名（《1917》《86》）不被年份剔除误杀
        if raw_wanted == raw_other:
            return 1.0
        # 纯数字或纯年份查询（如误提取的「2021」或「86」）只认精确一致，绝不靠子串给《学校2021》刷分
        if raw_wanted.isdigit() or not wanted:
            continue
        other = _without_year_tokens(raw_other)
        if not other:
            continue
        if wanted == other:
            return 1.0
        ratio = SequenceMatcher(None, wanted, other).ratio()
        # 一方完整包含另一方（如带副标题）给较高分，但不视为完全一致。
        if wanted in other or other in wanted:
            ratio = max(ratio, 0.85 * min(len(wanted), len(other)) / max(len(wanted), len(other)) + 0.15)
            # 只差一个字且多出的不是篇/季/章等后缀字时多半是另一部作品（海贼王 vs 海贼王女），压到不可接受
            longer, shorter = (other, wanted) if len(other) > len(wanted) else (wanted, other)
            if len(longer) - len(shorter) == 1 and longer.startswith(shorter) \
                    and longer[-1] not in "篇季章期部集话話":
                ratio = min(ratio, 0.59)
        best = max(best, ratio)
    return best


def candidate_year(candidate: dict) -> int | None:
    date = candidate.get("release_date") or candidate.get("first_air_date") or ""
    return int(date[:4]) if date[:4].isdigit() else None


def _title_overlap(query: str, candidate: dict) -> bool:
    """查询名与候选名是否有真实重叠：CJK 二字片段或拉丁词（≥3 字母）任一共同出现。

    年份精确一致时的相似度放宽（0.6）只适用于译名差异这类真重叠；脏标题靠
    SequenceMatcher 字符巧合刷到 0.67、与候选毫无共同片段的（如丁丁全集包误认
    《大唐名相》），不能靠年份放行。
    """
    wanted = _without_year_tokens(normalize(strip_season_suffix(query)))
    if not wanted:
        return False
    cjk = {wanted[i:i + 2] for i in range(len(wanted) - 1)
           if all('\u4e00' <= ch <= '\u9fff' for ch in wanted[i:i + 2])}
    latin = {tok for tok in re.findall(r'[a-z]{3,}', (query or '').lower())}
    for name in (candidate.get("title"), candidate.get("name"),
                 candidate.get("original_title"), candidate.get("original_name")):
        other = _without_year_tokens(normalize(strip_season_suffix(name)))
        if not other:
            continue
        if wanted in other or other in wanted:
            return True
        if any(frag in other for frag in cjk):
            return True
        other_latin = {tok for tok in re.findall(r'[a-z]{3,}', (name or '').lower())}
        if latin & other_latin:
            return True
    return False


def score(query: str, year: int | None, candidate: dict) -> tuple[float, bool]:
    """返回 (综合分, 是否可接受)。年份差超过 1 年直接不接受；年份放宽须有真实片名重叠。"""
    similarity = title_similarity(query, candidate)
    found = candidate_year(candidate)
    if year and found and abs(year - found) > 1:
        return similarity - 0.5, False
    exact_year = bool(year and found == year)
    accepted = similarity >= ACCEPT_SCORE or (
        exact_year and similarity >= ACCEPT_SCORE_YEAR and _title_overlap(query, candidate))
    return similarity + (0.1 if exact_year else 0.0), accepted


def search(kind: str, title: str, year: int | None, *, language: str, timeout: float) -> list[dict]:
    def load():
        params = {"query": title, "language": language}
        if year:
            params["year" if kind == "movie" else "first_air_date_year"] = year
        results = _request(f"/search/{kind}", params, timeout=timeout).get("results") or []
        if not results and year:  # 年份可能差一年（跨年首播、地区上映差）：去掉年份再搜一次
            params.pop("year", None)
            params.pop("first_air_date_year", None)
            results = _request(f"/search/{kind}", params, timeout=timeout).get("results") or []
        return results[:10]
    return _cached(("search", kind, normalize(title), year, language), load)


def alternative_titles(kind: str, tmdb_id: int, *, timeout: float) -> list[str]:
    """条目的别名列表（字幕组译名常只出现在别名里，如「画完这个再去死」之于《描绘直至生命尽头》）。

    电影接口回 ``titles``、剧集接口回 ``results``，两种都认。失败回空表，不阻断匹配。
    """
    def load():
        try:
            data = _request(f"/{kind}/{int(tmdb_id)}/alternative_titles", {}, timeout=timeout)
        except Exception:  # noqa: BLE001 - 别名只是补强，拿不到按无别名处理
            return []
        rows = data.get("results") or data.get("titles") or []
        return [str(row["title"]).strip() for row in rows
                if isinstance(row, dict) and str(row.get("title") or "").strip()]
    return _cached(("alternative_titles", kind, int(tmdb_id)), load)


def _alias_score(title: str, kind: str, candidate: dict, *, timeout: float) -> tuple[float, str | None]:
    """查询名与候选别名的最高相似度及命中的别名；无别名命中回 (0, None)。"""
    tmdb_id = candidate.get("id")
    if type(tmdb_id) is not int:
        return 0.0, None
    canonical = {normalize(candidate.get(key)) for key in
                 ("title", "name", "original_title", "original_name")} - {""}
    best, best_alias = 0.0, None
    for alias in alternative_titles(kind, tmdb_id, timeout=timeout):
        if normalize(alias) in canonical:
            continue  # 与规范名/原名相同的不算别名，年份冲突等约束照旧
        value = title_similarity(title, {"name": alias})
        if value > best:
            best, best_alias = value, alias
    return best, best_alias


def best_match(kind: str, title: str, year: int | None, *, language: str,
               timeout: float) -> tuple[dict | None, list[dict]]:
    """返回 (可接受的最佳候选或 None, 前 3 个候选摘要)。

    规范名/原名比对不过线时，再拿前 3 个候选的 TMDB 别名比对：字幕组译名与 TMDB
    中文名完全不同、只登记在别名里的作品（如「启程的魔王城」=《离巢的魔王城》）
    靠这一步认对；别名相似度同样要过接受线，年份冲突同样拒绝。
    """
    title = strip_season_suffix(title)
    norm_title = normalize(title)
    if not norm_title:
        return None, []
    if not _without_year_tokens(norm_title):
        # 纯年份与发行年一致（如从《黄蜂》(2021) 误提取 2021）或无年份剧集查询，不搜也不匹配；
        # 真实数字片名（如《1917》2019 /《2012》2009）放行查询，由 title_similarity 强制精确一致。
        if (year is not None and norm_title == str(year)) or (year is None and kind == "tv"):
            return None, []
    if re.fullmatch(r"0\d+|\d+\s*[-~～]\s*\d+", title.strip()):
        return None, []  # 「01」「01-12」是集号/集数段，不是片名
    ranked = []
    for index, candidate in enumerate(search(kind, title, year, language=language, timeout=timeout)):
        value, accepted = score(title, year, candidate)
        ranked.append((value, -index, accepted, candidate))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    summary = [{"id": c.get("id"), "title": c.get("title") or c.get("name"),
                "year": candidate_year(c), "score": round(v, 2)} for v, _, _, c in ranked[:3]]
    for value, _, accepted, candidate in ranked:
        if accepted:
            return {**candidate, "_kind": kind, "_score": round(value, 2)}, summary
        break  # 只看最高分；最高分不可接受时不退而求其次（别名比对除外，见下）
    # 别名命中的条目规范名相似度可能接近 0、被打分排序挤到后面：按搜索顺序的前 3 条也查别名
    pool = {id(c): c for _, _, _, c in ranked[:3]}
    pool.update({id(c): c for _, _, _, c in sorted(ranked, key=lambda item: -item[1])[:3]})
    for candidate in pool.values():
        found = candidate_year(candidate)
        alias_value, alias = _alias_score(title, kind, candidate, timeout=timeout)
        # 别名精确命中是强身份信号：字幕组/AI 给的年份常错（如存量 2024 vs TMDB 2026），
        # 不因年份冲突拒绝；非精确的别名相似仍受年份冲突约束
        if year and found and abs(year - found) > 1 and alias_value < 0.99:
            continue
        exact_year = bool(year and found == year)
        if alias and (alias_value >= ACCEPT_SCORE or (exact_year and alias_value >= ACCEPT_SCORE_YEAR
                                                 and _title_overlap(title, {"name": alias}))):
            value = alias_value + (0.1 if exact_year else 0.0)
            return {**candidate, "_kind": kind, "_score": round(value, 2),
                    "_matched_alias": alias}, summary
    return None, summary


def find_by_imdb(imdb_id: str, *, language: str, timeout: float) -> dict | None:
    """按 IMDb ID（如 tt1234567）精确查找 TMDB 条目，避免中文字幕组译名差异导致漏匹配。"""
    clean = (imdb_id or "").strip().lower()
    if not re.fullmatch(r"tt\d{5,12}", clean):
        return None

    def load():
        data = _request(f"/find/{clean}", {"external_source": "imdb_id", "language": language}, timeout=timeout)
        for kind, key in (("movie", "movie_results"), ("tv", "tv_results")):
            hits = data.get(key) or []
            if hits and isinstance(hits[0], dict):
                return {**hits[0], "_kind": kind, "_score": 1.0}
        return None

    return _cached(("find_imdb", clean, language), load)


def details(kind: str, tmdb_id: int, *, language: str, timeout: float) -> dict:
    """条目的评分、语言与主演（前 5 位），一次请求（附带演职员）。通知卡片展示用。"""
    from .rules import LANGUAGES

    def load():
        data = _request(f"/{kind}/{int(tmdb_id)}", {"language": language, "append_to_response": "credits"},
                        timeout=timeout)
        codes = [item.get("iso_639_1") for item in data.get("spoken_languages") or [] if isinstance(item, dict)]
        original = data.get("original_language")
        if original and original not in codes:
            codes.insert(0, original)  # 原始语言放最前
        else:
            codes = sorted(codes, key=lambda code: code != original)
        cast = sorted((c for c in (data.get("credits") or {}).get("cast") or [] if isinstance(c, dict) and c.get("name")),
                      key=lambda c: c.get("order", 99))
        rating = data.get("vote_average")
        out: dict[str, Any] = {
            "languages": [LANGUAGES.get(code, code) for code in dict.fromkeys(filter(None, codes))][:3],
            "cast": [c["name"] for c in cast[:5]],
            "rating": round(float(rating), 1) if type(rating) in (int, float) and rating > 0 else None,
        }
        if kind == "tv":
            season_totals = {
                str(s["season_number"]): int(s["episode_count"])
                for s in data.get("seasons") or []
                if isinstance(s, dict)
                and type(s.get("season_number")) is int and s["season_number"] > 0
                and type(s.get("episode_count")) is int and s["episode_count"] > 0
            }
            if season_totals:
                out["season_totals"] = season_totals
            total_eps = data.get("number_of_episodes")
            if type(total_eps) is int and total_eps > 0:
                out["total_episodes"] = total_eps
        elif kind == "movie":
            col = data.get("belongs_to_collection")
            if isinstance(col, dict) and type(col.get("id")) is int:
                out["collection_id"] = int(col["id"])
                if col.get("name"):
                    out["collection_name"] = str(col["name"])
        return out
    return _cached(("details", kind, int(tmdb_id), language), load)


def movie_collection(movie_id: int, *, language: str, timeout: float) -> dict[str, Any]:
    """查询电影的题材与所属 TMDB 系列合集（belongs_to_collection），返回按上映日期排序的全系列影片列表。"""
    def load():
        data = _request(f"/movie/{int(movie_id)}", {"language": language}, timeout=timeout)
        genre_ids = [g["id"] for g in data.get("genres") or [] if isinstance(g, dict) and type(g.get("id")) is int]
        col = data.get("belongs_to_collection")
        if not isinstance(col, dict) or type(col.get("id")) is not int:
            return {"genre_ids": genre_ids, "collection": None}
        col_id = int(col["id"])
        col_data = _request(f"/collection/{col_id}", {"language": language}, timeout=timeout)
        parts = []
        for item in col_data.get("parts") or []:
            if not isinstance(item, dict) or type(item.get("id")) is not int:
                continue
            rating = item.get("vote_average")
            parts.append({
                "tmdbid": int(item["id"]),
                "title": str(item.get("title") or item.get("original_title") or "").strip(),
                "original_title": str(item.get("original_title") or "").strip(),
                "release_date": str(item.get("release_date") or "").strip(),
                "year": candidate_year(item),
                "poster_path": item.get("poster_path"),
                "rating": round(float(rating), 1) if type(rating) in (int, float) and rating > 0 else None,
                "overview": str(item.get("overview") or "").strip()[:240],
            })
        # 按上映日期从早到晚排序，未定档的排在最后
        parts.sort(key=lambda x: (x["release_date"] == "", x["release_date"], x["tmdbid"]))
        return {
            "genre_ids": genre_ids,
            "collection": {
                "id": col_id,
                "name": str(col_data.get("name") or col.get("name") or "").strip(),
                "poster_path": col_data.get("poster_path") or col.get("poster_path"),
                "backdrop_path": col_data.get("backdrop_path") or col.get("backdrop_path"),
                "parts": parts,
            },
        }
    return _cached(("movie_collection", int(movie_id), language), load)


def movie_snapshot(movie_id: int, *, language: str, timeout: float) -> dict[str, Any]:
    """按 tmdbid 读取电影完整规范元数据（含 origin_country/production_countries、题材、合集与演职员），供合集拆分精准入库与分类。"""
    from .rules import LANGUAGES

    def load():
        data = _request(f"/movie/{int(movie_id)}", {"language": language, "append_to_response": "credits"},
                        timeout=timeout)
        genre_ids = [
            int(g["id"]) for g in data.get("genres") or []
            if isinstance(g, dict) and type(g.get("id")) is int and g["id"] > 0
        ]
        countries = [
            str(c).upper() for c in (data.get("origin_country") or [])
            if isinstance(c, str) and len(c) == 2
        ]
        if not countries:
            countries = [
                str(c.get("iso_3166_1") or "").upper()
                for c in (data.get("production_countries") or [])
                if isinstance(c, dict) and len(str(c.get("iso_3166_1") or "")) == 2
            ]
        codes = [item.get("iso_639_1") for item in data.get("spoken_languages") or [] if isinstance(item, dict)]
        original_lang = data.get("original_language")
        if original_lang and original_lang not in codes:
            codes.insert(0, original_lang)
        else:
            codes = sorted(codes, key=lambda code: code != original_lang)
        cast = sorted(
            (c for c in (data.get("credits") or {}).get("cast") or [] if isinstance(c, dict) and c.get("name")),
            key=lambda c: c.get("order", 99),
        )
        rating = data.get("vote_average")
        col = data.get("belongs_to_collection")
        out: dict[str, Any] = {
            "id": int(data.get("id") or movie_id),
            "title": str(data.get("title") or data.get("original_title") or "").strip(),
            "original_title": str(data.get("original_title") or "").strip(),
            "year": candidate_year(data),
            "poster_path": data.get("poster_path"),
            "backdrop_path": data.get("backdrop_path"),
            "overview": str(data.get("overview") or "").strip()[:500],
            "rating": round(float(rating), 1) if type(rating) in (int, float) and rating > 0 else None,
            "genre_ids": genre_ids,
            "origin_country": list(dict.fromkeys(countries)),
            "languages": [LANGUAGES.get(code, code) for code in dict.fromkeys(filter(None, codes))][:3],
            "cast": [c["name"] for c in cast[:5]],
        }
        if isinstance(col, dict) and type(col.get("id")) is int:
            out["collection_id"] = int(col["id"])
            if col.get("name"):
                out["collection_name"] = str(col["name"]).strip()
        return out

    return _cached(("movie_snapshot", int(movie_id), language), load)



def tv_details(tv_id: int, *, language: str, timeout: float) -> dict:
    """剧集条目的季列表（季号与集数），供订阅时选择季与填写总集数。"""
    def load():
        data = _request(f"/tv/{int(tv_id)}", {"language": language}, timeout=timeout)
        return {"id": data.get("id"), "name": data.get("name"), "poster_path": data.get("poster_path"),
                "first_air_date": data.get("first_air_date"), "status": data.get("status"),
                "genre_ids": [g["id"] for g in data.get("genres") or [] if isinstance(g, dict) and type(g.get("id")) is int],
                "seasons": [{"season": s.get("season_number"), "episodes": s.get("episode_count"),
                             "air_date": s.get("air_date")}
                            for s in data.get("seasons") or [] if type(s.get("season_number")) is int]}
    return _cached(("tv", int(tv_id), language), load)


def season_episodes(tv_id: int, season: int, *, language: str, timeout: float) -> list[dict]:
    """某季的集列表（含 air_date），供追更检查计算已播集数。"""
    def load():
        data = _request(f"/tv/{int(tv_id)}/season/{int(season)}", {"language": language}, timeout=timeout)
        return [{"episode": e.get("episode_number"), "air_date": e.get("air_date")}
                for e in data.get("episodes") or [] if type(e.get("episode_number")) is int]
    return _cached(("season", int(tv_id), int(season), language), load)
