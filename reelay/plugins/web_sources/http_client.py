"""网页资源源 HTTP 抓取客户端（薄转发层，复用 core.http_fetch 保持向后兼容）。"""
from __future__ import annotations

from ...core.http_fetch import (
    DEFAULT_RETRIES,
    MAX_BYTES,
    USER_AGENT,
    _DIRECT_OPENER,
    _ENV_PROXY_OPENER,
    _SSL_CONTEXT,
    _fetch_once,
    _is_retryable,
    _proxy_url,
    _read_bounded,
    build_ssl_context,
    fetch_bytes,
    fetch_html,
    format_fetch_error,
)

__all__ = [
    "DEFAULT_RETRIES",
    "MAX_BYTES",
    "USER_AGENT",
    "_DIRECT_OPENER",
    "_ENV_PROXY_OPENER",
    "_SSL_CONTEXT",
    "_fetch_once",
    "_is_retryable",
    "_proxy_url",
    "_read_bounded",
    "build_ssl_context",
    "fetch_bytes",
    "fetch_html",
    "format_fetch_error",
]
