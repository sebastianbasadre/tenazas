"""NAS fixed-command SSH endpoint for the ChatGPT skills tools.

The VM's restricted key is forced to run this file inside the openclaw
container. It reads one validated JSON request from stdin, answers one JSON
line, and never accepts a shell command, a path or a URL.
"""

import json
import os
import sys

from mcp_skills_contract import MAX_REQUEST, validate
from skills_pack import documents, knowledge_graph, notes

SEARCH_LIMIT = 10
SOURCE_MARK = "(ChatGPT)"


def dispatch(name, arguments):
    validate(name, arguments)
    if name == "search_notes":
        query = arguments["query"].strip()
        found = notes.search(query, limit=SEARCH_LIMIT + 1)
        return {
            "query": query,
            "matches": [{"file": f, "line": n, "text": t} for f, n, t in found[:SEARCH_LIMIT]],
            "truncated": len(found) > SEARCH_LIMIT,
        }
    if name == "add_note":
        text = arguments["text"].strip()
        # The vault is shared (Obsidian sync reads it as another user), so its
        # files get the usual 644/755, not this process's private umask.
        previous = os.umask(0o022)
        try:
            path = notes.capture(f"{SOURCE_MARK} {text}")
        except notes.UnsafeVault:
            raise ValueError("El Inbox del vault es un enlace; no escribí la nota.") from None
        finally:
            os.umask(previous)
        return {"saved_to": path.relative_to(notes.vault()).as_posix(), "characters": len(text)}
    if name == "get_knowledge":
        entity = knowledge_graph.lookup(arguments["name"])
        return {"found": entity is not None, "entity": entity}
    if name == "search_documents":
        query = arguments["query"].strip()
        matches, truncated = documents.search_archive(query)
        return {"query": query, "matches": matches, "truncated": truncated}
    raise ValueError("Operación no permitida.")


def main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise ValueError("Solicitud demasiado grande.")
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) != {"name", "arguments"}:
            raise ValueError("Solicitud inválida.")
        value = {"ok": True, "data": dispatch(request["name"], request["arguments"])}
    except ValueError as error:
        # Only our own validation messages; a JSONDecodeError (a ValueError
        # subclass) or any source exception is never echoed.
        value = {
            "ok": False,
            "data": {
                "code": "INVALID_REQUEST",
                "message": str(error) if type(error) is ValueError else "Solicitud inválida.",
            },
        }
    except Exception:
        value = {"ok": False, "data": {"code": "SKILLS_SERVICE_UNAVAILABLE"}}
    print(json.dumps(value, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
