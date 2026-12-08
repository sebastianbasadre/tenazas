---
name: knowledge-graph
description: "Grafo local de entidades y relaciones (qué depende de qué). Triggers: recordá que X depende de Y, qué sabés de X."
---

# knowledge-graph

SQLite local. Formas: "recordá que A es un T", "recordá que A depende de / está en / pertenece a / usa / corre en / se conecta a B", "qué sabés de A".

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `recordá que sonarr depende de gluetun`
- `qué sabés de gluetun`
