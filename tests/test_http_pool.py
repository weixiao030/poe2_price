"""Loopback coverage for real keep-alive sockets and simultaneous route probes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import sys
import threading
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "物价补丁/tools"))
from price_sources import http_client as http


@contextmanager
def market():
    calls = []
    blocked = threading.Event()
    disconnected = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            calls.append((self.path, self.client_address[1]))
            if self.path == "/blocked":
                blocked.set()
                self.connection.settimeout(3)
                try:
                    if not self.rfile.read(1):
                        disconnected.set()
                except ConnectionError:
                    disconnected.set()
                except socket.timeout:
                    pass
                self.close_connection = True
                return
            if self.path.startswith("http://"):
                # This is the proxy half of a real race against the direct request.
                assert urlsplit(self.path).path == "/blocked"
                assert blocked.wait(2)
            redirect = self.path in {"/redirect", "/loop", "/bad"}
            body = b'{"price": 5}'
            self.send_response(302 if redirect else 200)
            if redirect:
                self.send_header("Location", {"/redirect": "prices?c=1#local",
                                               "/bad": "file:///invalid",
                                               "/loop": "/loop"}[self.path])
            self.send_header("Content-Length", str(len(body) + (3 if self.path == "/truncated" else 0)))
            if self.path == "/close":
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            if self.path in {"/stale", "/truncated"}:
                self.close_connection = True

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    client = http.RetryingRequests(max_retries=0, timeout=3)
    client._proxies = {}
    try:
        yield client, f"http://127.0.0.1:{server.server_port}", calls, disconnected
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        thread.join(3)


def test_keep_alive_stale_reconnect_and_server_close():
    with market() as (client, url, calls, _):
        assert client.get_json(url + "/prices") == {"price": 5}
        assert client.get(url + "/redirect").url.endswith("/prices?c=1#local")
        client.get(url + "/stale")
        assert [path for path, _ in calls] == ["/prices", "/redirect", "/prices?c=1", "/stale"]
        assert len({port for _, port in calls}) == 1
        assert client.get_json(url + "/close") == {"price": 5}
        assert calls[-1][1] != calls[0][1]
        assert not any(client._pool.values())
        assert all(entry["attempts"] == 1 for entry in client.request_metrics())


def test_truncated_body_and_invalid_redirects_are_rejected():
    with market() as (client, url, calls, _):
        with pytest.raises(IncompleteRead):
            client.get(url + "/truncated")
        assert not any(client._pool.values())
        with pytest.raises(ValueError, match="unsupported"):
            client.get(url + "/bad")
        with pytest.raises(RuntimeError, match="too many"):
            client.get(url + "/loop")
        assert sum(path == "/loop" for path, _ in calls) == http.MAX_HTTP_REDIRECTS + 1


def test_deadline_interrupts_the_socket_and_does_not_pool_it():
    with market() as (client, url, _, disconnected):
        client.timeout = 0.25
        with pytest.raises(TimeoutError):
            client.get(url + "/blocked")
        assert disconnected.wait(1)
        assert not any(client._pool.values())
        assert client.get_json(url + "/normal") == {"price": 5}
        client.close()
        assert not client._pool


def test_proxy_wins_real_race_and_stops_direct_connection(monkeypatch):
    with market() as (client, url, calls, disconnected):
        client._proxies = {"http": url}
        client._bypass_patterns = ()
        monkeypatch.setattr(http, "_is_direct_preferred_host", lambda host: False)
        assert client.get_json(url + "/blocked") == {"price": 5}
        assert disconnected.wait(1)
        assert list(client._host_routes.values()) == ["proxy"]
        assert client.get_json(url + "/blocked") == {"price": 5}
        assert sum(path == "/blocked" for path, _ in calls) == 1
        ports = [port for path, port in calls if path.startswith("http://")]
        assert len(ports) == 2 and ports[0] == ports[1]


def test_queued_requests_do_not_hold_probe_lock_and_fast_error_does_not_win(monkeypatch):
    client = http.RetryingRequests(max_retries=0, timeout=5)
    client._proxies = {"https": "http://proxy.invalid"}
    client._bypass_patterns = ()
    started, release = threading.Event(), threading.Event()
    parallel = threading.Barrier(3, timeout=3)
    routes = []

    def fetch(url, route, proxy_url, deadline, cancel_event):
        routes.append(route)
        if url.endswith("/first"):
            if route == "proxy":
                started.set()
                return http.HttpResponse(url, 403, "Forbidden", b"")
            assert release.wait(3)
        else:
            parallel.wait()
        return http.HttpResponse(url, 200, "OK", b"{}")

    monkeypatch.setattr(client, "_pooled_request_with_redirects", fetch)
    try:
        with ThreadPoolExecutor(4) as pool:
            first = pool.submit(client.get, "https://poe.ninja/first")
            assert started.wait(2)
            jobs = [pool.submit(client.get, f"https://poe.ninja/{i}") for i in range(3)]
            release.set()
            assert first.result().status_code == 200
            assert all(job.result().status_code == 200 for job in jobs)
        assert routes.count("direct") == 4 and routes.count("proxy") == 1
        assert list(client._host_routes.values()) == ["direct"]
    finally:
        client.close()


def test_one_snapshot_per_full_url_separate_json_for_each_consumer():
    with market() as (client, url, calls, _):
        snapshot = url + "/prices?league=New&type=UniqueTablets"
        with ThreadPoolExecutor(8) as pool:
            responses = list(pool.map(client.get_json_once, [snapshot] * 8))
        responses[0]["price"] = 0
        assert responses[-1]["price"] == 5
        assert client.get_json_once(snapshot.replace("New", "Old"))["price"] == 5
        assert len(calls) == len(client.request_metrics()) == 2
        client.get_json(snapshot)
        assert len(calls) == 3  # ordinary live reads are never cached


def test_slow_workers_are_bounded_and_close_interrupts_all(monkeypatch):
    monkeypatch.setattr(http, "MAX_HTTP_WORKERS", 2)
    client = http.RetryingRequests(max_retries=0)
    release = threading.Event()
    cancels = [http._RequestCancel() for _ in range(3)]
    running = [client._start_worker("test-worker", cancel, release.wait, 3) for cancel in cancels[:2]]
    try:
        with pytest.raises(http.RequestDeadlineExceeded, match="worker limit"):
            client._start_worker("extra-worker", cancels[2], release.wait, 3)
        client.close()
        assert all(cancel.is_set() for cancel in cancels[:2])
    finally:
        release.set()
        for thread in running:
            thread.join(3)
    assert not client._active
    assert not any(thread.is_alive() for thread in running)


def test_direct_preferred_site_remembers_working_proxy(monkeypatch):
    client = http.RetryingRequests(max_retries=0)
    client._proxies = {"https": "http://proxy.invalid"}
    client._bypass_patterns = ()
    routes = []

    def fetch(url, route, proxy_url, deadline, cancel_event):
        routes.append(route)
        if route == "direct":
            raise ConnectionError("direct route unavailable")
        return http.HttpResponse(url, 200, "OK", b"{}")

    monkeypatch.setattr(client, "_pooled_request_with_redirects", fetch)
    try:
        for _ in range(2):
            assert client.get_json("https://poecurrency.top/api/summary") == {}
        assert routes == ["direct", "proxy", "proxy"]
    finally:
        client.close()


def test_proxy_exceptions_are_local_and_port_specific(monkeypatch):
    client = http.RetryingRequests()
    client._proxies = {"https": "127.0.0.1:1234"}
    client._bypass_patterns = ("<local>", ".local.test", "127.*", "api.example:8443", "[::1]:443")
    monkeypatch.setattr(http.urllib.request, "proxy_bypass", lambda host: pytest.fail("slow proxy lookup"))
    for host, port in [("intranet", 443), ("cdn.local.test", 443), ("127.0.0.1", 80),
                       ("api.example", 8443), ("::1", 443)]:
        assert not client._proxy_for_url("https", host, port)
    for host in ("poe.ninja", "api.example", "notlocal.test"):
        assert client._proxy_for_url("https", host, 443) == "http://127.0.0.1:1234"
