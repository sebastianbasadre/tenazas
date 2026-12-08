---
name: skill-guard
description: "Revisa un skill antes de activarlo: bloquea descargas ejecutadas en una shell, lectura de credenciales y acceso al socket de Docker. Triggers: revisá el skill X."
---

# skill-guard

Escáner con reglas fijas (no un checklist para el modelo). Veredicto OK / REVISAR / BLOQUEADO. CLI: python3 -m skills_pack.skill_guard <carpeta> --name owner/slug. Correlo antes de instalar cualquier skill de ClawHub o de aceptar uno de skill-factory.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `revisá el skill weather`
