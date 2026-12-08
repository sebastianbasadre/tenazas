---
name: web-search
description: "Búsqueda web con el SearXNG local, con fuentes citadas. Triggers: buscá, googleá, investigá."
---

# web-search

Busca en el SearXNG del NAS (sin API key) y devuelve hasta 5 resultados con su URL. Cachea 1 hora. Si SearXNG está caído y hay TAVILY_API_KEY, usa Tavily.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `buscá precio del dólar blue`
- `googleá la última versión de ollama`
