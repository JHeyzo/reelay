"""已注册的网页资源源适配器清单。"""
from __future__ import annotations

from .base import SiteAdapter
from .btbtla import BtbtlaAdapter

ADAPTERS: dict[str, SiteAdapter] = {
    BtbtlaAdapter.site_id: BtbtlaAdapter(),
}


def get_adapter(site_id: str) -> SiteAdapter:
    try:
        return ADAPTERS[site_id]
    except KeyError as exc:
        raise ValueError(f"未知的网页资源站：{site_id}") from exc


def list_adapters() -> list[SiteAdapter]:
    return list(ADAPTERS.values())
