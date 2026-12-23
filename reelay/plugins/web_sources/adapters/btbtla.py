"""BT影视（btbtla.com）适配器。

- 列表入口：``/tt/gxlist.html``（按分钟倒序的实时种子更新流，每页约 100 条）
- 详情入口：``/tdown/<id>.html``（静态 HTML，直接包含磁力链接、中文片名、类型、年份、种子片名与体积）
"""
from __future__ import annotations

import html
import re
import urllib.parse

from ....core import parse_rules
from ....core.media import resolution_name
from .base import SiteAdapter
from .models_ref import FeedEntry, ResolvedItem

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_CELL_RE = re.compile(r'<div\s+class="tgxtablecell[^"]*"[^>]*>(.*?)</div>', re.S | re.I)
_TDOWN_LINK_RE = re.compile(
    r'<a[^>]+href=["\'](/tdown/(\d+)\.html)["\'][^>]*>(.*?)</a>',
    re.S | re.I,
)
_TITLE_ATTR_RE = re.compile(r'title=["\']([^"\']+)["\']', re.I)
_SIZE_BADGE_RE = re.compile(r'badge-secondary[^>]*>([^<]+)<', re.I)
_TIME_SMALL_RE = re.compile(r"<small[^>]*>([^<]+)</small>", re.I)

_PAGE_TITLE_H1_RE = re.compile(r'<h1[^>]*class="[^"]*page-title[^"]*"[^>]*>(.*?)</h1>', re.S | re.I)
_ALL_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_SUBTITLE_H2_RE = re.compile(r'<h2[^>]*class="[^"]*video-subtitle[^"]*"[^>]*>(.*?)</h2>', re.S | re.I)
_SUBTITLE_H3_RE = re.compile(r'<h3[^>]*class="[^"]*video-subtitle[^"]*"[^>]*>(.*?)</h3>', re.S | re.I)
_TAG_ICON_RE = re.compile(r'<span[^>]*class="[^"]*video-tag-icon[^"]*"[^>]*>(.*?)</span>', re.S | re.I)
_TAG_YEAR_RE = re.compile(r'<a[^>]*class="[^"]*tag-link[^"]*"[^>]*>\s*((?:19|20)\d{2})\s*</a>', re.I)
_INFO_ITEM_RE = re.compile(
    r'<span[^>]*class="[^"]*video-info-itemtitle[^"]*"[^>]*>(.*?)</span>\s*'
    r'<div[^>]*class="[^"]*video-info-item[^"]*"[^>]*>(.*?)</div>',
    re.S | re.I,
)
_HASH_HEX_RE = re.compile(r"\b([0-9a-fA-F]{40})\b")
_CLEAN_HINT_RE = re.compile(r"纯净版|无水印", re.I)
_WATERMARK_CELL_SAFE_RE = re.compile(r"^(?:无|无水印|纯净|纯净版|-|—|--)$", re.I)


def _strip_html(raw: str) -> str:
    text = html.unescape(_TAG_RE.sub(" ", raw or ""))
    return _WS_RE.sub(" ", text).strip()


def _clean_item_value(raw: str) -> str:
    text = _strip_html(raw)
    return text.lstrip("/ ").strip()


def _strip_torrent_suffix(name: str) -> str:
    return re.sub(r"\s*\.torrent\s*$", "", name or "", flags=re.I).strip()


class BtbtlaAdapter(SiteAdapter):
    site_id = "btbtla"
    label = "BT影视 (btbtla.com)"
    description = "定时拉取 BT影视 实时更新列表并解析磁力链接（免登录、静态页面）。"
    default_base_url = "https://www.btbtla.com"
    listing_path = "/tt/gxlist.html"

    def parse_listing(self, html_text: str, base_url: str) -> list[FeedEntry]:
        if not html_text:
            return []
        root = base_url.rstrip("/")
        entries: list[FeedEntry] = []
        seen: set[str] = set()
        parts = html_text.split('class="tgxtablerow')
        for chunk in parts[1:]:
            link_match = _TDOWN_LINK_RE.search(chunk)
            if not link_match:
                continue
            rel_path, entry_id, inner = link_match.groups()
            if entry_id in seen:
                continue
            seen.add(entry_id)

            # 优先用 <a> 标签内文本，缺失时退回 title 属性
            raw_title = _strip_html(inner)
            if not raw_title:
                attr = _TITLE_ATTR_RE.search(link_match.group(0))
                raw_title = html.unescape(attr.group(1)).strip() if attr else ""
            raw_title = _strip_torrent_suffix(raw_title)

            cells = _CELL_RE.findall(chunk[:4000])
            has_watermark = False
            if len(cells) >= 2:
                wm_text = _strip_html(cells[1])
                if wm_text and not _WATERMARK_CELL_SAFE_RE.match(wm_text):
                    has_watermark = True

            sz_m = _SIZE_BADGE_RE.search(chunk[:4000])
            tm_m = _TIME_SMALL_RE.search(chunk[:4000])
            entries.append(
                FeedEntry(
                    site=self.site_id,
                    entry_id=entry_id,
                    detail_url=urllib.parse.urljoin(root + "/", rel_path.lstrip("/")),
                    raw_title=raw_title,
                    size_text=html.unescape(sz_m.group(1)).strip() if sz_m else "",
                    published_at=html.unescape(tm_m.group(1)).strip() if tm_m else "",
                    has_watermark=has_watermark,
                )
            )
        return entries

    def parse_detail(self, html_text: str, entry: FeedEntry, base_url: str) -> ResolvedItem | None:
        if not html_text:
            return None

        # 1. 提取元数据键值对（种子片名 / Hash / 影片大小 / 种子时间 / 集数 / 上映）
        fields: dict[str, str] = {}
        for raw_key, raw_val in _INFO_ITEM_RE.findall(html_text):
            key = _strip_html(raw_key).rstrip(":： ")
            val = _clean_item_value(raw_val)
            if key and val and key not in fields:
                fields[key] = val

        # 2. 提取磁力链接（优先直接匹配 magnet:?，否则按 Hash 构造）
        magnets = parse_rules.parse_magnet(html_text, [])
        magnet = magnets[0]["url"] if magnets else ""
        if not magnet and fields.get("Hash"):
            hm = _HASH_HEX_RE.search(fields["Hash"])
            if hm:
                magnet = f"magnet:?xt=urn:btih:{hm.group(1).lower()}"
        ed2ks = parse_rules.parse_ed2k(html_text, [])
        ed2k = ed2ks[0]["url"] if ed2ks else ""
        if not magnet and not ed2k:
            return None

        # 3. 提取作品主标题与别名
        show_title = ""
        h1_page = _PAGE_TITLE_H1_RE.search(html_text)
        if h1_page:
            show_title = _strip_html(h1_page.group(1))
        if not show_title:
            for m in _ALL_H1_RE.finditer(html_text):
                cand = _strip_html(m.group(1))
                if cand and cand != "BT影视":
                    show_title = cand
                    break

        aliases = ""
        h2_sub = _SUBTITLE_H2_RE.search(html_text)
        if h2_sub:
            aliases = _strip_html(h2_sub.group(1))

        # 4. 种子完整发布名
        release_title = fields.get("种子片名") or ""
        if not release_title:
            h3_sub = _SUBTITLE_H3_RE.search(html_text)
            if h3_sub:
                release_title = _strip_html(h3_sub.group(1))
        if not release_title:
            release_title = entry.raw_title
        release_title = _strip_torrent_suffix(release_title)

        # 5. 类型判定（Movie / TV）
        media_type: str | None = None
        tag_m = _TAG_ICON_RE.search(html_text)
        if tag_m:
            tag_text = _strip_html(tag_m.group(1)).lower()
            if "movie" in tag_text or "电影" in tag_text:
                media_type = "movie"
            elif "tv" in tag_text or "电视" in tag_text or "剧" in tag_text:
                media_type = "tv"
        if media_type is None and fields.get("集数"):
            media_type = "tv"

        # 6. 年份、清晰度、季集
        year: int | None = None
        yr_m = _TAG_YEAR_RE.search(html_text)
        if yr_m:
            year = int(yr_m.group(1))
        elif fields.get("上映"):
            m_yr = re.search(r"((?:19|20)\d{2})", fields["上映"])
            if m_yr:
                year = int(m_yr.group(1))

        parsed = parse_rules.regex_fields(f"{show_title}\n{release_title}")
        if year is None:
            year = parsed.get("year")
        if media_type is None:
            media_type = parsed.get("media_type")

        season = parsed.get("season") if media_type != "movie" else None
        episodes = list(parsed.get("episodes") or []) if media_type != "movie" else []
        if media_type == "tv" and season is None and episodes:
            season = 1
        resolution = resolution_name(release_title) or parsed.get("resolution") or resolution_name(entry.raw_title)
        size_text = fields.get("影片大小") or entry.size_text or parsed.get("size") or ""
        published_at = fields.get("种子时间") or entry.published_at
        is_clean = bool(_CLEAN_HINT_RE.search(release_title) or _CLEAN_HINT_RE.search(entry.raw_title))

        return ResolvedItem(
            site=self.site_id,
            site_label=self.label,
            entry_id=entry.entry_id,
            detail_url=entry.detail_url,
            release_title=release_title,
            show_title=show_title or (parsed.get("title") or ""),
            aliases=aliases,
            media_type=media_type,
            year=year,
            season=season,
            episodes=episodes,
            resolution=resolution,
            size_text=size_text,
            magnet=magnet,
            ed2k=ed2k,
            published_at=published_at,
            has_watermark=entry.has_watermark,
            is_clean_edition=is_clean,
        )
