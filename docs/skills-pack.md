# Skills pack — 10 skills basados en los más instalados de ClawHub

Código: `workspace/runtime/skills_pack/`. Tests: `tests/test_skills_pack.py`.

Cada skill toma la idea de uno de los skills más instalados de ClawHub (datos de BetterClaw, que los saca de la API de ClawHub, al 25/11/2026) y la rehace con las reglas de Tenazas:

- **Ruteo determinístico.** El router los atrapa por palabras clave (Tier 0 de `classify_intent`, después de búsqueda de trabajo, IOL y finanzas) y nunca pasan por el LLM para decidir.
- **Local primero.** Nada se manda a modelos en la nube; los resúmenes usan el Ollama del HomeLab.
- **Toda escritura hacia afuera pasa por aprobación.** El skill llama a `common.propose()`: guarda la acción, `approval_queue` manda el botón y la acción corre solo desde `approvals.run_approved()` cuando la aprobás, una sola vez.
- **Su salida no pasa por el humanizador**, para que URLs, montos e IDs de aprobación lleguen tal cual.

| # | Skill (categoría) | Basado en | Qué hace | Escribe | Necesita |
|---|---|---|---|---|---|
| 1 | `skill:self-improve` | Self-Improving Agent (18.551) | Registra tus correcciones; con 3 en 30 días sobre el mismo skill, propone una lección para su SKILL.md | SKILL.md, con aprobación | — |
| 2 | `skill:skill-guard` | Skill Vetter (12.282) | Escáner con reglas fijas: pipe a shell, credenciales, config protegida, docker.sock, typosquatting | nada | — |
| 3 | `skill:github` | GitHub (7.671) | CI, PRs, issues; alerta una vez por corrida fallida | issue, con aprobación | `GITHUB_TOKEN` |
| 4 | `skill:knowledge-graph` | Ontology (7.339, marcado sospechoso) | Grafo SQLite de entidades y relaciones | estado local | — |
| 5 | `skill:web-search` | Multi Search / Tavily / Brave | Busca en el SearXNG local, cita URLs, caché de 1 h | estado local | SearXNG (ya corre); `TAVILY_API_KEY` opcional |
| 6 | `skill:google-workspace` | Gog (5.510) | Busca en Drive; vuelca el portafolio IOL a Sheets | Sheet, con aprobación | token propio (`scripts/google_workspace_auth.py`), `TENAZAS_FINANCE_SHEET_ID` |
| 7 | `skill:summarize` | Summarize / News Summary | Resume links y videos con qwen2.5:32b; titulares | nada | HomeLab; `yt-dlp` para YouTube |
| 8 | `skill:documents` | Nano PDF / PDF / Word DOCX | Lee facturas/extractos PDF (`/factura`, `/extracto`), saca CUIT, CAE, total | texto en `TENAZAS_DOCS_DIR` | — |
| 9 | `skill:notes` | Obsidian / Notion | "anotá: …" al Inbox del vault; búsqueda en notas | vault local | `TENAZAS_OBSIDIAN_VAULT` |
| 10 | `skill:browser` | Agent Browser / Playwright | Lee páginas con JS en un contenedor aislado; clics solo con aprobación y en dominios permitidos | sitios, con aprobación | `docker compose --profile browser up -d browser`, `BROWSER_SERVICE_TOKEN`, `TENAZAS_BROWSER_ACTION_DOMAINS` |

## Activar

1. Copiar las variables nuevas de `.env.example` a `.env` (ver la sección "Skills pack"). Generar `BROWSER_SERVICE_TOKEN` con `openssl rand -hex 32`.
2. Reiniciar `openclaw`, que carga `skill_executor` y el router con el paquete.
3. Instalar los SKILL.md (cada uno pasa por skill-guard antes de copiarse):
   `docker exec openclaw python3 /home/tenazas/runtime/skills_pack/install.py`
4. Opcional:
   - `ENABLE_SKILLS_PACK_WATCH=true` activa la alerta de CI, las lecciones de los domingos a las 21 y las noticias a la hora `TENAZAS_NEWS_HOUR`, cada 15 minutos vía `service_supervisor`.
   - El navegador: `docker compose --profile browser up -d browser`.

## Límites conocidos

- La protección contra SSRF de `summarize` y `browser` filtra hosts privados por nombre y por IP literal, y también en las redirecciones. Un dominio público que resuelve a una IP privada (DNS rebinding) solo lo frena el contenedor del navegador, que resuelve antes de navegar; `summarize` no lo frena.
- `documents` no lee PDFs escaneados (no hace OCR).
- El grafo entiende solo las frases documentadas en `knowledge_graph.py`.
- La imagen del contenedor no trae `yt-dlp`; hasta agregarlo, los resúmenes de YouTube responden que falta.
