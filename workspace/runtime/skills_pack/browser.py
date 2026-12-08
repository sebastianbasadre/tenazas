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
import unicodedata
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


CLICK_VERBS = {"click", "clic", "clickeá", "hacé_clic"}
FILL_VERBS = {"fill", "completá", "escribí"}
WAIT_VERBS = {"wait", "esperá"}
# Only double quotes: a curly apostrophe (O’Brien) stays a letter, not an open quote.
_SMART_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u00ab": '"', "\u00bb": '"'})


def normalize_command(text: str) -> str:
    """NFC accents and straight quotes: phones send “smart” quotes and NFD accents."""
    return unicodedata.normalize("NFC", text or "").translate(_SMART_QUOTES)


def parse_steps(text: str) -> tuple[str, list[dict]]:
    """'navegador: URL | click "X" | fill "Campo" "valor"' → (url, steps).

    Errors never quote the step: it may hold a typed value, and the error is
    shown in the reply, which is stored in history and feedback.
    """
    parts = [p.strip() for p in normalize_command(text).split("|")]
    url_match = URL_RE.search(parts[0])
    if not url_match:
        raise ValueError("falta la URL")
    steps = []
    for number, part in enumerate(parts[1:], 1):
        if not part:
            continue
        try:
            tokens = shlex.split(part)
        except ValueError:
            raise ValueError(f"el paso {number} tiene comillas sin cerrar") from None
        verb = tokens[0].lower()
        if verb in CLICK_VERBS and len(tokens) == 2:
            steps.append({"click": tokens[1]})
        elif verb in FILL_VERBS and len(tokens) == 3:
            steps.append({"fill": [tokens[1], tokens[2]]})
        elif verb in WAIT_VERBS and len(tokens) == 2 and tokens[1].isdigit():
            steps.append({"wait_ms": min(int(tokens[1]), 10_000)})
        else:
            raise ValueError(f"no entiendo el paso {number}")
    return url_match.group(0), steps


# Every verb parse_steps types with, plus spellings close enough that the owner
# may have meant one: hiding too much in a log costs nothing.
_REDACT_VERBS = FILL_VERBS | {"completa", "escribi", "escribe", "type", "tipeá", "tipea"}


def _segment_verb(segment: str) -> str:
    """The first word as shlex reads it (f"ill", fi\\ll and 'fi'll are all "fill")."""
    segment = normalize_command(segment).strip()
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = re.sub(r"[\\\"']", "", segment).split()
    return tokens[0].lower() if tokens else ""


def _harmless_segment(segment: str) -> bool:
    """A segment that cannot carry a typed value: empty, a valid click or wait
    step, or at most two words none of which is a typing verb."""
    segment = normalize_command(segment).strip()
    if not segment:
        return True
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return False
    verb = tokens[0].lower() if tokens else ""
    if verb in _REDACT_VERBS:
        return False
    if (verb in CLICK_VERBS and len(tokens) == 2) or (verb in WAIT_VERBS and len(tokens) == 2):
        return True
    return len(tokens) <= 2


def redact_typed_values(text: str) -> str:
    """Hide what a browser step command may type, for logs, history and memory.

    When the part before the first "|" has a URL, every later segment must be
    harmless (_harmless_segment); otherwise only that first part is kept and
    the rest is replaced whole. That covers fill steps, typing verbs the parser
    does not know ("completar", "poné"), values with quotes or a "|" inside,
    and lines cut short. Hiding too much costs nothing: the skill itself gets
    the real text. A message without a URL before a "|", such as "escribí un
    poema", comes back unchanged.
    """
    if not isinstance(text, str) or "|" not in text:
        return text
    head, _, tail = text.partition("|")
    if not URL_RE.search(head):
        return text
    if all(_harmless_segment(part) for part in tail.split("|")):
        return text
    return f"{head.rstrip()} | [pasos ocultos: pueden incluir valores escritos]"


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
