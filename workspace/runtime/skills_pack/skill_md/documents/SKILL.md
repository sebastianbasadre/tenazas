---
name: documents
description: "Lee facturas y extractos PDF enviados por Telegram con /factura o /extracto."
---

# documents

Saca tipo, CUIT, CAE, fecha, vencimiento y total con reglas (sin modelo) y guarda el texto para el RAG. Otros PDFs siguen yendo al flujo de CV.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `(PDF con comentario) /factura luz noviembre`
