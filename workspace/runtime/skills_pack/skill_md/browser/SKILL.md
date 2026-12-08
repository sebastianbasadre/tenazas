---
name: browser
description: "Navegador aislado: lee páginas con JavaScript; clics y formularios solo con aprobación."
---

# browser

Corre en el contenedor tenazas-browser (perfil compose "browser"), sin volúmenes ni socket de Docker, y rechaza IPs privadas. Acciones solo en dominios de TENAZAS_BROWSER_ACTION_DOMAINS y después de aprobar.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `abrí en el navegador https://…`
- `navegador: https://… | click "Ingresar" | fill "Email" "x@y.com"`
