"""#6 google-workspace: Drive search and Sheets, next to the existing Calendar.

ClawHub's Gog bundles Gmail, Calendar, Drive, Sheets and Docs with full write
access. Tenazas already reads Gmail (himalaya) and Calendar (gcal.py), so this
adds only what is missing, with the same no-library approach as gcal.py:
- read: search Drive by name or content;
- write, through approval: append rows to a Sheet (for example the IOL
  portfolio or finance-daily totals).

Token: TENAZAS_GOOGLE_TOKEN (default /home/tenazas/.openclaw/google-workspace-token.json),
an authorized-user JSON with client_id, client_secret and refresh_token whose
scopes include drive.readonly and spreadsheets. The Calendar token does not
have those scopes; a 403 is reported as "falta re-autorizar".
Sheet for exports: TENAZAS_FINANCE_SHEET_ID.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from . import common

SKILL = "skill:google-workspace"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE = "https://www.googleapis.com/drive/v3/files"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"


class NeedsReauth(PermissionError):
    pass


def _token_path() -> Path:
    return Path(os.environ.get("TENAZAS_GOOGLE_TOKEN",
                               "/home/tenazas/.openclaw/google-workspace-token.json"))


def access_token() -> str:
    path = _token_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NeedsReauth(f"no encuentro el token de Google en {path}") from exc
    body = urllib.parse.urlencode({
        "client_id": data["client_id"], "client_secret": data["client_secret"],
        "refresh_token": data["refresh_token"], "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=common.HTTP_TIMEOUT) as resp:
            token = json.loads(resp.read()).get("access_token")
    except urllib.error.HTTPError as exc:
        raise NeedsReauth(f"Google rechazó el refresh token ({exc.code})") from exc
    if not token:
        raise NeedsReauth("Google no devolvió access token")
    return token


def _call(url: str, *, method: str = "GET", params: dict | None = None,
          body: dict | None = None) -> dict:
    status, data = common.http_json(url, method=method, params=params, body=body,
                                    headers={"Authorization": f"Bearer {access_token()}"})
    if status in (401, 403):
        raise NeedsReauth("el token no tiene permiso para Drive/Sheets: falta re-autorizar")
    if status >= 300 or not isinstance(data, dict):
        raise OSError(f"Google respondió {status}")
    return data


def drive_search(text: str, limit: int = 8) -> list[dict]:
    safe = text.replace("\\", "\\\\").replace("'", "\\'")
    data = _call(DRIVE, params={
        "q": f"(name contains '{safe}' or fullText contains '{safe}') and trashed = false",
        "pageSize": limit, "orderBy": "modifiedTime desc",
        "fields": "files(id,name,mimeType,modifiedTime,webViewLink)",
    })
    return data.get("files", [])


def format_files(text: str, files: list[dict]) -> str:
    if not files:
        return f"No encontré archivos con \"{text}\" en Drive."
    lines = [f"En Drive, \"{text}\":"]
    for f in files:
        lines.append(f"• {f['name']} ({f.get('modifiedTime', '')[:10]}) {f.get('webViewLink', '')}")
    return "\n".join(lines)


def append_rows(payload: dict) -> str:
    """Runs only after approval."""
    sheet_id, rng, rows = payload["sheet_id"], payload.get("range", "A1"), payload["rows"]
    _call(f"{SHEETS}/{sheet_id}/values/{urllib.parse.quote(rng)}:append",
          method="POST", params={"valueInputOption": "USER_ENTERED"}, body={"values": rows})
    return f"Agregué {len(rows)} fila(s) a la planilla."


def portfolio_rows() -> list[list]:
    """Current IOL portfolio as rows: fecha, símbolo, cantidad, valorizado."""
    try:
        from iol_portfolio import get_portfolio  # skill module on the container path
    except ImportError:
        return []
    today = datetime.now().strftime("%Y-%m-%d")
    rows = []
    for asset in (get_portfolio() or {}).get("activos", []):
        titulo = asset.get("titulo", {})
        rows.append([today, titulo.get("simbolo", ""), asset.get("cantidad", 0),
                     asset.get("valorizado", 0)])
    return rows


_DRIVE_RE = re.compile(r"(?:busc[aá]\w*|encontr[aá]\w*)\s+(?:en\s+(?:mi\s+)?drive\s+)?(.+?)"
                       r"(?:\s+en\s+(?:mi\s+)?drive)?\s*\??$", re.I)


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    q = query.lower()
    try:
        if re.search(r"(export|pas[aá]|volc[aá]|guard[aá])\w*.{0,30}(portafolio|portfolio|cartera)"
                     r".{0,30}(planilla|sheet)", q):
            sheet_id = os.environ.get("TENAZAS_FINANCE_SHEET_ID", "").strip()
            if not sheet_id:
                return common.failure(SKILL, "Falta TENAZAS_FINANCE_SHEET_ID con la planilla destino.",
                                      "not_configured")
            rows = portfolio_rows()
            if not rows:
                return common.failure(SKILL, "No pude leer el portafolio de IOL.", "no_data")
            aid = common.propose("google-workspace", "append_rows",
                                 {"sheet_id": sheet_id, "range": "Portafolio!A1", "rows": rows},
                                 f"Agregar {len(rows)} filas del portafolio a la planilla")
            return common.result(SKILL, common.proposal_text(
                f"agregar {len(rows)} filas del portafolio a la planilla", aid))
        m = _DRIVE_RE.search(query)
        text = (m.group(1) if m else query).strip(" \"'")
        return common.result(SKILL, format_files(text, drive_search(text)))
    except NeedsReauth as exc:
        return common.failure(SKILL, f"Google Drive/Sheets: {exc}. Corré "
                                     f"scripts/google_workspace_auth.py para autorizar.", "needs_reauth")
    except OSError as exc:
        return common.failure(SKILL, f"No pude hablar con Google: {exc}", "google_error")
