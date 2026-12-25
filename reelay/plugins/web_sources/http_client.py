"""网页资源源 HTTP 抓取客户端（支持直连与可选系统代理）。"""
from __future__ import annotations

import urllib.request
from typing import Any

from ...core import proxy, runtime, secret_store

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _proxy_url(cfg: dict[str, Any] | None) -> str | None:
    section = cfg.get("proxy") if cfg is not None else runtime.get("proxy")
    if not isinstance(section, dict) or not section.get("url"):
        return None
    return proxy.with_password(str(section["url"]), secret_store.get("proxy_password"))


def fetch_html(
    url: str,
    *,
    timeout: float = 15.0,
    use_proxy: bool = False,
    cfg: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> str:
    """抓取指定 URL 的 HTML/XML 文本；启用代理且系统配置了 proxy.url 时自动走代理。"""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if extra_headers:
        for k, v in extra_headers.items():
            if k and v is not None:
                headers[str(k)] = str(v)
    if use_proxy:
        p_url = _proxy_url(cfg)
        if p_url:
            client = proxy.http_client(p_url)
            resp = client.get(url, headers=headers, timeout=timeout, follow_redirects=True)
            resp.raise_for_status()
            return resp.text

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")
