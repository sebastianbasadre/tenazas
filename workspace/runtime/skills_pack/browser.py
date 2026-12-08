"""#10 browser: read pages that need JavaScript; act on them only with approval.

ClawHub's Agent Browser and community Playwright skills run a browser inside
the agent's own environment, with whatever access the agent has; the
scanner flags most of them as Suspicious. Here the browser lives in its own
container (tools/browser_service, compose profile "browser") with no volumes
and no docker.sock, and refuses LAN addresses. Tenazas only talks to it over
HTTP with a shared token.

- "abrí en el navegador https://…"  → text snapshot of the rendered page (read only)
- "navegador: https://… | click \"Ingresar\" | fill \"Email\" \"x@y.com\""
  → a proposal; the steps run only after approval, and only while the page is
    on a domain listed in TENAZAS_BROWSER_ACTION_DOMAINS (the service checks it
    before every step, so a click that leaves the domain stops the run).
    Typed values never appear in the proposal text.
"""

from __future__ import annotations

import os
import re
import shlex
import urllib.parse

from . import common

SKILL = "skill:browser"
URL_RE = re.compile(r"https?://[^\s|<>\"']+")


def _service() -> tuple[str, dict]:
    url = os.environ.get("TENAZAS_BROWSER_URL", "http://127.0.0.1:8930").rstrip("/")
    token = os.environ.get("BROWSER_SERVICE_TOKEN", "").strip()
    if not token:
        raise PermissionError("falta BROWSER_SERVICE_TOKEN")
    return url, {"Authorization": f"Bearer {token}"}


def action_domains() -> set[str]:
    return {d.strip().lower() for d in os.environ.get("TENAZAS_BROWSER_ACTION_DOMAINS", "").split(",")
            if d.strip()}


def domain_allowed(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in action_domains())


def parse_steps(text: str) -> tuple[str, list[dict]]:
    """'navegador: URL | click "X" | fill "Campo" "valor"' → (url, steps)."""
    parts = [p.strip() for p in text.split("|")]
    url_match = URL_RE.search(parts[0])
    if not url_match:
        raise ValueError("falta la URL")
    steps = []
    for part in parts[1:]:
        if not part:
            continue
        tokens = shlex.split(part)
        verb = tokens[0].lower()
        if verb in ("click", "clic", "clickeá", "hacé_clic") and len(tokens) == 2:
            steps.append({"click": tokens[1]})
        elif verb in ("fill", "completá", "escribí") and len(tokens) == 3:
            steps.append({"fill": [tokens[1], tokens[2]]})
        elif verb in ("wait", "esperá") and len(tokens) == 2 and tokens[1].isdigit():
            steps.append({"wait_ms": min(int(tokens[1]), 10_000)})
        else:
            raise ValueError(f"no entiendo el paso \"{part}\"")
    return url_match.group(0), steps


_FILL_VERBS = ("fill", "completá", "escribí")


def is_step_command(text: str) -> bool:
    """A browser step command: "navegador: URL | paso | paso"."""
    head = (text or "").split("|", 1)[0]
    return "|" in (text or "") and bool(URL_RE.search(head)) and "navegador" in text.lower()


def redact_typed_values(text: str) -> str:
    """Hide the value of every fill step of a browser step command.

    Any other message comes back unchanged: "escribí un poema" is not a step.
    A fill segment that does not parse is hidden whole, so a value with
    escaped quotes never leaks partly.
    """
    if not isinstance(text, str) or not is_step_command(text):
        return text
    parts = text.split("|")
    out = [parts[0]]
    for part in parts[1:]:
        words = part.strip().split(None, 1)
        if not words or words[0].lower() not in _FILL_VERBS:
            out.append(part)
            continue
        try:
            tokens = shlex.split(part)
            label = tokens[1] if len(tokens) >= 2 else "?"
        except ValueError:
            label = "?"
        out.append(f' {words[0]} "{label}" "•••" ')
    return "|".join(out)


def describe_steps(steps: list[dict]) -> str:
    """Human-readable steps. Typed values are hidden: they may be passwords, and this
    text is stored in the approval queue, its log and the Telegram message."""
    out = []
    for step in steps:
        if "click" in step:
            out.append(f'click "{step["click"]}"')
        elif "fill" in step:
            out.append(f'fill "{step["fill"][0]}" "•••"')
        elif "wait_ms" in step:
            out.append(f"wait {step['wait_ms']}")
    return "; ".join(out)


def snapshot(url: str) -> dict:
    base, headers = _service()
    status, body = common.http_json(f"{base}/snapshot", method="POST", headers=headers,
                                    body={"url": url}, timeout=60)
    if status != 200 or not isinstance(body, dict):
        raise OSError(f"el navegador respondió {status}: {str(body)[:200]}")
    return body


def run_steps(payload: dict) -> str:
    """Runs only after approval."""
    if not domain_allowed(payload["url"]):
        raise PermissionError("ese dominio no está en TENAZAS_BROWSER_ACTION_DOMAINS")
    base, headers = _service()
    status, body = common.http_json(f"{base}/act", method="POST", headers=headers,
                                    body={"url": payload["url"], "steps": payload["steps"],
                                          "allowed_domains": sorted(action_domains())}, timeout=120)
    if status != 200 or not isinstance(body, dict):
        raise OSError(f"el navegador respondió {status}: {str(body)[:200]}")
    return f"Listo. La página quedó en: {body.get('title', '')}\n{body.get('text', '')[:1500]}"


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    try:
        if "|" in query:
            url, steps = parse_steps(query)
            if common.is_private_url(url):
                return common.failure(SKILL, "El navegador no entra a la red local.", "private_url")
            if not steps:
                return common.failure(SKILL, "No hay pasos después de la URL.", "no_steps")
            if not domain_allowed(url):
                return common.failure(SKILL, "Para hacer clics o completar campos, el dominio tiene que "
                                             "estar en TENAZAS_BROWSER_ACTION_DOMAINS.", "domain_not_allowed")
            described = describe_steps(steps)
            aid = common.propose("browser", "run_steps", {"url": url, "steps": steps},
                                 f"Navegador en {urllib.parse.urlsplit(url).hostname}: {described}",
                                 risk_level="high")
            # The approval message truncates its text; the full step list is shown here.
            return common.result(SKILL, common.proposal_text(f"en {url}: {described}", aid))
        m = URL_RE.search(query)
        if not m:
            return common.failure(SKILL, "Pasame la URL que querés que abra.", "no_url")
        url = m.group(0)
        if common.is_private_url(url):
            return common.failure(SKILL, "El navegador no entra a la red local.", "private_url")
        page = snapshot(url)
        text = page.get("text", "")[:3000]
        return common.result(SKILL, f"{page.get('title', url)}\n{text}\n\nFuente: {url}")
    except ValueError as exc:
        return common.failure(SKILL, f"Formato: navegador: URL | click \"Texto\" | fill \"Campo\" \"valor\" ({exc})",
                              "bad_steps")
    except PermissionError as exc:
        return common.failure(SKILL, f"Navegador no configurado: {exc}.", "not_configured")
    except OSError as exc:
        return common.failure(SKILL, f"No pude usar el navegador: {exc}", "browser_error")
