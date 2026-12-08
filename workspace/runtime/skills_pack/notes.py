"""#9 notes: quick capture from Telegram into an Obsidian vault on the NAS.

ClawHub's Obsidian and Notion skills edit a vault or a cloud workspace. For a
local-first assistant the vault on the NAS is the better home: plain Markdown,
synced to phone and PC by Obsidian, readable by the RAG.

- "anotá: …" / "nota: …"     → appended to Tenazas/Inbox/YYYY-MM-DD.md
- "buscá en mis notas X"     → literal search across the vault, with file and line
Vault: TENAZAS_OBSIDIAN_VAULT (default /home/tenazas/.openclaw/notes-vault).
Expense notes ("anotá un gasto …") stay with the expense skill.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

from . import common

SKILL = "skill:notes"
MAX_NOTE = 4000
MAX_HITS = 10

_CAPTURE_RE = re.compile(r"^\s*(?:tenazas[,:]?\s*)?(?:anot[aá](?:me)?|nota|apunt[aá])\s*[:,-]?\s*(.+)$",
                         re.I | re.S)
_SEARCH_RE = re.compile(r"(?:busc[aá]\w*|encontr[aá]\w*|qu[eé]\s+anot[eé])\s+(?:en\s+)?(?:mis\s+)?"
                        r"notas?\s+(?:sobre\s+|de\s+)?(.+?)\s*\??$", re.I)


def vault() -> Path:
    return Path(os.environ.get("TENAZAS_OBSIDIAN_VAULT", "/home/tenazas/.openclaw/notes-vault"))


class UnsafeVault(OSError):
    """The Inbox or the day file is a link, or resolves outside the vault."""


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def capture(text: str, now: datetime | None = None) -> Path:
    """Append one note to today's Inbox file.

    Reachable from ChatGPT, so it never follows a link: a symlinked (or, on
    Windows, junctioned) Tenazas/Inbox folder or day file is refused rather
    than written through, and each folder is checked before it is created, so
    a linked Tenazas folder never gets an Inbox made inside its target. Every
    open appends (O_APPEND), the creating one included, so Telegram and the
    ChatGPT runner writing at the same moment never overwrite each other; in
    that rare race the header can land after the other writer's line.
    """
    now = now or datetime.now()
    root = vault()
    root.mkdir(parents=True, exist_ok=True)
    real_root = root.resolve()
    inbox = root / "Tenazas" / "Inbox"
    for folder in (root / "Tenazas", inbox):
        if folder.is_symlink() or (folder.exists() and not folder.resolve().is_relative_to(real_root)):
            raise UnsafeVault("Inbox folder is a link")
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or not folder.resolve().is_relative_to(real_root):
            raise UnsafeVault("Inbox folder is a link")
    path = inbox / f"{now:%Y-%m-%d}.md"
    if path.is_symlink():
        raise UnsafeVault("Inbox file is a link")
    clean = text.strip()[:MAX_NOTE].replace("\r", "")
    body = clean.replace("\n", "\n  ")
    line = f"- {now:%H:%M} {body}\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o644)
        line = f"# Inbox {now:%Y-%m-%d}\n\n" + line
    except FileExistsError:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | _NOFOLLOW)
        except OSError as exc:  # ELOOP: became a link after the check
            raise UnsafeVault("Inbox file is a link") from exc
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)
    return path


def search(term: str, limit: int = MAX_HITS) -> list[tuple[str, int, str]]:
    """Literal search across the vault. Symlinked files are skipped: the vault
    is reachable from ChatGPT, so a link must not read a file outside it."""
    term_l = term.strip().lower()
    hits = []
    root = vault()
    if not term_l or not root.exists():
        return hits
    real_root = root.resolve()
    for path in sorted(root.rglob("*.md")):
        if ".obsidian" in path.parts or ".trash" in path.parts or path.is_symlink():
            continue
        if not path.resolve().is_relative_to(real_root):  # a symlinked folder inside the vault
            continue
        try:
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if term_l in line.lower():
                    hits.append((str(path.relative_to(root).as_posix()), n, line.strip()[:200]))
                    if len(hits) >= limit:
                        return hits
        except OSError:
            continue
    return hits


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    if m := _SEARCH_RE.search(query):
        term = m.group(1).strip(" \"'")
        hits = search(term)
        if not hits:
            return common.result(SKILL, f"No encontré \"{term}\" en tus notas.")
        lines = [f"En tus notas, \"{term}\":"] + [f"• {f}:{n} — {t}" for f, n, t in hits]
        return common.result(SKILL, "\n".join(lines))
    if m := _CAPTURE_RE.search(query):
        try:
            path = capture(m.group(1))
        except OSError as exc:
            return common.failure(SKILL, f"No pude escribir en el vault: {exc}", "vault_error")
        return common.result(SKILL, f"Anotado en {path.relative_to(vault())}.")
    return common.failure(SKILL, "Probá \"anotá: …\" o \"buscá en mis notas …\".", "unparsed")
