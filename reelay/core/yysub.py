"""YYeTs 人人影视（www.yysub.cc）客户端与页面解析器。

提供零第三方依赖的 HTML 解析与接口调用（走代理时复用 ``core/proxy.py`` 的 httpx2 客户端）：
- 认证探活：``GET /user/login/getCurUserTopInfo``，核对登录 Cookie 并取得 ``uid``、昵称与等级组；
- 更新发现：解析首页「今日播出」「最后更新」与播出表 ``/tv/schedule``，自动提取 ``/resource/<rid>``；
- 站内搜索：``GET /search/index?keyword=...&type=resource``，按片名反查 ``rid`` 并经详情页 IMDb/年份核对；
- 资源清单：携带用户 Cookie 读取 ``/resource/list/<rid>``，提取各季、各清晰度分组与条目 ``data-id``；
- 磁力/电驴换链：``GET /apinew/resource_link?itemid=<id>&way=2``（磁力）/ ``way=1``（电驴），
  请求头附带 ``client: 7`` 与 ``uid``，并自动为缺失 ``dn=`` 的磁力补齐规范文件名，方便 Reelay 精准选集与命名。
"""
from __future__ import annotations

import gzip
import html as html_lib
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import asdict, dataclass, field
from typing import Any

from . import proxy

DEFAULT_BASE_URL = "https://www.yysub.cc"
DEFAULT_FORMATS = ("WEB-2160P", "WEB-1080P", "HR-HDTV")
KNOWN_FORMATS = ("WEB-2160P", "WEB-1080P", "WEB-720P", "HR-HDTV", "MP4", "RMVB", "BD-1080P", "BD-720P")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = 15
MAX_BYTES = 4_000_000
LINK_WAY_ED2K = 1
LINK_WAY_MAGNET = 2

_TAG_RE = re.compile(r"<[^>]+>")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_WS_RE = re.compile(r"\s+")
_RID_URL_RE = re.compile(r"yysub\.cc/resource/(?:list/)?(\d+)", re.I)
_IMDB_RE = re.compile(r"\b(tt\d{6,10})\b")
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_SIZE_RE = re.compile(r"\(\s*([0-9]+(?:\.[0-9]+)?\s*(?:[KMGT]i?B|B))\s*\)", re.I)
_CHINESE_SUB_RE = re.compile(r"中字|中文|双语|简繁|简体|繁体|字幕组|特效字幕|内嵌|内封", re.I)


class YysubError(RuntimeError):
    """YYSUB 接口或页面读取失败。"""


class YysubAuthError(YysubError):
    """Cookie 未配置、已失效或账号等级不足。"""


class YysubBlockedError(YysubError):
    """目标页面触发 Cloudflare / 403 拦截。"""


@dataclass(slots=True)
class YysubSummary:
    rid: str
    title: str
    original_title: str = ""
    year: int | None = None
    category: str = ""
    poster: str = ""
    episode_hint: str = ""
    published_at: int | None = None
    updated_at: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class YysubDetail:
    rid: str
    title: str
    original_title: str = ""
    year: int | None = None
    imdb_id: str = ""
    category: str = ""
    poster: str = ""
    overview: str = ""
    genres: list[str] = field(default_factory=list)
    cast: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class YysubItem:
    item_id: str
    format: str
    season: int | None
    episode: int | None
    name: str
    size: str = ""
    has_magnet: bool = False
    has_ed2k: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class YysubResourceList:
    rid: str
    title: str
    category: str = ""
    status_text: str = ""
    restricted: bool = False
    seasons: list[int] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    items: list[YysubItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rid": self.rid,
            "title": self.title,
            "category": self.category,
            "status_text": self.status_text,
            "restricted": self.restricted,
            "seasons": list(self.seasons),
            "formats": list(self.formats),
            "items": [item.to_dict() for item in self.items],
        }


# --------------------------------------------------------------------------- #
# 通用辅助与纯解析函数
# --------------------------------------------------------------------------- #
def _clean_text(fragment: str) -> str:
    text = _COMMENT_RE.sub("", fragment or "")
    text = _TAG_RE.sub(" ", text)
    text = html_lib.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def extract_rid(value: str) -> str | None:
    """从纯数字 ID 或 yysub.cc 资源链接中提取数字 rid。"""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.isdecimal():
        return raw
    match = _RID_URL_RE.search(raw)
    return match.group(1) if match else None


def parse_uid_from_cookie(cookie: str | None) -> str | None:
    """从 Cookie 里的 GINFO 字段提取数字 uid。"""
    if not cookie:
        return None
    for part in cookie.split(";"):
        name, sep, value = part.strip().partition("=")
        if not sep or name.strip() != "GINFO":
            continue
        decoded = urllib.parse.unquote(value.strip())
        match = re.search(r"(?:^|&)uid=(\d+)", decoded)
        if match:
            return match.group(1)
    return None


def inject_magnet_dn(magnet_url: str, filename: str) -> str:
    """若磁力链接缺少 dn= 参数，补齐规范文件名，方便 Reelay 选集与命名。"""
    url = (magnet_url or "").strip()
    name = (filename or "").strip()
    if not url.lower().startswith("magnet:?") or not name:
        return url
    _, _, query = url.partition("?")
    params = urllib.parse.parse_qsl(query, keep_blank_values=True)
    if any(k.lower() == "dn" and v.strip() for k, v in params):
        return url
    suffix = "&dn=" + urllib.parse.quote(name, safe="")
    return url + suffix


def _is_cf_challenge(status: int, body: str) -> bool:
    if status in (403, 503) and ("__cf_chl" in body or "Just a moment" in body or "challenge-platform" in body):
        return True
    if "<title>Just a moment...</title>" in body:
        return True
    return False


def parse_home_updates(html_text: str) -> list[YysubSummary]:
    """解析首页「今日播出」和「最後更新 / 最后更新」中的资源条目，按 rid 去重。"""
    results: dict[str, YysubSummary] = {}

    # 1. 今日播出（today-list-wrap）
    today_match = re.search(r'<div[^>]+class="[^"]*today-list-wrap[^"]*"[^>]*>(.*?)</div>', html_text, re.S | re.I)
    if today_match:
        for li in re.finditer(r"<li[^>]*>(.*?)</li>", today_match.group(1), re.S | re.I):
            a_match = re.search(r'<a[^>]+href="[^"]*/resource/(\d+)"[^>]*>(.*?)</a>', li.group(1), re.S | re.I)
            if not a_match:
                continue
            rid = a_match.group(1)
            strong = re.search(r"<strong[^>]*>(.*?)</strong>", a_match.group(2), re.S | re.I)
            full_text = _clean_text(a_match.group(2))
            title = _clean_text(strong.group(1)) if strong else full_text
            ep_match = re.search(r"\b(S\d{1,2}E\d{1,3})\b", full_text, re.I)
            if rid not in results:
                results[rid] = YysubSummary(
                    rid=rid,
                    title=title,
                    episode_hint=ep_match.group(1).upper() if ep_match else "",
                )

    # 2. 最後更新 / 最后更新
    latest_pos = html_text.find("最後更新")
    if latest_pos < 0:
        latest_pos = html_text.find("最后更新")
    if latest_pos >= 0:
        ul_match = re.search(r"<ul[^>]*>(.*?)</ul>", html_text[latest_pos:latest_pos + 20000], re.S | re.I)
        if ul_match:
            for li in re.finditer(r"<li[^>]*>(.*?)</li>", ul_match.group(1), re.S | re.I):
                block = li.group(1)
                rid_match = re.search(r'href="[^"]*/resource/(\d+)"', block, re.I)
                if not rid_match:
                    continue
                rid = rid_match.group(1)
                tag_match = re.search(r'<label[^>]+class="[^"]*m-tag1[^"]*"[^>]*>(.*?)</label>', block, re.S | re.I)
                title_match = re.search(
                    r'<a[^>]+href="[^"]*/resource/\d+"[^>]*>\s*<strong[^>]*>(.*?)</strong>',
                    block,
                    re.S | re.I,
                )
                orig_match = re.search(r"原名[：:]\s*<strong[^>]*>(.*?)</strong>", block, re.S | re.I)
                title = _clean_text(title_match.group(1)) if title_match else ""
                original = _clean_text(orig_match.group(1)) if orig_match else ""
                category = _clean_text(tag_match.group(1)) if tag_match else ""
                if rid in results:
                    if not results[rid].original_title and original:
                        results[rid].original_title = original
                    if not results[rid].category and category:
                        results[rid].category = category
                elif title:
                    results[rid] = YysubSummary(
                        rid=rid,
                        title=title,
                        original_title=original,
                        category=category,
                    )

    return list(results.values())


def parse_schedule_today(html_text: str) -> list[YysubSummary]:
    """解析 /tv/schedule 当天（class 含 cur）以及前一天格子的播出剧集。"""
    results: dict[str, YysubSummary] = {}
    cells = list(re.finditer(r"<td([^>]*)>(.*?)</td>", html_text, re.S | re.I))
    target_indices: list[int] = []
    for idx, match in enumerate(cells):
        attrs = match.group(1) or ""
        if re.search(r'\bclass="[^"]*\bcur\b[^"]*"', attrs, re.I):
            target_indices.append(idx)
            if idx > 0:
                target_indices.append(idx - 1)
    if not target_indices:
        return []
    for idx in sorted(set(target_indices)):
        cell_html = cells[idx].group(2)
        for dd in re.finditer(r"<dd[^>]*>(.*?)</dd>", cell_html, re.S | re.I):
            a_match = re.search(r'<a[^>]+href="[^"]*/resource/(\d+)"[^>]*>(.*?)</a>', dd.group(1), re.S | re.I)
            if not a_match:
                continue
            rid = a_match.group(1)
            text = _clean_text(a_match.group(2))
            ep_match = re.search(r"\b(S\d{1,2}E\d{1,3})\b", text, re.I)
            title = text[:ep_match.start()].strip() if ep_match else text
            if rid not in results and title:
                results[rid] = YysubSummary(
                    rid=rid,
                    title=title,
                    episode_hint=ep_match.group(1).upper() if ep_match else "",
                )
    return list(results.values())


def parse_search_results(html_text: str) -> list[YysubSummary]:
    """解析 /search/index?keyword=...&type=resource 搜索结果页。"""
    results: list[YysubSummary] = []
    seen: set[str] = set()
    block_match = re.search(r'<div[^>]+class="[^"]*search-result[^"]*"[^>]*>(.*?)</ul>', html_text, re.S | re.I)
    scope = block_match.group(1) if block_match else html_text
    for li in re.finditer(r"<li[^>]*>(.*?)</li>", scope, re.S | re.I):
        item_html = li.group(1)
        rid_match = re.search(r'href="[^"]*/resource/(\d+)"', item_html, re.I)
        if not rid_match:
            continue
        rid = rid_match.group(1)
        if rid in seen:
            continue
        seen.add(rid)
        poster_match = re.search(r'<img[^>]+src="([^"]+)"', item_html, re.I)
        cat_match = re.search(r"<em[^>]*>(.*?)</em>", item_html, re.S | re.I)
        title_line_match = re.search(
            r'<a[^>]+href="[^"]*/resource/\d+"[^>]*>(.*?)</a>',
            item_html[item_html.find("fl-info"):] if "fl-info" in item_html else item_html,
            re.S | re.I,
        )
        raw_title_line = _clean_text(title_line_match.group(1)) if title_line_match else ""
        cn_match = re.search(r"《([^》]+)》", raw_title_line)
        orig_match = re.search(r"》\s*\(([^)]+)\)", raw_title_line)
        year_match = _YEAR_RE.search(raw_title_line[orig_match.end():] if orig_match else raw_title_line)
        title = cn_match.group(1).strip() if cn_match else raw_title_line
        original = orig_match.group(1).strip() if orig_match else ""
        year = int(year_match.group(1)) if year_match else None
        pub_match = re.search(r'发布[：:]\s*<span[^>]*>(\d+)</span>', item_html)
        upd_match = re.search(r'更新[：:]\s*<span[^>]*>(\d+)</span>', item_html)
        results.append(YysubSummary(
            rid=rid,
            title=title,
            original_title=original,
            year=year,
            category=_clean_text(cat_match.group(1)) if cat_match else "",
            poster=poster_match.group(1).strip() if poster_match else "",
            published_at=int(pub_match.group(1)) if pub_match else None,
            updated_at=int(upd_match.group(1)) if upd_match else None,
        ))
    return results


def parse_resource_detail(html_text: str, rid: str) -> YysubDetail:
    """解析 /resource/<rid> 详情页中的片名、原名、年份、分类与 IMDb ID。"""
    title = ""
    category = ""
    h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, re.S | re.I)
    if h1_match:
        h1_text = _clean_text(h1_match.group(1))
        cat_match = re.search(r"\[\s*([^\]]+)\s*\]", h1_text)
        if cat_match:
            category = cat_match.group(1).strip()
        cn_match = re.search(r"《([^》]+)》", h1_text)
        title = cn_match.group(1).strip() if cn_match else h1_text
    if not title:
        t_match = re.search(r"<title>(.*?)</title>", html_text, re.S | re.I)
        if t_match:
            title = _clean_text(t_match.group(1)).split("|")[0].strip()

    orig_match = re.search(r"原名[：:]\s*</span>\s*<strong[^>]*>(.*?)</strong>", html_text, re.S | re.I)
    original = _clean_text(orig_match.group(1)) if orig_match else ""

    year: int | None = None
    air_match = re.search(r"(?:首播|上映)[：:]\s*</span>\s*<strong[^>]*>(.*?)</strong>", html_text, re.S | re.I)
    if air_match:
        ym = _YEAR_RE.search(_clean_text(air_match.group(1)))
        if ym:
            year = int(ym.group(1))
    if year is None:
        t_match = re.search(r"<title>(.*?)</title>", html_text, re.S | re.I)
        if t_match:
            ym = _YEAR_RE.search(t_match.group(1))
            if ym:
                year = int(ym.group(1))

    imdb_match = _IMDB_RE.search(html_text)

    # 海报图（imglink / fl-img / resource-img）
    poster = ""
    img_m = re.search(
        r'class="[^"]*(?:imglink|fl-img|resource-img|img-box)[^"]*"[^>]*>.*?<img[^>]+(?:data-src|src)=["\']([^"\']+)["\']',
        html_text[:15000],
        re.S | re.I,
    )
    if img_m:
        raw_src = html_lib.unescape(img_m.group(1)).strip()
        if raw_src.startswith("//"):
            poster = "https:" + raw_src
        elif raw_src.startswith("/"):
            poster = DEFAULT_BASE_URL.rstrip("/") + raw_src
        elif raw_src.startswith(("http://", "https://")):
            poster = raw_src

    # 剧情简介（div.con / resource-desc / 剧情简介块）
    overview = ""
    for pattern in (
        r'<div[^>]+class="[^"]*(?:resource-desc|con)[^"]*"[^>]*>(.*?)</div>',
        r"(?:剧情简介|简介)[：:]\s*</(?:span|strong|h\d)>\s*<[^>]+>(.*?)</(?:div|p)>",
    ):
        ov_m = re.search(pattern, html_text, re.S | re.I)
        if ov_m:
            cand = _clean_text(ov_m.group(1))
            if len(cand) >= 12:
                overview = cand[:500]
                break

    # 类型标签
    genres: list[str] = []
    genre_m = re.search(r"类型[：:]\s*</span>\s*<strong[^>]*>(.*?)</strong>", html_text, re.S | re.I)
    if genre_m:
        for part in re.split(r"[/,，、\s]+", _clean_text(genre_m.group(1))):
            val = part.strip()
            if val and val not in genres:
                genres.append(val)

    # 主演列表
    cast: list[str] = []
    cast_m = re.search(r"主演[：:]\s*</span>\s*<strong[^>]*>(.*?)</strong>", html_text, re.S | re.I)
    if not cast_m:
        cast_m = re.search(r"主演[：:]\s*</span>(.*?)</li>", html_text, re.S | re.I)
    if cast_m:
        for part in re.split(r"[/,，、]+", _clean_text(cast_m.group(1))):
            val = part.strip()
            if val and val not in cast:
                cast.append(val)

    return YysubDetail(
        rid=str(rid),
        title=title,
        original_title=original,
        year=year,
        imdb_id=imdb_match.group(1) if imdb_match else "",
        category=category,
        poster=poster,
        overview=overview,
        genres=genres[:6],
        cast=cast[:6],
    )


def parse_resource_list(html_text: str, rid: str) -> YysubResourceList:
    """解析 /resource/list/<rid> 页面：提取剧名、季标签、画质分组与全部可下载条目。"""
    title = ""
    category = ""
    status_text = ""
    h2_match = re.search(r'<div[^>]+class="[^"]*resource-tit[^"]*"[^>]*>.*?<h2[^>]*>(.*?)</h2>', html_text, re.S | re.I)
    if h2_match:
        h2_raw = h2_match.group(1)
        cat_match = re.search(r"<span[^>]*>(.*?)</span>", h2_raw, re.S | re.I)
        if cat_match:
            category = _clean_text(cat_match.group(1))
        h2_text = _clean_text(h2_raw)
        cn_match = re.search(r"《([^》]+)》", h2_text)
        if cn_match:
            title = cn_match.group(1).strip()
            tail = h2_text[cn_match.end():].replace("返回详情介绍页", "").strip()
            status_text = tail
        else:
            title = h2_text.replace("返回详情介绍页", "").strip()
    if not title:
        t_match = re.search(r"<title>(.*?)</title>", html_text, re.S | re.I)
        if t_match:
            title = _clean_text(t_match.group(1)).split(",")[0].strip()

    items: list[YysubItem] = []
    seen_ids: set[str] = set()
    formats_seen: list[str] = []
    seasons_set: set[int] = set()

    # 季切换标签
    tab_match = re.search(r'<div[^>]+class="[^"]*media-tab[^"]*"[^>]*>(.*?)</div>', html_text, re.S | re.I)
    if tab_match:
        for sm in re.finditer(r'season="(\d+)"', tab_match.group(1), re.I):
            seasons_set.add(int(sm.group(1)))

    # 下载列表区域
    box_match = re.search(r'<div[^>]+class="[^"]*media-box[^"]*"[^>]*>(.*)', html_text, re.S | re.I)
    scope = box_match.group(1) if box_match else html_text
    # 截断到后面的 media-control 或 footer，防止误扫评论区
    end_idx = scope.find('<div class="media-control">')
    if end_idx > 0:
        scope = scope[:end_idx]

    for li_match in re.finditer(r"<li([^>]*)>(.*?)</li>", scope, re.S | re.I):
        attrs, inner = li_match.group(1) or "", li_match.group(2)
        fmt_match = re.search(r'\bformat="([^"]+)"', attrs, re.I)
        season_match = re.search(r'\bseason="(\d+)"', attrs, re.I)
        ep_match = re.search(r'\bepisode="(\d+)"', attrs, re.I)
        magnet_match = re.search(r'<a[^>]+class="[^"]*\bd_magnet\b[^"]*"[^>]+data-id="(\d+)"', inner, re.I)
        if not magnet_match:
            magnet_match = re.search(r'<a[^>]+data-id="(\d+)"[^>]+class="[^"]*\bd_magnet\b[^"]*"', inner, re.I)
        ed2k_match = re.search(r'<a[^>]+class="[^"]*\bd_ed2k\b[^"]*"[^>]+data-id="(\d+)"', inner, re.I)
        if not ed2k_match:
            ed2k_match = re.search(r'<a[^>]+data-id="(\d+)"[^>]+class="[^"]*\bd_ed2k\b[^"]*"', inner, re.I)
        if not magnet_match and not ed2k_match:
            continue
        item_id = (magnet_match or ed2k_match).group(1)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        fl_match = re.search(r'<div[^>]+class="[^"]*\bfl\b[^"]*"[^>]*>(.*?)</div>', inner, re.S | re.I)
        fl_raw = fl_match.group(1) if fl_match else inner
        size_match = _SIZE_RE.search(_clean_text(fl_raw))
        size = size_match.group(1) if size_match else ""
        # 去掉 <font class="f3">(...)</font> 拿干净文件名
        fl_without_size = re.sub(r'<font[^>]*>.*?</font>', "", fl_raw, flags=re.S | re.I)
        name = _clean_text(fl_without_size)
        if size and name.endswith(f"({size})"):
            name = name[:-len(f"({size})")].strip()
        if not name:
            continue

        fmt = fmt_match.group(1).strip() if fmt_match else "其他"
        season = int(season_match.group(1)) if season_match else None
        episode = int(ep_match.group(1)) if ep_match else None
        if season is not None:
            seasons_set.add(season)
        if fmt not in formats_seen:
            formats_seen.append(fmt)

        items.append(YysubItem(
            item_id=item_id,
            format=fmt,
            season=season,
            episode=episode,
            name=name,
            size=size,
            has_magnet=bool(magnet_match),
            has_ed2k=bool(ed2k_match),
        ))

    restricted = (not items) and (
        "resource_view_tips" in html_text
        or "等级不够" in html_text
        or "貌似本片无资源" in html_text
    )
    return YysubResourceList(
        rid=str(rid),
        title=title,
        category=category,
        status_text=status_text,
        restricted=restricted,
        seasons=sorted(seasons_set, reverse=True),
        formats=formats_seen,
        items=items,
    )


def select_preferred_items(
    items: list[YysubItem],
    preferred_formats: list[str] | tuple[str, ...] | None = None,
    *,
    season: int | None = None,
) -> list[YysubItem]:
    """按清晰度优先级为每一集选出最合适的一条资源，避免多画质混推导致选集冲突。

    - 若配置了 ``preferred_formats``，仅从中选择并按列表先后作为优先级；
    - 同一季同一集存在多个候选（如内嵌中文字幕版与纯英文原版）时，优先内嵌/中文字幕版，其次按 item_id 较新者。
    """
    filtered = [it for it in items if season is None or it.season == season]
    if not filtered:
        return []
    pref = [fmt.strip().upper() for fmt in (preferred_formats or ()) if fmt and fmt.strip()]
    if pref:
        allowed = set(pref)
        filtered = [it for it in filtered if it.format.upper() in allowed]
        if not filtered:
            return []

    def rank(item: YysubItem) -> tuple[int, int, int]:
        fmt_upper = item.format.upper()
        fmt_rank = pref.index(fmt_upper) if fmt_upper in pref else len(pref)
        sub_rank = 0 if _CHINESE_SUB_RE.search(item.name) else 1
        num_id = int(item.item_id) if item.item_id.isdecimal() else 0
        return (fmt_rank, sub_rank, -num_id)

    best_by_slot: dict[tuple[int | None, int | None, str], YysubItem] = {}
    for item in filtered:
        # 有季集号时按 (season, episode) 归并；电影或无集号时按 item_id 各自保留（电影取最高优先级一条）
        if item.episode is not None:
            key = (item.season, item.episode, "ep")
        else:
            key = (item.season, None, "single")
        prev = best_by_slot.get(key)
        if prev is None or rank(item) < rank(prev):
            best_by_slot[key] = item

    return sorted(
        best_by_slot.values(),
        key=lambda it: (it.season or 0, it.episode or 0, int(it.item_id) if it.item_id.isdecimal() else 0),
    )


def _norm_title(value: str) -> str:
    return re.sub(r"[\s·•:：\-—_.,!！?？'\"()（）《》\[\]【】]+", "", (value or "").lower())


def match_search_candidate(
    candidates: list[YysubSummary],
    *,
    title: str,
    original_title: str = "",
    year: int | None = None,
) -> list[YysubSummary]:
    """对搜索结果按片名与年份排序，返回最可能匹配的候选列表。"""
    targets = {_norm_title(t) for t in (title, original_title) if _norm_title(t)}
    scored: list[tuple[int, YysubSummary]] = []
    for item in candidates:
        names = {_norm_title(n) for n in (item.title, item.original_title) if _norm_title(n)}
        score = 0
        if targets & names:
            score += 100
        elif any(t in n or n in t for t in targets for n in names):
            score += 50
        else:
            continue
        if year is not None and item.year is not None:
            diff = abs(item.year - year)
            if diff == 0:
                score += 40
            elif diff == 1:
                score += 15
            else:
                score -= 50
        scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], -(pair[1].updated_at or 0)))
    return [item for score, item in scored if score >= 50]


# --------------------------------------------------------------------------- #
# HTTP 客户端
# --------------------------------------------------------------------------- #
_DIRECT_CLIENT_LOCK = threading.Lock()
_DIRECT_CLIENT: Any = None


def _direct_http_client() -> Any | None:
    """进程级直连 Keep-Alive 连接池（trust_env=False 严格隔离容器环境代理，自动 gzip 解压）。"""
    global _DIRECT_CLIENT
    with _DIRECT_CLIENT_LOCK:
        if _DIRECT_CLIENT is not None:
            return _DIRECT_CLIENT
        try:
            import httpx2
            _DIRECT_CLIENT = httpx2.Client(
                trust_env=False,
                follow_redirects=True,
                limits=httpx2.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=60.0),
            )
            return _DIRECT_CLIENT
        except Exception:  # noqa: BLE001 - 无 httpx2 时自动回退标准库 urllib
            return None


def _decode_compressed(raw: bytes, encoding: str | None) -> bytes:
    enc = (encoding or "").lower().strip()
    if not raw or not enc:
        return raw
    if "gzip" in enc:
        try:
            return gzip.decompress(raw)
        except Exception:  # noqa: BLE001
            return raw
    if "deflate" in enc:
        try:
            return zlib.decompress(raw)
        except Exception:  # noqa: BLE001
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except Exception:  # noqa: BLE001
                return raw
    return raw


class YysubClient:
    """同步 HTTP 客户端（在异步上下文里经 asyncio.to_thread 调用）。"""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        cookie: str | None = None,
        use_proxy: bool = False,
        timeout: float = TIMEOUT,
    ) -> None:
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.cookie = (cookie or "").strip()
        self.use_proxy = bool(use_proxy)
        self.timeout = float(timeout)
        self._uid: str | None = parse_uid_from_cookie(self.cookie)

    def _proxy_url(self) -> str | None:
        if not self.use_proxy:
            return None
        from . import runtime, secret_store
        section = runtime.get("proxy")
        if not isinstance(section, dict) or not section.get("url"):
            return None
        return proxy.with_password(str(section["url"]), secret_store.get("proxy_password"))

    def _headers(self, extra: dict[str, str] | None = None, *, with_cookie: bool = True) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Referer": f"{self.base_url}/",
        }
        if with_cookie and self.cookie:
            headers["Cookie"] = self.cookie
        if extra:
            headers.update(extra)
        return headers

    def _get_text(self, path: str, *, extra_headers: dict[str, str] | None = None, with_cookie: bool = True) -> str:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        headers = self._headers(extra_headers, with_cookie=with_cookie)
        via = self._proxy_url()
        status = 0
        body_bytes = b""
        try:
            http_client = proxy.http_client(via) if via else (None if self.use_proxy else _direct_http_client())
            if http_client is not None:
                with http_client.stream("GET", url, headers=headers, timeout=self.timeout, follow_redirects=True) as resp:
                    status = resp.status_code
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        chunks += chunk
                        if len(chunks) > MAX_BYTES:
                            raise YysubError(f"页面体积超过 {MAX_BYTES} 字节限制")
                    body_bytes = bytes(chunks)
            else:
                req = urllib.request.Request(url, headers=headers)
                opener = urllib.request.urlopen if self.use_proxy else urllib.request.build_opener(
                    urllib.request.ProxyHandler({})
                ).open
                with opener(req, timeout=self.timeout) as resp:
                    status = getattr(resp, "status", 200)
                    chunks = bytearray()
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        chunks += chunk
                        if len(chunks) > MAX_BYTES:
                            raise YysubError(f"页面体积超过 {MAX_BYTES} 字节限制")
                    content_encoding = resp.headers.get("Content-Encoding") if hasattr(resp, "headers") else None
                    body_bytes = _decode_compressed(bytes(chunks), content_encoding)
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                body_bytes = _decode_compressed(exc.read(65536), exc.headers.get("Content-Encoding") if exc.headers else None)
            except Exception:  # noqa: BLE001
                body_bytes = b""
        except YysubError:
            raise
        except Exception as exc:
            msg = str(exc)
            lowered = msg.lower()
            if isinstance(exc, TimeoutError) or "timed out" in lowered or "timeout" in lowered:
                if not via:
                    hint = "请在「设置 → 渠道 → YYSUB」开启「使用代理」，并在「高级与系统」填写代理地址"
                    raise YysubError(f"连接 YYSUB 超时（当前未走代理），{hint}") from exc
                raise YysubError("通过代理连接 YYSUB 超时，请稍后重试或检查代理线路") from exc
            raise YysubError(f"请求 YYSUB 失败：{msg}") from exc

        text = body_bytes.decode("utf-8", errors="replace")
        if _is_cf_challenge(status, text):
            raise YysubBlockedError(f"YYSUB 触发 Cloudflare 安全验证（HTTP {status}），请稍后重试或检查网络/代理")
        if status >= 400:
            raise YysubError(f"YYSUB 返回 HTTP {status}")
        return text

    def probe_auth(self) -> dict[str, Any]:
        """校验当前 Cookie 登录态并返回账号信息。"""
        if not self.cookie:
            raise YysubAuthError("尚未配置 YYSUB Cookie")
        raw = self._get_text(
            "/user/login/getCurUserTopInfo",
            extra_headers={"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest"},
        )
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise YysubAuthError("无法解析 YYSUB 登录态响应，请检查 Cookie 是否完整（需含 PHPSESSID 与 GINFO/GKEY）") from exc
        if not isinstance(payload, dict) or payload.get("status") != 1:
            raise YysubAuthError("YYSUB Cookie 已失效或未登录，请重新抓取并保存")
        userinfo = (payload.get("data") or {}).get("userinfo") or {}
        uid = str(userinfo.get("uid") or self._uid or "").strip()
        if not uid or uid == "0":
            raise YysubAuthError("YYSUB Cookie 未包含有效登录会话，请确认已开启 HttpOnly 抓取 PHPSESSID 与 GKEY")
        self._uid = uid
        group = str(userinfo.get("main_group_name") or userinfo.get("common_group_name") or userinfo.get("group_name") or "").strip()
        return {
            "ok": True,
            "uid": uid,
            "nickname": str(userinfo.get("nickname") or "").strip(),
            "group_name": group,
        }

    def ensure_uid(self) -> str:
        if self._uid:
            return self._uid
        info = self.probe_auth()
        return info["uid"]

    def fetch_home(self) -> list[YysubSummary]:
        return parse_home_updates(self._get_text("/", with_cookie=False))

    def fetch_schedule_today(self) -> list[YysubSummary]:
        return parse_schedule_today(self._get_text("/tv/schedule", with_cookie=False))

    def search(self, keyword: str) -> list[YysubSummary]:
        q = (keyword or "").strip()
        if not q:
            return []
        encoded = urllib.parse.quote(q)
        html_text = self._get_text(f"/search/index?keyword={encoded}&type=resource", with_cookie=False)
        return parse_search_results(html_text)

    def fetch_detail(self, rid: str) -> YysubDetail:
        clean = extract_rid(rid)
        if not clean:
            raise ValueError("无效的 YYSUB 资源编号")
        return parse_resource_detail(self._get_text(f"/resource/{clean}", with_cookie=False), clean)

    def fetch_list(self, rid: str) -> YysubResourceList:
        clean = extract_rid(rid)
        if not clean:
            raise ValueError("无效的 YYSUB 资源编号")
        if not self.cookie:
            raise YysubAuthError("尚未配置 YYSUB Cookie，无法读取下载列表")
        html_text = self._get_text(f"/resource/list/{clean}", with_cookie=True)
        parsed = parse_resource_list(html_text, clean)
        if parsed.restricted:
            # 区分真正无资源 vs Cookie 失效：再探活一次确认
            self.probe_auth()
        return parsed

    def fetch_link(self, item_id: str, *, way: int = LINK_WAY_MAGNET, rid: str | None = None) -> str:
        """调 /apinew/resource_link 换取真实磁力（way=2）或电驴（way=1）链接。"""
        if not self.cookie:
            raise YysubAuthError("尚未配置 YYSUB Cookie")
        uid = self.ensure_uid()
        referer = f"{self.base_url}/resource/list/{rid}" if rid else f"{self.base_url}/"
        raw = self._get_text(
            f"/apinew/resource_link?itemid={urllib.parse.quote(str(item_id))}&way={int(way)}",
            extra_headers={
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
                "client": "7",
                "uid": uid,
                "Referer": referer,
            },
            with_cookie=True,
        )
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise YysubError("获取下载链接响应格式无效") from exc
        if not isinstance(payload, dict) or payload.get("status") != 1 or not payload.get("data"):
            info = str((payload or {}).get("info") or "获取链接失败")
            if any(token in info for token in ("登录", "权限", "等级")):
                raise YysubAuthError(f"YYSUB 拒绝获取链接：{info}")
            raise YysubError(f"YYSUB 获取链接失败：{info}")
        return str(payload["data"]).strip()

    def resolve_subscription_rid(
        self,
        *,
        title: str,
        original_title: str = "",
        year: int | None = None,
        imdb_id: str = "",
    ) -> str | None:
        """按剧名/英文名在 YYSUB 站内搜索，并用详情页 IMDb ID 或年份校对，返回唯一可信 rid。"""
        queries = [q for q in (title, original_title) if (q or "").strip()]
        candidates: dict[str, YysubSummary] = {}
        for q in queries:
            for item in self.search(q):
                candidates.setdefault(item.rid, item)
            if candidates:
                break
        ranked = match_search_candidate(
            list(candidates.values()),
            title=title,
            original_title=original_title,
            year=year,
        )
        if not ranked:
            return None
        # 若只有唯一高度匹配且未要求 IMDb 强校对，或逐个看前 3 个详情页确认 IMDb / 年份
        for cand in ranked[:3]:
            if imdb_id:
                detail = self.fetch_detail(cand.rid)
                if detail.imdb_id and detail.imdb_id.lower() == imdb_id.lower():
                    return cand.rid
                if year is not None and detail.year is not None and abs(detail.year - year) > 1:
                    continue
            if year is not None and cand.year is not None and abs(cand.year - year) <= 1:
                return cand.rid
        return ranked[0].rid if len(ranked) == 1 else None
