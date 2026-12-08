"""#4 knowledge-graph: typed entities and relations, local SQLite.

Replaces ClawHub's Ontology skill (7k installs, flagged Suspicious by the
ClawHub scanner) with a small graph Tenazas owns. It complements the RAG: the
RAG answers "what does the doc say", the graph answers "what depends on what".

Facts come in from Telegram in three fixed shapes, parsed without a model:
    "recordá que <A> es un/una <tipo>"
    "recordá que <A> depende de <B>" / "está en" / "pertenece a" / "usa"
    "qué sabés de <A>"   (entity, its type, attributes and neighbours)
``seed_from_inventory`` loads critical_devices.json so devices exist from day one.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import common

SKILL = "skill:knowledge-graph"

RELATIONS = {
    "depende de": "depends_on",
    "está en": "located_in",
    "esta en": "located_in",
    "pertenece a": "belongs_to",
    "usa": "uses",
    "corre en": "runs_on",
    "se conecta a": "connects_to",
}
REL_LABEL = {
    "depends_on": "depende de", "located_in": "está en", "belongs_to": "pertenece a",
    "uses": "usa", "runs_on": "corre en", "connects_to": "se conecta a",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'cosa',
    attrs TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS relations (
    src TEXT NOT NULL REFERENCES entities(key),
    rel TEXT NOT NULL,
    dst TEXT NOT NULL REFERENCES entities(key),
    created_at REAL NOT NULL,
    PRIMARY KEY (src, rel, dst)
);
"""


@contextmanager
def _db():
    conn = sqlite3.connect(common.state_dir() / "knowledge_graph.sqlite")
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def _key(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().strip("\"'").lower())


def upsert_entity(name: str, etype: str | None = None, attrs: dict | None = None) -> str:
    key = _key(name)
    with _db() as conn:
        row = conn.execute("SELECT type, attrs FROM entities WHERE key = ?", (key,)).fetchone()
        if row:
            merged = {**json.loads(row[1]), **(attrs or {})}
            conn.execute("UPDATE entities SET type = ?, attrs = ?, updated_at = ? WHERE key = ?",
                         (etype or row[0], json.dumps(merged, ensure_ascii=False), time.time(), key))
        else:
            conn.execute("INSERT INTO entities VALUES (?, ?, ?, ?, ?)",
                         (key, name.strip().strip("\"'"), etype or "cosa",
                          json.dumps(attrs or {}, ensure_ascii=False), time.time()))
    return key


def add_relation(src: str, rel: str, dst: str) -> None:
    s, d = upsert_entity(src), upsert_entity(dst)
    with _db() as conn:
        conn.execute("INSERT OR IGNORE INTO relations VALUES (?, ?, ?, ?)", (s, rel, d, time.time()))


MAX_LOOKUP_RELATIONS = 50


def lookup(name: str) -> dict | None:
    """One entity, its attributes and its relations both ways, or None.

    Exact key first, then the shortest key containing the name (LIKE wildcards
    in the name are escaped, so "_" and "%" match themselves).
    """
    key = _key(name)
    if not key:
        return None
    with _db() as conn:
        row = conn.execute("SELECT name, type, attrs FROM entities WHERE key = ?", (key,)).fetchone()
        if not row:
            pattern = "%" + key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            row = conn.execute("SELECT name, type, attrs, key FROM entities WHERE key LIKE ? ESCAPE '\\' "
                               "ORDER BY length(key) LIMIT 1", (pattern,)).fetchone()
            if not row:
                return None
            key = row[3]
        # Insertion order, as Telegram always listed them; one extra row tells truncation.
        out_rel = conn.execute("SELECT r.rel, e.name FROM relations r JOIN entities e "
                               "ON e.key = r.dst WHERE r.src = ? ORDER BY r.created_at, r.rowid LIMIT ?",
                               (key, MAX_LOOKUP_RELATIONS + 1)).fetchall()
        in_rel = conn.execute("SELECT r.rel, e.name FROM relations r JOIN entities e "
                              "ON e.key = r.src WHERE r.dst = ? ORDER BY r.created_at, r.rowid LIMIT ?",
                              (key, MAX_LOOKUP_RELATIONS + 1)).fetchall()
    truncated = len(out_rel) > MAX_LOOKUP_RELATIONS or len(in_rel) > MAX_LOOKUP_RELATIONS
    return {
        "name": row[0],
        "type": row[1],
        "attributes": json.loads(row[2]),
        "outgoing": [{"relation": r, "label": REL_LABEL.get(r, r), "entity": n}
                     for r, n in out_rel[:MAX_LOOKUP_RELATIONS]],
        "incoming": [{"relation": r, "label": REL_LABEL.get(r, r), "entity": n}
                     for r, n in in_rel[:MAX_LOOKUP_RELATIONS]],
        "truncated": truncated,
    }


def describe(name: str) -> str | None:
    found = lookup(name)
    if not found:
        return None
    lines = [f"{found['name']} ({found['type']})"]
    for k, v in found["attributes"].items():
        lines.append(f"• {k}: {v}")
    lines += [f"• {r['label']} {r['entity']}" for r in found["outgoing"]]
    lines += [f"• {r['entity']} {r['label']} {found['name']}" for r in found["incoming"]]
    if found["truncated"]:
        lines.append(f"• … y más relaciones (muestro hasta {MAX_LOOKUP_RELATIONS} por sentido)")
    return "\n".join(lines)


def seed_from_inventory(path: str | Path) -> int:
    """Load devices from critical_devices.json. Returns how many were loaded."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    devices = data.get("devices", data) if isinstance(data, dict) else data
    if isinstance(devices, dict):
        devices = [{"name": k, **v} if isinstance(v, dict) else {"name": k} for k, v in devices.items()]
    count = 0
    for dev in devices or []:
        if not isinstance(dev, dict) or not dev.get("name"):
            continue
        attrs = {k: v for k, v in dev.items() if k in ("ip", "mac", "role", "vendor", "host")}
        upsert_entity(str(dev["name"]), dev.get("type") or "dispositivo", attrs)
        count += 1
    return count


_REMEMBER = r"^\s*(?:tenazas[,:]?\s*)?(?:record[aá]|acordate|anot[aá]\s+en\s+el\s+grafo)\s+que\s+"
_TYPE_RE = re.compile(_REMEMBER + r"(.+?)\s+es\s+(?:un|una)\s+(.+?)\s*\.?$", re.I)
_REL_RE = re.compile(_REMEMBER + r"(.+?)\s+(" + "|".join(map(re.escape, RELATIONS)) +
                     r")\s+(?:el\s+|la\s+)?(.+?)\s*\.?$", re.I)
_ASK_RE = re.compile(r"(?:qu[eé]\s+sab[eé]s\s+(?:de|del|sobre)|contame\s+(?:de|del|sobre)|"
                     r"qu[eé]\s+depende\s+de)\s+(?:el\s+|la\s+)?(.+?)\s*\??$", re.I)


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    if m := _REL_RE.search(query):
        src, rel_text, dst = m.group(1), m.group(2).lower(), m.group(3)
        add_relation(src, RELATIONS[rel_text], dst)
        return common.result(SKILL, f"Anotado: {src.strip()} {rel_text} {dst.strip()}.")
    if m := _TYPE_RE.search(query):
        upsert_entity(m.group(1), m.group(2).strip().lower())
        return common.result(SKILL, f"Anotado: {m.group(1).strip()} es {m.group(2).strip()}.")
    if m := _ASK_RE.search(query):
        found = describe(m.group(1))
        if not found:
            return common.result(SKILL, f"No tengo nada sobre \"{m.group(1).strip()}\".")
        return common.result(SKILL, found)
    return common.failure(SKILL, "Probá: \"recordá que sonarr depende de gluetun\" o "
                                 "\"qué sabés de gluetun\".", "unparsed")
