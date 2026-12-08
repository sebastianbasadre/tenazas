"""Skills pack: ten skills modelled on the most-installed ClawHub skills,
rebuilt for Tenazas (local-first, deterministic routing, writes behind approval).

Wiring:
- ``classify(text)`` is Tier 0 in telegram_router.classify_intent, after the
  job-search / IOL / finance keyword tiers and before the finetuned router.
  Browser step commands and portfolio exports are checked before those tiers.
- ``HANDLERS`` are registered in skill_executor.SKILL_MAP under ``skill:<name>``.
- ``approvals.run_approved(entry)`` runs a write after the owner approves it.

Docs: docs/skills-pack.md.
"""

from __future__ import annotations

import re

from . import (
    browser,
    documents,
    github,
    google_workspace,
    knowledge_graph,
    notes,
    self_improve,
    skill_guard,
    summarize,
    web_search,
)

HANDLERS = {
    "skill:web-search": web_search.handle,
    "skill:skill-guard": skill_guard.handle,
    "skill:self-improve": self_improve.handle,
    "skill:github": github.handle,
    "skill:knowledge-graph": knowledge_graph.handle,
    "skill:google-workspace": google_workspace.handle,
    "skill:summarize": summarize.handle,
    "skill:documents": documents.handle,
    "skill:notes": notes.handle,
    "skill:browser": browser.handle,
}

DESCRIPTIONS = {
    "skill:web-search": "Búsqueda web con SearXNG",
    "skill:skill-guard": "Revisión de seguridad de un skill",
    "skill:self-improve": "Correcciones y lecciones aprendidas",
    "skill:github": "CI, PRs e issues de GitHub",
    "skill:knowledge-graph": "Grafo de entidades y relaciones",
    "skill:google-workspace": "Google Drive y Sheets",
    "skill:summarize": "Resumen de links, videos y noticias",
    "skill:documents": "Lectura de facturas y extractos PDF",
    "skill:notes": "Notas en el vault de Obsidian",
    "skill:browser": "Navegador aislado",
}

_I = re.IGNORECASE
_URL = r"https?://\S+"

# Words that belong to existing skills. A pack route never takes a message that has them:
# expenses (skill:expense), reminders, mail, job search, arr-monitor (series and movies).
_EXPENSE = r"gast\w*|pagu[eé]|compr[eé]|\d+\s*(?:pesos|mangos|lucas|usd|d[oó]lares)"
_AMOUNT = r"(?!(?s:.*)\$\s*\d)"  # "$5000" (no word boundary before "$", so it is its own lookahead)
_REMINDER = (r"lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo|ma[ñn]ana|hoy|pasado|"
             r"vence\w*|vencimiento|turno|cumple\w*|pagar|llamar|a\s+las|\d{1,2}(?::\d{2})?\s*(?:hs?|am|pm)|"
             r"el\s+\d{1,2}\b|\d{1,2}/\d{1,2}")
_MAIL = r"mails?|correos?|emails?|inbox"
_JOBS = r"trabajo|laburo|empleo|vacantes?"
_MEDIA = r"series?|episodios?|cap[ií]tulos?|temporadas?|pel[ií]culas?|torrents?|anime"

# Order matters: the first match wins. Specific skills before web-search.
ROUTES: list[tuple[str, re.Pattern]] = [
    ("skill:self-improve", re.compile(r"\bqu[eé]\s+aprendiste\b|\btus\s+correcciones\b|"
                                      r"\blecciones\s+aprendidas\b", _I)),
    ("skill:skill-guard", re.compile(r"\b(?:revis[aá]|escane[aá]|audit[aá]|vet)\w*\s+el\s+skill\b|"
                                     r"\bskill[- ]guard\b", _I)),
    ("skill:notes", re.compile(r"(?:busc[aá]\w*|encontr[aá]\w*)\s+(?:en\s+)?mis\s+notas\b|"
                               r"^\s*(?:tenazas[,:]?\s*)?(?:anot[aá](?:me)?|nota|apunt[aá])\s*[:,-]?\s+"
                               r"(?!.*\b(?:" + _EXPENSE + r")\b)" + _AMOUNT + r"(?!.*\bgastos?\b)(?!en\s+el\s+grafo)", _I)),
    ("skill:browser", re.compile(r"\bnavegador\b.*" + _URL + r"|" + _URL + r".*\bnavegador\b", _I | re.S)),
    ("skill:summarize", re.compile(r"\b(?:resum[ií]\w*|tl;?dr|de\s+qu[eé]\s+(?:trata|habla))\b.*" + _URL +
                                   r"|^\s*" + _URL + r"\s*$"
                                   r"|^\s*(?:tenazas[,:]?\s*)?(?:las\s+)?(?:noticias|titulares)"
                                   r"(?:\s+de\s+hoy|\s+del\s+d[ií]a)?\s*[?.!]?\s*$"
                                   r"|\b(?:resumen|resum[ií]\w*)\s+(?:de\s+)?(?:las\s+)?noticias\b"
                                   r"|\bqu[eé]\s+noticias\s+hay\b", _I | re.S)),
    ("skill:google-workspace", re.compile(r"\b(?:en\s+(?:mi\s+)?drive|google\s+drive)\b|"
                                          r"(?:portafolio|portfolio|cartera).{0,30}\b(?:planilla|sheet)", _I)),
    # case-insensitive except "PR"/"PRs", so the Spanish word "pr" never matches
    ("skill:github", re.compile(r"(?i:\bgithub\b|\bel\s+ci\b|\bci\s+de\b|\bpull\s+requests?\b|"
                                r"\b(?:cre[aá]|abr[ií])\w*\s+(?:un\s+)?issue\b|"
                                r"\b(?:los|mis)\s+issues\b|\bissues\s+(?:abiert[oa]s|pendientes|del\s+repo)\b)"
                                r"|\bPRs?\b")),
    ("skill:knowledge-graph", re.compile(r"^\s*(?:tenazas[,:]?\s*)?(?:record[aá]|acordate)\s+que\s+"
                                         r"(?!.*\b(?:" + _REMINDER + r")\b)(?!.*\b(?:" + _EXPENSE + r")\b)" + _AMOUNT +
                                         r".+\s+(?:es\s+(?:un|una)|depende\s+de|est[aá]\s+en|pertenece\s+a|"
                                         r"usa|corre\s+en|se\s+conecta\s+a)\s+|"
                                         r"\bqu[eé]\s+sab[eé]s\s+(?:de|del|sobre)\b(?!.*\b(?:" + _MAIL + r")\b)|"
                                         r"\bqu[eé]\s+depende\s+de\b", _I)),
    ("skill:web-search", re.compile(r"^\s*(?:tenazas[,:]?\s*)?(?:busc[aá](?:me)?|buscar|google[aá]\w*|search|"
                                    r"investig[aá])\b(?!.*\b(?:" + "|".join((_MAIL, _JOBS, _MEDIA, _EXPENSE)) +
                                    r"|notas|recordatorios?)\b)" + _AMOUNT, _I)),
]


_PRIORITY = {
    "skill:browser": dict(ROUTES)["skill:browser"],
    "skill:google-workspace": re.compile(r"(?:portafolio|portfolio|cartera).{0,30}\b(?:planilla|sheet)", _I),
}


def classify_priority(text: str) -> str | None:
    """Pack messages that must win over the job-search/IOL/finance tiers because
    they name their words ("broker", "portafolio"): a browser command or a
    portfolio export to Sheets. Nothing else; other Drive phrases keep their order."""
    for category, pattern in _PRIORITY.items():
        if pattern.search(text or ""):
            return category
    return None


def classify(text: str) -> str | None:
    """Return a skills-pack category for the message, or None."""
    for category, pattern in ROUTES:
        if pattern.search(text or ""):
            return category
    return None
