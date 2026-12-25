"""通用资源站 YAML 模板引擎（无需改源码，放进 data/sites/*.yaml 即可接入任意 RSS / HTML 资源站）。

- 数据目录（Docker 为 ``/app/data/sites/*.yaml``）独立于仓库代码与镜像，拉取新版本永不覆盖；
- 支持 ``mode: rss``（RSS 2.0 / Atom / Torznab / Jackett / Prowlarr）与 ``mode: html``（静态网页正则规则）；
- 示例模板见仓库根目录 ``sites/custom_site.yaml.example`` 与 ``sites/rss_site.yaml.example``，
  可直接交给 AI 按目标站点页面结构自动生成 YAML。
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from ....core import parse_rules
from ....core.media import resolution_name
from .base import HtmlFetcher, SiteAdapter
from .models_ref import FeedEntry, ResolvedItem

log = logging.getLogger("reelay.plugin.web_sources.yaml")

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DEFAULT_MAGNET_RE = re.compile(r"""magnet:\?xt=urn:btih:[A-Za-z0-9]{32,40}[^\s"'<>]*""", re.I)
_DEFAULT_ED2K_RE = re.compile(r"""ed2k://\|file\|[^\s"'<>]+""", re.I)
_YEAR_FALLBACK_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_SIZE_FALLBACK_RE = re.compile(r"\b(\d+(?:\.\d+)?\s*(?:TB|GB|MB|GiB|MiB))\b", re.I)


def _strip_html(raw: str) -> str:
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", raw or ""))).strip()


def _compile_optional(pattern: Any, *, field_name: str) -> re.Pattern[str] | None:
    if not pattern:
        return None
    if not isinstance(pattern, str):
        raise ValueError(f"{field_name} 必须是正则表达式字符串")
    try:
        return re.compile(pattern, re.S | re.I)
    except re.error as exc:
        raise ValueError(f"{field_name} 正则表达式无效：{exc}") from exc


def _first_match(pattern: re.Pattern[str] | None, text: str) -> str:
    if pattern is None or not text:
        return ""
    m = pattern.search(text)
    if not m:
        return ""
    if m.lastindex and m.lastindex >= 1:
        return _strip_html(m.group(1) or "")
    return _strip_html(m.group(0) or "")


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _child_text(node: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in node:
        if _local_tag(child.tag) in wanted and child.text:
            val = child.text.strip()
            if val:
                return val
    return ""


def _entry_id_from(raw_id: str, detail_url: str, title: str) -> str:
    candidate = (raw_id or "").strip()
    if candidate and len(candidate) <= 64 and not candidate.startswith("http"):
        return candidate
    if candidate:
        m = re.search(r"(\d{4,})", candidate)
        if m:
            return m.group(1)
    if detail_url:
        m = re.search(r"(\d{4,})", detail_url)
        if m:
            return m.group(1)
    basis = detail_url or candidate or title
    return hashlib.sha1(basis.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _extract_links(
    text: str,
    *,
    magnet_re: re.Pattern[str] | None,
    ed2k_re: re.Pattern[str] | None,
    infohash_re: re.Pattern[str] | None,
) -> tuple[str, str]:
    blob = html.unescape(text or "")
    magnet = ""
    ed2k = ""
    m_mag = (magnet_re or _DEFAULT_MAGNET_RE).search(blob)
    if m_mag:
        magnet = (m_mag.group(1) if (m_mag.lastindex and m_mag.lastindex >= 1) else m_mag.group(0)).strip()
    elif infohash_re is not None:
        m_hash = infohash_re.search(blob)
        if m_hash:
            h = (m_hash.group(1) if (m_hash.lastindex and m_hash.lastindex >= 1) else m_hash.group(0)).strip()
            if re.fullmatch(r"[0-9a-fA-F]{40}|[A-Za-z2-7]{32}", h):
                magnet = f"magnet:?xt=urn:btih:{h.lower()}"
    m_ed2k = (ed2k_re or _DEFAULT_ED2K_RE).search(blob)
    if m_ed2k:
        ed2k = (m_ed2k.group(1) if (m_ed2k.lastindex and m_ed2k.lastindex >= 1) else m_ed2k.group(0)).strip()
    return magnet, ed2k


class YamlSiteAdapter(SiteAdapter):
    """由用户 YAML 模板驱动的通用网页 / RSS 资源站适配器。"""

    is_custom_yaml: bool = True

    def __init__(self, spec: dict[str, Any], *, source_file: str = "") -> None:
        site_id = str(spec.get("id") or "").strip().lower()
        if not _SITE_ID_RE.match(site_id):
            raise ValueError("id 必须由小写字母、数字、下划线或连字符组成（长度 1~49）")

        mode = str(spec.get("mode") or "html").strip().lower()
        if mode not in ("rss", "html"):
            raise ValueError(f"站点 {site_id} 的 mode 必须是 rss 或 html")

        base_url = str(spec.get("base_url") or "").strip().rstrip("/")
        if not re.match(r"^https?://[^/\s]+", base_url, re.I):
            raise ValueError(f"站点 {site_id} 的 base_url 必须是有效的 http(s):// 地址")

        listing = spec.get("listing")
        if not isinstance(listing, dict):
            raise ValueError(f"站点 {site_id} 缺少 listing 配置块")
        listing_path = str(listing.get("path") or listing.get("url") or "").strip()
        if not listing_path:
            raise ValueError(f"站点 {site_id} 缺少 listing.path 或 listing.url")

        self.site_id = site_id
        self.label = str(spec.get("label") or site_id).strip()
        self.description = str(spec.get("description") or f"自定义 YAML 模板（{mode.upper()}）").strip()
        self.default_base_url = base_url
        self.listing_path = listing_path
        self.mode = mode
        self.source_file = source_file
        self.default_enabled = bool(spec.get("default_enabled", True))

        raw_types = spec.get("default_media_types") or ["movie", "tv"]
        if isinstance(raw_types, list):
            self.default_media_types = [t for t in raw_types if t in ("movie", "tv")] or ["movie", "tv"]
        else:
            self.default_media_types = ["movie", "tv"]

        raw_headers = spec.get("headers")
        self.custom_headers: dict[str, str] = (
            {str(k): str(v) for k, v in raw_headers.items() if k and v is not None}
            if isinstance(raw_headers, dict)
            else {}
        )
        self.cookie_env = str(spec.get("cookie_env") or "").strip()

        # 列表规则
        self.item_split = str(listing.get("item_split") or "")
        self.link_re = _compile_optional(listing.get("link_pattern"), field_name="listing.link_pattern")
        if mode == "html" and self.link_re is None:
            raise ValueError(f"HTML 站点 {site_id} 必须配置 listing.link_pattern")
        self.listing_size_re = _compile_optional(listing.get("size_pattern"), field_name="listing.size_pattern")
        self.listing_time_re = _compile_optional(listing.get("time_pattern"), field_name="listing.time_pattern")
        self.watermark_re = _compile_optional(listing.get("watermark_pattern"), field_name="listing.watermark_pattern")
        self.magnet_in_feed = bool(listing.get("magnet_in_feed", True))

        # 详情页规则
        detail = spec.get("detail") if isinstance(spec.get("detail"), dict) else {}
        self.has_detail_rules = bool(detail)
        self.magnet_re = _compile_optional(detail.get("magnet_pattern"), field_name="detail.magnet_pattern")
        self.ed2k_re = _compile_optional(detail.get("ed2k_pattern"), field_name="detail.ed2k_pattern")
        self.infohash_re = _compile_optional(detail.get("infohash_pattern"), field_name="detail.infohash_pattern")
        self.title_re = _compile_optional(detail.get("title_pattern"), field_name="detail.title_pattern")
        self.release_title_re = _compile_optional(
            detail.get("release_title_pattern"),
            field_name="detail.release_title_pattern",
        )
        self.year_re = _compile_optional(detail.get("year_pattern"), field_name="detail.year_pattern")
        self.detail_size_re = _compile_optional(detail.get("size_pattern"), field_name="detail.size_pattern")
        self.movie_hint_re = _compile_optional(
            detail.get("media_type_movie_pattern"),
            field_name="detail.media_type_movie_pattern",
        )
        self.tv_hint_re = _compile_optional(
            detail.get("media_type_tv_pattern"),
            field_name="detail.media_type_tv_pattern",
        )
        self.clean_hint_re = _compile_optional(
            detail.get("clean_edition_pattern"),
            field_name="detail.clean_edition_pattern",
        )

    def build_headers(self) -> dict[str, str]:
        headers = dict(self.custom_headers)
        if self.cookie_env:
            cookie_val = os.environ.get(self.cookie_env, "").strip()
            if cookie_val:
                headers["Cookie"] = cookie_val
        return headers

    def fetch_listing(self, base_url: str, fetch_html: HtmlFetcher) -> list[FeedEntry]:
        if re.match(r"^https?://", self.listing_path, re.I):
            url = self.listing_path
        else:
            url = base_url.rstrip("/") + "/" + self.listing_path.lstrip("/")
        return self.parse_listing(fetch_html(url), base_url)

    def parse_listing(self, html_text: str, base_url: str) -> list[FeedEntry]:
        if not html_text:
            return []
        if self.mode == "rss":
            return self._parse_rss_listing(html_text, base_url)
        return self._parse_html_listing(html_text, base_url)

    def _parse_rss_listing(self, xml_text: str, base_url: str) -> list[FeedEntry]:
        try:
            root = ET.fromstring(xml_text.strip())
        except ET.ParseError as exc:
            raise ValueError(f"RSS/Atom XML 解析失败：{exc}") from exc

        nodes = [el for el in root.iter() if _local_tag(el.tag) in ("item", "entry")]
        entries: list[FeedEntry] = []
        seen: set[str] = set()
        for node in nodes:
            raw_title = _strip_html(_child_text(node, "title"))
            if not raw_title:
                continue

            link = _child_text(node, "link")
            enclosure_url = ""
            enclosure_len = ""
            for child in node:
                tag = _local_tag(child.tag)
                if tag == "link" and not link:
                    href = (child.attrib.get("href") or "").strip()
                    if href:
                        link = href
                elif tag == "enclosure":
                    enclosure_url = (child.attrib.get("url") or "").strip()
                    enclosure_len = (child.attrib.get("length") or "").strip()

            guid = _child_text(node, "guid", "id")
            desc = _child_text(node, "description", "summary", "content")
            pub = _child_text(node, "pubdate", "published", "updated")
            detail_url = urllib.parse.urljoin(base_url.rstrip("/") + "/", link) if link else ""
            entry_id = _entry_id_from(guid, detail_url, raw_title)
            if entry_id in seen:
                continue
            seen.add(entry_id)

            blob = "\n".join(p for p in (enclosure_url, link, desc) if p)
            magnet, ed2k = _extract_links(
                blob,
                magnet_re=self.magnet_re,
                ed2k_re=self.ed2k_re,
                infohash_re=self.infohash_re,
            )

            size_text = _first_match(self.listing_size_re, desc)
            if not size_text and enclosure_len.isdigit() and int(enclosure_len) > 0:
                mb = int(enclosure_len) / (1024 * 1024)
                size_text = f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"
            if not size_text:
                m_sz = _SIZE_FALLBACK_RE.search(f"{raw_title} {desc}")
                if m_sz:
                    size_text = m_sz.group(1)

            has_wm = bool(self.watermark_re and self.watermark_re.search(f"{raw_title} {desc}"))
            entries.append(
                FeedEntry(
                    site=self.site_id,
                    entry_id=entry_id,
                    detail_url=detail_url,
                    raw_title=raw_title,
                    size_text=size_text,
                    published_at=pub,
                    has_watermark=has_wm,
                    extra={
                        "magnet": magnet,
                        "ed2k": ed2k,
                        "description": _strip_html(desc)[:400],
                    },
                )
            )
        return entries

    def _parse_html_listing(self, html_text: str, base_url: str) -> list[FeedEntry]:
        assert self.link_re is not None
        root = base_url.rstrip("/")
        chunks = html_text.split(self.item_split)[1:] if self.item_split else [html_text]
        entries: list[FeedEntry] = []
        seen: set[str] = set()

        for chunk in chunks:
            matches = [self.link_re.search(chunk)] if self.item_split else list(self.link_re.finditer(chunk))
            for m in matches:
                if not m:
                    continue
                gd = m.groupdict()
                rel_url = (gd.get("url") or (m.group(1) if m.lastindex and m.lastindex >= 1 else "")).strip()
                if not rel_url:
                    continue
                raw_title = _strip_html(gd.get("title") or (m.group(2) if m.lastindex and m.lastindex >= 2 else ""))
                detail_url = urllib.parse.urljoin(root + "/", rel_url)
                entry_id = _entry_id_from(gd.get("id") or "", detail_url, raw_title)
                if entry_id in seen:
                    continue
                seen.add(entry_id)

                scope = chunk if self.item_split else html_text[max(0, m.start() - 200): m.end() + 600]
                size_text = _first_match(self.listing_size_re, scope)
                pub = _first_match(self.listing_time_re, scope)
                has_wm = bool(self.watermark_re and self.watermark_re.search(scope))
                entries.append(
                    FeedEntry(
                        site=self.site_id,
                        entry_id=entry_id,
                        detail_url=detail_url,
                        raw_title=raw_title,
                        size_text=size_text,
                        published_at=pub,
                        has_watermark=has_wm,
                    )
                )
        return entries

    def resolve_entry(self, entry: FeedEntry, base_url: str, fetch_html: HtmlFetcher) -> ResolvedItem | None:
        # RSS 条目若已自带磁力/电驴，免请求详情页
        if self.mode == "rss" and self.magnet_in_feed:
            pre_mag = str(entry.extra.get("magnet") or "")
            pre_ed2k = str(entry.extra.get("ed2k") or "")
            if pre_mag or pre_ed2k:
                return self._build_resolved_item(
                    entry=entry,
                    detail_text=str(entry.extra.get("description") or ""),
                    magnet=pre_mag,
                    ed2k=pre_ed2k,
                )
        if not entry.detail_url or entry.detail_url.startswith(("magnet:", "ed2k:")):
            magnet, ed2k = _extract_links(
                entry.detail_url,
                magnet_re=self.magnet_re,
                ed2k_re=self.ed2k_re,
                infohash_re=self.infohash_re,
            )
            if not magnet and not ed2k:
                return None
            return self._build_resolved_item(entry=entry, detail_text="", magnet=magnet, ed2k=ed2k)
        return self.parse_detail(fetch_html(entry.detail_url), entry, base_url)

    def parse_detail(self, html_text: str, entry: FeedEntry, base_url: str) -> ResolvedItem | None:
        if not html_text:
            return None
        magnet, ed2k = _extract_links(
            html_text,
            magnet_re=self.magnet_re,
            ed2k_re=self.ed2k_re,
            infohash_re=self.infohash_re,
        )
        if not magnet and not ed2k:
            return None
        return self._build_resolved_item(entry=entry, detail_text=html_text, magnet=magnet, ed2k=ed2k)

    def _build_resolved_item(
        self,
        *,
        entry: FeedEntry,
        detail_text: str,
        magnet: str,
        ed2k: str,
    ) -> ResolvedItem:
        release_title = _first_match(self.release_title_re, detail_text) or entry.raw_title
        show_title = _first_match(self.title_re, detail_text) or release_title
        size_text = _first_match(self.detail_size_re, detail_text) or entry.size_text
        if not size_text:
            m_sz = _SIZE_FALLBACK_RE.search(f"{release_title} {_strip_html(detail_text)[:500]}")
            if m_sz:
                size_text = m_sz.group(1)

        year: int | None = None
        year_raw = _first_match(self.year_re, detail_text)
        if year_raw.isdigit():
            year = int(year_raw)
        else:
            m_yr = _YEAR_FALLBACK_RE.search(f"{release_title} {show_title}")
            if m_yr:
                year = int(m_yr.group(1))

        parsed = parse_rules.regex_fields(f"{show_title}\n{release_title}")
        season = parsed.get("season") if isinstance(parsed.get("season"), int) else None
        episodes = [int(ep) for ep in (parsed.get("episodes") or []) if isinstance(ep, int)]
        resolution = resolution_name(release_title) or (
            str(parsed.get("resolution")) if parsed.get("resolution") else None
        )

        media_type: str | None = None
        probe = f"{release_title} {show_title} {_strip_html(detail_text)[:600]}"
        if season is not None or episodes:
            media_type = "tv"
        elif self.tv_hint_re and self.tv_hint_re.search(probe):
            media_type = "tv"
        elif self.movie_hint_re and self.movie_hint_re.search(probe):
            media_type = "movie"
        elif len(self.default_media_types) == 1:
            media_type = self.default_media_types[0]

        has_wm = entry.has_watermark or bool(self.watermark_re and self.watermark_re.search(probe))
        is_clean = bool(self.clean_hint_re and self.clean_hint_re.search(probe))

        return ResolvedItem(
            site=self.site_id,
            site_label=self.label,
            entry_id=entry.entry_id,
            detail_url=entry.detail_url,
            release_title=release_title,
            show_title=show_title,
            media_type=media_type,
            year=year,
            season=season,
            episodes=list(episodes or []),
            resolution=resolution,
            size_text=size_text,
            magnet=magnet,
            ed2k=ed2k,
            published_at=entry.published_at,
            has_watermark=has_wm,
            is_clean_edition=is_clean,
        )


def load_yaml_adapters(sites_dir: Path | None) -> tuple[dict[str, SiteAdapter], list[dict[str, str]]]:
    """从指定目录加载全部自定义资源站 YAML 模板；单文件出错隔离记录，不影响其余站点。"""
    loaded: dict[str, SiteAdapter] = {}
    errors: list[dict[str, str]] = []
    if sites_dir is None or not sites_dir.is_dir():
        return loaded, errors

    import yaml

    files = sorted(
        p for p in sites_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() in (".yaml", ".yml")
        and not p.name.startswith("_")
        and not p.name.endswith(".example")
    )
    for path in files:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            if raw is None:
                continue
            if not isinstance(raw, dict):
                raise ValueError("顶层必须是 YAML 映射对象")
            adapter = YamlSiteAdapter(raw, source_file=path.name)
            loaded[adapter.site_id] = adapter
        except Exception as exc:  # noqa: BLE001
            log.warning("加载自定义资源站模板失败 (%s): %s", path.name, exc)
            errors.append({"file": path.name, "error": str(exc)})
    return loaded, errors
