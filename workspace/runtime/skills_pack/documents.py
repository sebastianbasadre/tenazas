"""#8 documents: invoices and bank statements sent as PDF on Telegram.

ClawHub's Nano PDF / PDF / Word DOCX skills edit documents through a model.
What Tenazas needs is the other direction: read a PDF it receives, pull out the
figures in code (no model inventing amounts), keep the text for the RAG, and
hand totals to finance-daily.

Trigger: a PDF whose caption starts with /factura, /extracto or /doc, or says
"factura", "extracto", "resumen de cuenta". Every other PDF keeps going to the
CV flow as before.
"""

from __future__ import annotations

import io
import json
import re
from datetime import datetime
from pathlib import Path

from . import common

SKILL = "skill:documents"
MAX_PDF_BYTES = 20 * 1024 * 1024
CAPTION_RE = re.compile(r"^\s*/(factura|extracto|doc)\b|\b(factura|extracto|resumen\s+de\s+cuenta|"
                        r"recibo|comprobante)\b", re.I)

# Argentine money: $ 1.234.567,89  |  ARS 1234,50  |  USD 1,234.56
_AMOUNT = r"(?:\$|ARS|U\$S|USD|US\$)\s?(-?\d{1,3}(?:[.\s]\d{3})*(?:,\d{2})?|-?\d+(?:,\d{2})?)"
_TOTAL_RE = re.compile(r"(?:importe\s+total|total\s+a\s+pagar|total\s+factura|saldo\s+actual|"
                       r"total)\s*:?\s*" + _AMOUNT, re.I)
_ANY_AMOUNT_RE = re.compile(_AMOUNT, re.I)
_CUIT_RE = re.compile(r"\b(?:CUIT|C\.U\.I\.T\.?)\s*:?\s*(\d{2}-?\d{8}-?\d)\b", re.I)
_CAE_RE = re.compile(r"\bCAE\s*(?:N[°º]?)?\s*:?\s*(\d{14})\b", re.I)
_DATE_RE = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")
_VTO_RE = re.compile(r"(?:vencimiento|vto\.?|fecha\s+de\s+vto\.?)\s*:?\s*(\d{2}/\d{2}/\d{4})", re.I)
_TYPE_RE = re.compile(r"\bFACTURA\s+([ABCEM])\b|\b(NOTA\s+DE\s+CR[EÉ]DITO)\b", re.I)


def wants_documents(caption: str) -> bool:
    return bool(CAPTION_RE.search(caption or ""))


def parse_amount(text: str) -> float | None:
    raw = text.replace(" ", "")
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif raw.count(".") > 1 or re.search(r"\.\d{3}$", raw):
        raw = raw.replace(".", "")
    try:
        return float(raw)
    except ValueError:
        return None


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # in requirements.txt

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:30])


def extract_fields(text: str) -> dict:
    fields: dict = {}
    if m := _TYPE_RE.search(text):
        fields["tipo"] = f"Factura {m.group(1).upper()}" if m.group(1) else "Nota de crédito"
    if m := _CUIT_RE.search(text):
        fields["cuit"] = m.group(1)
    if m := _CAE_RE.search(text):
        fields["cae"] = m.group(1)
    if m := _VTO_RE.search(text):
        fields["vencimiento"] = m.group(1)
    dates = _DATE_RE.findall(text)
    if dates:
        fields["fecha"] = dates[0]
    totals = [parse_amount(m.group(1)) for m in _TOTAL_RE.finditer(text)]
    totals = [t for t in totals if t is not None]
    if totals:
        # the last "total" in a document is the grand total far more often than the first
        fields["total"] = totals[-1]
    else:
        amounts = [a for a in (parse_amount(m.group(1)) for m in _ANY_AMOUNT_RE.finditer(text))
                   if a is not None]
        if amounts:
            fields["monto_mayor"] = max(amounts)
    return fields


MAX_SEARCH_HITS = 10


def docs_dir() -> Path:
    """Where archived document text lives; the RAG ingester reads it too (TENAZAS_DOCS_DIR)."""
    import os
    return Path(os.environ.get("TENAZAS_DOCS_DIR", "/home/tenazas/.openclaw/workspace/knowledge/documents"))


def search_archive(term: str) -> tuple[list[dict], bool]:
    """Literal, case-insensitive search over archived documents.

    Returns (matches, truncated). Newest documents first; each match names the
    archived file, the line and the line's text (cut to 200 characters).
    """
    term_l = term.strip().lower()
    root = docs_dir()
    hits: list[dict] = []
    if not term_l or not root.is_dir():
        return hits, False
    real_root = root.resolve()
    for path in sorted(root.glob("*.md"), reverse=True):
        # Reachable from ChatGPT: a link must not read a file outside the archive.
        if path.is_symlink() or not path.is_file() or path.resolve().parent != real_root:
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for n, line in enumerate(lines, 1):
            if term_l in line.lower():
                if len(hits) >= MAX_SEARCH_HITS:
                    return hits, True
                hits.append({"document": path.name, "line": n, "text": line.strip()[:200]})
    return hits, False


def _archive(text: str, fields: dict, filename: str) -> Path:
    """Keep the text where the RAG ingester reads it (TENAZAS_DOCS_DIR)."""
    base = docs_dir()
    base.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]", "_", Path(filename).stem)[:60] or "documento"
    path = base / f"{datetime.now():%Y%m%d-%H%M%S}-{stem}.md"
    header = "\n".join(f"- {k}: {v}" for k, v in fields.items())
    path.write_text(f"# {filename}\n\n{header}\n\n---\n\n{text}", encoding="utf-8")
    return path


def format_fields(fields: dict) -> str:
    if not fields:
        return "No encontré montos ni datos fiscales en el documento."
    labels = {"tipo": "Tipo", "fecha": "Fecha", "vencimiento": "Vence", "cuit": "CUIT",
              "cae": "CAE", "total": "Total", "monto_mayor": "Monto más alto (sin 'Total' explícito)"}
    lines = []
    for key, label in labels.items():
        if key in fields:
            value = fields[key]
            if isinstance(value, float):
                value = f"$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            lines.append(f"• {label}: {value}")
    return "\n".join(lines)


def process_pdf(data: bytes, filename: str) -> dict:
    if len(data) > MAX_PDF_BYTES:
        return common.failure(SKILL, "El PDF pesa más de 20 MB.", "too_large")
    if not data.startswith(b"%PDF"):
        return common.failure(SKILL, "Eso no es un PDF.", "not_pdf")
    try:
        text = pdf_text(data)
    except Exception as exc:  # pypdf raises many types on broken files
        return common.failure(SKILL, f"No pude leer el PDF: {exc}", "pdf_error")
    if len(text.strip()) < 20:
        return common.failure(SKILL, "El PDF no tiene texto (parece escaneado).", "no_text")
    fields = extract_fields(text)
    path = _archive(text, fields, filename)
    common.log({"event": "document_processed", "file": filename, "fields": list(fields)})
    out = f"{filename}\n{format_fields(fields)}\n\nGuardado para búsquedas ({path.name})."
    return common.result(SKILL, out, raw=json.dumps(fields, ensure_ascii=False))


def handle_telegram_document(token: str, document: dict, caption: str) -> str:
    """Called by telegram_router for PDFs whose caption asks for this skill."""
    if document.get("mime_type") != "application/pdf":
        return "Por ahora solo leo PDFs."
    if document.get("file_size", 0) > MAX_PDF_BYTES:
        return "El PDF pesa más de 20 MB."
    status, info = common.http_json(f"https://api.telegram.org/bot{token}/getFile",
                                    params={"file_id": document["file_id"]})
    if status != 200 or not isinstance(info, dict) or not info.get("ok"):
        return "No pude descargar el archivo de Telegram."
    import urllib.request
    url = f"https://api.telegram.org/file/bot{token}/{info['result']['file_path']}"
    with urllib.request.urlopen(url, timeout=30) as resp:
        data = resp.read(MAX_PDF_BYTES + 1)
    return process_pdf(data, document.get("file_name", "documento.pdf"))["output"]


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    return common.result(SKILL, "Mandame el PDF con el texto /factura o /extracto en el "
                                "comentario y te saco los montos.")
