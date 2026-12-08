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

import hmac
import ipaddress
import json
import os
import select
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
MAX_HEAD = 65_536
IDLE_SECONDS = 60


class PrivateAddress(ValueError):
    pass


def ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified
            or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT))


def resolve_public(host: str, port: int) -> tuple:
    """Resolve once and return (family, sockaddr) to connect to. Raise
    PrivateAddress when the name does not resolve or any address is private."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, ValueError) as exc:
        raise PrivateAddress(f"cannot resolve {host}") from exc
    if not infos:
        raise PrivateAddress(f"cannot resolve {host}")
    for info in infos:
        if ip_blocked(ipaddress.ip_address(info[4][0].split("%")[0])):
            raise PrivateAddress(f"{host} resolves to a private address")
    return infos[0][0], infos[0][4]


def host_is_private(url: str) -> bool:
    """Early refusal before a navigation. The proxy is what enforces it."""
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        return True
    try:
        resolve_public(host, 443)
    except PrivateAddress:
        return True
    return False


def host_allowed(url: str, domains: list[str]) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


# ── Egress proxy ─────────────────────────────────────────────────────


def _relay(a: socket.socket, b: socket.socket) -> None:
    sockets = [a, b]
    while True:
        ready, _, _ = select.select(sockets, [], [], IDLE_SECONDS)
        if not ready:
            return
        for s in ready:
            data = s.recv(65_536)
            if not data:
                return
            (b if s is a else a).sendall(data)


def parse_proxy_request(head: bytes, rest: bytes) -> tuple[str, str, int, bytes]:
    """Return (method, host, port, bytes to send upstream first).

    CONNECT host:port opens a tunnel (HTTPS, WSS). An absolute-URI request
    (plain HTTP, WS) is rewritten to origin form with "Connection: close", so
    one upstream connection carries one request and a reused proxy connection
    can never send a request for another host to this address.
    """
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ", 2)
    if method.upper() == "CONNECT":
        host, _, port = target.rpartition(":")
        return "CONNECT", host.strip("[]"), int(port), rest
    parts = urllib.parse.urlsplit(target)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError("only absolute http:// URLs or CONNECT")
    path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    headers = [h for h in lines[1:]
               if not h.lower().startswith(("proxy-connection:", "connection:", "keep-alive:",
                                            "proxy-authorization:"))]
    first = ("\r\n".join([f"{method} {path} {version}", *headers, "Connection: close"])
             + "\r\n\r\n").encode("latin-1") + rest
    return method, parts.hostname, parts.port or 80, first


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(IDLE_SECONDS)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = client.recv(8192)
            if not chunk or len(buf) > MAX_HEAD:
                return
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        try:
            method, host, port, first = parse_proxy_request(head, rest)
        except ValueError:
            return client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        try:
            family, address = resolve_public(host, port)
        except PrivateAddress as exc:
            self.server.blocked.append(f"{host}:{port}")
            print(f"[browser] egress refused: {exc}", flush=True)
            return client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        try:
            upstream = socket.socket(family, socket.SOCK_STREAM)
            upstream.settimeout(IDLE_SECONDS)
            upstream.connect(address)  # the address that was checked, not a new lookup
        except OSError:
            return client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        with upstream:
            if method == "CONNECT":
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if first:
                upstream.sendall(first)
            _relay(client, upstream)


class EgressProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _ProxyHandler)
        self.blocked: list[str] = []
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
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
        if proxy.blocked:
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
