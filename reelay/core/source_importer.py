"""外部资源源包导入器（支持 GitHub 仓库链接、ZIP 链接、单文件 Raw 链接与本地上传）。

统一支持导入两类扩展资产，主仓零特定站点绑定：
- ``sites/*.yaml``（或根目录 ``*.yaml`` / ``*.yml``）：校验后写入 ``data/sites/<id>.yaml`` 并立即热加载；
- ``plugins/<pkg>/__init__.py`` 或 ``plugins/<name>.py``：安全解压写入 ``data/plugins/`` 并触发注册表热重载。
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import yaml

from . import http_fetch, paths, secret_store

log = logging.getLogger("reelay.source_importer")

MAX_BUNDLE_BYTES = 10 * 1024 * 1024  # 10 MB 归档体积上限
MAX_PLUGIN_FILES = 100
_PLUGIN_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,48}$")
_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")
_GITHUB_REPO_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+?)(?:\.git)?(?:/tree/([^/\s#?]+))?/?$",
    re.I,
)
_GITHUB_BLOB_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s]+)/blob/([^/\s]+)/(.+)$",
    re.I,
)


def plugins_dir() -> Path:
    base = paths.configured_data_dir() or paths.DATA
    return base / "plugins"


def sites_dir() -> Path:
    base = paths.configured_data_dir() or paths.DATA
    return base / "sites"


def resolve_download_url(raw_url: str) -> tuple[str, str]:
    """把常见链接规范化为实际下载地址与类型提示（``zip`` / ``yaml`` / ``py`` / ``auto``）。

    支持：
    - ``https://github.com/<owner>/<repo>`` 或 ``.../tree/<branch>`` → GitHub zipball API
    - ``https://github.com/<owner>/<repo>/blob/<ref>/<path>`` → raw.githubusercontent.com
    - 直接 ``.zip`` / ``.yaml`` / ``.yml`` / ``.py`` 链接
    """
    url = (raw_url or "").strip()
    if not re.match(r"^https?://[^/\s]+", url, re.I):
        raise ValueError("请输入有效的 http:// 或 https:// 链接")

    m_blob = _GITHUB_BLOB_RE.match(url)
    if m_blob:
        owner, repo, ref, fpath = m_blob.groups()
        raw_target = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{fpath}"
        lower = fpath.lower()
        kind = "yaml" if lower.endswith((".yaml", ".yml")) else ("py" if lower.endswith(".py") else "auto")
        return raw_target, kind

    m_repo = _GITHUB_REPO_RE.match(url)
    if m_repo:
        owner, repo, ref = m_repo.groups()
        ref_part = f"/{urllib.parse.quote(ref, safe='')}" if ref else ""
        return f"https://api.github.com/repos/{owner}/{repo}/zipball{ref_part}", "zip"

    parsed = urllib.parse.urlsplit(url)
    lower_path = parsed.path.lower()
    if lower_path.endswith(".zip") or "/zipball" in lower_path:
        return url, "zip"
    if lower_path.endswith((".yaml", ".yml")):
        return url, "yaml"
    if lower_path.endswith(".py"):
        return url, "py"
    return url, "auto"


def _strip_yaml_fences(content: str) -> str:
    cleaned = content.lstrip("\ufeff").strip()
    fence_match = re.match(r"^```(?:ya?ml)?\s*\r?\n(.*?)\r?\n```\s*$", cleaned, re.S | re.I)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def _save_site_yaml_text(
    content: str,
    *,
    source_name: str,
    registry: Any | None = None,
) -> dict[str, str]:
    cleaned = _strip_yaml_fences(content)
    if not cleaned:
        raise ValueError(f"{source_name} 内容为空")
    if len(cleaned.encode("utf-8")) > 64_000:
        raise ValueError(f"{source_name} 超过 64 KB 限制")

    if registry is not None:
        savers = registry.capabilities("save_web_site_yaml", None)
        if savers:
            saved = savers[0]({"content": cleaned})
            site_id = str(saved.get("site_id") or "")
            return {
                "site_id": site_id,
                "label": str(saved.get("label") or site_id),
                "file": f"{site_id}.yaml",
            }

    raw = yaml.safe_load(cleaned)
    if not isinstance(raw, dict):
        raise ValueError(f"{source_name} 顶层必须是键值对对象")
    site_id = str(raw.get("id") or "").strip().lower()
    if not _SITE_ID_RE.match(site_id):
        raise ValueError(f"{source_name} 缺少有效的 id（小写字母、数字、下划线或连字符）")
    mode = str(raw.get("mode") or "html").strip().lower()
    if mode not in ("rss", "html", "json"):
        raise ValueError(f"{source_name} 的 mode 必须是 rss、html 或 json")
    base_url = str(raw.get("base_url") or "").strip()
    if not re.match(r"^https?://[^/\s]+", base_url, re.I):
        raise ValueError(f"{source_name} 缺少有效的 base_url")
    listing = raw.get("listing")
    if not isinstance(listing, dict) or not str(listing.get("path") or listing.get("url") or "").strip():
        raise ValueError(f"{source_name} 缺少 listing.path 或 listing.url")
    label = str(raw.get("label") or site_id).strip()
    directory = sites_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{site_id}.yaml"
    target.write_text(cleaned.rstrip() + "\n", encoding="utf-8")
    return {"site_id": site_id, "label": label, "file": target.name}


def _safe_rel_parts(raw_name: str) -> list[str] | None:
    parts = [p for p in raw_name.replace("\\", "/").split("/") if p and p != "."]
    if not parts or any(p == ".." or p.startswith("/") or ":" in p for p in parts):
        return None
    return parts


def _install_plugin_file(name: str, data: bytes) -> dict[str, str]:
    stem = Path(name).stem
    if not _PLUGIN_NAME_RE.match(stem):
        raise ValueError(f"无效的插件文件名：{name}")
    pdir = plugins_dir()
    pdir.mkdir(parents=True, exist_ok=True)
    target = pdir / f"{stem}.py"
    target.write_bytes(data)
    return {"name": stem, "kind": "file", "path": target.name}


def _import_zip_bytes(data: bytes, *, registry: Any | None = None) -> dict[str, Any]:
    sites_imported: list[dict[str, str]] = []
    plugins_imported: list[dict[str, str]] = []
    errors: list[str] = []

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"不是有效的 ZIP 归档文件：{exc}") from None

    with zf:
        entries = [info for info in zf.infolist() if not info.is_dir()]
        if not entries:
            raise ValueError("ZIP 归档为空")
        if sum(info.file_size for info in entries) > MAX_BUNDLE_BYTES * 2:
            raise ValueError("ZIP 解压后体积超过安全限制")

        # GitHub zipball 会多包一层 "<owner>-<repo>-<sha>/" 顶层目录，自动剥离公共前缀
        split_entries: list[tuple[zipfile.ZipInfo, list[str]]] = []
        for info in entries:
            # 跳过软链接（Unix mode 0120000）
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                continue
            parts = _safe_rel_parts(info.filename)
            if not parts:
                continue
            if any(p.startswith(".") or p == "__pycache__" for p in parts):
                continue
            split_entries.append((info, parts))

        top_dirs = {parts[0] for _, parts in split_entries if len(parts) > 1}
        has_root_files = any(len(parts) == 1 for _, parts in split_entries)
        if len(top_dirs) == 1 and not has_root_files:
            only_top = next(iter(top_dirs))
            if only_top not in ("sites", "plugins"):
                split_entries = [(info, parts[1:]) for info, parts in split_entries if len(parts) > 1]

        # 收集插件目录包与单文件插件
        plugin_packages: dict[str, list[tuple[list[str], zipfile.ZipInfo]]] = {}
        plugin_single_files: list[tuple[str, zipfile.ZipInfo]] = []

        for info, parts in split_entries:
            fname = parts[-1]
            lower = fname.lower()
            if fname.startswith("_") or lower.endswith(".example"):
                # __init__.py 属于插件包内文件，保留给插件包处理
                if not (parts[0] == "plugins" and fname == "__init__.py"):
                    continue

            # 1) sites/*.yaml 或根目录 *.yaml
            if (len(parts) == 2 and parts[0] == "sites" and lower.endswith((".yaml", ".yml"))) or (
                len(parts) == 1 and lower.endswith((".yaml", ".yml"))
            ):
                try:
                    text = zf.read(info).decode("utf-8", errors="replace")
                    sites_imported.append(
                        _save_site_yaml_text(text, source_name="/".join(parts), registry=registry)
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{'/'.join(parts)}：{exc}")
                continue

            # 2) plugins/<pkg>/... 或 plugins/<name>.py
            if parts[0] == "plugins" and len(parts) >= 2:
                if len(parts) == 2 and lower.endswith(".py") and not fname.startswith("_"):
                    plugin_single_files.append((fname, info))
                elif len(parts) >= 3:
                    pkg_name = parts[1]
                    if _PLUGIN_NAME_RE.match(pkg_name):
                        plugin_packages.setdefault(pkg_name, []).append((parts[2:], info))
                continue

            # 3) 归档顶层本身就是单个插件包（含 __init__.py）
            if len(parts) >= 2 and any(
                p[0] == parts[0] and len(p) == 2 and p[1] == "__init__.py" for _, p in split_entries
            ):
                pkg_name = parts[0]
                if _PLUGIN_NAME_RE.match(pkg_name):
                    plugin_packages.setdefault(pkg_name, []).append((parts[1:], info))

        pdir = plugins_dir()
        for fname, info in plugin_single_files:
            try:
                plugins_imported.append(_install_plugin_file(fname, zf.read(info)))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"plugins/{fname}：{exc}")

        for pkg_name, pkg_files in sorted(plugin_packages.items()):
            has_init = any(rel == ["__init__.py"] for rel, _ in pkg_files)
            if not has_init:
                continue
            if len(pkg_files) > MAX_PLUGIN_FILES:
                errors.append(f"插件 {pkg_name} 文件数过多（超过 {MAX_PLUGIN_FILES}）")
                continue
            target_dir = pdir / pkg_name
            tmp_dir = pdir / f".tmp_{pkg_name}"
            try:
                pdir.mkdir(parents=True, exist_ok=True)
                if tmp_dir.exists():
                    shutil.rmtree(tmp_dir)
                for rel, info in pkg_files:
                    dest = tmp_dir.joinpath(*rel)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info))
                if target_dir.exists():
                    shutil.rmtree(target_dir)
                tmp_dir.replace(target_dir)
                plugins_imported.append({"name": pkg_name, "kind": "package", "path": pkg_name})
            except Exception as exc:  # noqa: BLE001
                shutil.rmtree(tmp_dir, ignore_errors=True)
                errors.append(f"插件 {pkg_name} 安装失败：{exc}")

    return {
        "sites_imported": sites_imported,
        "plugins_imported": plugins_imported,
        "errors": errors,
    }


def import_bytes(
    filename: str,
    data: bytes,
    *,
    registry: Any | None = None,
    hint_kind: str = "auto",
) -> dict[str, Any]:
    """导入单个文件或 ZIP 归档（自动识别 YAML / Python 插件 / 仓库 ZIP 包）。"""
    if not data:
        raise ValueError("文件内容为空")
    if len(data) > MAX_BUNDLE_BYTES:
        raise ValueError(f"文件体积超过 {MAX_BUNDLE_BYTES // (1024 * 1024)} MB 限制")

    lower = (filename or "").lower()
    is_zip = hint_kind == "zip" or lower.endswith(".zip") or data[:4] == b"PK\x03\x04"
    is_py = hint_kind == "py" or lower.endswith(".py")
    is_yaml = hint_kind == "yaml" or lower.endswith((".yaml", ".yml"))

    sites_imported: list[dict[str, str]] = []
    plugins_imported: list[dict[str, str]] = []
    errors: list[str] = []

    if is_zip:
        res = _import_zip_bytes(data, registry=registry)
        sites_imported = res["sites_imported"]
        plugins_imported = res["plugins_imported"]
        errors = res["errors"]
    elif is_py:
        plugins_imported.append(_install_plugin_file(filename or "custom_plugin.py", data))
    elif is_yaml or not is_zip:
        text = data.decode("utf-8", errors="replace")
        sites_imported.append(_save_site_yaml_text(text, source_name=filename or "site.yaml", registry=registry))

    if sites_imported and registry is not None:
        for reloader in registry.capabilities("reload_web_sites", None):
            reloader()
    load_errors: list[dict[str, str]] = []
    if plugins_imported and registry is not None:
        load_errors = registry.reload_external()
        for err in load_errors:
            errors.append(f"插件加载失败（{err.get('source')}）：{err.get('error')}")

    if not sites_imported and not plugins_imported:
        detail = f"：{errors[0]}" if errors else "（请确认归档内包含 sites/*.yaml 或 plugins/<插件名>/__init__.py）"
        raise ValueError(f"未在导入内容中发现有效的资源站 YAML 或插件{detail}")

    return {
        "ok": not errors,
        "sites_imported": sites_imported,
        "plugins_imported": plugins_imported,
        "errors": errors,
        "plugin_load_errors": load_errors,
    }


def import_from_url(
    url: str,
    *,
    token: str | None = None,
    use_proxy: bool = True,
    cfg: dict[str, Any] | None = None,
    registry: Any | None = None,
) -> dict[str, Any]:
    """从 GitHub 仓库链接 / ZIP 链接 / Raw 文件链接下载并导入站点 YAML 与外部插件。"""
    download_url, kind = resolve_download_url(url)
    eff_token = (token or "").strip() or (secret_store.get("source_repo_token") or "").strip()
    extra_headers: dict[str, str] = {"Accept": "*/*"}
    host = (urllib.parse.urlsplit(download_url).hostname or "").lower()
    if "api.github.com" in host:
        extra_headers["Accept"] = "application/vnd.github+json"
        extra_headers["X-GitHub-Api-Version"] = "2022-11-28"
    if eff_token:
        extra_headers["Authorization"] = f"Bearer {eff_token}"

    try:
        data, _ = http_fetch.fetch_bytes(
            download_url,
            timeout=30.0,
            use_proxy=use_proxy,
            cfg=cfg,
            extra_headers=extra_headers,
            max_bytes=MAX_BUNDLE_BYTES,
            retries=2,
        )
    except Exception as exc:  # noqa: BLE001
        msg = http_fetch.format_fetch_error(exc, used_proxy=use_proxy)
        if "404" in msg or "401" in msg or "403" in msg:
            msg += "（若是私有仓库，请填入具有 Contents 只读权限的 GitHub Token）"
        raise ValueError(f"拉取外部源失败：{msg}") from None

    filename = Path(urllib.parse.urlsplit(download_url).path).name or (
        "bundle.zip" if kind == "zip" else ("site.yaml" if kind == "yaml" else "plugin.py")
    )
    result = import_bytes(filename, data, registry=registry, hint_kind=kind)
    result["download_url"] = download_url
    return result


def list_external_plugins(registry: Any | None = None) -> list[dict[str, Any]]:
    """列举 data/plugins/ 中已安装的外部插件文件/目录。"""
    pdir = plugins_dir()
    if not pdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(pdir.iterdir()):
        if p.name.startswith(("_", ".")):
            continue
        if p.is_dir() and (p / "__init__.py").is_file():
            out.append({"name": p.name, "kind": "package", "path": p.name})
        elif p.is_file() and p.suffix == ".py":
            out.append({"name": p.stem, "kind": "file", "path": p.name})
    return out


def delete_external_plugin(name: str, *, registry: Any | None = None) -> dict[str, Any]:
    """删除 data/plugins/ 中的指定外部插件并刷新注册表。"""
    clean = (name or "").strip()
    if not _PLUGIN_NAME_RE.match(clean):
        raise ValueError("无效的插件名称")
    pdir = plugins_dir()
    removed = False
    pkg_dir = pdir / clean
    py_file = pdir / f"{clean}.py"
    if pkg_dir.is_dir():
        shutil.rmtree(pkg_dir)
        removed = True
    if py_file.is_file():
        py_file.unlink()
        removed = True
    if registry is not None:
        registry.reload_external()
    return {"ok": True, "name": clean, "removed": removed}
