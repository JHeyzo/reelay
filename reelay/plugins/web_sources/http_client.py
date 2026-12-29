"""网页资源源 HTTP 抓取客户端（支持直连与可选系统代理）。"""
from __future__ import annotations

import urllib.request
from typing import Any

from ...core import proxy, runtime, secret_store

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


MAX_BYTES = 4 * 1024 * 1024  # 4 MB 上限，防止误抓大文件流导致内存暴涨
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_bounded(resp: Any, limit: int = MAX_BYTES) -> bytes:
    chunks = bytearray()
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        chunks += chunk
        if len(chunks) > limit:
            raise ValueError(f"网页响应体积超过 {limit // (1024 * 1024)} MB 限制")
    return bytes(chunks)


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
    method: str = "GET",
    body: bytes | str | None = None,
) -> str:
    """抓取指定 URL 的 HTML/XML 文本（支持 GET 与可选 POST 表单）。

    - ``use_proxy=True``：优先走系统配置的 ``proxy.url``；未填 ``proxy.url`` 时回退环境变量 ``HTTP(S)_PROXY``；
    - ``use_proxy=False``：显式绕过环境变量代理强制直连（仅受网络层透明代理规则影响）。
    """
    req_method = (method or "GET").strip().upper()
    data_bytes: bytes | None = None
    if body is not None:
        data_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if extra_headers:
        for k, v in extra_headers.items():
            if k and v is not None:
                headers[str(k)] = str(v)
    if data_bytes is not None and not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"

    if use_proxy:
        p_url = _proxy_url(cfg)
        if p_url:
            client = proxy.http_client(p_url)
            stream_kwargs: dict[str, Any] = {
                "headers": headers,
                "timeout": timeout,
                "follow_redirects": True,
            }
            if data_bytes is not None:
                stream_kwargs["content"] = data_bytes
            with client.stream(req_method, url, **stream_kwargs) as resp:
                resp.raise_for_status()
                chunks = bytearray()
                for chunk in resp.iter_bytes():
                    chunks += chunk
                    if len(chunks) > MAX_BYTES:
                        raise ValueError(f"网页响应体积超过 {MAX_BYTES // (1024 * 1024)} MB 限制")
                charset = resp.encoding or "utf-8"
                return bytes(chunks).decode(charset, errors="replace")

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=req_method)
    opener = urllib.request.urlopen if use_proxy else _DIRECT_OPENER.open
    with opener(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return _read_bounded(resp).decode(charset, errors="replace")
