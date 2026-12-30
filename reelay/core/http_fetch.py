"""通用外部 HTTP 抓取客户端（支持直连、系统代理、OpenSSL 3.0 兼容与瞬时断连自动重试）。"""
from __future__ import annotations

import logging
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

from . import proxy, runtime, secret_store

log = logging.getLogger("reelay.http_fetch")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

MAX_BYTES = 4 * 1024 * 1024  # 4 MB 上限，防止误抓大文件流导致内存暴涨
DEFAULT_RETRIES = 2
_RETRY_BACKOFFS = (0.35, 0.85)


def build_ssl_context() -> ssl.SSLContext:
    """构造兼容 OpenSSL 3.0 的 SSLContext。

    大量代理节点与 CDN 断开空闲/响应隧道时不发送标准 TLS close_notify，
    Python 3.12 + OpenSSL 3.0 默认会抛 ``SSL: UNEXPECTED_EOF_WHILE_READING``；
    开启 ``OP_IGNORE_UNEXPECTED_EOF`` 可安全容忍此类未发 close_notify 的正常关闭。
    """
    ctx = ssl.create_default_context()
    ignore_eof = getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)
    if ignore_eof:
        ctx.options |= ignore_eof
    return ctx


_SSL_CONTEXT = build_ssl_context()
_DIRECT_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_SSL_CONTEXT),
)
_ENV_PROXY_OPENER = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=_SSL_CONTEXT),
)


def _read_bounded(resp: Any, limit: int = MAX_BYTES) -> bytes:
    chunks = bytearray()
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        chunks += chunk
        if len(chunks) > limit:
            raise ValueError(f"响应体积超过 {limit // (1024 * 1024)} MB 限制")
    return bytes(chunks)


def _proxy_url(cfg: dict[str, Any] | None) -> str | None:
    section = cfg.get("proxy") if cfg is not None else runtime.get("proxy")
    if not isinstance(section, dict) or not section.get("url"):
        return None
    return proxy.with_password(str(section["url"]), secret_store.get("proxy_password"))


def _is_retryable(exc: BaseException) -> bool:
    """仅对瞬时网络/TLS 断连错误重试，HTTP 4xx/体积超限等确定性错误不重试。"""
    if isinstance(exc, ValueError):
        return False
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (429, 502, 503, 504)
    if isinstance(exc, (ssl.SSLError, ConnectionResetError, BrokenPipeError, TimeoutError, OSError)):
        return True
    name = type(exc).__name__
    if name == "HTTPStatusError":
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", 0)
        return code in (429, 502, 503, 504)
    if any(tok in name for tok in ("Connect", "Read", "RemoteProtocol", "Proxy", "Timeout", "Network", "SSL")):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "unexpected_eof",
            "eof occurred",
            "connection has been closed",
            "connection reset",
            "broken pipe",
            "timed out",
        )
    )


def format_fetch_error(exc: BaseException, *, used_proxy: bool = False) -> str:
    """将底层 urllib / httpx2 / OpenSSL 异常转成可读的中文诊断信息。"""
    if isinstance(exc, ValueError):
        return str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 403:
            return "站点拒绝访问（HTTP 403，可能触发反爬或需切换代理节点/Cookie）"
        if exc.code == 404:
            return "页面不存在（HTTP 404，请检查站点域名或路径规则）"
        if exc.code == 429:
            return "请求过于频繁被限流（HTTP 429），请稍后再试"
        return f"站点返回 HTTP {exc.code}"
    if type(exc).__name__ == "HTTPStatusError":
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", 0)
        if code == 403:
            return "站点拒绝访问（HTTP 403，可能触发反爬或需切换代理节点/Cookie）"
        if code == 404:
            return "页面不存在（HTTP 404，请检查站点域名或路径规则）"
        if code == 429:
            return "请求过于频繁被限流（HTTP 429），请稍后再试"
        return f"站点返回 HTTP {code}"

    raw = str(exc)
    low = raw.lower()
    via = "经代理" if used_proxy else "直连"
    if (
        "unexpected_eof" in low
        or "eof occurred in violation of protocol" in low
        or "connection has been closed (eof)" in low
        or "tls/ssl connection has been closed" in low
    ):
        if used_proxy:
            return "经代理 TLS 握手被中断（常见于代理节点拦截 BT/磁力域名或节点抖动，建议切换代理节点或将该站点改为强制直连）"
        return "直连 TLS 连接被中断（目标站可能阻断直连，建议为此站点开启代理）"
    if "connection reset by peer" in low or "errno 104" in low:
        return (
            "代理连接被重置（节点异常或目标站拦截，建议切换代理节点）"
            if used_proxy
            else "直连被重置（可能被网络拦截，建议为此站点开启代理）"
        )
    if "network is unreachable" in low or "errno 101" in low:
        return (
            "经代理网络不可达，请检查代理服务与节点是否正常"
            if used_proxy
            else "直连网络不可达，建议为此站点开启代理"
        )
    if "timed out" in low or "timeout" in type(exc).__name__.lower():
        return f"{via}请求超时（站点响应过慢或节点不通）"
    if "name or service not known" in low or "temporary failure in name resolution" in low or "getaddrinfo" in low:
        return f"{via}域名解析失败，请确认站点地址是否有效"
    if "certificate" in low or "ssl" in low:
        return f"{via} SSL/TLS 握手失败：{raw[:120]}"
    return raw[:220] or type(exc).__name__


def _fetch_once(
    url: str,
    *,
    timeout: float,
    use_proxy: bool,
    cfg: dict[str, Any] | None,
    headers: dict[str, str],
    req_method: str,
    data_bytes: bytes | None,
    max_bytes: int,
) -> tuple[bytes, str]:
    if use_proxy:
        p_url = _proxy_url(cfg)
        if p_url:
            import httpx2

            # 抓取外部网页资源站使用短连接客户端（max_keepalive_connections=0 + OpenSSL 3.0 EOF 兼容 + trust_env=False），
            # 避免容器环境变量代理干扰以及复用已被节点掐断的空闲 TLS 隧道。
            limits = httpx2.Limits(max_connections=4, max_keepalive_connections=0)
            with httpx2.Client(
                proxy=p_url,
                verify=_SSL_CONTEXT,
                trust_env=False,
                limits=limits,
                follow_redirects=True,
                timeout=timeout,
            ) as client:
                stream_kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout}
                if data_bytes is not None:
                    stream_kwargs["content"] = data_bytes
                with client.stream(req_method, url, **stream_kwargs) as resp:
                    resp.raise_for_status()
                    chunks = bytearray()
                    for chunk in resp.iter_bytes():
                        chunks += chunk
                        if len(chunks) > max_bytes:
                            raise ValueError(f"响应体积超过 {max_bytes // (1024 * 1024)} MB 限制")
                    charset = resp.encoding or "utf-8"
                    return bytes(chunks), charset

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=req_method)
    opener = _ENV_PROXY_OPENER.open if use_proxy else _DIRECT_OPENER.open
    with opener(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return _read_bounded(resp, limit=max_bytes), charset


def fetch_bytes(
    url: str,
    *,
    timeout: float = 20.0,
    use_proxy: bool = False,
    cfg: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    method: str = "GET",
    body: bytes | str | None = None,
    max_bytes: int = MAX_BYTES,
    retries: int = DEFAULT_RETRIES,
) -> tuple[bytes, str]:
    """抓取指定 URL 的原始字节流与字符集，带瞬时网络/TLS 断连自动重试。"""
    req_method = (method or "GET").strip().upper()
    data_bytes: bytes | None = None
    if body is not None:
        data_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Connection": "close",
    }
    if extra_headers:
        for k, v in extra_headers.items():
            if k and v is not None:
                headers[str(k)] = str(v)
    if data_bytes is not None and not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"

    attempts = max(1, int(retries) + 1)
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return _fetch_once(
                url,
                timeout=timeout,
                use_proxy=use_proxy,
                cfg=cfg,
                headers=headers,
                req_method=req_method,
                data_bytes=data_bytes,
                max_bytes=max_bytes,
            )
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 >= attempts or not _is_retryable(exc):
                raise
            delay = _RETRY_BACKOFFS[min(attempt, len(_RETRY_BACKOFFS) - 1)]
            log.debug("抓取 %s 遇到瞬时异常（%s），%.2fs 后重试（%d/%d）", url, exc, delay, attempt + 1, attempts - 1)
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def fetch_html(
    url: str,
    *,
    timeout: float = 15.0,
    use_proxy: bool = False,
    cfg: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    method: str = "GET",
    body: bytes | str | None = None,
    retries: int = DEFAULT_RETRIES,
) -> str:
    """抓取指定 URL 的 HTML/XML 文本（支持 GET 与可选 POST 表单）。"""
    raw, charset = fetch_bytes(
        url,
        timeout=timeout,
        use_proxy=use_proxy,
        cfg=cfg,
        extra_headers=extra_headers,
        method=method,
        body=body,
        max_bytes=MAX_BYTES,
        retries=retries,
    )
    return raw.decode(charset, errors="replace")
