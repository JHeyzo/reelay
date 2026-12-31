"""通用资源站 YAML 模板引擎（无需改源码，放进 data/sites/*.yaml 即可接入任意 RSS / HTML / JSON 资源站）。

- 数据目录（Docker 为 ``/app/data/sites/*.yaml``）独立于仓库代码与镜像，拉取新版本永不覆盖；
- 支持 ``mode: rss``（RSS 2.0 / Atom / Torznab / Jackett / Prowlarr）、``mode: html``（静态网页正则规则）与 ``mode: json``（JSON API 字段映射）；
- 支持列表/搜索 ``exclude_pattern`` 过滤、详情页 ``detail.torrent_pattern`` 自动下载 ``.torrent`` 转磁力链接；
- 示例模板见仓库根目录 ``sites/site.yaml.example``，支持按需修改或交给 AI 按目标站点结构生成。
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ....core import parse_rules
from ....core.media import resolution_name
from .base import BytesFetcher, HtmlFetcher, SiteAdapter
from .models_ref import FeedEntry, ResolvedItem

log = logging.getLogger("reelay.plugin.web_sources.yaml")

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DEFAULT_MAGNET_RE = re.compile(r"""magnet:\?xt=urn:btih:[A-Za-z0-9]{32,40}[^\s"'<>]*""", re.I)
_DEFAULT_ED2K_RE = re.compile(r"""ed2k://\|file\|[^\s"'<>]+""", re.I)
_YEAR_FALLBACK_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_SIZE_FALLBACK_RE = re.compile(r"\b(\d+(?:\.\d+)?\s*(?:TB|GB|MB|GiB|MiB))\b", re.I)
_HEX40_RE = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{40})(?![0-9a-fA-F])")
_URL_NUM_ID_RE = re.compile(r"(?:[/?=&_-]|^)(\d{4,})(?:[.?&#/_-]|$)")

MAX_TORRENT_BYTES = 2 * 1024 * 1024  # 单个 .torrent 文件下载体积上限（2 MB）
MAX_TORRENT_LINKS = 10  # 详情页最多尝试下载转换的 .torrent 链接数
_UNSET: Any = object()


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


def _descendant_text(node: ET.Element, *names: str) -> str:
    """在直接子节点之外递归查找嵌套子元素文本（如 ``<torrent><pubDate>...</pubDate></torrent>``）。"""
    wanted = {n.lower() for n in names}
    for child in node.iter():
        if child is node:
            continue
        if _local_tag(child.tag) in wanted and child.text:
            val = child.text.strip()
            if val:
                return val
    return ""


def _extract_url_id(url: str) -> str:
    """从详情页 URL 路径/查询串提取 40 位 hex hash 或真实数字 ID（忽略协议与域名）。"""
    if not url:
        return ""
    parts = urllib.parse.urlsplit(url)
    target = f"{parts.path}?{parts.query}" if parts.query else parts.path
    if not target:
        target = url
    m_hex = _HEX40_RE.search(target)
    if m_hex:
        return m_hex.group(1).lower()
    m_num = _URL_NUM_ID_RE.search(target)
    if m_num:
        return m_num.group(1)
    return ""


def _entry_id_from(raw_id: str, detail_url: str, title: str) -> str:
    candidate = (raw_id or "").strip()
    is_url_candidate = bool(re.match(r"^https?://", candidate, re.I))
    # 短的、非 URL 标识（如数字 ID、短 hash、短 slug）直接使用；含空格的长标题不直接截数字避免误提 1080/2026
    if candidate and len(candidate) <= 64 and not is_url_candidate and not _WS_RE.search(candidate):
        return candidate
    if detail_url:
        uid = _extract_url_id(detail_url)
        if uid:
            return uid
    if is_url_candidate:
        uid = _extract_url_id(candidate)
        if uid:
            return uid
    if candidate:
        m_hex = _HEX40_RE.search(candidate)
        if m_hex:
            return m_hex.group(1).lower()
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


# ---------------------------------------------------------------------------
# 纯标准库极简 bencode 解析：定位顶层 info 字典原始字节切片计算 SHA-1 infoHash
# ---------------------------------------------------------------------------

def _bdecode_next(buf: bytes, pos: int, *, depth: int = 0) -> tuple[Any, int]:
    if depth > 64:
        raise ValueError("bencode 嵌套层级过深")
    if pos >= len(buf):
        raise ValueError("bencode 数据意外截断")
    ch = buf[pos : pos + 1]
    if ch == b"i":
        end = buf.find(b"e", pos + 1)
        if end < 0:
            raise ValueError("bencode 整数缺少结束符")
        return int(buf[pos + 1 : end]), end + 1
    if ch == b"l":
        pos += 1
        items: list[Any] = []
        while pos < len(buf) and buf[pos : pos + 1] != b"e":
            val, pos = _bdecode_next(buf, pos, depth=depth + 1)
            items.append(val)
        if pos >= len(buf):
            raise ValueError("bencode 列表缺少结束符")
        return items, pos + 1
    if ch == b"d":
        pos += 1
        mapping: dict[bytes, Any] = {}
        while pos < len(buf) and buf[pos : pos + 1] != b"e":
            key, pos = _bdecode_next(buf, pos, depth=depth + 1)
            if not isinstance(key, bytes):
                raise ValueError("bencode 字典键必须是字节串")
            val, pos = _bdecode_next(buf, pos, depth=depth + 1)
            mapping[key] = val
        if pos >= len(buf):
            raise ValueError("bencode 字典缺少结束符")
        return mapping, pos + 1
    if b"0" <= ch <= b"9":
        colon = buf.find(b":", pos)
        if colon < 0:
            raise ValueError("bencode 字符串缺少冒号")
        length = int(buf[pos:colon])
        if length < 0 or colon + 1 + length > len(buf):
            raise ValueError("bencode 字符串长度越界")
        start = colon + 1
        return buf[start : start + length], start + length
    raise ValueError(f"无法识别的 bencode 标记：{ch!r}")


def torrent_bytes_to_magnet(data: bytes) -> str:
    """将 ``.torrent`` 二进制内容解析为标准磁力链接（精确对顶层 ``info`` 原始字节切片求 SHA-1）。"""
    if not data or len(data) > MAX_TORRENT_BYTES:
        raise ValueError("种子文件为空或体积超出限制")
    if data[:1] != b"d":
        raise ValueError("不是有效的 .torrent 文件（缺少顶层 bencode 字典）")

    pos = 1
    info_raw: bytes | None = None
    info_dict: dict[bytes, Any] | None = None
    while pos < len(data) and data[pos : pos + 1] != b"e":
        key, pos = _bdecode_next(data, pos, depth=1)
        if not isinstance(key, bytes):
            raise ValueError("bencode 顶层键必须是字节串")
        val_start = pos
        val, val_end = _bdecode_next(data, pos, depth=1)
        pos = val_end
        if key == b"info":
            if not isinstance(val, dict) or data[val_start : val_start + 1] != b"d":
                raise ValueError(".torrent 的 info 字段必须是字典")
            info_raw = data[val_start:val_end]
            info_dict = val
            break

    if info_raw is None or info_dict is None:
        raise ValueError(".torrent 文件缺少 info 字典")

    infohash = hashlib.sha1(info_raw).hexdigest().lower()
    raw_name = info_dict.get(b"name.utf-8") or info_dict.get(b"name")
    if isinstance(raw_name, bytes) and raw_name:
        display_name = raw_name.decode("utf-8", errors="replace").strip()
        if display_name:
            return f"magnet:?xt=urn:btih:{infohash}&dn={urllib.parse.quote(display_name, safe='')}"
    return f"magnet:?xt=urn:btih:{infohash}"


# ---------------------------------------------------------------------------
# JSON 列表/搜索通用字段映射工具
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _JsonMapping:
    items_path: str = ""
    id_field: str = ""
    title_field: str = ""
    url_field: str = ""
    url_template: str = ""
    time_field: str = ""
    size_field: str = ""
    poster_field: str = ""
    overview_field: str = ""


def _parse_json_mapping(section: dict[str, Any], fallback: _JsonMapping | None = None) -> _JsonMapping:
    base = fallback or _JsonMapping()

    def _str(key: str, default: str) -> str:
        if key in section and section[key] is not None:
            return str(section[key]).strip()
        return default

    return _JsonMapping(
        items_path=_str("items_path", base.items_path),
        id_field=_str("id_field", base.id_field),
        title_field=_str("title_field", base.title_field),
        url_field=_str("url_field", base.url_field),
        url_template=_str("url_template", base.url_template),
        time_field=_str("time_field", base.time_field),
        size_field=_str("size_field", base.size_field),
        poster_field=_str("poster_field", base.poster_field),
        overview_field=_str("overview_field", base.overview_field),
    )


def _json_get(obj: Any, path: str) -> Any:
    """按点分路径读取嵌套 JSON 字段（空路径返回原对象，支持数组数字下标）。"""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


def _format_json_time(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return ""
    ts: float | None = None
    if isinstance(val, (int, float)):
        ts = float(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            return ""
        if re.fullmatch(r"\d{9,13}(?:\.\d+)?", s):
            ts = float(s)
        else:
            return _strip_html(s)
    if ts is not None and ts > 0:
        if ts >= 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            return str(val)
    return _strip_html(str(val))


def _format_json_size(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return ""
    if isinstance(val, (int, float)) and val > 0:
        mb = float(val) / (1024 * 1024)
        return f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"
    s = _strip_html(str(val))
    if s.isdigit() and int(s) > 1024:
        mb = int(s) / (1024 * 1024)
        return f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"
    return s


class YamlSiteAdapter(SiteAdapter):
    """由用户 YAML 模板驱动的通用网页 / RSS / JSON 资源站适配器。"""

    is_custom_yaml: bool = True

    def __init__(self, spec: dict[str, Any], *, source_file: str = "") -> None:
        site_id = str(spec.get("id") or "").strip().lower()
        if not _SITE_ID_RE.match(site_id):
            raise ValueError("id 必须由小写字母、数字、下划线或连字符组成（长度 1~49）")

        mode = str(spec.get("mode") or "html").strip().lower()
        if mode not in ("rss", "html", "json"):
            raise ValueError(f"站点 {site_id} 的 mode 必须是 rss、html 或 json")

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
        self.default_poll_enabled = bool(
            spec["default_poll_enabled"] if "default_poll_enabled" in spec else self.default_enabled
        )
        self.default_search_enabled = bool(spec.get("default_search_enabled", True))

        raw_proxy_mode = spec.get("proxy_mode")
        if raw_proxy_mode is None and "use_proxy" in spec and type(spec.get("use_proxy")) is bool:
            raw_proxy_mode = "proxy" if spec["use_proxy"] else "direct"
        proxy_mode = str(raw_proxy_mode or "inherit").strip().lower()
        if proxy_mode not in ("inherit", "proxy", "direct"):
            raise ValueError(f"站点 {site_id} 的 proxy_mode 必须是 inherit、proxy 或 direct")
        self.default_proxy_mode = proxy_mode

        raw_types = spec.get("default_media_types") or ["movie", "tv"]
        if isinstance(raw_types, list):
            self.default_media_types = [t for t in raw_types if t in ("movie", "tv", "anime")] or ["movie", "tv"]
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
        self.listing_json = _parse_json_mapping(listing)
        if mode == "json" and not self.listing_json.title_field:
            raise ValueError(f"JSON 站点 {site_id} 必须配置 listing.title_field")
        self.listing_size_re = _compile_optional(listing.get("size_pattern"), field_name="listing.size_pattern")
        self.listing_time_re = _compile_optional(listing.get("time_pattern"), field_name="listing.time_pattern")
        self.watermark_re = _compile_optional(listing.get("watermark_pattern"), field_name="listing.watermark_pattern")
        self.exclude_re = _compile_optional(listing.get("exclude_pattern"), field_name="listing.exclude_pattern")
        self.magnet_in_feed = bool(listing.get("magnet_in_feed", True))

        # 详情页规则
        detail = spec.get("detail") if isinstance(spec.get("detail"), dict) else {}
        self.has_detail_rules = bool(detail)
        self.magnet_re = _compile_optional(detail.get("magnet_pattern"), field_name="detail.magnet_pattern")
        self.ed2k_re = _compile_optional(detail.get("ed2k_pattern"), field_name="detail.ed2k_pattern")
        self.infohash_re = _compile_optional(detail.get("infohash_pattern"), field_name="detail.infohash_pattern")
        self.torrent_re = _compile_optional(detail.get("torrent_pattern"), field_name="detail.torrent_pattern")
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

        # 可选：站内搜索规则（配置 search.path 后自动接入管理台「聚合搜片 / 换源重搜」，支持 GET 与 POST 表单）
        search = spec.get("search") if isinstance(spec.get("search"), dict) else {}
        self.search_path = str(search.get("path") or search.get("url") or "").strip()
        search_mode = str(search.get("mode") or mode).strip().lower()
        if self.search_path and search_mode not in ("rss", "html", "json"):
            raise ValueError(f"站点 {site_id} 的 search.mode 必须是 rss、html 或 json")
        self.search_mode = search_mode
        search_method = str(search.get("method") or "get").strip().lower()
        if self.search_path and search_method not in ("get", "post"):
            raise ValueError(f"站点 {site_id} 的 search.method 必须是 get 或 post")
        self.search_method = search_method
        raw_post_body = search.get("post_body")
        if raw_post_body is None:
            raw_post_body = search.get("body")
        if raw_post_body is None:
            raw_post_body = search.get("data")
        if raw_post_body is not None and not isinstance(raw_post_body, (dict, str)):
            raise ValueError(f"站点 {site_id} 的 search.post_body 必须是键值对对象或表单字符串")
        self.search_post_body: dict[str, Any] | str | None = raw_post_body
        self.search_item_split = str(search.get("item_split")) if search.get("item_split") is not None else self.item_split
        self.search_link_re = (
            _compile_optional(search.get("link_pattern"), field_name="search.link_pattern")
            if search.get("link_pattern")
            else self.link_re
        )
        if self.search_path and self.search_mode == "html" and self.search_link_re is None:
            raise ValueError(f"HTML 搜索站点 {site_id} 必须配置 search.link_pattern 或 listing.link_pattern")
        self.search_json = _parse_json_mapping(search, self.listing_json if mode == "json" else None)
        if self.search_path and self.search_mode == "json" and not self.search_json.title_field:
            raise ValueError(f"JSON 搜索站点 {site_id} 必须配置 search.title_field 或 listing.title_field")
        self.search_size_re = (
            _compile_optional(search.get("size_pattern"), field_name="search.size_pattern")
            if search.get("size_pattern")
            else self.listing_size_re
        )
        self.search_time_re = (
            _compile_optional(search.get("time_pattern"), field_name="search.time_pattern")
            if search.get("time_pattern")
            else self.listing_time_re
        )
        self.search_watermark_re = (
            _compile_optional(search.get("watermark_pattern"), field_name="search.watermark_pattern")
            if search.get("watermark_pattern")
            else self.watermark_re
        )
        self.search_exclude_re = (
            _compile_optional(search.get("exclude_pattern"), field_name="search.exclude_pattern")
            if "exclude_pattern" in search
            else self.exclude_re
        )
        self.search_poster_re = _compile_optional(search.get("poster_pattern"), field_name="search.poster_pattern")
        self.search_overview_re = _compile_optional(search.get("overview_pattern"), field_name="search.overview_pattern")
        self.search_genres_re = _compile_optional(search.get("genres_pattern"), field_name="search.genres_pattern")
        # 可选：二层作品页规则（如搜索结果进入作品详情页，页内再列出多条子下载页链接，再由 detail 规则提取磁力）
        self.work_url_template = str(search.get("work_url_template") or "").strip()
        self.sub_item_split = str(search.get("sub_item_split") or "")
        self.sub_link_re = _compile_optional(search.get("sub_link_pattern"), field_name="search.sub_link_pattern")
        self.sub_size_re = _compile_optional(search.get("sub_size_pattern"), field_name="search.sub_size_pattern")
        self.sub_watermark_re = _compile_optional(
            search.get("sub_watermark_pattern"),
            field_name="search.sub_watermark_pattern",
        )
        self.work_title_re = _compile_optional(search.get("work_title_pattern"), field_name="search.work_title_pattern")
        self.work_year_re = _compile_optional(search.get("work_year_pattern"), field_name="search.work_year_pattern")
        self._search_entries: dict[str, FeedEntry] = {}
        self._sub_entries: dict[str, FeedEntry] = {}

    @property
    def supports_search(self) -> bool:
        return bool(self.search_path)

    @property
    def has_sub_items(self) -> bool:
        return self.sub_link_re is not None

    def build_search_url(self, base_url: str, query: str) -> str:
        encoded = urllib.parse.quote((query or "").strip())
        path = self.search_path.replace("{query}", encoded) if "{query}" in self.search_path else (
            f"{self.search_path}{'&' if '?' in self.search_path else '?'}q={encoded}"
        )
        if re.match(r"^https?://", path, re.I):
            return path
        return base_url.rstrip("/") + "/" + path.lstrip("/")

    def build_search_request(self, base_url: str, query: str) -> tuple[str, str, str | None]:
        """构造站内搜索请求 ``(method, url, body)``，兼容 GET 与 POST 表单。"""
        clean_q = (query or "").strip()
        if self.search_method != "post":
            return "GET", self.build_search_url(base_url, clean_q), None

        raw_path = self.search_path
        encoded_form = urllib.parse.quote_plus(clean_q)
        body: str | None = None
        if isinstance(self.search_post_body, dict):
            pairs = [
                (str(k), str(v).replace("{query}", clean_q))
                for k, v in self.search_post_body.items()
                if k and v is not None
            ]
            body = urllib.parse.urlencode(pairs)
        elif isinstance(self.search_post_body, str):
            body = self.search_post_body.replace("{query}", encoded_form)
        elif "?" in raw_path:
            # 未单独写 post_body 但 path 带查询参数时，自动把参数部分拆作 POST 表单体
            path_part, qs_part = raw_path.split("?", 1)
            raw_path = path_part
            body = qs_part.replace("{query}", encoded_form)
        else:
            body = urllib.parse.urlencode({"q": clean_q})

        if "{query}" in raw_path:
            raw_path = raw_path.replace("{query}", urllib.parse.quote(clean_q))
        url = raw_path if re.match(r"^https?://", raw_path, re.I) else (
            base_url.rstrip("/") + "/" + raw_path.lstrip("/")
        )
        return "POST", url, body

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
        if self.mode == "json":
            return self._parse_json_listing(html_text, base_url, mapping=self.listing_json)
        return self._parse_html_listing(html_text, base_url)

    def parse_search(self, html_text: str, base_url: str) -> list[dict[str, Any]]:
        """解析站内搜索结果页，返回与聚合搜片完全同构的影视条目列表，并缓存条目上下文供点选拉取下载链。"""
        if not html_text:
            return []
        if self.search_mode == "rss":
            entries = self._parse_rss_listing(
                html_text,
                base_url,
                size_re=self.search_size_re,
                watermark_re=self.search_watermark_re,
                exclude_re=self.search_exclude_re,
            )
        elif self.search_mode == "json":
            entries = self._parse_json_listing(
                html_text,
                base_url,
                mapping=self.search_json,
                watermark_re=self.search_watermark_re,
                exclude_re=self.search_exclude_re,
            )
        else:
            entries = self._parse_html_listing(
                html_text,
                base_url,
                item_split=self.search_item_split,
                link_re=self.search_link_re,
                size_re=self.search_size_re,
                time_re=self.search_time_re,
                watermark_re=self.search_watermark_re,
                exclude_re=self.search_exclude_re,
                poster_re=self.search_poster_re,
                overview_re=self.search_overview_re,
                genres_re=self.search_genres_re,
            )
        if len(self._search_entries) > 256:
            self._search_entries.clear()
        out: list[dict[str, Any]] = []
        for entry in entries[:40]:
            self._search_entries[entry.entry_id] = entry
            parsed = parse_rules.regex_fields(entry.raw_title, source=self.site_id)
            season = parsed.get("season") if isinstance(parsed.get("season"), int) else None
            episodes = [int(ep) for ep in (parsed.get("episodes") or []) if isinstance(ep, int)]
            res_hint = resolution_name(entry.raw_title) or (
                str(parsed.get("resolution")) if parsed.get("resolution") else ""
            )
            year: int | None = None
            m_yr = _YEAR_FALLBACK_RE.search(entry.raw_title)
            if m_yr:
                year = int(m_yr.group(1))
            media_type = ("anime" if self.site_id in parse_rules.ANIME_SOURCES else "tv") if (season is not None or episodes) else (
                self.default_media_types[0] if len(self.default_media_types) == 1 else "movie"
            )
            subtitle = " · ".join(p for p in (res_hint, entry.size_text, entry.published_at) if p)
            poster = str(entry.extra.get("poster") or "").strip()
            if poster and not re.match(r"^https?://", poster, re.I):
                poster = urllib.parse.urljoin(base_url.rstrip("/") + "/", poster)
            genres = entry.extra.get("genres") if isinstance(entry.extra.get("genres"), list) else []
            out.append({
                "source": self.site_id,
                "id": entry.entry_id,
                "title": entry.raw_title,
                "original_title": "",
                "year": year,
                "media_type": media_type,
                "category": self.label,
                "poster": poster,
                "genres": genres,
                "subtitle": subtitle,
                "overview": str(entry.extra.get("description") or "")[:200],
            })
        return out

    def get_cached_search_entry(self, entry_id: str) -> FeedEntry | None:
        return self._search_entries.get(entry_id)

    def get_cached_sub_entry(self, item_id: str) -> FeedEntry | None:
        return self._sub_entries.get(item_id)

    def build_work_url(self, base_url: str, resource_id: str) -> str:
        if not self.work_url_template:
            return ""
        path = self.work_url_template.replace("{id}", str(resource_id))
        if re.match(r"^https?://", path, re.I):
            return path
        return base_url.rstrip("/") + "/" + path.lstrip("/")

    def _parse_rss_listing(
        self,
        xml_text: str,
        base_url: str,
        *,
        size_re: re.Pattern[str] | None = None,
        watermark_re: re.Pattern[str] | None = None,
        exclude_re: Any = _UNSET,
    ) -> list[FeedEntry]:
        eff_size_re = size_re if size_re is not None else self.listing_size_re
        eff_wm_re = watermark_re if watermark_re is not None else self.watermark_re
        eff_exclude_re: re.Pattern[str] | None = self.exclude_re if exclude_re is _UNSET else exclude_re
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
            if eff_exclude_re is not None:
                raw_node_xml = ET.tostring(node, encoding="unicode")
                if eff_exclude_re.search(raw_title) or eff_exclude_re.search(raw_node_xml):
                    continue

            link = _child_text(node, "link")
            enclosure_url = ""
            enclosure_len = ""
            rss_infohash = ""
            rss_magnet_attr = ""
            rss_size_raw = ""
            for child in node:
                tag = _local_tag(child.tag)
                if tag == "link" and not link:
                    href = (child.attrib.get("href") or "").strip()
                    if href:
                        link = href
                elif tag == "enclosure":
                    enclosure_url = (child.attrib.get("url") or "").strip()
                    enclosure_len = (child.attrib.get("length") or "").strip()
                elif tag == "infohash" and not rss_infohash:
                    val = (child.text or "").strip()
                    if val:
                        rss_infohash = val
                elif tag in ("size", "contentlength") and not rss_size_raw:
                    val = (child.text or "").strip()
                    if val:
                        rss_size_raw = val
                elif tag == "attr":
                    attr_name = str(child.attrib.get("name") or "").strip().lower()
                    attr_val = str(child.attrib.get("value") or "").strip()
                    if not attr_val:
                        continue
                    if attr_name == "infohash" and not rss_infohash:
                        rss_infohash = attr_val
                    elif attr_name == "magneturl" and not rss_magnet_attr:
                        rss_magnet_attr = attr_val
                    elif attr_name == "size" and not rss_size_raw:
                        rss_size_raw = attr_val

            guid = _child_text(node, "guid", "id")
            desc = _child_text(node, "description", "summary", "content")
            pub = (
                _child_text(node, "pubdate", "published", "updated")
                or _descendant_text(node, "pubdate", "published", "updated")
            )
            # Nyaa 等站点的 <link> 指向 .torrent 下载地址而 <guid> 才是详情页 URL：优先用详情页链接避免后续抓二进制文件
            effective_link = link
            if (
                link
                and re.search(r"\.torrent(?:[?#].*)?$", link, re.I)
                and guid
                and re.match(r"^https?://", guid, re.I)
            ):
                effective_link = guid
            detail_url = urllib.parse.urljoin(base_url.rstrip("/") + "/", effective_link) if effective_link else ""
            entry_id = _entry_id_from(guid, detail_url, raw_title)
            if entry_id in seen:
                continue
            seen.add(entry_id)

            blob = "\n".join(p for p in (rss_magnet_attr, enclosure_url, link, desc) if p)
            magnet, ed2k = _extract_links(
                blob,
                magnet_re=self.magnet_re,
                ed2k_re=self.ed2k_re,
                infohash_re=self.infohash_re,
            )
            if not magnet and rss_infohash and re.fullmatch(r"[0-9a-fA-F]{40}|[A-Za-z2-7]{32}", rss_infohash):
                magnet = f"magnet:?xt=urn:btih:{rss_infohash.lower()}"

            size_text = _first_match(eff_size_re, desc)
            if not size_text and rss_size_raw:
                if rss_size_raw.isdigit() and int(rss_size_raw) > 0:
                    mb = int(rss_size_raw) / (1024 * 1024)
                    size_text = f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"
                else:
                    size_text = rss_size_raw
            if not size_text and enclosure_len.isdigit() and int(enclosure_len) > 0:
                mb = int(enclosure_len) / (1024 * 1024)
                size_text = f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"
            if not size_text:
                m_sz = _SIZE_FALLBACK_RE.search(f"{raw_title} {desc}")
                if m_sz:
                    size_text = m_sz.group(1)

            has_wm = bool(eff_wm_re and eff_wm_re.search(f"{raw_title} {desc}"))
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

    def _parse_json_listing(
        self,
        json_text: str,
        base_url: str,
        *,
        mapping: _JsonMapping,
        watermark_re: re.Pattern[str] | None = None,
        exclude_re: Any = _UNSET,
    ) -> list[FeedEntry]:
        eff_wm_re = watermark_re if watermark_re is not None else self.watermark_re
        eff_exclude_re: re.Pattern[str] | None = self.exclude_re if exclude_re is _UNSET else exclude_re
        try:
            payload = json.loads(json_text.strip())
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 响应解析失败：{exc}") from exc

        raw_items = _json_get(payload, mapping.items_path)
        if not isinstance(raw_items, list):
            return []

        root = base_url.rstrip("/")
        entries: list[FeedEntry] = []
        seen: set[str] = set()
        for obj in raw_items:
            if not isinstance(obj, dict):
                continue
            raw_title_val = _json_get(obj, mapping.title_field) if mapping.title_field else None
            raw_title = _strip_html(str(raw_title_val)) if raw_title_val is not None else ""
            if not raw_title:
                continue

            if eff_exclude_re is not None:
                raw_block = json.dumps(obj, ensure_ascii=False)
                if eff_exclude_re.search(raw_title) or eff_exclude_re.search(raw_block):
                    continue

            raw_id_val = _json_get(obj, mapping.id_field) if mapping.id_field else None
            raw_id = str(raw_id_val).strip() if raw_id_val is not None else ""

            raw_url_val = _json_get(obj, mapping.url_field) if mapping.url_field else None
            rel_url = str(raw_url_val).strip() if raw_url_val is not None else ""
            if not rel_url and mapping.url_template and raw_id:
                rel_url = mapping.url_template.replace("{id}", raw_id)
            elif (
                rel_url
                and mapping.url_template
                and not rel_url.startswith(("http://", "https://", "/", "magnet:", "ed2k:"))
                and "/" not in rel_url
            ):
                # url_field 仅返回裸 ID 时，按 url_template 拼接详情页地址
                rel_url = mapping.url_template.replace("{id}", rel_url)

            if rel_url.startswith(("magnet:", "ed2k:")):
                detail_url = rel_url
            elif rel_url:
                detail_url = urllib.parse.urljoin(root + "/", rel_url)
            else:
                detail_url = ""

            entry_id = _entry_id_from(raw_id, detail_url, raw_title)
            if entry_id in seen:
                continue
            seen.add(entry_id)

            pub = _format_json_time(_json_get(obj, mapping.time_field)) if mapping.time_field else ""
            size_text = _format_json_size(_json_get(obj, mapping.size_field)) if mapping.size_field else ""
            overview_val = _json_get(obj, mapping.overview_field) if mapping.overview_field else None
            overview = _strip_html(str(overview_val)) if overview_val is not None else ""
            if not size_text:
                m_sz = _SIZE_FALLBACK_RE.search(f"{raw_title} {overview}")
                if m_sz:
                    size_text = m_sz.group(1)

            extra: dict[str, Any] = {}
            if mapping.poster_field:
                poster_val = _json_get(obj, mapping.poster_field)
                if poster_val is not None:
                    poster_str = str(poster_val).strip()
                    if poster_str:
                        extra["poster"] = poster_str
            if overview:
                extra["description"] = overview[:400]

            has_wm = bool(eff_wm_re and eff_wm_re.search(f"{raw_title} {overview}"))
            entries.append(
                FeedEntry(
                    site=self.site_id,
                    entry_id=entry_id,
                    detail_url=detail_url,
                    raw_title=raw_title,
                    size_text=size_text,
                    published_at=pub,
                    has_watermark=has_wm,
                    extra=extra,
                )
            )
        return entries

    def _parse_html_listing(
        self,
        html_text: str,
        base_url: str,
        *,
        item_split: str | None = None,
        link_re: re.Pattern[str] | None = None,
        size_re: re.Pattern[str] | None = None,
        time_re: re.Pattern[str] | None = None,
        watermark_re: re.Pattern[str] | None = None,
        exclude_re: Any = _UNSET,
        poster_re: re.Pattern[str] | None = None,
        overview_re: re.Pattern[str] | None = None,
        genres_re: re.Pattern[str] | None = None,
    ) -> list[FeedEntry]:
        eff_link_re = link_re if link_re is not None else self.link_re
        assert eff_link_re is not None
        eff_split = self.item_split if item_split is None else item_split
        eff_size_re = size_re if size_re is not None else self.listing_size_re
        eff_time_re = time_re if time_re is not None else self.listing_time_re
        eff_wm_re = watermark_re if watermark_re is not None else self.watermark_re
        eff_exclude_re: re.Pattern[str] | None = self.exclude_re if exclude_re is _UNSET else exclude_re

        root = base_url.rstrip("/")
        chunks = html_text.split(eff_split)[1:] if eff_split else [html_text]
        entries: list[FeedEntry] = []
        seen: set[str] = set()

        for chunk in chunks:
            if eff_split and eff_exclude_re is not None and eff_exclude_re.search(chunk):
                continue
            matches = [eff_link_re.search(chunk)] if eff_split else list(eff_link_re.finditer(chunk))
            for m in matches:
                if not m:
                    continue
                gd = m.groupdict()
                rel_url = (gd.get("url") or (m.group(1) if m.lastindex and m.lastindex >= 1 else "")).strip()
                if not rel_url:
                    continue
                raw_title = _strip_html(gd.get("title") or (m.group(2) if m.lastindex and m.lastindex >= 2 else ""))
                if eff_exclude_re is not None:
                    if eff_exclude_re.search(raw_title) or (not eff_split and eff_exclude_re.search(m.group(0))):
                        continue
                detail_url = urllib.parse.urljoin(root + "/", rel_url)
                entry_id = _entry_id_from(gd.get("id") or "", detail_url, raw_title)
                if entry_id in seen:
                    continue
                seen.add(entry_id)

                scope = chunk if eff_split else html_text[max(0, m.start() - 200): m.end() + 600]
                size_text = _first_match(eff_size_re, scope)
                pub = _first_match(eff_time_re, scope)
                has_wm = bool(eff_wm_re and eff_wm_re.search(scope))
                extra: dict[str, Any] = {}
                if poster_re is not None:
                    p_val = _first_match(poster_re, scope)
                    if p_val:
                        extra["poster"] = p_val
                if overview_re is not None:
                    ov_val = _first_match(overview_re, scope)
                    if ov_val:
                        extra["description"] = ov_val
                if genres_re is not None:
                    g_raw = _first_match(genres_re, scope)
                    if g_raw:
                        extra["genres"] = [g.strip() for g in re.split(r"[,，/、|]+", g_raw) if g.strip()][:6]
                entries.append(
                    FeedEntry(
                        site=self.site_id,
                        entry_id=entry_id,
                        detail_url=detail_url,
                        raw_title=raw_title,
                        size_text=size_text,
                        published_at=pub,
                        has_watermark=has_wm,
                        extra=extra,
                    )
                )
        return entries

    def _extract_all_links(self, text: str) -> list[tuple[str, str]]:
        """从页面中提取全部去重后的 (kind, url) 列表（kind 为 magnet 或 ed2k）。"""
        blob = html.unescape(text or "")
        found: list[tuple[str, str]] = []
        seen: set[str] = set()

        mag_pat = self.magnet_re or _DEFAULT_MAGNET_RE
        for m in mag_pat.finditer(blob):
            val = (m.group(1) if (m.lastindex and m.lastindex >= 1) else m.group(0)).strip()
            if not val:
                continue
            key = val.split("&", 1)[0].lower()
            if key not in seen:
                seen.add(key)
                found.append(("magnet", val))

        if not found and self.infohash_re is not None:
            for m in self.infohash_re.finditer(blob):
                h = (m.group(1) if (m.lastindex and m.lastindex >= 1) else m.group(0)).strip()
                if re.fullmatch(r"[0-9a-fA-F]{40}|[A-Za-z2-7]{32}", h):
                    url = f"magnet:?xt=urn:btih:{h.lower()}"
                    key = url.lower()
                    if key not in seen:
                        seen.add(key)
                        found.append(("magnet", url))

        ed2k_pat = self.ed2k_re or _DEFAULT_ED2K_RE
        for m in ed2k_pat.finditer(blob):
            val = (m.group(1) if (m.lastindex and m.lastindex >= 1) else m.group(0)).strip()
            if val and val not in seen:
                seen.add(val)
                found.append(("ed2k", val))

        return found

    def _extract_torrent_urls(
        self,
        html_text: str,
        base_url: str,
        *,
        limit: int = MAX_TORRENT_LINKS,
    ) -> list[str]:
        """按 ``detail.torrent_pattern`` 从详情页提取去重后的 ``.torrent`` 下载地址列表。"""
        if self.torrent_re is None or not html_text:
            return []
        blob = html.unescape(html_text)
        parsed_base = urllib.parse.urlsplit(base_url)
        root = base_url if parsed_base.path else (base_url.rstrip("/") + "/")
        urls: list[str] = []
        seen: set[str] = set()
        for m in self.torrent_re.finditer(blob):
            gd = m.groupdict()
            raw_u = (gd.get("url") or (m.group(1) if (m.lastindex and m.lastindex >= 1) else m.group(0)) or "").strip()
            if not raw_u:
                continue
            full_u = urllib.parse.urljoin(root, raw_u)
            if full_u not in seen:
                seen.add(full_u)
                urls.append(full_u)
                if len(urls) >= limit:
                    break
        return urls

    def _resolve_torrent_magnets(
        self,
        html_text: str,
        base_url: str,
        fetch_bytes: BytesFetcher | None,
        *,
        first_only: bool = False,
        limit: int = MAX_TORRENT_LINKS,
    ) -> list[tuple[str, str]]:
        """下载详情页匹配的 ``.torrent`` 附件并转换为标准磁力链接（单条失败静默跳过）。"""
        if fetch_bytes is None or self.torrent_re is None or not html_text:
            return []
        torrent_urls = self._extract_torrent_urls(html_text, base_url, limit=limit)
        if not torrent_urls:
            return []
        found: list[tuple[str, str]] = []
        seen_hashes: set[str] = set()
        for t_url in torrent_urls:
            try:
                raw_bytes = fetch_bytes(t_url)
                magnet = torrent_bytes_to_magnet(raw_bytes)
            except Exception as exc:  # noqa: BLE001 - 单条种子下载或解析失败降级跳过
                log.debug("站点 %s 转换 .torrent 失败 (%s): %s", self.site_id, t_url, exc)
                continue
            key = magnet.split("&", 1)[0].lower()
            if key not in seen_hashes:
                seen_hashes.add(key)
                found.append(("magnet", magnet))
                if first_only:
                    break
        return found

    @staticmethod
    def _name_from_link(kind: str, url: str) -> str:
        if kind == "magnet":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            dn = (qs.get("dn") or [""])[0].strip()
            if dn:
                return urllib.parse.unquote_plus(dn)
        elif kind == "ed2k":
            parts = url.split("|")
            if len(parts) >= 4 and parts[2]:
                return urllib.parse.unquote(parts[2]).strip()
        return ""

    def _extract_sub_items_work(
        self,
        entry: FeedEntry,
        html_text: str,
        base_url: str,
    ) -> tuple[dict[str, Any], dict[str, ResolvedItem]]:
        """二层作品页解析：从作品页提取多条子下载页链接，选定后再按 detail 规则拉取磁力。"""
        assert self.sub_link_re is not None
        sub_entries = self._parse_html_listing(
            html_text,
            base_url,
            item_split=self.sub_item_split,
            link_re=self.sub_link_re,
            size_re=self.sub_size_re or self.listing_size_re,
            watermark_re=self.sub_watermark_re or self.watermark_re,
            exclude_re=None,
        )
        title = _first_match(self.work_title_re, html_text) or _first_match(self.title_re, html_text) or entry.raw_title
        year: int | None = None
        yr_raw = _first_match(self.work_year_re, html_text) or _first_match(self.year_re, html_text)
        if yr_raw.isdigit():
            year = int(yr_raw)
        else:
            m_yr = _YEAR_FALLBACK_RE.search(title)
            if m_yr:
                year = int(m_yr.group(1))

        if len(self._sub_entries) > 512:
            self._sub_entries.clear()

        res_rank = {"2160p": 4, "1080p": 3, "720p": 2}
        ui_items: list[dict[str, Any]] = []
        for sub in sub_entries[:80]:
            name = re.sub(r"\s*\.torrent\s*$", "", sub.raw_title or "", flags=re.I).strip() or f"资源 #{sub.entry_id}"
            size_text = sub.size_text
            if not size_text:
                m_sz = _SIZE_FALLBACK_RE.search(name)
                if m_sz:
                    size_text = m_sz.group(1)
            parsed = parse_rules.regex_fields(f"{title}\n{name}", source=self.site_id)
            if year is None and parsed.get("year"):
                year = int(parsed["year"])
            norm_res = resolution_name(name) or (str(parsed.get("resolution")) if parsed.get("resolution") else "其他")
            ep_season = parsed.get("season") if isinstance(parsed.get("season"), int) else None
            ep_list = [int(ep) for ep in (parsed.get("episodes") or []) if isinstance(ep, int)]
            self._sub_entries[sub.entry_id] = FeedEntry(
                site=self.site_id,
                entry_id=sub.entry_id,
                detail_url=sub.detail_url,
                raw_title=name,
                size_text=size_text,
                published_at=sub.published_at,
                has_watermark=sub.has_watermark,
                extra={"show_title": title, "year": year},
            )
            ui_items.append({
                "item_id": sub.entry_id,
                "name": name,
                "resolution": norm_res,
                "raw_format": norm_res,
                "season": ep_season,
                "episode": ep_list[0] if len(ep_list) == 1 else None,
                "episodes": ep_list,
                "size": size_text,
                "has_magnet": True,
                "has_ed2k": False,
                "has_watermark": sub.has_watermark,
                "detail_url": sub.detail_url,
            })

        ui_items.sort(
            key=lambda it: (
                1 if it["has_watermark"] else 0,
                -res_rank.get(it["resolution"], 1),
                it["season"] if it["season"] is not None else 999,
                it["episode"] if it["episode"] is not None else 9999,
            )
        )
        seasons = sorted({int(it["season"]) for it in ui_items if it.get("season") is not None}, reverse=True)
        resolutions = sorted(
            {it["resolution"] for it in ui_items if it["resolution"]},
            key=lambda r: (-res_rank.get(r, 0), r),
        )
        media_type = ("anime" if self.site_id in parse_rules.ANIME_SOURCES else "tv") if (seasons or any(it["episodes"] for it in ui_items)) else (
            self.default_media_types[0] if len(self.default_media_types) == 1 else "movie"
        )
        resource = {
            "source": self.site_id,
            "id": entry.entry_id,
            "title": title or f"{self.label} #{entry.entry_id}",
            "original_title": "",
            "year": year,
            "media_type": media_type,
            "status_text": f"共 {len(ui_items)} 个版本" if ui_items else "暂无可用版本",
            "seasons": seasons,
            "resolutions": resolutions,
            "items": ui_items,
        }
        return resource, {}

    def extract_work_downloads(
        self,
        entry: FeedEntry,
        detail_html: str | None,
        base_url: str,
        *,
        fetch_bytes: BytesFetcher | None = None,
    ) -> tuple[dict[str, Any], dict[str, ResolvedItem]]:
        """把自定义 YAML 站点的单个搜索结果展开为聚合搜片选片模型，并返回各条目对应的 ResolvedItem 缓存。"""
        if self.has_sub_items and detail_html:
            return self._extract_sub_items_work(entry, detail_html, base_url)

        pre_mag = str(entry.extra.get("magnet") or "")
        pre_ed2k = str(entry.extra.get("ed2k") or "")
        detail_text = detail_html or str(entry.extra.get("description") or "")

        links: list[tuple[str, str]] = []
        if self.search_mode == "rss" and self.magnet_in_feed and (pre_mag or pre_ed2k):
            if pre_mag:
                links.append(("magnet", pre_mag))
            if pre_ed2k:
                links.append(("ed2k", pre_ed2k))
        elif entry.detail_url.startswith(("magnet:", "ed2k:")):
            links = self._extract_all_links(entry.detail_url)
        else:
            links = self._extract_all_links(detail_text)
            if not links and self.torrent_re is not None and fetch_bytes is not None:
                links = self._resolve_torrent_magnets(
                    detail_text,
                    entry.detail_url or base_url,
                    fetch_bytes,
                    first_only=False,
                )

        if not links:
            raise ValueError(f"未在「{self.label}」页面中找到有效的磁力或电驴链接")

        base_resolved = self._build_resolved_item(
            entry=entry,
            detail_text=detail_text,
            magnet=links[0][1] if links[0][0] == "magnet" else "",
            ed2k=links[0][1] if links[0][0] == "ed2k" else "",
        )
        res_rank = {"2160p": 4, "1080p": 3, "720p": 2}
        ui_items: list[dict[str, Any]] = []
        resolved_map: dict[str, ResolvedItem] = {}

        for idx, (kind, url) in enumerate(links[:50]):
            item_id = hashlib.sha1(f"{self.site_id}:{entry.entry_id}:{url}".encode("utf-8", errors="ignore")).hexdigest()[:12]
            link_name = self._name_from_link(kind, url)
            rel_title = link_name or (base_resolved.release_title if idx == 0 else f"{base_resolved.release_title} #{idx + 1}")
            parsed = parse_rules.regex_fields(f"{base_resolved.show_title}\n{rel_title}", source=self.site_id)
            ep_list = [int(ep) for ep in (parsed.get("episodes") or []) if isinstance(ep, int)]
            ep_season = parsed.get("season") if isinstance(parsed.get("season"), int) else base_resolved.season
            if not ep_list and len(links) == 1:
                ep_list = list(base_resolved.episodes)
            norm_res = resolution_name(rel_title) or base_resolved.resolution or "其他"
            size_text = base_resolved.size_text if len(links) == 1 else ""
            if not size_text:
                m_sz = _SIZE_FALLBACK_RE.search(rel_title)
                if m_sz:
                    size_text = m_sz.group(1)
            item_media_type = (base_resolved.media_type if base_resolved.media_type == "anime" else "tv") if (ep_season is not None or ep_list) else (base_resolved.media_type or "movie")

            resolved = ResolvedItem(
                site=self.site_id,
                site_label=self.label,
                entry_id=item_id,
                detail_url=entry.detail_url,
                release_title=rel_title,
                show_title=base_resolved.show_title,
                media_type=item_media_type,
                year=base_resolved.year,
                season=ep_season,
                episodes=ep_list,
                resolution=norm_res if norm_res != "其他" else None,
                size_text=size_text,
                magnet=url if kind == "magnet" else "",
                ed2k=url if kind == "ed2k" else "",
                published_at=entry.published_at,
                has_watermark=base_resolved.has_watermark,
                is_clean_edition=base_resolved.is_clean_edition,
            )
            resolved_map[item_id] = resolved
            ui_items.append({
                "item_id": item_id,
                "name": rel_title,
                "resolution": norm_res,
                "raw_format": norm_res,
                "season": ep_season,
                "episode": ep_list[0] if len(ep_list) == 1 else None,
                "episodes": ep_list,
                "size": size_text,
                "has_magnet": kind == "magnet",
                "has_ed2k": kind == "ed2k",
                "has_watermark": base_resolved.has_watermark,
            })

        seasons = sorted({int(it["season"]) for it in ui_items if it.get("season") is not None})
        resolutions = sorted(
            {it["resolution"] for it in ui_items if it["resolution"]},
            key=lambda r: (-res_rank.get(r, 0), r),
        )
        work_media_type = (base_resolved.media_type if base_resolved.media_type == "anime" else "tv") if seasons or any(it["episodes"] for it in ui_items) else (base_resolved.media_type or "movie")
        resource = {
            "source": self.site_id,
            "id": entry.entry_id,
            "title": base_resolved.show_title,
            "original_title": "",
            "year": base_resolved.year,
            "media_type": work_media_type,
            "status_text": self.label,
            "seasons": seasons,
            "resolutions": resolutions,
            "items": ui_items,
        }
        return resource, resolved_map

    def resolve_entry(
        self,
        entry: FeedEntry,
        base_url: str,
        fetch_html: HtmlFetcher,
        *,
        fetch_bytes: BytesFetcher | None = None,
    ) -> ResolvedItem | None:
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
        return self.parse_detail(fetch_html(entry.detail_url), entry, base_url, fetch_bytes=fetch_bytes)

    def parse_detail(
        self,
        html_text: str,
        entry: FeedEntry,
        base_url: str,
        *,
        fetch_bytes: BytesFetcher | None = None,
    ) -> ResolvedItem | None:
        if not html_text:
            return None
        magnet, ed2k = _extract_links(
            html_text,
            magnet_re=self.magnet_re,
            ed2k_re=self.ed2k_re,
            infohash_re=self.infohash_re,
        )
        if not magnet and not ed2k and self.torrent_re is not None and fetch_bytes is not None:
            converted = self._resolve_torrent_magnets(
                html_text,
                entry.detail_url or base_url,
                fetch_bytes,
                first_only=True,
            )
            if converted:
                magnet = converted[0][1]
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

        parsed = parse_rules.regex_fields(f"{show_title}\n{release_title}", source=self.site_id)
        season = parsed.get("season") if isinstance(parsed.get("season"), int) else None
        episodes = [int(ep) for ep in (parsed.get("episodes") or []) if isinstance(ep, int)]
        # 字幕组发布名清洗：show_title 换成干净片名，其余候选名进 aliases 供 TMDB 多候选查询
        aliases = ""
        fansub = parse_rules.fansub_fields(release_title, source=self.site_id) \
            or parse_rules.fansub_fields(show_title, source=self.site_id)
        if fansub:
            show_title = fansub["title"]
            aliases = " / ".join(fansub["title_candidates"][1:])
            if not episodes:
                episodes = fansub["episodes"]
            if season is None:
                season = fansub["season"]
            if year is None:
                year = fansub["year"]
        resolution = resolution_name(release_title) or (
            str(parsed.get("resolution")) if parsed.get("resolution") else None
        )

        media_type: str | None = None
        title_probe = f"{release_title} {show_title}"
        probe = f"{title_probe} {_strip_html(detail_text)[:600]}"
        raw_head = (detail_text or "")[:4000]
        if self.site_id in parse_rules.ANIME_SOURCES or "anime" in self.default_media_types:
            media_type = "anime"
        elif season is not None or episodes:
            media_type = "tv"
        else:
            title_tv = bool(self.tv_hint_re and self.tv_hint_re.search(title_probe))
            title_movie = bool(self.movie_hint_re and self.movie_hint_re.search(title_probe))
            if title_tv and not title_movie:
                media_type = "tv"
            elif title_movie and not title_tv:
                media_type = "movie"
            else:
                # 回退到页面正文时，若 movie 与 tv 同时命中（常见于论坛顶部导航栏同时列出电影/剧集版块），
                # 视为无明确区分，交由下游解析器与 TMDB 判断，绝不盲目覆盖为 tv。
                page_tv = bool(self.tv_hint_re and (self.tv_hint_re.search(raw_head) or self.tv_hint_re.search(probe)))
                page_movie = bool(
                    self.movie_hint_re and (self.movie_hint_re.search(raw_head) or self.movie_hint_re.search(probe))
                )
                if page_tv and not page_movie:
                    media_type = "tv"
                elif page_movie and not page_tv:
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
            aliases=aliases,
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
