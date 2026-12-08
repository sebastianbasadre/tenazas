"""Run a skills-pack write after the owner approved it in Telegram.

approval_queue only records the decision. telegram_router calls
``run_approved(entry)`` when a callback returns "approved" for an action whose
name starts with ``pack:``. The stored payload is taken (removed) first, so a
double tap or a replayed callback cannot run the same write twice.
"""

from __future__ import annotations

from . import browser, common, github, google_workspace, self_improve

EXECUTORS = {
    ("self-improve", "append_lesson"): self_improve.apply_lesson,
    ("github", "create_issue"): github.create_issue,
    ("google-workspace", "append_rows"): google_workspace.append_rows,
    ("browser", "run_steps"): browser.run_steps,
}


def is_pack_action(entry: dict) -> bool:
    return str(entry.get("action_name", "")).startswith("pack:")


def run_approved(entry: dict) -> str:
    if entry.get("status") != "approved":
        return "La acción no está aprobada."
    item = common.take_pending(entry.get("id", ""))
    if not item:
        return "No encontré los datos de esa propuesta (¿ya se ejecutó o venció?)."
    executor = EXECUTORS.get((item["skill"], item["op"]))
    if not executor:
        return f"No sé ejecutar {item['skill']}:{item['op']}."
    try:
        output = executor(item["payload"])
    except Exception as exc:  # report every failure back to Telegram
        common.log({"event": "approved_failed", "id": entry.get("id"), "error": str(exc)})
        return f"Falló al ejecutar \"{item['summary']}\": {exc}"
    common.log({"event": "approved_ran", "id": entry.get("id"), "op": item["op"]})
    return output
