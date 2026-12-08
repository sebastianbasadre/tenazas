"""Shared helpers for the skills pack.

Every skill handler returns the same dict shape as skill_executor.execute_skill:
    {"skill", "success", "output", "raw", "destructive", "error"}

Write actions never run inside a handler. A handler that wants to change
something outside Tenazas calls ``propose()``: the action and its payload are
stored, an approval button is sent through approval_queue, and the action runs
only from ``approvals.run_approved()`` after the owner taps "Aprobar".
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

DEFAULT_STATE_DIR = "/home/tenazas/.openclaw/state/skills_pack"
HTTP_TIMEOUT = 15
USER_AGENT = "Tenazas/1.0 (+local assistant)"


def state_dir() -> Path:
    """Directory for the pack's own state. Overridable for tests."""
    path = Path(os.environ.get("TENAZAS_SKILLS_PACK_STATE", DEFAULT_STATE_DIR))
    path.mkdir(parents=True, exist_ok=True)
    return path


def result(skill: str, output: str, *, success: bool = True, raw: str = "",
           destructive: bool = False, error: str | None = None) -> dict:
    return {
        "skill": skill,
        "success": success,
        "output": output,
        "raw": raw,
        "destructive": destructive,
        "error": error,
    }


def failure(skill: str, output: str, error: str) -> dict:
    return result(skill, output, success=False, error=error)


def log(event: dict) -> None:
    event = dict(event)
    event["ts"] = datetime.now().astimezone().isoformat()
    try:
        with open(state_dir() / "skills_pack.log", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


# ── HTTP ────────────────────────────────────────────────────────────


PRIVATE_HOST_RE = re.compile(
    r"^(?:localhost|127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|169\.254\.|"
    r"::1$|::$|f[cd][0-9a-f]{0,2}:|fe80:|0\.0\.0\.0|0$|.*\.local$|.*\.lan$|.*\.internal$)", re.I)


def is_private_url(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    return not host or bool(PRIVATE_HOST_RE.match(host))


class _PublicOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect from a public page into the LAN (SSRF)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if is_private_url(newurl):
            raise urllib.error.URLError(f"redirect to a private address refused: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url: str, *, params: dict | None = None, headers: dict | None = None,
             timeout: int = HTTP_TIMEOUT, max_bytes: int = 2_000_000,
             public_only: bool = False) -> tuple[int, str]:
    """GET a URL. Returns (status, body). Raises OSError on network failure.

    public_only: refuse private addresses, also when reached by a redirect.
    Use it for any URL that came from a message rather than from config.
    """
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    if public_only and is_private_url(url):
        raise urllib.error.URLError(f"private address refused: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    opener = (urllib.request.build_opener(_PublicOnlyRedirects) if public_only
              else urllib.request.build_opener())
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(max_bytes).decode(resp.headers.get_content_charset() or "utf-8", "replace")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(200_000).decode("utf-8", "replace")


def http_json(url: str, *, method: str = "GET", params: dict | None = None,
              headers: dict | None = None, body: dict | list | None = None,
              timeout: int = HTTP_TIMEOUT) -> tuple[int, object]:
    """Request JSON. Returns (status, parsed body or raw text)."""
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        status = exc.code
    try:
        return status, json.loads(text) if text else None
    except json.JSONDecodeError:
        return status, text


# ── Local model ─────────────────────────────────────────────────────


def local_llm(prompt: str, *, role: str = "heavy", max_chars: int = 12_000,
              timeout: int = 120) -> str | None:
    """Ask the HomeLab Ollama. Returns None when it is unreachable.

    Local only: content summarised here (pages, PDFs, notes) never leaves the LAN.
    """
    try:
        from runtime_config import OLLAMA_GPU_URL
    except ImportError:  # pragma: no cover - package import path
        from workspace.runtime.runtime_config import OLLAMA_GPU_URL
    models = {
        "fast": os.environ.get("TENAZAS_PACK_MODEL_FAST", "qwen2.5:7b"),
        "heavy": os.environ.get("TENAZAS_PACK_MODEL_HEAVY", "qwen2.5:32b"),
    }
    payload = {
        "model": models.get(role, models["fast"]),
        "prompt": prompt[:max_chars],
        "stream": False,
        "options": {"temperature": 0.2},
    }
    try:
        status, body = http_json(f"{OLLAMA_GPU_URL}/api/generate", method="POST",
                                 body=payload, timeout=timeout)
    except OSError as exc:
        log({"event": "llm_unreachable", "error": str(exc)})
        return None
    if status != 200 or not isinstance(body, dict):
        log({"event": "llm_error", "status": status})
        return None
    return (body.get("response") or "").strip() or None


# ── Proposals (writes behind approval) ──────────────────────────────

PENDING_FILE = "pending_actions.json"
PROPOSAL_TTL = 1800  # matches approval_queue.EXPIRATION_SECONDS


def _load_pending() -> dict:
    path = state_dir() / PENDING_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_pending(data: dict) -> None:
    now = time.time()
    data = {k: v for k, v in data.items() if v.get("expires_at", now + 1) > now - 86400}
    (state_dir() / PENDING_FILE).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def propose(skill: str, op: str, payload: dict, summary: str, *,
            risk_level: str = "medium") -> str:
    """Queue a write action for owner approval. Returns the approval id."""
    try:
        from approval_queue import enqueue
    except ImportError:  # pragma: no cover
        from workspace.runtime.approval_queue import enqueue
    action_name = f"pack:{skill}:{op}"
    approval_id = enqueue(action_name, target=summary[:120], context=summary,
                          risk_level=risk_level)
    pending = _load_pending()
    pending[approval_id] = {
        "skill": skill,
        "op": op,
        "payload": payload,
        "summary": summary,
        "created_at": time.time(),
        "expires_at": time.time() + PROPOSAL_TTL,
    }
    _save_pending(pending)
    log({"event": "proposed", "id": approval_id, "action": action_name})
    return approval_id


def take_pending(approval_id: str) -> dict | None:
    """Remove and return a stored proposal, so it can run at most once."""
    pending = _load_pending()
    item = pending.pop(approval_id, None)
    _save_pending(pending)
    return item


def proposal_text(summary: str, approval_id: str) -> str:
    # approval_queue.approve_by_text matches the action name or target, not the id,
    # so only the button is offered here.
    return (f"Propuesta lista: {summary}\n"
            f"No se ejecuta hasta que la apruebes con el botón del mensaje de aprobación "
            f"(ref. {approval_id}). Vence en 30 minutos.")
