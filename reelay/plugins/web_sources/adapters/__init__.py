"""已注册的网页资源源适配器清单（内置站点 + 用户 data/sites/*.yaml 自定义模板）。"""
from __future__ import annotations

from pathlib import Path

from ....core import paths
from .base import SiteAdapter
from .btbtla import BtbtlaAdapter
from .yaml_site import YamlSiteAdapter, load_yaml_adapters

ADAPTERS: dict[str, SiteAdapter] = {
    BtbtlaAdapter.site_id: BtbtlaAdapter(),
}

_yaml_cache_sig: tuple[Path, tuple[tuple[str, int, int], ...]] | None = None
_yaml_cache_adapters: dict[str, SiteAdapter] = {}
_yaml_cache_errors: list[dict[str, str]] = []


def sites_dir() -> Path:
    """用户自定义资源站 YAML 模板目录（Docker 为 /app/data/sites，拉新镜像永不覆盖）。"""
    base = paths.configured_data_dir() or paths.DATA
    return base / "sites"


def _dir_signature(directory: Path) -> tuple[tuple[str, int, int], ...]:
    if not directory.is_dir():
        return ()
    items: list[tuple[str, int, int]] = []
    for p in sorted(directory.iterdir()):
        if p.is_file() and p.suffix.lower() in (".yaml", ".yml"):
            try:
                st = p.stat()
                items.append((p.name, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
    return tuple(items)


def _ensure_yaml_loaded() -> None:
    global _yaml_cache_sig, _yaml_cache_adapters, _yaml_cache_errors
    directory = sites_dir()
    sig = (directory, _dir_signature(directory))
    if _yaml_cache_sig == sig:
        return
    adapters, errors = load_yaml_adapters(directory)
    _yaml_cache_sig = sig
    _yaml_cache_adapters = adapters
    _yaml_cache_errors = errors


def reload_yaml_adapters() -> None:
    """强制刷新自定义 YAML 模板缓存（在线保存或删除模板后调用）。"""
    global _yaml_cache_sig
    _yaml_cache_sig = None
    _ensure_yaml_loaded()


def all_adapters() -> dict[str, SiteAdapter]:
    """返回全部可用站点适配器（内置 + 用户 YAML 模板；同 ID 时用户模板可覆盖内置默认）。"""
    _ensure_yaml_loaded()
    merged = dict(ADAPTERS)
    merged.update(_yaml_cache_adapters)
    return merged


def yaml_load_errors() -> list[dict[str, str]]:
    _ensure_yaml_loaded()
    return list(_yaml_cache_errors)


def get_adapter(site_id: str) -> SiteAdapter:
    adapters = all_adapters()
    try:
        return adapters[site_id]
    except KeyError as exc:
        raise ValueError(f"未知的网页资源站：{site_id}") from exc


def list_adapters() -> list[SiteAdapter]:
    return list(all_adapters().values())


__all__ = [
    "ADAPTERS",
    "SiteAdapter",
    "BtbtlaAdapter",
    "YamlSiteAdapter",
    "all_adapters",
    "get_adapter",
    "list_adapters",
    "reload_yaml_adapters",
    "sites_dir",
    "yaml_load_errors",
]
