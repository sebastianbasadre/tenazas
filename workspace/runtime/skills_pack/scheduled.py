#!/usr/bin/env python3
"""Periodic work for the skills pack, run by service_supervisor every 15 min
when ENABLE_SKILLS_PACK_WATCH=true.

Each run, at most once per slot (state in skills_pack/scheduled.json):
- CI watch: Telegram alert when the default branch's last run failed (once per run).
- Weekly lessons: Sunday from 21:00, proposals from self_improve.propose_lessons().
- News: daily from TENAZAS_NEWS_HOUR (HH:MM, empty = off), the news brief.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent.parent
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

from skills_pack import common, github, self_improve, summarize  # noqa: E402


def _state_path() -> Path:
    return common.state_dir() / "scheduled.json"


def _load() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    _state_path().write_text(json.dumps(data, indent=2), encoding="utf-8")


def send(text: str) -> bool:
    from approval_queue import _tg_request
    from runtime_config import get_default_telegram_chat_id, get_telegram_bot_token

    chat, token = get_default_telegram_chat_id(), get_telegram_bot_token()
    if not chat or not token:
        return False
    return bool(_tg_request("sendMessage", {"chat_id": chat, "text": text[:4000],
                                            "disable_web_page_preview": True}, token))


def due_jobs(now: datetime, state: dict) -> list[str]:
    jobs = ["ci"] if os.environ.get("GITHUB_TOKEN") else []
    week = now.strftime("%G-W%V")
    if now.weekday() == 6 and now.hour >= 21 and state.get("lessons") != week:
        jobs.append("lessons")
    news_at = os.environ.get("TENAZAS_NEWS_HOUR", "").strip()
    if news_at:
        try:
            hour, minute = map(int, news_at.split(":"))
        except ValueError:
            hour = minute = None
        if hour is not None and (now.hour, now.minute) >= (hour, minute) \
                and state.get("news") != now.date().isoformat():
            jobs.append("news")
    return jobs


def run(now: datetime | None = None) -> list[str]:
    now = now or datetime.now()
    state = _load()
    done = []
    for job in due_jobs(now, state):
        if job == "ci":
            alert = github.ci_watch()
            if alert:
                send(alert)
        elif job == "lessons":
            for message in self_improve.propose_lessons():
                send(message)
            state["lessons"] = now.strftime("%G-W%V")
        elif job == "news":
            send(summarize.news_brief())
            state["news"] = now.date().isoformat()
        done.append(job)
    _save(state)
    return done


if __name__ == "__main__":
    print(json.dumps({"ran": run()}))
