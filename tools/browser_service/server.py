#!/usr/bin/env python3
"""Sandboxed headless browser for Tenazas (skill: browser).

Runs in its own container (docker-compose profile "browser"): no volumes, no
docker.sock, not on the host network, as a non-root user. Two endpoints, both
need "Authorization: Bearer $BROWSER_SERVICE_TOKEN":

  POST /snapshot {"url": ...}                 → {"title", "text", "url"}
  POST /act      {"url": ..., "steps": [...], "allowed_domains": [...]}
     steps: {"click": "visible text"} | {"fill": ["label or placeholder", "value"]} | {"wait_ms": n}
     Every step runs only while the page is on one of allowed_domains.

Private addresses (LAN, loopback, link-local, CGNAT) are refused in layers:
- every request the page starts goes through a route that resolves the host;
- the route fetches without following redirects and refuses a Location that
  points to a private address (Playwright calls a route only for the first URL
  of a redirect chain, so the chain is checked here);
- WebSockets to private addresses are closed; service workers are blocked;
- every request the context saw, redirect hops included, is audited after
  the run: if any went to a private address, no page content is returned.
"""

import hmac
import ipaddress
import json
import os
import re
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

TOKEN = os.environ.get("BROWSER_SERVICE_TOKEN", "")
PORT = int(os.environ.get("BROWSER_SERVICE_PORT", "8930"))
MAX_TEXT = 20_000
NAV_TIMEOUT_MS = 30_000
PLACEHOLDER_TOKENS = {"replace-with-random-32-byte-token", "changeme"}
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class PrivateAddress(ValueError):
    pass


def ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified
            or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT))


def host_is_private(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return True
    return any(ip_blocked(ipaddress.ip_address(info[4][0].split("%")[0])) for info in infos)


def host_allowed(url: str, domains: list[str]) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def _guard(route):
    url = route.request.url
    if url.startswith(("data:", "blob:", "about:")):
        return route.continue_()
    if not url.startswith(("http://", "https://")) or host_is_private(url):
        return route.abort()
    try:
        response = route.fetch(max_redirects=0)
    except Exception:
        return route.abort()
    if 300 <= response.status < 400:
        location = response.headers.get("location", "")
        if not location or host_is_private(urllib.parse.urljoin(url, location)):
            return route.abort()
    return route.fulfill(response=response)


def _ws_guard(ws):
    if host_is_private(ws.url.replace("ws://", "http://", 1).replace("wss://", "https://", 1)):
        ws.close()
    else:
        ws.connect_to_server()


def run(url: str, steps: list, allowed_domains: list[str] | None = None) -> dict:
    if host_is_private(url):
        raise PrivateAddress("private address refused")
    if steps and not allowed_domains:
        raise ValueError("steps need allowed_domains")
    domains = [d.strip().lower() for d in (allowed_domains or []) if d.strip()]
    seen: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            context = browser.new_context(accept_downloads=False, java_script_enabled=True,
                                          service_workers="block")
            context.on("request", lambda req: seen.append(req.url))
            context.route("**/*", _guard)
            context.route_web_socket(re.compile(".*"), _ws_guard)
            page = context.new_page()
            page.set_default_timeout(NAV_TIMEOUT_MS)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_load_state("networkidle", timeout=10_000)
            for step in steps:
                if not host_allowed(page.url, domains):
                    raise PermissionError(f"the page left the allowed domains: {page.url}")
                if "click" in step:
                    page.get_by_text(step["click"], exact=False).first.click()
                elif "fill" in step:
                    label, value = step["fill"]
                    field = page.get_by_label(label)
                    if field.count() == 0:
                        field = page.get_by_placeholder(label)
                    field.first.fill(value)
                elif "wait_ms" in step:
                    page.wait_for_timeout(min(int(step["wait_ms"]), 10_000))
                else:
                    raise ValueError(f"unknown step {step}")
            text = page.inner_text("body")[:MAX_TEXT]
            title, final_url = page.title(), page.url
        finally:
            browser.close()
    leaked = [u for u in seen if u.startswith(("http://", "https://")) and host_is_private(u)]
    if leaked or host_is_private(final_url):
        raise PrivateAddress("the page reached a private address; content withheld")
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


if __name__ == "__main__":
    if not TOKEN or TOKEN in PLACEHOLDER_TOKENS or len(TOKEN) < 32:
        raise SystemExit("BROWSER_SERVICE_TOKEN is required: at least 32 random characters "
                         "(openssl rand -hex 32), not the .env.example placeholder")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
