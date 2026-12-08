---
name: summarize
description: "Resume links, videos de YouTube y noticias con el modelo local. Triggers: resumí <url>, noticias."
---

# summarize

Extrae el texto en código y resume con qwen2.5:32b en el HomeLab: nada sale de la LAN. No abre direcciones de la red local. YouTube necesita yt-dlp en el contenedor.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `resumí https://…`
- `noticias`
