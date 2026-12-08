#!/usr/bin/env python3
"""Copy the pack's SKILL.md files into OpenClaw's workspace/skills.

state/ is not in git, so the SKILL.md files live here (skills_pack/skill_md)
and this script places them. Each one goes through skill_guard first: a
"block" verdict is never copied, a "review" verdict needs --accept-review.

Inside the container:
    python3 /home/tenazas/runtime/skills_pack/install.py [--dry-run] [--accept-review]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

from skills_pack import skill_guard  # noqa: E402

SOURCE = Path(__file__).resolve().parent / "skill_md"


def _approved_lessons(path: Path) -> str:
    """The "## Lecciones" section of an installed SKILL.md (lessons the owner
    approved through self-improve), so a reinstall keeps them."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    start = text.find("## Lecciones")
    return text[start:].rstrip() if start >= 0 else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--accept-review", action="store_true")
    args = parser.parse_args(argv)
    target_root = Path(os.environ.get("TENAZAS_SKILLS_DIR", "/home/tenazas/.openclaw/workspace/skills"))
    status = 0
    for src in sorted(p for p in SOURCE.iterdir() if p.is_dir()):
        report = skill_guard.scan(src)
        dest = target_root / src.name
        if report.verdict == "block" or (report.verdict == "review" and not args.accept_review):
            print(skill_guard.format_report(report))
            print(f"  -> NO instalado: {src.name}")
            status = 1
            continue
        existed = dest.exists()
        if args.dry_run:
            action = "se actualizaría" if existed else "se instalaría"
        else:
            dest.mkdir(parents=True, exist_ok=True)
            text = (src / "SKILL.md").read_text(encoding="utf-8")
            lessons = _approved_lessons(dest / "SKILL.md")
            if lessons:
                text = text.rstrip() + "\n\n" + lessons + "\n"
            (dest / "SKILL.md").write_text(text, encoding="utf-8")
            action = "actualizado" if existed else "instalado"
        print(f"{src.name}: {report.verdict} — {action} en {dest}")
    return status


if __name__ == "__main__":
    sys.exit(main())
