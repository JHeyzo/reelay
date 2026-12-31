"""网页资源源站点适配器接口。

新增站点或 RSS/Torznab 源时，只需在 ``adapters/`` 下实现一个 ``SiteAdapter`` 子类并在
``adapters/__init__.py`` 中注册，即可自动复用调度、水位线、三层优选与管理台状态展示。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from ....core.contracts import RawMessage
from .models_ref import FeedEntry, ResolvedItem

HtmlFetcher = Callable[[str], str]
BytesFetcher = Callable[[str], bytes]


class SiteAdapter(ABC):
    """单个资源站点的抓取与解析适配器。"""

    site_id: str = ""
    label: str = ""
    description: str = ""
    default_base_url: str = ""
    listing_path: str = ""

    @abstractmethod
    def parse_listing(self, html_text: str, base_url: str) -> list[FeedEntry]:
        """从更新列表页 HTML 中解析出按时间倒序排列的条目列表。"""

    @abstractmethod
    def parse_detail(self, html_text: str, entry: FeedEntry, base_url: str) -> ResolvedItem | None:
        """从详情/下载页 HTML 中解析完整条目（含磁力/电驴链与元数据）。"""

    def fetch_listing(self, base_url: str, fetch_html: HtmlFetcher) -> list[FeedEntry]:
        url = base_url.rstrip("/") + self.listing_path
        return self.parse_listing(fetch_html(url), base_url)

    def resolve_entry(self, entry: FeedEntry, base_url: str, fetch_html: HtmlFetcher) -> ResolvedItem | None:
        return self.parse_detail(fetch_html(entry.detail_url), entry, base_url)

    def format_raw_message(self, item: ResolvedItem, *, group_key: str) -> RawMessage:
        """将解析好的网页条目组装为标准 RawMessage，复用 Reelay 完整识别与审批链路。"""
        title = item.show_title or item.release_title
        header = f"《{title}》"
        if item.year:
            header += f" ({item.year})"
        if item.media_type == "movie":
            header += " [电影]"
        elif item.media_type == "tv":
            header += " [剧集]"
        elif item.media_type == "anime":
            header += " [动漫]"

        lines = [header]
        if item.release_title and item.release_title != title:
            lines.append(item.release_title)
        if item.size_text:
            lines.append(f"大小：{item.size_text}")
        link = item.magnet or item.ed2k
        if link:
            lines.append(link)
        if item.detail_url:
            lines.append(f"来源：{item.site_label or item.site} {item.detail_url}")

        urls = [u for u in (item.magnet, item.ed2k) if u]
        return RawMessage(
            source=item.site,
            msg_id=f"{item.site}:{item.entry_id}",
            text="\n".join(lines),
            urls=urls,
            extra={
                "web_source": item.site,
                "site_label": item.site_label or item.site,
                "entry_id": item.entry_id,
                "detail_url": item.detail_url,
                "group_key": group_key,
                "structured_media": {
                    "title": item.show_title or item.release_title,
                    "title_candidates": [item.show_title or item.release_title,
                                         *(part.strip() for part in (item.aliases or "").split("/") if part.strip())],
                    "original_title": (item.aliases.split("/")[0].strip() if item.aliases else "") or None,
                    "media_type": item.media_type,
                    "year": item.year,
                    "season": item.season,
                    "episodes": list(item.episodes or []),
                    "resolution": item.resolution,
                    "size": item.size_text or None,
                    "source_label": item.site_label or item.site,
                    **({"poster": item.extra["poster"]} if item.extra.get("poster") else {}),
                    **({"overview": item.extra["overview"]} if item.extra.get("overview") else {}),
                    **({"genres": item.extra["genres"]} if item.extra.get("genres") else {}),
                    **({"cast": item.extra["cast"]} if item.extra.get("cast") else {}),
                },
            },
        )
