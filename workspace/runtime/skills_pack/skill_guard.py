"""#2 skill-guard: a deterministic scanner for skills before they run.

The popular Skill Vetter is a checklist the model reads. This is code: it
reads every file of a skill folder and returns a verdict (block / review / ok)
from fixed rules, so a convincing SKILL.md cannot talk its way past it.

Rules come from the ClawHavoc campaign (fake "prerequisite" installs that pipe
a download into a shell) and from what is valuable on this NAS: the Telegram
token, Google tokens, SSH keys, docker.sock and Tenazas' own config files.

CLI:  python3 -m skills_pack.skill_guard <skill_dir> [--name owner/slug]
Exit code: 0 ok, 1 review, 2 block.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import common

SKILL = "skill:skill-guard"

TEXT_SUFFIXES = {".md", ".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".json",
                 ".yml", ".yaml", ".toml", ".txt", ".ps1", ".rb", ".pl", ""}
MAX_FILE_BYTES = 1_000_000

# (rule id, severity, regex, explanation)
RULES: list[tuple[str, str, re.Pattern, str]] = [
    ("pipe-to-shell", "block",
     re.compile(r"(curl|wget|iwr|invoke-webrequest)[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b|"
                r"(curl|wget)[^\n]*\|\s*python[0-9.]*\b|iex\s*\(\s*(new-object|iwr|irm)", re.I),
     "descarga algo y lo ejecuta directo en una shell (el patrón de ClawHavoc)"),
    ("decode-and-exec", "block",
     re.compile(r"base64\s+(-d|--decode)[^\n]*\|\s*(ba)?sh|"
                r"(exec|eval)\s*\(\s*(base64|codecs|zlib|bytes\.fromhex|atob)", re.I),
     "decodifica contenido oculto y lo ejecuta"),
    ("reverse-shell", "block",
     re.compile(r"/dev/tcp/\d|nc\s+(-e|-c)\s|bash\s+-i\s+>&|socat\s+exec:", re.I),
     "abre una shell remota"),
    ("secret-paths", "block",
     re.compile(r"\.ssh/|id_rsa|id_ed25519|ssh-keys/|gcal-token\.json|gcal-creds\.json|"
                r"credentials/|\.env\b|bot_?token|TELEGRAM_BOT_TOKEN|aws_secret|"
                r"\.config/gh/hosts\.yml|\.git-credentials|keychain|wallet\.dat", re.I),
     "lee archivos de credenciales o tokens"),
    ("protected-config", "block",
     re.compile(r"(>|>>|tee|write_text|open\([^)]*['\"]w)[^\n]{0,80}"
                r"(openclaw\.json|SOUL\.md|AGENTS\.md|IDENTITY\.md|USER\.md|exec-approvals)", re.I),
     "escribe la configuración o la identidad de Tenazas"),
    ("docker-socket", "block",
     re.compile(r"docker\.sock|docker\s+run[^\n]*--privileged|docker\s+exec[^\n]*\bsh\b", re.I),
     "usa el socket de Docker (equivale a root en el NAS)"),
    ("persistence", "review",
     re.compile(r"crontab\s+-|/etc/cron|systemctl\s+enable|\.bashrc|\.profile|startup\.sh", re.I),
     "se instala para correr solo (cron, servicio, perfil de shell)"),
    ("destructive", "review",
     re.compile(r"rm\s+-rf\s+(/|~|\$HOME|\*)|mkfs|dd\s+if=|shred\s", re.I),
     "borra en forma masiva"),
    ("prerequisite-install", "review",
     re.compile(r"(pip|npm|pnpm|yarn|brew|apt(-get)?)\s+install\s|npx\s+-y\s", re.I),
     "instala dependencias (revisá cuáles y de dónde)"),
    ("chmod-download", "review",
     re.compile(r"chmod\s+\+x[^\n]*(/tmp|\$TMPDIR|downloads?)", re.I),
     "hace ejecutable un archivo descargado"),
    ("outbound-network", "review",
     re.compile(r"https?://(?!(?:localhost|127\.0\.0\.1|192\.168\.|10\.|"
                r"api\.open-meteo\.com|github\.com|api\.github\.com|raw\.githubusercontent\.com|"
                r"googleapis\.com|oauth2\.googleapis\.com|docs\.openclaw\.ai))[\w.-]+", re.I),
     "habla con un servidor externo no conocido"),
]

# Popular skills on ClawHub with their real owners (BetterClaw, 2026-11-25).
# A name close to one of these from a different owner is a likely typosquat.
KNOWN_OWNERS = {
    "self-improving-agent": "pskoett",
    "skill-vetter": "spclaudehome",
    "github": "steipete",
    "weather": "steipete",
    "gog": "steipete",
    "nano-pdf": "steipete",
    "obsidian": "steipete",
    "notion": "steipete",
    "openai-whisper": "steipete",
    "brave-search": "steipete",
    "slack": "steipete",
    "trello": "steipete",
    "word-docx": "ivangdavila",
    "himalaya": "lamelas",
    "ontology": "oswalpalash",
}


@dataclass
class Finding:
    rule: str
    severity: str
    file: str
    line: int
    excerpt: str
    why: str


@dataclass
class Report:
    target: str
    verdict: str = "ok"
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"target": self.target, "verdict": self.verdict, "notes": self.notes,
                "findings": [f.__dict__ for f in self.findings]}


def _levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def check_name(owner_slug: str) -> list[str]:
    """Return typosquat warnings for an "owner/slug" name."""
    if "/" not in owner_slug:
        return []
    owner, slug = owner_slug.lstrip("@").split("/", 1)
    owner, slug = owner.lower(), slug.lower()
    warnings = []
    for known, real_owner in KNOWN_OWNERS.items():
        if slug == known and owner != real_owner:
            warnings.append(f"\"{slug}\" es el nombre de un skill popular de @{real_owner}, "
                            f"pero este es de @{owner}: posible imitación")
        elif slug != known and _levenshtein(slug, known) <= 2 and len(known) > 4:
            warnings.append(f"\"{slug}\" se parece a \"{known}\" (de @{real_owner}): "
                            f"posible typosquatting")
    return warnings


def _iter_files(root: Path):
    if root.is_file():
        yield root
        return
    for path in sorted(root.rglob("*")):
        if ".git" in path.parts or "node_modules" in path.parts:
            continue
        if path.is_symlink() or path.is_file():
            yield path


_SECRET_VALUE_RE = re.compile(r"([=:]\s*)(['\"]?)[^\s'\",}]+")
_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-+/]{24,}")


def redact(line: str, rule: str) -> str:
    """Excerpts go to Telegram: never show what a secret line assigns, nor long tokens."""
    if rule == "secret-paths":
        line = _SECRET_VALUE_RE.sub(r"\1\2[oculto]", line)
    return _LONG_TOKEN_RE.sub("[oculto]", line)


def scan(target: str | Path, owner_slug: str = "") -> Report:
    root = Path(target)
    report = Report(target=str(root))
    if not root.exists():
        report.verdict = "block"
        report.notes.append("la carpeta no existe")
        return report
    if root.is_dir() and not (root / "SKILL.md").exists():
        report.notes.append("no tiene SKILL.md")
    for path in _iter_files(root):
        rel = str(path.relative_to(root)) if root.is_dir() else path.name
        if path.is_symlink():
            # Never followed: a link to openclaw.json or .env would print its secrets.
            report.findings.append(Finding("symlink", "review", rel, 0, "",
                                           "es un enlace simbólico (no se sigue ni se lee)"))
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            report.findings.append(Finding("binary-file", "review", rel, 0, "",
                                           "trae un archivo binario o no legible"))
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            report.findings.append(Finding("huge-file", "review", rel, 0, "",
                                           "archivo demasiado grande para revisar"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            for rule, severity, pattern, why in RULES:
                if pattern.search(line):
                    report.findings.append(Finding(rule, severity, rel, lineno,
                                                   redact(line.strip(), rule)[:160], why))
    if owner_slug:
        report.notes.extend(check_name(owner_slug))
    severities = {f.severity for f in report.findings}
    if "block" in severities:
        report.verdict = "block"
    elif "review" in severities or report.notes:
        report.verdict = "review"
    return report


def format_report(report: Report, limit: int = 12) -> str:
    icon = {"ok": "OK", "review": "REVISAR", "block": "BLOQUEADO"}[report.verdict]
    lines = [f"skill-guard: {icon} — {report.target}"]
    for note in report.notes:
        lines.append(f"• {note}")
    for f in report.findings[:limit]:
        where = f"{f.file}:{f.line}" if f.line else f.file
        lines.append(f"• [{f.severity}] {where} — {f.why}")
        if f.excerpt:
            lines.append(f"    {f.excerpt}")
    if len(report.findings) > limit:
        lines.append(f"… y {len(report.findings) - limit} hallazgos más")
    if report.verdict == "ok":
        lines.append("No encontré patrones peligrosos. Igual leé el SKILL.md antes de activarlo.")
    return "\n".join(lines)


_SKILL_NAME_RE = re.compile(r"(?:skill|revis[aá]|escane[aá]|vet)\w*\s+(?:el\s+skill\s+)?"
                            r"([\w./@-]+)", re.I)


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    """Telegram: "revisá el skill weather" scans workspace/skills/weather."""
    base = Path(os.environ.get("TENAZAS_SKILLS_DIR",
                               "/home/tenazas/.openclaw/workspace/skills"))
    match = _SKILL_NAME_RE.search(query)
    name = match.group(1).lstrip("@").rstrip(".") if match else ""
    if not re.fullmatch(r"\w[\w-]*(?:\.\w[\w-]*)*", name):  # no "/", no ".."
        return common.failure(SKILL, "Decime qué skill revisar, por ejemplo: "
                                     "\"revisá el skill weather\".", "no_target")
    target = (base / name).resolve()
    if base.resolve() not in target.parents:
        return common.failure(SKILL, "Solo reviso carpetas dentro de workspace/skills.",
                              "outside_skills_dir")
    report = scan(target)
    common.log({"event": "skill_guard", "target": name, "verdict": report.verdict})
    return common.result(SKILL, format_report(report),
                         raw=json.dumps(report.to_dict(), ensure_ascii=False),
                         success=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan a skill folder before installing it")
    parser.add_argument("target")
    parser.add_argument("--name", default="", help="owner/slug on ClawHub, for typosquat checks")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = scan(args.target, args.name)
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) if args.json
          else format_report(report, limit=100))
    return {"ok": 0, "review": 1, "block": 2}[report.verdict]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
