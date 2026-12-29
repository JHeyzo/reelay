"""网页资源源插件设置（``plugins.web_sources``）：默认值与校验。

规范化配置时由 ``core/config.py`` 按内置插件目录自动调用 ``DEFAULTS`` 与 ``normalize``。
"""
from __future__ import annotations

import re
from typing import Any

MIN_RESOLUTIONS = ("any", "720p", "1080p", "2160p")
DEDUP_MODES = ("upgrade", "first", "off")
MEDIA_TYPES = ("movie", "tv")
PROXY_MODES = ("inherit", "proxy", "direct")
DEFAULT_EXCLUDE_KEYWORDS = ["TC", "TS", "CAM", "枪版", "预告", "花絮"]

# 主仓零内置站点：所有站点由用户通过 data/sites/*.yaml 按需导入。
SITE_DEFAULTS: dict[str, dict[str, Any]] = {}

DEFAULTS: dict[str, Any] = {
    "poll_interval_minutes": 15,
    "min_resolution": "1080p",
    "exclude_watermark": True,
    "exclude_keywords": list(DEFAULT_EXCLUDE_KEYWORDS),
    "include_keywords": [],
    "subscriptions_only": False,
    "dedup_mode": "upgrade",
    "hold_minutes": 0,
    "max_items_per_poll": 20,
    "use_proxy": False,
    "source_repo_url": "",
    "source_repo_use_proxy": True,
    "sites": {},
}

_URL_RE = re.compile(r"^https?://[^/\s]+", re.I)
_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")


def _normalize_keywords(value: Any, key: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError(f"plugins.web_sources.{key} 必须是最多 100 项的字符串列表")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if type(item) is not str:
            raise ValueError(f"plugins.web_sources.{key} 的每一项都必须是字符串")
        text = item.strip()
        if not text:
            continue
        if len(text) > 80:
            raise ValueError(f"plugins.web_sources.{key} 单项长度不能超过 80 字")
        low = text.lower()
        if low not in seen:
            seen.add(low)
            cleaned.append(text)
    return cleaned


def _normalize_site_entry(site_id: str, raw: Any, defaults: dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError(f"plugins.web_sources.sites.{site_id} 必须是对象")
    allowed_fields = {"enabled", "poll_enabled", "search_enabled", "proxy_mode", "base_url", "media_types"}
    unknown = set(raw) - allowed_fields
    if unknown:
        raise ValueError(f"plugins.web_sources.sites.{site_id} 包含未知字段：{'、'.join(sorted(unknown))}")

    base_defaults = defaults or {
        "enabled": True,
        "poll_enabled": True,
        "search_enabled": True,
        "proxy_mode": "inherit",
        "base_url": "",
        "media_types": ["movie", "tv"],
    }
    enabled = raw.get("enabled", base_defaults["enabled"])
    if type(enabled) is not bool:
        raise ValueError(f"plugins.web_sources.sites.{site_id}.enabled 必须是布尔值")

    poll_enabled = raw.get("poll_enabled", base_defaults.get("poll_enabled", enabled))
    if type(poll_enabled) is not bool:
        raise ValueError(f"plugins.web_sources.sites.{site_id}.poll_enabled 必须是布尔值")

    search_enabled = raw.get("search_enabled", base_defaults.get("search_enabled", True))
    if type(search_enabled) is not bool:
        raise ValueError(f"plugins.web_sources.sites.{site_id}.search_enabled 必须是布尔值")

    proxy_mode = str(raw.get("proxy_mode", base_defaults.get("proxy_mode", "inherit")) or "inherit").strip().lower()
    if proxy_mode not in PROXY_MODES:
        raise ValueError(f"plugins.web_sources.sites.{site_id}.proxy_mode 必须为 inherit、proxy 或 direct")

    base_url = raw.get("base_url", base_defaults["base_url"])
    if type(base_url) is not str:
        raise ValueError(f"plugins.web_sources.sites.{site_id}.base_url 必须是字符串")
    base_url = base_url.strip().rstrip("/")
    if base_url and not _URL_RE.match(base_url):
        raise ValueError(f"plugins.web_sources.sites.{site_id}.base_url 必须是有效的 http(s):// 地址")

    raw_types = raw.get("media_types", base_defaults["media_types"])
    if not isinstance(raw_types, list) or not raw_types:
        raise ValueError(f"plugins.web_sources.sites.{site_id}.media_types 至少选择电影或剧集之一")
    media_types: list[str] = []
    for item in raw_types:
        if item not in MEDIA_TYPES:
            raise ValueError(f"plugins.web_sources.sites.{site_id}.media_types 只能包含 movie 或 tv")
        if item not in media_types:
            media_types.append(item)

    return {
        "enabled": enabled,
        "poll_enabled": poll_enabled,
        "search_enabled": search_enabled,
        "proxy_mode": proxy_mode,
        "base_url": base_url,
        "media_types": media_types,
    }


def normalize(section: dict[str, Any]) -> None:
    interval = section.get("poll_interval_minutes")
    if type(interval) is not int or not (interval == 0 or 5 <= interval <= 1440):
        raise ValueError("plugins.web_sources.poll_interval_minutes 必须是 0（仅手动）或 5 到 1440 的整数")

    if section.get("min_resolution") not in MIN_RESOLUTIONS:
        raise ValueError(f"plugins.web_sources.min_resolution 必须为 {'、'.join(MIN_RESOLUTIONS)} 之一")

    if section.get("dedup_mode") not in DEDUP_MODES:
        raise ValueError("plugins.web_sources.dedup_mode 必须为 upgrade（高配递进）、first（仅推首条）或 off（关闭）")

    hold = section.get("hold_minutes")
    if type(hold) is not int or not 0 <= hold <= 60:
        raise ValueError("plugins.web_sources.hold_minutes 必须是 0 到 60 的整数")

    max_items = section.get("max_items_per_poll")
    if type(max_items) is not int or not 1 <= max_items <= 100:
        raise ValueError("plugins.web_sources.max_items_per_poll 必须是 1 到 100 的整数")

    for key in ("exclude_watermark", "subscriptions_only", "use_proxy", "source_repo_use_proxy"):
        if type(section.get(key)) is not bool:
            raise ValueError(f"plugins.web_sources.{key} 必须是布尔值")

    repo_url = section.get("source_repo_url", "")
    if type(repo_url) is not str:
        raise ValueError("plugins.web_sources.source_repo_url 必须是字符串")
    repo_url = repo_url.strip()
    if repo_url and not _URL_RE.match(repo_url):
        raise ValueError("plugins.web_sources.source_repo_url 必须是有效的 http(s):// 地址")
    section["source_repo_url"] = repo_url

    section["exclude_keywords"] = _normalize_keywords(section.get("exclude_keywords"), "exclude_keywords")
    section["include_keywords"] = _normalize_keywords(section.get("include_keywords"), "include_keywords")

    sites = section.get("sites")
    if not isinstance(sites, dict):
        raise ValueError("plugins.web_sources.sites 必须是对象")

    normalized_sites: dict[str, dict[str, Any]] = {}
    for site_id, raw in sites.items():
        if not isinstance(site_id, str) or not _SITE_ID_RE.match(site_id):
            raise ValueError(f"plugins.web_sources.sites 包含无效站点标识：{site_id}")
        normalized_sites[site_id] = _normalize_site_entry(site_id, raw, SITE_DEFAULTS.get(site_id))

    section["sites"] = normalized_sites
