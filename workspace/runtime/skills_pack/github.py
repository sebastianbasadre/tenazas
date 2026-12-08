"""#3 github: CI, pull requests and issues of Tenazas' own repository.

Compared with ClawHub's GitHub skill (a wrapper over the gh CLI with full
write access), this one reads by default and is narrow:
- reads: CI status, open PRs, open issues;
- ``ci_watch()`` for the scheduler: one Telegram alert per failed run on the
  default branch, never repeated for the same run;
- the only write, creating an issue, goes through approval.

Needs GITHUB_TOKEN (fine-grained, this repo only: Actions read, Pull requests
read, Issues read/write). Repo: TENAZAS_GITHUB_REPO, default sebastianbasadre/tenazas.
"""

from __future__ import annotations

import json
import os
import re

from . import common

SKILL = "skill:github"
API = "https://api.github.com"


def _repo() -> str:
    return os.environ.get("TENAZAS_GITHUB_REPO", "sebastianbasadre/tenazas")


def _headers() -> dict:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise PermissionError("falta GITHUB_TOKEN")
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def _get(path: str, **params) -> object:
    status, body = common.http_json(f"{API}{path}", params=params or None, headers=_headers())
    if status == 401:
        raise PermissionError("GITHUB_TOKEN inválido o vencido")
    if status != 200:
        raise OSError(f"GitHub respondió {status}")
    return body


def ci_runs(limit: int = 5) -> list[dict]:
    body = _get(f"/repos/{_repo()}/actions/runs", per_page=limit)
    return body.get("workflow_runs", []) if isinstance(body, dict) else []


def format_ci(runs: list[dict]) -> str:
    if not runs:
        return "No hay corridas de CI."
    icons = {"success": "OK", "failure": "FALLÓ", "cancelled": "cancelado",
             "timed_out": "timeout", None: "corriendo"}
    lines = [f"CI de {_repo()}:"]
    for run in runs:
        state = icons.get(run.get("conclusion"), run.get("conclusion") or run.get("status"))
        lines.append(f"• {state} — {run.get('name')} en {run.get('head_branch')} "
                     f"({(run.get('head_sha') or '')[:7]}) {run.get('html_url', '')}")
    return "\n".join(lines)


def open_prs() -> str:
    prs = _get(f"/repos/{_repo()}/pulls", state="open", per_page=10)
    if not prs:
        return "No hay PRs abiertos."
    return "PRs abiertos:\n" + "\n".join(
        f"• #{p['number']} {p['title']} ({p['head']['ref']}) {p['html_url']}" for p in prs)


def open_issues() -> str:
    items = [i for i in _get(f"/repos/{_repo()}/issues", state="open", per_page=15)
             if "pull_request" not in i]
    if not items:
        return "No hay issues abiertos."
    return "Issues abiertos:\n" + "\n".join(
        f"• #{i['number']} {i['title']} {i['html_url']}" for i in items)


def ci_watch() -> str | None:
    """For the scheduler. Returns an alert text once per failed run, else None."""
    try:
        repo_info = _get(f"/repos/{_repo()}")
        default = repo_info.get("default_branch", "main") if isinstance(repo_info, dict) else "main"
        runs = [r for r in ci_runs(10) if r.get("head_branch") == default]
    except (OSError, PermissionError) as exc:
        common.log({"event": "ci_watch_error", "error": str(exc)})
        return None
    if not runs or runs[0].get("conclusion") != "failure":
        return None
    run = runs[0]
    seen_path = common.state_dir() / "ci_alerted.json"
    try:
        seen = set(json.loads(seen_path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError):
        seen = set()
    if str(run["id"]) in seen:
        return None
    seen.add(str(run["id"]))
    seen_path.write_text(json.dumps(sorted(seen)[-200:]), encoding="utf-8")
    return (f"El CI de {default} falló: {run.get('name')} "
            f"({(run.get('head_sha') or '')[:7]}). {run.get('html_url', '')}")


def create_issue(payload: dict) -> str:
    """Runs only after approval."""
    status, body = common.http_json(f"{API}/repos/{_repo()}/issues", method="POST",
                                    headers=_headers(),
                                    body={"title": payload["title"], "body": payload.get("body", "")})
    if status != 201 or not isinstance(body, dict):
        raise OSError(f"GitHub respondió {status} al crear el issue")
    return f"Issue creado: #{body['number']} {body['html_url']}"


_ISSUE_RE = re.compile(r"(?:cre[aá]|abr[ií]|nuevo)\w*\s+(?:un\s+)?issue\s*[:,-]?\s*(.+)", re.I | re.S)


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    q = query.lower()
    try:
        match = _ISSUE_RE.search(query)
        if match:
            title, _, body = match.group(1).strip().partition("\n")
            aid = common.propose("github", "create_issue",
                                 {"title": title[:200], "body": body.strip()},
                                 f"Crear issue en {_repo()}: {title[:80]}")
            return common.result(SKILL, common.proposal_text(f"crear el issue \"{title[:80]}\"", aid))
        if re.search(r"\b(pr|prs|pull\s*requests?)\b", q):
            return common.result(SKILL, open_prs())
        if re.search(r"\bissues?\b", q):
            return common.result(SKILL, open_issues())
        return common.result(SKILL, format_ci(ci_runs()))
    except PermissionError as exc:
        return common.failure(SKILL, f"GitHub no está configurado: {exc}.", "not_configured")
    except OSError as exc:
        return common.failure(SKILL, f"No pude hablar con GitHub: {exc}", "github_error")
