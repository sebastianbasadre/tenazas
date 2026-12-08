# Skills pack — 10 skills basados en los más instalados de ClawHub

Código: `workspace/runtime/skills_pack/`. Tests: `tests/test_skills_pack.py`.

Cada skill toma la idea de uno de los skills más instalados de ClawHub (datos de BetterClaw, que los saca de la API de ClawHub, al 25/11/2026) y la rehace con las reglas de Tenazas:

- **Ruteo determinístico.** El router los atrapa por palabras clave (Tier 0 de `classify_intent`, después de búsqueda de trabajo, IOL y finanzas, salvo el navegador y la exportación a Sheets, que van antes) y nunca pasan por el LLM para decidir.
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
| 10 | `skill:browser` | Agent Browser / Playwright | Lee páginas con JS en un contenedor aislado; clics solo con aprobación y en dominios permitidos | sitios, con aprobación | `docker compose --profile browser up -d browser`, `BROWSER_SERVICE_TOKEN` (32+ caracteres; el servicio no arranca con uno vacío o de ejemplo), `TENAZAS_BROWSER_ACTION_DOMAINS` |

## Activar

1. Copiar las variables nuevas de `.env.example` a `.env` (ver la sección "Skills pack"). Generar `BROWSER_SERVICE_TOKEN` con `openssl rand -hex 32`.
2. Reiniciar `openclaw`, que carga `skill_executor` y el router con el paquete.
3. Instalar los SKILL.md (cada uno pasa por skill-guard antes de copiarse):
   `docker exec openclaw python3 /home/tenazas/runtime/skills_pack/install.py`
4. Opcional:
   - `ENABLE_SKILLS_PACK_WATCH=true` activa la alerta de CI, las lecciones de los domingos a las 21 y las noticias a la hora `TENAZAS_NEWS_HOUR`, cada 15 minutos vía `service_supervisor`.
   - El navegador: `docker compose --profile browser up -d browser`.

## Desde ChatGPT

Notas (buscar y agregar), el grafo y la búsqueda en documentos también se usan desde ChatGPT, por el MCP de Tenazas: [chatgpt-skills-mcp.md](chatgpt-skills-mcp.md). La búsqueda en notas y en documentos ignora los enlaces simbólicos que salen del vault o del archivo.

## Aprobaciones

- Las acciones del pack se aprueban solo con el botón de su mensaje. `aprobar <texto>` las ignora, porque un texto como "navegador" podría coincidir con otra propuesta pendiente.
- Cada propuesta lleva un hash de su contenido en el destino que ve `approval_queue`. Dos propuestas con el mismo resumen y distinto contenido generan dos aprobaciones distintas, y nunca se cambia lo que estás aprobando.
- Los valores que el navegador escribe (`fill`) se ocultan en el mensaje de aprobación, la cola, los logs del router (`telegram_router.log`, `router_decisions.jsonl`, `skill_runs.jsonl`), el historial de conversación, la memoria corta (`user_memory`), el feedback de skills y el registro de correcciones. Quedan solo en `pending_actions.json` hasta que la acción corre o vence, y en tu propio mensaje en el chat de Telegram. En un mensaje con una URL antes de un `|`, si algún paso después no es inofensivo (un `click` o `wait` válido, o dos palabras como mucho sin verbo de escritura), se guarda solo la parte hasta la URL y el resto se reemplaza entero. Así se cubren `fill`, verbos mal escritos con campo y valor (`completar "Clave" "…"`), valores con comillas o con `|` y líneas cortadas. Los skills reciben siempre el texto real, pero una charla común con una URL, un `|` y tres palabras o más después (por ejemplo "mirá https://x.com | qué opinás de esto") también se oculta, y el modelo ve ese marcador en lugar de la pregunta. Un paso de dos palabras o menos no se oculta (por ejemplo "clave hunter2"): el navegador lo rechaza, pero queda en los logs tal como lo escribiste. Un mensaje sin URL antes de un `|`, como "escribí un poema", se guarda tal cual. Si un paso no se entiende, el error dice solo su número, nunca su texto. Las comillas dobles tipográficas del teléfono (“ ”) se aceptan como comillas; el apóstrofo curvo (O’Brien) queda como letra. Un valor no puede contener `|`, porque separa los pasos.

## Rutas

Los skills del pack no toman mensajes que traen palabras de otros skills: gastos ("gasté", "pagué", montos), recordatorios (días, horas, "vence", "turno"), mail, trabajo, series y películas (arr-monitor). La lista está en `skills_pack/__init__.py`. Solo los comandos del navegador y la exportación del portafolio a Sheets ("portafolio … planilla") se reconocen antes que búsqueda de trabajo, IOL y finanzas, porque pueden nombrar palabras de esos skills ("broker", "portafolio"). "Exportá el portafolio a la planilla" va a Google Sheets; "mi portafolio" sigue yendo a IOL. Cualquier otra frase con Drive ("guardá el CV en mi drive") respeta el orden de siempre: búsqueda de trabajo, IOL y finanzas primero.

## Límites conocidos

- `summarize` y `web-search` rechazan direcciones privadas por nombre (`localhost`, `.local`, `.lan`, `.internal`, `.home.arpa`), por IP literal en cualquier forma (decimal, hexadecimal, octal, IPv6 con IPv4 adentro, CGNAT/Tailscale) y resolviendo el dominio, también en cada redirección. Un dominio que cambia su respuesta entre esa consulta y la descarga (DNS rebinding) todavía pasa.
- El navegador sale a internet solo a través de un proxy propio que corre dentro del servicio: Chromium no resuelve nombres ni se conecta por su cuenta (QUIC y WebRTC por fuera del proxy están apagados). El proxy resuelve cada nombre una vez, lo rechaza si alguna dirección es privada y se conecta a la dirección que comprobó. Eso cubre las redirecciones de cualquier largo, los WebSockets, los pedidos que hace el JavaScript de la página y los dominios que cambian su respuesta (DNS rebinding). Si la página intentó llegar a una dirección privada, no devuelve nada. Un dominio que no existe (por ejemplo, un recurso de un tercero dado de baja) no cuenta como privado: ese recurso falla y la página se devuelve igual.
- Las acciones corren solo mientras la página está en un dominio de `TENAZAS_BROWSER_ACTION_DOMAINS`: se comprueba antes de cada paso y otra vez justo antes de escribir. Si una página permitida redirige con JavaScript en el instante entre esa comprobación y la escritura, el valor podría escribirse en otro dominio; por eso solo conviene permitir dominios en los que confiás.
- `documents` no lee PDFs escaneados (no hace OCR).
- El grafo entiende solo las frases documentadas en `knowledge_graph.py`; "recordá que X es el/la …" ya no se guarda en el grafo, porque esas frases suelen ser recordatorios.
- La imagen del contenedor no trae `yt-dlp`; hasta agregarlo, los resúmenes de YouTube responden que falta.
- `install.py` reemplaza los SKILL.md del pack, pero conserva la sección "## Lecciones" que aprobaste. Una lección se propone una sola vez por cada grupo de correcciones.
