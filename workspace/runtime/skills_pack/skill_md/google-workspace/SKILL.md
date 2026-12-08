---
name: google-workspace
description: "Buscar en Google Drive y volcar el portafolio a una planilla (con aprobación). Triggers: en mi drive, portafolio a la planilla."
---

# google-workspace

Lectura de Drive; escribir en Sheets pasa por aprobación. Token propio con scopes drive.readonly + spreadsheets (scripts/google_workspace_auth.py). Planilla: TENAZAS_FINANCE_SHEET_ID.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `buscá en mi drive el contrato`
- `exportá el portafolio a la planilla`
