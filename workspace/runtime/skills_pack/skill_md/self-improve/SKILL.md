---
name: self-improve
description: "Aprende de las correcciones del dueño y propone lecciones con aprobación. Triggers: qué aprendiste."
---

# self-improve

Cuando el dueño corrige una respuesta ("no, eso está mal"), se guarda. Si un skill acumula 3 correcciones en 30 días, propone agregar una lección a su SKILL.md; solo se escribe después de aprobar en Telegram. Nunca toca openclaw.json, SOUL.md ni AGENTS.md. Corre solo los domingos 21:00 si ENABLE_SKILLS_PACK_WATCH=true.

Lo ejecuta el router de Telegram en forma determinística (skills_pack, sin LLM para decidir).
Código: `/home/tenazas/runtime/skills_pack/`. Documentación: `docs/skills-pack.md`.

## Ejemplos

- `qué aprendiste esta semana`
