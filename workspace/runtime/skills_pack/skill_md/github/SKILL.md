---
name: github
description: "CI, PRs e issues del repo de Tenazas. Triggers: CI, PRs, issues, github."
---

# github

Solo lectura por defecto. Crear un issue pasa por aprobación. Avisa una vez por Telegram cuando falla el CI de la rama principal (ENABLE_SKILLS_PACK_WATCH=true). Necesita GITHUB_TOKEN fine-grained de este repo.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `cómo está el CI`
- `hay PRs abiertos?`
- `creá un issue: el router confunde la tele`
