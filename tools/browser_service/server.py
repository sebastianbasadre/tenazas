#!/usr/bin/env python3
"""Sandboxed headless browser for Tenazas (skill: browser).

Runs in its own container (docker-compose profile "browser"): no volumes, no
docker.sock, not on the host network. Two endpoints, both need
"Authorization: Bearer $BROWSER_SERVICE_TOKEN":

  POST /snapshot {"url": ...}                 → {"title", "text", "url"}
  POST /act      {"url": ..., "steps": [...]} → {"title", "text", "url"}
     steps: {"click": "visible text"} | {"fill": ["label or placeholder", "value"]} | {"wait_ms": n}

Every request the page makes to a private address (LAN, loopback, link-local)
is aborted, so a public page cannot reach the NAS or the router through it.
"""

import hmac
import ipaddress
import json
import os
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

TOKEN = os.environ.get("BROWSER_SERVICE_TOKEN", "")
PORT = int(os.environ.get("BROWSER_SERVICE_PORT", "8930"))
MAX_TEXT = 20_000
NAV_TIMEOUT_MS = 30_000


def host_is_private(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return True
    return False


def _guard(route):
    url = route.request.url
    if url.startswith(("data:", "blob:", "about:")):
        return route.continue_()
    if not url.startswith(("http://", "https://")) or host_is_private(url):
        return route.abort()
    return route.continue_()


def run(url: str, steps: list) -> dict:
    if host_is_private(url):
        raise ValueError("private address refused")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            context = browser.new_context(accept_downloads=False, java_script_enabled=True)
            context.route("**/*", _guard)
            page = context.new_page()
            page.set_default_timeout(NAV_TIMEOUT_MS)
            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_load_state("networkidle", timeout=10_000)
            for step in steps:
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
            return {"title": page.title(), "text": text, "url": page.url}
        finally:
            browser.close()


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
            return self._send(200, run(str(body["url"]), steps))
        except (KeyError, ValueError) as exc:
            return self._send(400, {"error": str(exc)})
        except Exception as exc:  # playwright timeouts and page errors
            return self._send(502, {"error": str(exc)[:300]})

    def log_message(self, fmt, *args):
        print(f"[browser] {self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("BROWSER_SERVICE_TOKEN is required")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
