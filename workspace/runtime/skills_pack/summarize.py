"""#7 summarize: links, YouTube videos and a news brief, summarised locally.

ClawHub's Summarize and News Summary send content to a cloud model. Here the
page text is extracted in code and summarised by qwen2.5:32b on the HomeLab,
so nothing leaves the LAN. If the HomeLab is down, the skill says so and
returns the page's first paragraphs instead of a guess.

- "resumí https://…"            → page summary with the source URL
- "resumí https://youtube.com/…" → subtitles via yt-dlp (no download of video)
- "noticias" / morning brief     → SearXNG news for TENAZAS_NEWS_TOPICS
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path

from . import common, web_search

SKILL = "skill:summarize"
MAX_TEXT = 12_000
URL_RE = re.compile(r"https?://[^\s<>\"']+")
YOUTUBE_RE = re.compile(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/)|youtu\.be/)([\w-]{11})")


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "br", "li", "h1", "h2", "h3", "div", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(html)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parser.parts))
    text = "\n".join(line.strip() for line in text.splitlines() if len(line.strip()) > 30)
    return parser.title.strip(), text


def vtt_to_text(vtt: str) -> str:
    lines, last = [], ""
    for line in vtt.splitlines():
        line = re.sub(r"<[^>]+>", "", line).strip()
        if not line or "-->" in line or line.startswith(("WEBVTT", "Kind:", "Language:")) or line.isdigit():
            continue
        if line != last:
            lines.append(line)
            last = line
    return " ".join(lines)


def youtube_transcript(video_id: str) -> str | None:
    """Subtitles (manual or automatic, es/en) via yt-dlp. None if unavailable."""
    if not shutil.which("yt-dlp"):
        raise FileNotFoundError("yt-dlp no está instalado en el contenedor")
    with tempfile.TemporaryDirectory() as tmp:
        cmd = ["yt-dlp", "--skip-download", "--write-subs", "--write-auto-subs",
               "--sub-langs", "es.*,en.*", "--sub-format", "vtt",
               "-o", str(Path(tmp) / "%(id)s.%(ext)s"),
               f"https://www.youtube.com/watch?v={video_id}"]
        try:
            subprocess.run(cmd, capture_output=True, timeout=90, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        subs = sorted(Path(tmp).glob("*.vtt"))
        if not subs:
            return None
        return vtt_to_text(subs[0].read_text(encoding="utf-8", errors="replace"))


def summarize_text(text: str, source: str, *, kind: str = "página") -> str:
    prompt = (f"Resumí en español rioplatense, en 5 viñetas como máximo, esta {kind}. "
              f"Solo lo que dice el texto, sin agregar nada. Al final, una línea con la "
              f"conclusión principal.\n\nTEXTO:\n{text[:MAX_TEXT]}")
    summary = common.local_llm(prompt, role="heavy")
    if not summary:
        head = "\n".join(text.splitlines()[:6])[:900]
        return f"El HomeLab no respondió, así que no hay resumen. Primeros párrafos:\n{head}\n\nFuente: {source}"
    return f"{summary}\n\nFuente: {source}"


def summarize_url(url: str) -> dict:
    if common.is_private_url(url):
        return common.failure(SKILL, "No resumo direcciones de la red local.", "private_url")
    yt = YOUTUBE_RE.search(url)
    if yt:
        try:
            transcript = youtube_transcript(yt.group(1))
        except FileNotFoundError as exc:
            return common.failure(SKILL, f"No puedo leer videos: {exc}.", "missing_tool")
        if not transcript:
            return common.failure(SKILL, "Ese video no tiene subtítulos que pueda leer.", "no_transcript")
        return common.result(SKILL, summarize_text(transcript, url, kind="transcripción de video"))
    try:
        status, html = common.http_get(url, public_only=True)
    except OSError as exc:
        return common.failure(SKILL, f"No pude abrir el link: {exc}", "fetch_error")
    if status != 200:
        return common.failure(SKILL, f"El sitio respondió {status}.", "fetch_error")
    title, text = html_to_text(html)
    if len(text) < 200:
        return common.failure(SKILL, "La página casi no tiene texto (¿necesita JavaScript? "
                                     "Probá con \"abrí en el navegador\").", "no_text")
    out = summarize_text(text, url)
    return common.result(SKILL, f"{title}\n{out}" if title else out)


def news_brief(topics: list[str] | None = None, per_topic: int = 3) -> str:
    """For morning-greeting: headlines per topic with links, no model needed."""
    topics = topics or [t.strip() for t in os.environ.get(
        "TENAZAS_NEWS_TOPICS", "Argentina economía,inteligencia artificial").split(",") if t.strip()]
    sections = []
    for topic in topics:
        try:
            results, _ = web_search.search(topic, category="news")
        except OSError:
            results = []
        if results:
            items = "\n".join(f"• {r['title']} — {r['url']}" for r in results[:per_topic])
            sections.append(f"{topic}:\n{items}")
    return "Noticias:\n\n" + "\n\n".join(sections) if sections else "No pude traer noticias."


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    url = URL_RE.search(query)
    if url:
        return summarize_url(url.group(0).rstrip(").,;"))
    if re.search(r"\b(noticias|news|titulares)\b", query, re.I):
        return common.result(SKILL, news_brief())
    return common.failure(SKILL, "Pasame un link para resumir, o pedime \"noticias\".", "no_url")
