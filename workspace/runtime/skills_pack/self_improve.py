"""#1 self-improve: learn from the owner's corrections, with approval.

ClawHub's most-installed skill (Self-Improving Agent) lets the model rewrite
its own instructions. Here the loop is split so nothing changes silently:

1. ``record_turn`` remembers what Tenazas just answered (skill + reply).
2. ``maybe_record_correction`` spots a correction in the next message
   ("no, eso está mal", "te equivocaste", "en realidad…") and stores it in
   learnings.jsonl with the turn it corrects.
3. ``propose_lessons`` (weekly, from self-evolve, or "qué aprendiste") groups
   corrections by skill; a skill corrected ``MIN_REPEATS`` times or more gets a
   proposal to append a "Lecciones" entry to its SKILL.md.
4. The append runs only from approvals.run_approved, only on a SKILL.md
   under workspace/skills, never on openclaw.json, SOUL.md or AGENTS.md.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path

from . import common
from .browser import redact_typed_values

SKILL = "skill:self-improve"
MIN_REPEATS = 3
LOOKBACK_DAYS = 30
TURN_TTL = 15 * 60  # a correction must follow the answer within 15 minutes

PROTECTED_NAMES = {"openclaw.json", "SOUL.md", "AGENTS.md", "IDENTITY.md", "USER.md",
                   "CLAUDE.md", "exec-approvals.json"}

_CORRECTION_RE = re.compile(
    r"^\s*(?:no[,.!]\s|no\s+(?:es|era|eso|así|asi|te\s+ped[ií])\b)|"
    r"\b(?:eso\s+(?:est[aá]|es)\s+mal|est[aá]s?\s+equivocad[oa]|te\s+equivocaste|"
    r"no\s+es\s+as[ií]|incorrecto|en\s+realidad\b|no\s+era\s+eso|no\s+te\s+ped[ií]|"
    r"mal\s+ah[ií]|corregite|corregí|eso\s+no\s+(?:es|era))",
    re.IGNORECASE,
)


def _skills_dir() -> Path:
    return Path(os.environ.get("TENAZAS_SKILLS_DIR", "/home/tenazas/.openclaw/workspace/skills"))


def _learnings_path() -> Path:
    return common.state_dir() / "learnings.jsonl"


def _turn_path() -> Path:
    return common.state_dir() / "last_turn.json"


_NOT_CORRECTION_RE = re.compile(
    r"^\s*no[,.!]?\s+(?:gracias|hace\s+falta|por\s+ahora|importa|te\s+preocupes|pasa\s+nada)\b",
    re.IGNORECASE)


def is_correction(text: str) -> bool:
    text = text or ""
    return bool(_CORRECTION_RE.search(text)) and not _NOT_CORRECTION_RE.search(text)


def record_turn(chat_id: str, category: str, user_text: str, reply: str) -> None:
    """Called by the router after Tenazas answers."""
    data = {"chat_id": str(chat_id), "category": category,
            "user_text": redact_typed_values(user_text)[:300],
            "reply": reply[:600], "ts": time.time()}
    _turn_path().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _last_turn(chat_id: str) -> dict | None:
    try:
        data = json.loads(_turn_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if data.get("chat_id") != str(chat_id) or time.time() - data.get("ts", 0) > TURN_TTL:
        return None
    return data


def maybe_record_correction(chat_id: str, text: str) -> bool:
    """Store the message as a learning if it corrects the previous answer."""
    if not is_correction(text):
        return False
    turn = _last_turn(chat_id)
    if not turn:
        return False
    entry = {"ts": time.time(), "category": turn["category"], "asked": turn["user_text"],
             "answered": turn["reply"], "correction": redact_typed_values(text)[:500]}
    with open(_learnings_path(), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    common.log({"event": "correction_recorded", "category": turn["category"]})
    return True


def load_learnings(days: int = LOOKBACK_DAYS) -> list[dict]:
    cutoff = time.time() - days * 86400
    out = []
    try:
        with open(_learnings_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if item.get("ts", 0) >= cutoff:
                    out.append(item)
    except OSError:
        pass
    return out


def _skill_md_for(category: str) -> Path | None:
    name = category.split(":", 1)[-1].replace("_", "-")
    for candidate in (name, name.replace("-", "_")):
        path = _skills_dir() / candidate / "SKILL.md"
        if path.exists():
            return path
    return None


def lesson_text(category: str, items: list[dict]) -> str:
    """One lesson paragraph, built deterministically from the corrections."""
    examples = "\n".join(f"  - Pedido: \"{i['asked'][:90]}\" → corrección: "
                         f"\"{i['correction'][:120]}\"" for i in items[-3:])
    return (f"- {time.strftime('%Y-%m-%d')}: {len(items)} correcciones del dueño en "
            f"{LOOKBACK_DAYS} días. Antes de responder, revisá estos casos:\n{examples}")


PROPOSED_FILE = "lessons_proposed.json"


def _proposed_marks() -> dict:
    try:
        return json.loads((common.state_dir() / PROPOSED_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _mark_proposed(category: str, upto: float) -> None:
    marks = _proposed_marks()
    marks[category] = max(upto, marks.get(category, 0))
    (common.state_dir() / PROPOSED_FILE).write_text(json.dumps(marks), encoding="utf-8")


def propose_lessons() -> list[str]:
    """Create one approval per skill corrected often enough. Returns texts.

    Corrections already used in a proposal are not counted again, so the same
    lesson is not proposed every week while they are inside the lookback window.
    """
    marks = _proposed_marks()
    grouped: dict[str, list[dict]] = defaultdict(list)
    for item in load_learnings():
        if item.get("ts", 0) > marks.get(item["category"], 0):
            grouped[item["category"]].append(item)
    messages = []
    for category, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
        if len(items) < MIN_REPEATS:
            continue
        skill_md = _skill_md_for(category)
        if not skill_md:
            messages.append(f"{category}: {len(items)} correcciones, pero no tiene SKILL.md "
                            f"para anotar la lección.")
            continue
        lesson = lesson_text(category, items)
        aid = common.propose("self-improve", "append_lesson",
                             {"path": str(skill_md), "lesson": lesson},
                             f"Agregar lección a {skill_md.parent.name}/SKILL.md "
                             f"({len(items)} correcciones)", risk_level="low")
        _mark_proposed(category, max(i.get("ts", 0) for i in items))
        messages.append(common.proposal_text(f"lección para {skill_md.parent.name}", aid))
    return messages


def apply_lesson(payload: dict) -> str:
    """Runs only after approval. Appends to a SKILL.md, nothing else."""
    path = Path(payload["path"]).resolve()
    if path.name != "SKILL.md" or path.name in PROTECTED_NAMES:
        raise PermissionError("solo se puede escribir un SKILL.md")
    if _skills_dir().resolve() not in path.parents:
        raise PermissionError("el SKILL.md no está en workspace/skills")
    text = path.read_text(encoding="utf-8")
    if "## Lecciones" not in text:
        text = text.rstrip() + "\n\n## Lecciones\n\nAprendidas de correcciones del dueño, " \
                               "cada una aprobada en Telegram.\n"
    path.write_text(text.rstrip() + "\n" + payload["lesson"] + "\n", encoding="utf-8")
    return f"Lección agregada a {path.parent.name}/SKILL.md"


def summary() -> str:
    items = load_learnings()
    if not items:
        return f"No registré correcciones en los últimos {LOOKBACK_DAYS} días."
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        counts[item["category"]] += 1
    lines = [f"Correcciones de los últimos {LOOKBACK_DAYS} días:"]
    lines += [f"• {cat}: {n}" for cat, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    return "\n".join(lines)


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    """Telegram: "qué aprendiste" → summary plus proposals for recurring ones."""
    parts = [summary()] + propose_lessons()
    return common.result(SKILL, "\n\n".join(parts))
