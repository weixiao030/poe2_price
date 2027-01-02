"""Small standard-library HTTP client with retry, deadline, and metrics support."""

from __future__ import annotations

import fnmatch
import gzip
import http.client
import io
import ipaddress
import json
import math
import os
import queue
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any


DEFAULT_REQUEST_TIME_BUDGET = 45.0
DIRECT_PREFERRED_PROBE_TIMEOUT = 6.0
HTTP_READ_CHUNK_SIZE = 64 * 1024
MAX_HTTP_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_IDLE_CONNECTIONS_PER_ORIGIN = 8
MAX_HTTP_WORKERS = 32
MAX_HTTP_REDIRECTS = 5
REDIRECT_HTTP_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
POE_NINJA_RETRYABLE_HOSTS = frozenset({"poe.ninja", "www.poe.ninja"})
MIN_POE_NINJA_403_RETRY_DELAY = 1.5
DIRECT_PREFERRED_DOMAIN_SUFFIXES = ("poecurrency.top",)
_ORIG_URLOPEN = urllib.request.urlopen


def _load_proxy_bypass_patterns() -> tuple[str, ...]:
    """Read NO_PROXY and Windows ProxyOverride locally without slow reverse DNS."""
    patterns: list[str] = []
    env_no_proxy = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
    for item in env_no_proxy.split(","):
        token = item.strip().lower()
        if token:
            patterns.append(token)
    if os.name == "nt":
        try:
            import winreg  # type: ignore[import-not-found]
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                override, _ = winreg.QueryValueEx(key, "ProxyOverride")
            for item in str(override or "").split(";"):
                token = item.strip().lower()
                if token:
                    patterns.append(token)
        except OSError:
            pass
    return tuple(dict.fromkeys(patterns))


def _host_matches_bypass(host: str, patterns: tuple[str, ...], port: int | None = None) -> bool:
    normalized = (host or "").strip().lower().strip("[]")
    if not normalized:
        return False
    for pattern in patterns:
        # NO_PROXY may specify a port (including [IPv6]:port).
        if pattern.count(":") == 1 or "]:" in pattern:
            pattern, _, required_port = pattern.rpartition(":")
            if required_port != str(port):
                continue
        pattern = pattern.strip("[]")
        if pattern == "*":
            return True
        if pattern == "<local>":
            if "." not in normalized:
                return True
            continue
        if pattern.startswith("."):
            suffix = pattern[1:]
            if normalized == suffix or normalized.endswith(pattern):
                return True
            continue
        if "*" in pattern or "?" in pattern:
            if fnmatch.fnmatchcase(normalized, pattern):
                return True
            continue
        if normalized == pattern or normalized.endswith("." + pattern):
            return True
    return False


def _is_direct_preferred_host(host: str) -> bool:
    normalized = (host or "").strip().lower().strip("[]")
    if not normalized or normalized == "localhost":
        return True
    if any(
        normalized == suffix or normalized.endswith("." + suffix)
        for suffix in DIRECT_PREFERRED_DOMAIN_SUFFIXES
    ):
        return True
    try:
        ipaddress.ip_address(normalized)
        return True
    except ValueError:
        return False


def compact_text(value: Any, limit: int = 140) -> str:
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _unwrap_ssl_error(exc: BaseException | None) -> ssl.SSLError | None:
    if isinstance(exc, ssl.SSLError):
        return exc
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ssl.SSLError):
        return exc.reason
    return None


def _is_tls_compat_fallback_error(exc: BaseException | None) -> bool:
    """Return True for TLS transport/record errors where a TLS 1.2 retry may help."""
    ssl_exc = _unwrap_ssl_error(exc)
    return ssl_exc is not None and not isinstance(ssl_exc, ssl.SSLCertVerificationError)


@dataclass(frozen=True)
class HttpResponse:
    url: str
    status_code: int
    reason: str
    content: bytes
    encoding: str = "utf-8"
    content_type: str = ""
    retry_after_seconds: float | None = None

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)

    @property
    def content_bytes(self) -> int:
        return len(self.content)


class RequestDeadlineExceeded(TimeoutError):
    """A wall-clock deadline expired while an HTTP worker was still active."""


class _RequestCancel(threading.Event):
    """Interrupt a blocked receive. The owning worker always closes its socket."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._connection: http.client.HTTPConnection | None = None
        self.route_note: str = ""
        self.tls_mode: str = ""

    def attach(self, conn: http.client.HTTPConnection | None) -> None:
        with self._lock:
            self._connection = conn

    def set(self) -> None:
        with self._lock:
            super().set()
            sock = self._connection.sock if self._connection is not None else None
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class RetryingRequests:
    def __init__(
        self,
        max_retries: int = 4,
        backoff: float = 0.8,
        timeout: float = 25.0,
        total_timeout: float = DEFAULT_REQUEST_TIME_BUDGET,
        user_agent: str = "poe-price-patch/1.0",
    ) -> None:
        self.max_retries = max(0, int(max_retries))
        self.backoff = max(0.0, float(backoff))
        self.timeout = max(0.1, float(timeout))
        self.total_timeout = max(0.1, float(total_timeout))
        self.user_agent = user_agent
        self.retry_statuses = set(RETRYABLE_HTTP_STATUSES)
        self._metrics_lock = threading.Lock()
        self._request_metrics: list[dict[str, Any]] = []
        self._shared_json: dict[str, Future[HttpResponse]] = {}
        self._pool_lock = threading.Lock()
        self._pool: dict[tuple[str, str, str, int, str], list[http.client.HTTPConnection]] = {}
        self._closed = False
        self._active: set[_RequestCancel] = set()
        # DNS and some TLS handshakes cannot be interrupted by a socket timeout.
        # Count workers until they really exit, including abandoned probes.
        self._worker_slots = threading.BoundedSemaphore(MAX_HTTP_WORKERS)
        self._ssl_lock = threading.Lock()
        self._ssl_context: ssl.SSLContext | None = None
        self._ssl_context_tls12: ssl.SSLContext | None = None
        self._proxies: dict[str, str] | None = None
        self._bypass_patterns: tuple[str, ...] | None = None
        self._route_lock = threading.Lock()
        self._host_routes: dict[tuple[str, str, int], str] = {}
        self._host_tls_modes: dict[tuple[str, str, int], str] = {}
        self._host_probe_locks: dict[tuple[str, str, int], threading.Lock] = {}
        self._last_attempt_diag = threading.local()

    def close(self) -> None:
        with self._pool_lock:
            self._closed = True
            self._shared_json.clear()
            active = list(self._active)
            all_conns = [conn for bucket in self._pool.values() for conn in bucket]
            self._pool.clear()
        for cancel in active:
            cancel.set()
        for conn in all_conns:
            try:
                conn.close()
            except Exception:
                pass

    def _get_ssl_context(self, tls_mode: str = "default") -> ssl.SSLContext:
        if tls_mode == "tls12":
            ctx = self._ssl_context_tls12
            if ctx is not None:
                return ctx
            with self._ssl_lock:
                if self._ssl_context_tls12 is None:
                    ctx = ssl.create_default_context()
                    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
                    self._ssl_context_tls12 = ctx
                return self._ssl_context_tls12
        ctx = self._ssl_context
        if ctx is not None:
            return ctx
        with self._ssl_lock:
            if self._ssl_context is None:
                self._ssl_context = ssl.create_default_context()
            return self._ssl_context

    def _get_host_tls_mode(self, host_key: tuple[str, str, int]) -> str:
        with self._route_lock:
            return self._host_tls_modes.get(host_key, "default")

    def _set_host_tls_mode(self, host_key: tuple[str, str, int], tls_mode: str) -> None:
        with self._route_lock:
            self._host_tls_modes[host_key] = tls_mode

    def _get_proxies(self) -> dict[str, str]:
        if self._proxies is None:
            try:
                self._proxies = dict(urllib.request.getproxies())
            except Exception:
                self._proxies = {}
        return self._proxies

    def _proxy_for_url(self, scheme: str, host: str, port: int | None = None) -> str:
        proxies = self._get_proxies()
        proxy_url = proxies.get(scheme) or proxies.get("http") or ""
        if not proxy_url:
            return ""
        if self._bypass_patterns is None:
            self._bypass_patterns = _load_proxy_bypass_patterns()
        if _host_matches_bypass(host, self._bypass_patterns, port):
            return ""
        if "://" not in proxy_url:
            proxy_url = "http://" + proxy_url
        return proxy_url

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
        }

    def _decode_response(
        self,
        url: str,
        status_code: int,
        reason: str,
        headers: Any,
        content: bytes,
    ) -> HttpResponse:
        encoding = "utf-8"
        get_content_charset = getattr(headers, "get_content_charset", None)
        if callable(get_content_charset):
            encoding = get_content_charset() or encoding
        content_type = ""
        retry_after_seconds = None
        get_header = getattr(headers, "get", None)
        if callable(get_header):
            content_type = str(get_header("Content-Type", "") or "")
            retry_after_seconds = self._parse_retry_after(get_header("Retry-After"))
            content_encoding = str(get_header("Content-Encoding", "") or "").strip().lower()
            if content_encoding == "gzip":
                # Bound the expanded body too; reading through EOF validates CRC
                # and rejects truncated streams before JSON/HTML parsing.
                with gzip.GzipFile(fileobj=io.BytesIO(content)) as compressed:
                    content = compressed.read(MAX_HTTP_RESPONSE_BYTES + 1)
                if len(content) > MAX_HTTP_RESPONSE_BYTES:
                    raise RuntimeError(
                        f"decoded response exceeded {MAX_HTTP_RESPONSE_BYTES} byte safety limit: {url}"
                    )
            elif content_encoding not in {"", "identity"}:
                raise ValueError(f"unsupported Content-Encoding: {content_encoding}")
        return HttpResponse(
            url=url,
            status_code=status_code,
            reason=reason,
            content=content,
            encoding=encoding,
            content_type=content_type,
            retry_after_seconds=retry_after_seconds,
        )

    @staticmethod
    def _parse_retry_after(value: Any) -> float | None:
        """Parse both HTTP Retry-After forms without trusting invalid values."""

        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        try:
            seconds = float(text)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(text)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                seconds = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return None
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return seconds

    def _is_retryable_response(self, url: str, status_code: int) -> bool:
        if status_code in self.retry_statuses:
            return True
        if status_code != 403:
            return False
        hostname = (urllib.parse.urlsplit(url).hostname or "").lower()
        return hostname in POE_NINJA_RETRYABLE_HOSTS

    def _retry_delay(
        self,
        attempt: int,
        response: HttpResponse | None,
        backoff: float,
    ) -> float:
        delay = backoff * (2**attempt)
        if response is not None and response.retry_after_seconds is not None:
            delay = max(delay, response.retry_after_seconds)
        if (
            response is not None
            and response.status_code == 403
            and self._is_retryable_response(response.url, response.status_code)
        ):
            delay = max(delay, MIN_POE_NINJA_403_RETRY_DELAY)
        return delay

    def _record_request_metric(
        self,
        request_url: str,
        started: float,
        attempts: int,
        response: HttpResponse | None = None,
        error: BaseException | None = None,
        route: str = "",
        tls_mode: str = "",
    ) -> None:
        metric = {
            "request_url": request_url,
            "final_url": response.url if response is not None else "",
            "status_code": response.status_code if response is not None else None,
            "content_type": response.content_type if response is not None else "",
            "content_bytes": response.content_bytes if response is not None else None,
            "attempts": attempts,
            "elapsed_ms": max(0, round((time.monotonic() - started) * 1000)),
            "error": f"{type(error).__name__}: {error}" if error is not None else "",
        }
        if route:
            metric["route"] = route
        if tls_mode:
            metric["tls_mode"] = tls_mode
        with self._metrics_lock:
            self._request_metrics.append(metric)

    def request_metrics(self) -> list[dict[str, Any]]:
        with self._metrics_lock:
            return [dict(metric) for metric in self._request_metrics]

    @staticmethod
    def _set_response_socket_timeout(response: Any, timeout: float) -> None:
        """Update the underlying socket for urllib and pooled HTTP responses."""

        fp = getattr(response, "fp", None)
        raw = getattr(fp, "raw", None)
        sock = getattr(raw, "_sock", None)
        settimeout = getattr(sock, "settimeout", None)
        if callable(settimeout):
            settimeout(max(0.1, timeout))

    def _read_response_content(
        self,
        response: Any,
        url: str,
        deadline: float,
        cancel_event: threading.Event,
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        read_chunk = getattr(response, "read1", None)
        if not callable(read_chunk):
            read_chunk = response.read

        while True:
            if cancel_event.is_set():
                raise RequestDeadlineExceeded(f"request cancelled after deadline: {url}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RequestDeadlineExceeded(f"response body exceeded deadline: {url}")
            self._set_response_socket_timeout(response, min(self.timeout, remaining))
            chunk = read_chunk(HTTP_READ_CHUNK_SIZE)
            if not chunk:
                # read1() can return EOF without raising for a truncated body.
                if isinstance(response, http.client.HTTPResponse) and response.length:
                    raise http.client.IncompleteRead(b"".join(chunks), response.length)
                return b"".join(chunks)
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_HTTP_RESPONSE_BYTES:
                raise RuntimeError(
                    f"response exceeded {MAX_HTTP_RESPONSE_BYTES} byte safety limit: {url}"
                )

    def _urlopen_once(
        self,
        url: str,
        timeout: float,
        deadline: float,
        cancel_event: threading.Event,
    ) -> HttpResponse:
        request = urllib.request.Request(url, headers=self._headers(), method="GET")
        is_https = urllib.parse.urlsplit(url).scheme.lower() == "https"

        def open_once(tls_mode: str) -> HttpResponse:
            open_kwargs: dict[str, Any] = {"timeout": timeout}
            if is_https and tls_mode == "tls12" and urllib.request.urlopen is _ORIG_URLOPEN:
                open_kwargs["context"] = self._get_ssl_context("tls12")
            try:
                # URL scheme/host are validated by get() before reaching this path.
                with urllib.request.urlopen(request, **open_kwargs) as response:  # nosec B310
                    content = self._read_response_content(
                        response,
                        url,
                        deadline,
                        cancel_event,
                    )
                    return self._decode_response(
                        url=response.geturl(),
                        status_code=response.status,
                        reason=response.reason,
                        headers=response.headers,
                        content=content,
                    )
            except urllib.error.HTTPError as exc:
                try:
                    content = self._read_response_content(
                        exc,
                        url,
                        deadline,
                        cancel_event,
                    )
                    return self._decode_response(
                        url=exc.url,
                        status_code=exc.code,
                        reason=exc.reason,
                        headers=exc.headers,
                        content=content,
                    )
                finally:
                    exc.close()

        try:
            return open_once("default")
        except (urllib.error.URLError, ssl.SSLError) as exc:
            if (
                not is_https
                or urllib.request.urlopen is not _ORIG_URLOPEN
                or cancel_event.is_set()
                or not _is_tls_compat_fallback_error(exc)
                or deadline - time.monotonic() <= 0.2
            ):
                raise
            if isinstance(cancel_event, _RequestCancel):
                cancel_event.tls_mode = "default->tls12"
            return open_once("tls12")

    def _acquire_connection(
        self,
        key: tuple[str, str, str, int, str],
        timeout: float,
        *,
        fresh: bool,
    ) -> tuple[http.client.HTTPConnection, bool]:
        proxy_url, scheme, host, port, tls_mode = key
        with self._pool_lock:
            if self._closed:
                raise RequestDeadlineExceeded("HTTP client closed")
            bucket = self._pool.get(key)
            while not fresh and bucket:
                conn = bucket.pop()
                if conn.sock is not None:
                    return conn, True
                conn.close()

        target_host, target_port = host, port
        proxy_tls = False
        if proxy_url:
            proxy = urllib.parse.urlsplit(proxy_url)
            proxy_tls = proxy.scheme == "https"
            if not proxy.hostname or proxy.scheme not in {"http", "https"}:
                raise ValueError("invalid HTTP proxy")
            target_host = proxy.hostname
            target_port = proxy.port or (443 if proxy_tls else 80)
        if scheme == "https" or proxy_tls:
            conn = http.client.HTTPSConnection(
                target_host,
                target_port,
                timeout=timeout,
                context=self._get_ssl_context(tls_mode),
            )
            if proxy_url and scheme == "https":
                conn.set_tunnel(host, port)
        else:
            conn = http.client.HTTPConnection(target_host, target_port, timeout=timeout)
        return conn, False

    def _release_connection(
        self,
        key: tuple[str, str, str, int, str],
        conn: http.client.HTTPConnection,
        cancel_event: _RequestCancel,
    ) -> None:
        # Detach before publishing: a late cancellation must never interrupt
        # a different request that has already checked out this connection.
        cancel_event.attach(None)
        with self._pool_lock:
            if not self._closed and not cancel_event.is_set() and conn.sock is not None:
                bucket = self._pool.setdefault(key, [])
                if len(bucket) < MAX_IDLE_CONNECTIONS_PER_ORIGIN:
                    bucket.append(conn)
                    return
        conn.close()

    def _pooled_request_single_hop(
        self,
        url: str,
        proxy_url: str,
        deadline: float,
        cancel_event: _RequestCancel,
    ) -> tuple[HttpResponse, str]:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        host_key = (scheme, host.lower(), port)
        tls_mode = self._get_host_tls_mode(host_key) if scheme == "https" else "default"
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        if proxy_url and scheme == "http":
            target = parsed._replace(fragment="").geturl()
        headers = self._headers()
        headers["Host"] = parsed.netloc

        def send_with_tls_mode(active_tls_mode: str) -> tuple[HttpResponse, str]:
            key = (proxy_url, scheme, host, port, active_tls_mode)
            for retry_stale in (False, True):
                remaining = deadline - time.monotonic()
                if cancel_event.is_set() or remaining <= 0:
                    raise RequestDeadlineExceeded(f"request attempt exceeded deadline: {url}")
                req_timeout = min(self.timeout, remaining)
                conn, reused = self._acquire_connection(key, req_timeout, fresh=retry_stale)
                cancel_event.attach(conn)
                keep_alive = False
                try:
                    if cancel_event.is_set():
                        raise RequestDeadlineExceeded(f"request cancelled: {url}")
                    if conn.sock is not None:
                        conn.sock.settimeout(req_timeout)
                    else:
                        conn.timeout = req_timeout
                    conn.request("GET", target, headers=headers)
                    if cancel_event.is_set():
                        raise RequestDeadlineExceeded(f"request cancelled: {url}")
                    with conn.getresponse() as response:
                        content = self._read_response_content(response, url, deadline, cancel_event)
                        decoded = self._decode_response(
                            url, response.status, response.reason, response.headers, content
                        )
                        location = str(response.headers.get("Location", "") or "").strip()
                        if cancel_event.is_set() or time.monotonic() >= deadline:
                            raise RequestDeadlineExceeded(f"request expired: {url}")
                        keep_alive = not response.will_close
                        return decoded, location
                except (
                    http.client.RemoteDisconnected,
                    ConnectionError,
                    http.client.CannotSendRequest,
                    ssl.SSLError,
                ):
                    # Retry a stale keep-alive socket once, always on a fresh one.
                    if not reused or cancel_event.is_set():
                        raise
                finally:
                    if keep_alive:
                        self._release_connection(key, conn, cancel_event)
                    else:
                        cancel_event.attach(None)
                        conn.close()
            raise RuntimeError(f"pooled request exhausted retries: {url}")

        if scheme == "https":
            cancel_event.tls_mode = tls_mode
        try:
            return send_with_tls_mode(tls_mode)
        except ssl.SSLError as exc:
            if (
                scheme != "https"
                or tls_mode != "default"
                or cancel_event.is_set()
                or not _is_tls_compat_fallback_error(exc)
                or deadline - time.monotonic() <= 0.2
            ):
                raise
            cancel_event.tls_mode = "default->tls12"
            try:
                result = send_with_tls_mode("tls12")
            except RequestDeadlineExceeded:
                if cancel_event.is_set():
                    raise
                raise exc
            self._set_host_tls_mode(host_key, "tls12")
            return result

    def _pooled_request_with_redirects(
        self,
        url: str,
        route_mode: str,
        proxy_url: str,
        deadline: float,
        cancel_event: _RequestCancel,
    ) -> HttpResponse:
        current_url = url
        for hop in range(MAX_HTTP_REDIRECTS + 1):
            parsed = urllib.parse.urlsplit(current_url)
            scheme = parsed.scheme.lower()
            host = parsed.hostname
            if scheme not in {"http", "https"} or not host or parsed.username is not None:
                raise ValueError("unsupported HTTP redirect or missing host")
            if hop and route_mode == "proxy":
                # A redirect may change the protocol, port or proxy exclusions.
                proxy_url = self._proxy_for_url(scheme, host, parsed.port or (443 if scheme == "https" else 80))
            active_proxy = proxy_url if route_mode == "proxy" else ""
            resp, location = self._pooled_request_single_hop(
                current_url, active_proxy, deadline, cancel_event
            )
            if resp.status_code not in REDIRECT_HTTP_STATUSES or not location:
                return resp
            current_url = urllib.parse.urljoin(current_url, location)
        raise RuntimeError(f"too many HTTP redirects (>{MAX_HTTP_REDIRECTS}): {url}")

    def _start_worker(self, name: str, cancel: _RequestCancel, target, *args, deadline: float | None = None) -> threading.Thread:
        def run() -> None:
            try:
                target(*args)
            finally:
                release_slot()

        def release_slot() -> None:
            with self._pool_lock:
                self._active.discard(cancel)
            self._worker_slots.release()

        with self._pool_lock:
            if self._closed:
                raise RequestDeadlineExceeded("HTTP client closed or worker limit reached")
        if deadline is None:
            acquired = self._worker_slots.acquire(blocking=False)
        else:
            acquired = self._worker_slots.acquire(
                timeout=min(1.0, max(0.0, deadline - time.monotonic()))
            )
        if not acquired:
            raise RequestDeadlineExceeded("HTTP client closed or worker limit reached")
        with self._pool_lock:
            if self._closed:
                self._worker_slots.release()
                raise RequestDeadlineExceeded("HTTP client closed or worker limit reached")
            self._active.add(cancel)
        worker = threading.Thread(target=run, name=name, daemon=True)
        try:
            worker.start()
        except BaseException:
            release_slot()
            raise
        return worker

    def _get_host_probe_lock(self, host_key: tuple[str, str, int]) -> threading.Lock:
        with self._route_lock:
            lock = self._host_probe_locks.get(host_key)
            if lock is None:
                lock = threading.Lock()
                self._host_probe_locks[host_key] = lock
            return lock

    def _race_direct_and_proxy(
        self,
        url: str,
        proxy_url: str,
        deadline: float,
        parent_cancel: _RequestCancel,
    ) -> tuple[str, HttpResponse]:
        """Race once per origin. A fast error must not outrank a good response."""
        results: queue.Queue[tuple[str, HttpResponse | BaseException]] = queue.Queue()
        cancels = {"direct": _RequestCancel(), "proxy": _RequestCancel()}

        def run_route(mode: str) -> None:
            try:
                resp = self._pooled_request_with_redirects(
                    url, mode, proxy_url, deadline, cancels[mode]
                )
                results.put((mode, resp))
            except BaseException as exc:
                results.put((mode, exc))

        fallback = None
        errors: dict[str, BaseException] = {}
        try:
            for mode, cancel in cancels.items():
                self._start_worker(f"poe2-http-race-{mode}", cancel, run_route, mode, deadline=deadline)
            for _ in cancels:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or parent_cancel.is_set():
                    raise RequestDeadlineExceeded(f"route selection expired: {url}")
                try:
                    mode, payload = results.get(timeout=remaining)
                except queue.Empty:
                    raise RequestDeadlineExceeded(f"route selection expired: {url}") from None
                if isinstance(payload, BaseException):
                    errors[mode] = payload
                elif payload.status_code < 400:
                    parent_cancel.route_note = mode
                    parent_cancel.tls_mode = cancels[mode].tls_mode
                    return mode, payload
                elif fallback is None or payload.retry_after_seconds is not None:
                    fallback = (mode, payload)
            if fallback is not None:
                mode, _ = fallback
                parent_cancel.route_note = mode
                parent_cancel.tls_mode = cancels[mode].tls_mode
                return fallback
            if "direct" in errors and "proxy" in errors:
                parent_cancel.route_note = (
                    f"direct({compact_text(errors['direct'], 60)})+proxy"
                )
            elif errors:
                only_mode = next(iter(errors))
                parent_cancel.route_note = only_mode
            for mode in ("proxy", "direct"):
                if cancels[mode].tls_mode:
                    parent_cancel.tls_mode = cancels[mode].tls_mode
                    break
            raise errors.get("proxy") or errors.get("direct") or RuntimeError(f"request failed: {url}")
        finally:
            for cancel in cancels.values():
                cancel.set()

    def _get_once(
        self,
        url: str,
        timeout: float,
        cancel_event: _RequestCancel | None = None,
    ) -> HttpResponse:
        cancel_event = cancel_event or _RequestCancel()
        deadline = time.monotonic() + timeout
        # Preserve custom urllib transports and proxies needing urllib handlers.
        if urllib.request.urlopen is not _ORIG_URLOPEN:
            return self._urlopen_once(url, timeout, deadline, cancel_event)

        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        proxy_url = self._proxy_for_url(scheme, host, port)
        if not proxy_url:
            cancel_event.route_note = "direct"
            return self._pooled_request_with_redirects(url, "direct", "", deadline, cancel_event)
        proxy = urllib.parse.urlsplit(proxy_url)
        if proxy.scheme not in {"http", "https"} or proxy.username is not None:
            cancel_event.route_note = "proxy"
            return self._urlopen_once(url, timeout, deadline, cancel_event)

        host_key = (scheme, host.lower(), port)
        probe_lock = self._get_host_probe_lock(host_key)
        if not probe_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise RequestDeadlineExceeded(f"route selection expired: {url}")
        try:
            if cancel_event.is_set() or time.monotonic() >= deadline:
                raise RequestDeadlineExceeded(f"route selection expired: {url}")
            chosen = self._host_routes.get(host_key)
            if chosen is None:
                if _is_direct_preferred_host(host):
                    direct_error: BaseException | None = None
                    try:
                        cancel_event.route_note = "direct"
                        resp = self._pooled_request_with_redirects(
                            url,
                            "direct",
                            "",
                            min(deadline, time.monotonic() + DIRECT_PREFERRED_PROBE_TIMEOUT),
                            cancel_event,
                        )
                    except (OSError, http.client.HTTPException) as exc:
                        resp = None
                        direct_error = exc
                    chosen = "direct"
                    if resp is None or resp.status_code >= 500:
                        chosen = "proxy"
                        cancel_event.route_note = (
                            f"direct({compact_text(direct_error, 60)})->proxy"
                            if direct_error is not None
                            else "proxy"
                        )
                        resp = self._pooled_request_with_redirects(
                            url, chosen, proxy_url, deadline, cancel_event
                        )
                        if resp.status_code < 400:
                            cancel_event.route_note = "proxy"
                else:
                    chosen, resp = self._race_direct_and_proxy(url, proxy_url, deadline, cancel_event)
                if resp.status_code < 400 and not cancel_event.is_set():
                    self._host_routes[host_key] = chosen
                return resp
        finally:
            probe_lock.release()

        # Only the first request probes. Keep ALL subsequent network I/O outside
        # the probe lock, including requests already queued during that probe.
        cancel_event.route_note = chosen
        try:
            resp = self._pooled_request_with_redirects(url, chosen, proxy_url, deadline, cancel_event)
        except (OSError, http.client.HTTPException):
            with probe_lock:
                if self._host_routes.get(host_key) == chosen:
                    self._host_routes.pop(host_key, None)
            raise
        if self._is_retryable_response(url, resp.status_code):
            with probe_lock:
                if self._host_routes.get(host_key) == chosen:
                    self._host_routes.pop(host_key, None)
        return resp

    def _get_once_with_deadline(self, url: str, timeout: float) -> HttpResponse:
        """Run one HTTP request behind a real wall-clock deadline.

        ``urlopen(timeout=...)`` only limits individual blocking socket operations.
        A large response that keeps delivering a few bytes can therefore make
        an unbounded body read run forever. A daemon worker lets the caller move
        on to fallback/error handling even when DNS, TLS, or a trickling response
        ignores that socket-level timeout.
        """

        result: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
        cancel_event = _RequestCancel()

        def request_worker() -> None:
            try:
                result.put((True, self._get_once(url, timeout, cancel_event)))
            except BaseException as exc:
                result.put((False, exc))

        worker = self._start_worker(
            "poe2-price-http", cancel_event, request_worker, deadline=time.monotonic() + timeout
        )
        worker.join(timeout)
        self._last_attempt_diag.route = cancel_event.route_note
        self._last_attempt_diag.tls_mode = cancel_event.tls_mode
        if worker.is_alive():
            cancel_event.set()
            raise RequestDeadlineExceeded(
                f"request attempt exceeded {timeout:.1f}s wall-clock deadline: {url}"
            )

        succeeded, value = result.get_nowait()
        if succeeded:
            return value
        raise value

    def get(
        self, url: str, *, deadline: float | None = None, retry: bool = True, **kwargs: Any
    ) -> HttpResponse:
        parsed_url = urllib.parse.urlsplit(str(url))
        if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.netloc:
            raise ValueError(
                f"unsupported HTTP URL scheme or missing host: {compact_text(url)}"
            )
        last_error: Exception | None = None
        last_response: HttpResponse | None = None
        request_started = time.monotonic()
        request_deadline = request_started + self.total_timeout
        if deadline is not None:
            request_deadline = min(request_deadline, deadline)
        retries = self.max_retries if retry else 0
        attempts = 0
        last_route = ""
        last_tls_mode = ""
        for attempt in range(retries + 1):
            attempts = attempt + 1
            remaining = request_deadline - time.monotonic()
            if remaining <= 0:
                last_error = TimeoutError(
                    f"request exceeded {self.total_timeout:.1f}s total time budget: {url}"
                )
                break
            self._last_attempt_diag.route = ""
            self._last_attempt_diag.tls_mode = ""
            try:
                response = self._get_once_with_deadline(
                    url,
                    min(self.timeout, remaining),
                )
                last_route = str(getattr(self._last_attempt_diag, "route", "") or "")
                last_tls_mode = str(getattr(self._last_attempt_diag, "tls_mode", "") or "")
                if response.status_code < 400:
                    self._record_request_metric(
                        url,
                        request_started,
                        attempts,
                        response=response,
                        route=last_route,
                        tls_mode=last_tls_mode,
                    )
                    return response
                if not self._is_retryable_response(url, response.status_code):
                    self._record_request_metric(
                        url,
                        request_started,
                        attempts,
                        response=response,
                        route=last_route,
                        tls_mode=last_tls_mode,
                    )
                    return response
                last_response = response
                last_error = RuntimeError(f"{response.status_code} {response.reason}: {url}")
            except RequestDeadlineExceeded as exc:
                # The daemon may still be unwinding a blocked DNS/TLS/socket call.
                # Do not create another worker for this URL; fallback sources can
                # proceed immediately and this leaves at most one orphan thread.
                last_route = str(getattr(self._last_attempt_diag, "route", "") or "")
                last_tls_mode = str(getattr(self._last_attempt_diag, "tls_mode", "") or "")
                last_error = exc
                break
            except Exception as exc:
                last_route = str(getattr(self._last_attempt_diag, "route", "") or "")
                last_tls_mode = str(getattr(self._last_attempt_diag, "tls_mode", "") or "")
                last_response = None
                last_error = exc
            if attempt < retries:
                delay = self._retry_delay(attempt, last_response, self.backoff)
                remaining = request_deadline - time.monotonic()
                if remaining <= 0:
                    last_error = TimeoutError(
                        f"request exceeded {self.total_timeout:.1f}s total time budget: {url}"
                    )
                    break
                delay = min(delay, remaining)
                diag_parts = [part for part in (last_route, last_tls_mode) if part]
                diag_suffix = f" [{' / '.join(diag_parts)}]" if diag_parts else ""
                print(
                    "[进度] 请求失败，"
                    f"{delay:.1f}s 后重试 {attempt + 1}/{self.max_retries}: "
                    f"{compact_text(url)} ({compact_text(last_error)}){diag_suffix}",
                    file=sys.stderr,
                    flush=True,
                )
                time.sleep(delay)
        if last_error is None:
            last_error = RuntimeError(f"request failed without an error: {url}")
        if _is_tls_compat_fallback_error(last_error):
            print(
                "[提示] HTTPS/TLS 加密校验持续失败（已自动尝试 TLS 1.2 兼容回退），"
                "请排查代理/加速器 TUN 模式、杀毒软件 HTTPS 扫描或切换网络后重试。",
                file=sys.stderr,
                flush=True,
            )
        self._record_request_metric(
            url,
            request_started,
            attempts,
            response=last_response,
            error=last_error,
            route=last_route,
            tls_mode=last_tls_mode,
        )
        raise last_error

    def get_json(self, url: str, **kwargs: Any) -> Any:
        response = self.get(url, **kwargs)
        return response.json()

    def get_json_once(self, url: str, *, deadline: float | None = None) -> Any:
        """Share an explicitly selected snapshot only within this build's client.

        The full URL includes provider, league and category. Parse a fresh object
        per reader so the tablet cache and ordinary price parser stay independent.
        """
        with self._pool_lock:
            future = self._shared_json.get(url)
            owner = future is None
            if owner:
                future = self._shared_json[url] = Future()
        if owner:
            def _fetch() -> None:
                try:
                    response = self.get(url)
                except BaseException as exc:
                    with self._pool_lock:
                        if self._shared_json.get(url) is future:
                            self._shared_json.pop(url, None)
                    future.set_exception(exc)
                else:
                    future.set_result(response)

            if deadline is None:
                _fetch()
            else:
                threading.Thread(
                    target=_fetch, name="poe2-http-shared-json", daemon=True
                ).start()
        timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
        try:
            response = future.result(timeout=timeout)
        except FutureTimeoutError:
            raise RequestDeadlineExceeded(f"shared request deadline expired: {url}") from None
        return response.json()
