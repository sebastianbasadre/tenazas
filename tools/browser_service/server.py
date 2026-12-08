#!/usr/bin/env python3
"""Sandboxed headless browser for Tenazas (skill: browser).

Runs in its own container (docker-compose profile "browser"): no volumes, no
docker.sock, not on the host network, as a non-root user. Two endpoints, both
need "Authorization: Bearer $BROWSER_SERVICE_TOKEN":

  POST /snapshot {"url": ...}                 → {"title", "text", "url"}
  POST /act      {"url": ..., "steps": [...], "allowed_domains": [...]}
     steps: {"click": "visible text"} | {"fill": ["label or placeholder", "value"]} | {"wait_ms": n}
     Every step runs only while the page is on one of allowed_domains.

Private addresses (LAN, loopback, link-local, CGNAT) are refused by an egress
proxy that every connection of Chromium goes through (EgressProxy below):
it resolves the name once, refuses it when any address is private, and
connects to the address it checked. Redirect hops, WebSockets, fetches from
scripts and DNS answers that change on the second lookup all pass through it,
because Chromium never resolves or connects on its own. QUIC and non-proxied
WebRTC are off so nothing leaves outside the proxy. If the page tried a
private address, no page content is returned.
"""

import contextlib
import hmac
import ipaddress
import json
import os
import selectors
import socket
import socketserver
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

TOKEN = os.environ.get("BROWSER_SERVICE_TOKEN", "")
PORT = int(os.environ.get("BROWSER_SERVICE_PORT", "8930"))
MAX_TEXT = 20_000
NAV_TIMEOUT_MS = 30_000
PLACEHOLDER_TOKENS = {"replace-with-random-32-byte-token", "changeme"}
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_SITE_LOCAL = ipaddress.ip_network("fec0::/10")
MAX_HEAD = 65_536
IDLE_SECONDS = 60


class PrivateAddress(ValueError):
    pass


class Unresolvable(OSError):
    """A name with no address: a dead third-party domain, not an attack."""


def ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified
            or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT)
            or (isinstance(ip, ipaddress.IPv6Address) and ip in _SITE_LOCAL))


def resolve_public(host: str, port: int) -> list[tuple]:
    """Resolve once and return the (family, sockaddr) list to connect to.
    Raise PrivateAddress when any address is private, Unresolvable when none."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, ValueError) as exc:
        raise Unresolvable(f"cannot resolve {host}") from exc
    if not infos:
        raise Unresolvable(f"cannot resolve {host}")
    for info in infos:
        if ip_blocked(ipaddress.ip_address(info[4][0].split("%")[0])):
            raise PrivateAddress(f"{host} resolves to a private address")
    return [(info[0], info[4]) for info in infos]


def host_is_private(url: str) -> bool:
    """Early refusal before a navigation. The proxy is what enforces it.
    A name that does not resolve is refused here too: there is nothing to open."""
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        return True
    try:
        resolve_public(host, 443)
    except (PrivateAddress, Unresolvable):
        return True
    return False


def host_allowed(url: str, domains: list[str]) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


# ── Egress proxy ─────────────────────────────────────────────────────


def _relay(client: socket.socket, upstream: socket.socket, *, both_ways: bool) -> None:
    """Copy bytes until a side closes or IDLE_SECONDS pass.

    both_ways=False (plain HTTP, the request already sent whole) copies only
    upstream → client, and stops as soon as the client sends anything: that is
    a next request on a reused connection, which must not go to this upstream
    nor wait behind it. The client then retries on a new connection.
    """
    with selectors.DefaultSelector() as sel:  # epoll on Linux: no 1024-descriptor limit
        sel.register(upstream, selectors.EVENT_READ, client)
        sel.register(client, selectors.EVENT_READ, upstream if both_ways else None)
        while True:
            events = sel.select(IDLE_SECONDS)
            if not events:
                return
            for key, _ in events:
                if key.data is None:  # client spoke on a one-way relay
                    return
                data = key.fileobj.recv(65_536)
                if not data:
                    return
                key.data.sendall(data)


def parse_proxy_request(head: bytes, rest: bytes) -> tuple[str, str, int, bytes, int]:
    """Return (method, host, port, bytes to send upstream first, body bytes still to read).

    CONNECT host:port opens a tunnel (HTTPS, WSS). An absolute-URI request
    (plain HTTP) is rewritten to origin form with "Connection: close" and sent
    whole; after it only the response is relayed and the client connection is
    closed, so a reused proxy connection never carries a request for another
    host to this address. A chunked request body is refused (browsers send
    Content-Length).
    """
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ", 2)
    if method.upper() == "CONNECT":
        host, _, port = target.rpartition(":")
        return "CONNECT", host.strip("[]"), int(port), rest, 0
    parts = urllib.parse.urlsplit(target)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError("only absolute http:// URLs or CONNECT")
    path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    headers = [h for h in lines[1:]
               if not h.lower().startswith(("proxy-connection:", "connection:", "keep-alive:",
                                            "proxy-authorization:"))]
    if any(h.lower().startswith("transfer-encoding:") for h in headers):
        raise ValueError("chunked request bodies are not supported")
    length = 0
    for h in headers:
        if h.lower().startswith("content-length:"):
            length = int(h.split(":", 1)[1].strip())
    if len(rest) > length:
        raise ValueError("pipelined requests are not supported")
    first = ("\r\n".join([f"{method} {path} {version}", *headers, "Connection: close"])
             + "\r\n\r\n").encode("latin-1") + rest
    return method, parts.hostname, parts.port or 80, first, length - len(rest)


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        with contextlib.suppress(OSError):  # resets and timeouts are routine for a browser proxy
            self._handle(self.request)

    def _handle(self, client: socket.socket) -> None:
        client.settimeout(IDLE_SECONDS)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = client.recv(8192)
            if not chunk or len(buf) > MAX_HEAD:
                return
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        try:
            method, host, port, first, body_left = parse_proxy_request(head, rest)
        except ValueError:
            return client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        try:
            addresses = resolve_public(host, port)
        except PrivateAddress as exc:
            if not self.server.closed:
                self.server.blocked.append(f"{host}:{port}")
            print(f"[browser] egress refused: {exc}", flush=True)
            return client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        except Unresolvable:
            return client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        upstream = None
        for family, address in addresses:  # only addresses that were checked; no new lookup
            candidate = None
            try:
                candidate = socket.socket(family, socket.SOCK_STREAM)
                candidate.settimeout(IDLE_SECONDS)
                candidate.connect(address)
                upstream = candidate
                break
            except OSError:
                if candidate is not None:
                    candidate.close()
        if upstream is None:
            return client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        with upstream:
            if method == "CONNECT":
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if first:
                    upstream.sendall(first)
                return _relay(client, upstream, both_ways=True)
            upstream.sendall(first)
            while body_left > 0:
                chunk = client.recv(min(body_left, 65_536))
                if not chunk:
                    return
                upstream.sendall(chunk)
                body_left -= len(chunk)
            _relay(client, upstream, both_ways=False)
        # Returning closes the client connection: one plain-HTTP request per connection.


class EgressProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _ProxyHandler)
        self.blocked: list[str] = []
        self.closed = False
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self.closed = True
        self.shutdown()
        self.server_close()


# ── Browser ──────────────────────────────────────────────────────────


def _guard(route):
    url = route.request.url
    if url.startswith(("data:", "blob:", "about:", "http://", "https://")):
        return route.continue_()  # the egress proxy decides on the address
    return route.abort()


def launch_options(proxy_url: str) -> dict:
    return {
        "proxy": {"server": proxy_url},
        "args": [
            "--disable-dev-shm-usage",
            "--proxy-bypass-list=<-loopback>",  # loopback goes through the proxy too
            "--disable-quic",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ],
    }


def run(url: str, steps: list, allowed_domains: list[str] | None = None) -> dict:
    if host_is_private(url):
        raise PrivateAddress("private address refused")
    if steps and not allowed_domains:
        raise ValueError("steps need allowed_domains")
    domains = [d.strip().lower() for d in (allowed_domains or []) if d.strip()]

    def require_allowed(page):
        if not host_allowed(page.url, domains):
            raise PermissionError(f"the page left the allowed domains: {page.url}")

    with EgressProxy() as proxy, sync_playwright() as pw:
        browser = pw.chromium.launch(**launch_options(proxy.url))
        try:
            context = browser.new_context(accept_downloads=False, java_script_enabled=True,
                                          service_workers="block")
            context.route("**/*", _guard)
            page = context.new_page()
            page.set_default_timeout(NAV_TIMEOUT_MS)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_load_state("networkidle", timeout=10_000)
            for step in steps:
                require_allowed(page)
                if "click" in step:
                    page.get_by_text(step["click"], exact=False).first.click()
                    page.wait_for_load_state("domcontentloaded")
                elif "fill" in step:
                    label, value = step["fill"]
                    field = page.get_by_label(label)
                    if field.count() == 0:
                        field = page.get_by_placeholder(label)
                    target = field.first
                    target.wait_for(state="visible")
                    require_allowed(page)  # again, right before typing
                    target.fill(value)
                elif "wait_ms" in step:
                    page.wait_for_timeout(min(int(step["wait_ms"]), 10_000))
                else:
                    raise ValueError(f"unknown step {step}")
            text = page.inner_text("body")[:MAX_TEXT]
            title, final_url = page.title(), page.url
        finally:
            browser.close()
        blocked = list(proxy.blocked)  # browser closed: no new page connections
    if blocked:
        raise PrivateAddress("the page tried to reach a private address; content withheld")
    return {"title": title, "text": text, "url": final_url}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        if not TOKEN or not hmac.compare_digest(auth, f"Bearer {TOKEN}"):
            return self._send(401, {"error": "unauthorized"})
        if self.path not in ("/snapshot", "/act"):
            return self._send(404, {"error": "not found"})
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 100_000)
            body = json.loads(self.rfile.read(length) or b"{}")
            steps = body.get("steps", []) if self.path == "/act" else []
            domains = body.get("allowed_domains", []) if self.path == "/act" else []
            return self._send(200, run(str(body["url"]), steps, domains))
        except PermissionError as exc:
            return self._send(403, {"error": str(exc)})
        except (KeyError, ValueError) as exc:
            return self._send(400, {"error": str(exc)})
        except Exception as exc:  # playwright timeouts and page errors
            return self._send(502, {"error": str(exc)[:300]})

    def log_message(self, fmt, *args):
        print(f"[browser] {self.address_string()} {fmt % args}", flush=True)


def token_ok(token: str) -> bool:
    return bool(token) and token not in PLACEHOLDER_TOKENS and len(token) >= 32


if __name__ == "__main__":
    if not token_ok(TOKEN):
        raise SystemExit("BROWSER_SERVICE_TOKEN is required: at least 32 random characters "
                         "(openssl rand -hex 32), not the .env.example placeholder")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
