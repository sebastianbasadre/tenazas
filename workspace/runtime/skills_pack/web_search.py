"""#5 web-search: search through the SearXNG instance Tenazas already runs.

Improvements over the popular ClawHub search skills (Multi Search Engine,
Tavily, Brave): no API key, no third-party account, results cached locally,
every answer cites its URLs. Tavily is only a fallback, used when
TAVILY_API_KEY is set and SearXNG is down or returns nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

from . import common

SKILL = "skill:web-search"
CACHE_TTL = 3600
MAX_RESULTS = 5

_QUERY_PREFIX_RE = re.compile(
    r"^\s*(?:tenazas[,:]?\s*)?"
    r"(?:busc[aá](?:me)?|buscar|google[aá]r?|search|investig[aá])"
    r"(?:\s+en\s+(?:internet|la\s+web|google|la\s+red))?"
    r"(?:\s+(?:sobre|acerca\s+de|info(?:rmaci[oó]n)?\s+(?:de|sobre)))?\s*[:,]?\s*",
    re.IGNORECASE,
)


def extract_query(text: str) -> str:
    query = _QUERY_PREFIX_RE.sub("", text, count=1).strip(" ?¿!¡.")
    return query or text.strip()


def _searxng_url() -> str:
    try:
        from runtime_config import SEARXNG_URL
    except ImportError:  # pragma: no cover
        from workspace.runtime.runtime_config import SEARXNG_URL
    return SEARXNG_URL


def _cache_path(query: str, category: str):
    key = hashlib.sha1(f"{category}|{query.lower()}".encode()).hexdigest()[:16]
    return common.state_dir() / "search_cache" / f"{key}.json"


def _cache_get(query: str, category: str) -> list | None:
    path = _cache_path(query, category)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if time.time() - data.get("ts", 0) > CACHE_TTL:
        return None
    return data.get("results")


def _cache_put(query: str, category: str, results: list) -> None:
    path = _cache_path(query, category)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": time.time(), "results": results}, ensure_ascii=False),
                    encoding="utf-8")


def _clean(results: list) -> list:
    seen, cleaned = set(), []
    for item in results:
        url = (item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        cleaned.append({
            "title": (item.get("title") or url).strip()[:140],
            "url": url,
            "snippet": re.sub(r"\s+", " ", item.get("content") or "").strip()[:280],
            "date": item.get("publishedDate") or "",
        })
        if len(cleaned) >= MAX_RESULTS:
            break
    return cleaned


def searxng_search(query: str, category: str = "general", language: str = "es") -> list:
    status, body = common.http_json(
        f"{_searxng_url()}/search",
        params={"q": query, "format": "json", "categories": category,
                "language": language, "safesearch": 1},
    )
    if status != 200 or not isinstance(body, dict):
        raise OSError(f"SearXNG respondió {status}")
    return _clean(body.get("results", []))


def tavily_search(query: str) -> list:
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key:
        return []
    status, body = common.http_json(
        "https://api.tavily.com/search", method="POST",
        body={"api_key": key, "query": query, "max_results": MAX_RESULTS},
    )
    if status != 200 or not isinstance(body, dict):
        return []
    return _clean(body.get("results", []))


def search(query: str, category: str = "general") -> tuple[list, str]:
    """Return (results, source). source is cache, searxng, tavily or none."""
    cached = _cache_get(query, category)
    if cached is not None:
        return cached, "cache"
    results, searxng_ok = [], False
    try:
        results = searxng_search(query, category)
        searxng_ok = True
    except OSError as exc:
        common.log({"event": "searxng_error", "error": str(exc)})
    source = "searxng"
    if not results:
        fallback = tavily_search(query)
        if fallback:
            results, source = fallback, "tavily"
        elif not searxng_ok:
            source = "none"
    if results:
        _cache_put(query, category, results)
    return results, source


def format_results(query: str, results: list) -> str:
    if not results:
        return f"No encontré resultados para \"{query}\"."
    lines = [f"Resultados para \"{query}\":"]
    for i, item in enumerate(results, 1):
        lines.append(f"{i}. {item['title']}")
        if item["snippet"]:
            lines.append(f"   {item['snippet']}")
        lines.append(f"   {item['url']}")
    return "\n".join(lines)


def handle(skill_cat: str, query: str, skill: dict | None = None) -> dict:
    q = extract_query(query)
    if len(q) < 2:
        return common.failure(SKILL, "¿Qué querés que busque?", "empty_query")
    results, source = search(q)
    common.log({"event": "web_search", "query": q[:80], "source": source, "n": len(results)})
    if source == "none":
        return common.failure(SKILL, "La búsqueda no respondió (SearXNG caído y sin Tavily).",
                              "search_unavailable")
    return common.result(SKILL, format_results(q, results),
                         raw=json.dumps(results, ensure_ascii=False))
