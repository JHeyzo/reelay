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

        poster = ""
        pic_m = re.search(
            r'class="[^"]*module-item-pic[^"]*"[^>]*>.*?<img[^>]+(?:data-src|src)=["\']([^"\']+)["\']',
            html_text[:8000],
            re.S | re.I,
        )
        if pic_m:
            poster = html.unescape(pic_m.group(1)).strip()
            if poster.startswith("/"):
                poster = urllib.parse.urljoin(base_url.rstrip("/") + "/", poster.lstrip("/"))

        overview = ""
        ov_m = re.search(
            r'class="[^"]*(?:video-info-content|vod_content)[^"]*"[^>]*>(.*?)</div>',
            html_text,
            re.S | re.I,
        )
        if ov_m:
            ov_clean = re.sub(r"<a[^>]*>.*?</a>", "", ov_m.group(1), flags=re.S | re.I)
            overview = _strip_html(ov_clean)[:500]

        genres: list[str] = []
        aux_m = re.search(r'class="[^"]*video-info-aux[^"]*"[^>]*>(.*?)</div>\s*</div>', html_text[:8000], re.S | re.I)
        if aux_m:
            for g in re.findall(r"<a[^>]*>([^<]+)</a>", aux_m.group(1), re.I):
                val = _strip_html(g)
                if val and not val.isdigit() and val not in ("Movie", "TV") and val not in genres:
                    genres.append(val)

        cast: list[str] = []
        raw_cast = fields.get("主演") or ""
        if raw_cast:
            for name in re.split(r"[/,，、]+", raw_cast):
                n = name.strip()
                if n and n not in cast:
                    cast.append(n)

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
            extra={
                **({"poster": poster} if poster else {}),
                **({"overview": overview} if overview else {}),
                **({"genres": genres[:6]} if genres else {}),
                **({"cast": cast[:6]} if cast else {}),
            },
        )

    def parse_search(self, html_text: str, base_url: str) -> list[dict]:
        """解析 BT影视 ``/search/<keyword>`` 搜索结果页，返回统一作品摘要列表。"""
        if not html_text:
            return []
        root = base_url.rstrip("/")
        items: list[dict] = []
        seen: set[str] = set()
        parts = html_text.split('class="module-item"')
        for chunk in parts[1:]:
            link_m = re.search(
                r'href=["\'](/detail/(\d+)\.html)["\'](?:[^>]*title=["\']([^"\']*)["\'])?',
                chunk[:2500],
                re.I,
            )
            if not link_m:
                continue
            rel_path, work_id, attr_title = link_m.groups()
            if work_id in seen:
                continue
            seen.add(work_id)

            name_m = re.search(r'class="[^"]*video-name[^"]*"[^>]*>.*?<a[^>]*>(.*?)</a>', chunk[:3000], re.S | re.I)
            title = _strip_html(name_m.group(1)) if name_m else html.unescape(attr_title or "").strip()
            if not title:
                continue

            img_m = re.search(r'<img[^>]+(?:data-src|src)=["\']([^"\']+)["\']', chunk[:2500], re.I)
            poster = html.unescape(img_m.group(1)).strip() if img_m else ""
            if poster.startswith("/"):
                poster = urllib.parse.urljoin(root + "/", poster.lstrip("/"))

            cls_m = re.search(r'class="[^"]*video-class[^"]*"[^>]*>(.*?)</span>', chunk[:2500], re.S | re.I)
            category = _strip_html(cls_m.group(1)) if cls_m else ""

            text_m = re.search(r'class="[^"]*video-text[^"]*"[^>]*>(.*?)</div>', chunk[:3500], re.S | re.I)
            overview = _strip_html(text_m.group(1)) if text_m else ""

            yr_m = re.search(r"\b((?:19|20)\d{2})\b", chunk[:2500])
            year = int(yr_m.group(1)) if yr_m else None
            is_tv_hint = bool(re.search(r"第[一二三四五六七八九十\d]+季|全\d+集|更新至", title + " " + category))
            items.append({
                "source": self.site_id,
                "id": work_id,
                "title": title,
                "original_title": "",
                "year": year,
                "media_type": "tv" if is_tv_hint else "movie",
                "category": category,
                "poster": poster,
                "subtitle": category,
                "overview": overview[:260],
                "detail_url": urllib.parse.urljoin(root + "/", rel_path.lstrip("/")),
            })
        return items

    def parse_work_downloads(self, html_text: str, work_id: str, base_url: str) -> dict:
        """解析 BT影视 ``/detail/<work_id>.html`` 作品页，提取所有可勾选种子条目。"""
        root = base_url.rstrip("/")
        if not html_text:
            return {
                "source": self.site_id,
                "id": work_id,
                "title": f"BT影视 #{work_id}",
                "original_title": "",
                "year": None,
                "media_type": "movie",
                "status_text": "",
                "seasons": [],
                "resolutions": [],
                "items": [],
            }

        title = ""
        h1_page = _PAGE_TITLE_H1_RE.search(html_text)
        if h1_page:
            title = _strip_html(h1_page.group(1))
        if not title:
            for m in _ALL_H1_RE.finditer(html_text):
                cand = _strip_html(m.group(1))
                if cand and cand != "BT影视":
                    title = cand
                    break

        original_title = ""
        h2_sub = _SUBTITLE_H2_RE.search(html_text)
        if h2_sub:
            original_title = _strip_html(h2_sub.group(1))

        media_type = "movie"
        tag_m = _TAG_ICON_RE.search(html_text)
        if tag_m:
            tag_text = _strip_html(tag_m.group(1)).lower()
            if "tv" in tag_text or "电视" in tag_text or "剧" in tag_text:
                media_type = "tv"
            elif "movie" in tag_text or "电影" in tag_text:
                media_type = "movie"

        year: int | None = None
        yr_m = _TAG_YEAR_RE.search(html_text)
        if yr_m:
            year = int(yr_m.group(1))

        res_rank = {"2160p": 4, "1080p": 3, "720p": 2}
        raw_items: list[dict] = []
        seen_ids: set[str] = set()
        parts = html_text.split('class="module-row-info"')
        for chunk in parts[1:]:
            link_m = _TDOWN_LINK_RE.search(chunk[:2500])
            if not link_m:
                continue
            rel_path, tid, inner = link_m.groups()
            if tid in seen_ids:
                continue
            seen_ids.add(tid)

            h4_m = re.search(r"<h4[^>]*>(.*?)</h4>", inner, re.S | re.I)
            h4_raw = h4_m.group(1) if h4_m else inner
            has_watermark = bool(re.search(r'class=["\']wk["\']|\[水印\]', h4_raw, re.I))

            size_matches = re.findall(r"\[([0-9.]+\s*(?:GB|MB|TB|G|M))\]", h4_raw, re.I)
            size_text = size_matches[-1].strip() if size_matches else ""

            clean_h4 = re.sub(r"<span[^>]*>.*?</span>", " ", h4_raw, flags=re.S | re.I)
            name = _strip_torrent_suffix(_strip_html(clean_h4))
            if not name:
                attr = _TITLE_ATTR_RE.search(link_m.group(0))
                name = _strip_torrent_suffix(html.unescape(attr.group(1)).strip()) if attr else f"种子 #{tid}"

            parsed = parse_rules.regex_fields(f"{title}\n{name}")
            if year is None and parsed.get("year"):
                year = parsed["year"]
            res = resolution_name(name) or parsed.get("resolution") or "其他"
            season = parsed.get("season") if media_type != "movie" else None
            eps = list(parsed.get("episodes") or []) if media_type != "movie" else []
            if season is not None or eps:
                media_type = "tv"
            ep_num = eps[0] if len(eps) == 1 else None
            raw_items.append({
                "item_id": tid,
                "name": name,
                "resolution": res,
                "raw_format": res,
                "season": season,
                "episode": ep_num,
                "episodes": eps,
                "size": size_text,
                "has_magnet": True,
                "has_ed2k": False,
                "has_watermark": has_watermark,
                "detail_url": urllib.parse.urljoin(root + "/", rel_path.lstrip("/")),
            })

        # 无水印优先 → 清晰度从高到低 → 季/集升序
        raw_items.sort(
            key=lambda it: (
                1 if it["has_watermark"] else 0,
                -res_rank.get(it["resolution"], 1),
                it["season"] if it["season"] is not None else 999,
                it["episode"] if it["episode"] is not None else 9999,
            )
        )
        seasons = sorted({it["season"] for it in raw_items if it["season"] is not None}, reverse=True)
        resolutions = sorted(
            {it["resolution"] for it in raw_items if it["resolution"]},
            key=lambda r: (-res_rank.get(r, 0), r),
        )
        return {
            "source": self.site_id,
            "id": work_id,
            "title": title or f"BT影视 #{work_id}",
            "original_title": original_title,
            "year": year,
            "media_type": media_type,
            "status_text": f"共 {len(raw_items)} 个种子版本" if raw_items else "暂无可用种子",
            "seasons": seasons,
            "resolutions": resolutions,
            "items": raw_items,
        }
