"""网页资源源通用数据模型：列表条目与解析后的资源条目。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class FeedEntry:
    """站点更新列表里的轻量条目（尚未拉取下载详情页）。"""

    site: str
    entry_id: str
    detail_url: str
    raw_title: str
    size_text: str = ""
    published_at: str = ""
    has_watermark: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ResolvedItem:
    """拉取详情/下载页后得到的完整资源条目。"""

    site: str
    site_label: str
    entry_id: str
    detail_url: str
    release_title: str
    show_title: str = ""
    aliases: str = ""
    media_type: str | None = None  # "movie" | "tv" | None
    year: int | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    resolution: str | None = None
    size_text: str = ""
    magnet: str = ""
    ed2k: str = ""
    published_at: str = ""
    has_watermark: bool = False
    is_clean_edition: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResolvedItem":
        return cls(
            site=str(data.get("site") or ""),
            site_label=str(data.get("site_label") or ""),
            entry_id=str(data.get("entry_id") or ""),
            detail_url=str(data.get("detail_url") or ""),
            release_title=str(data.get("release_title") or ""),
            show_title=str(data.get("show_title") or ""),
            aliases=str(data.get("aliases") or ""),
            media_type=data.get("media_type"),
            year=data.get("year"),
            season=data.get("season"),
            episodes=[int(x) for x in (data.get("episodes") or [])],
            resolution=data.get("resolution"),
            size_text=str(data.get("size_text") or ""),
            magnet=str(data.get("magnet") or ""),
            ed2k=str(data.get("ed2k") or ""),
            published_at=str(data.get("published_at") or ""),
            has_watermark=bool(data.get("has_watermark", False)),
            is_clean_edition=bool(data.get("is_clean_edition", False)),
            extra=dict(data.get("extra") or {}),
        )
