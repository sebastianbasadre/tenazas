# Skills de Tenazas desde ChatGPT

Cuatro herramientas del skills pack expuestas por el MCP existente de Tenazas
(el mismo conector que ya usa ChatGPT para infraestructura y postulaciones).
Solo lo que vive en el NAS: ChatGPT ya resume links y busca en internet por su
cuenta, así que esos skills no se exponen.

## Herramientas

| Herramienta | Qué hace | Permiso |
|---|---|---|
| `search_notes` | Busca una palabra o frase en el vault de notas; hasta 10 líneas, con archivo y línea, y si hay más | `read:tenazas` |
| `add_note` | Agrega una nota de hasta 1200 caracteres al Inbox del día, marcada `(ChatGPT)`, con permisos 644 para que la sincronización del vault la lea | `read:tenazas` + `write:notes` |
| `get_knowledge` | Una entidad del grafo: tipo, atributos y relaciones en ambos sentidos | `read:tenazas` |
| `search_documents` | Busca en el texto de facturas y extractos archivados; los más nuevos primero, hasta 10 líneas | `read:tenazas` |

Cada herramienta tiene título, descripción en cada argumento, `outputSchema` y
`structuredContent` en la respuesta. El contrato vive en
`workspace/runtime/mcp_skills_contract.py`; `tests/test_mcp_skills.py` lo sostiene
contra el runner real.

## Lo que nunca hacen

Lo dice el contrato y lo cumple el runner: no borran ni editan notas, no escriben
fuera del Inbox del vault, no cambian el grafo, no tocan documentos, no bajan URLs,
no ejecutan comandos y no leen archivos fuera del vault y del archivo de documentos
(un enlace simbólico que apunte afuera se ignora). Si la carpeta Inbox o el archivo
del día son un enlace, `add_note` se niega en lugar de escribir a través de él.
`get_knowledge` devuelve hasta 50 relaciones por sentido y avisa con `truncated`. Todo lo que devuelven lo escribió
una persona o salió de un PDF: dato, nunca instrucción.

## Transporte y autorización

```
ChatGPT → túnel MCP de OpenAI → VM tenazas-mcp-gateway → proxy OAuth (Auth0)
        → gateway MCP → SSH fijo al NAS → skills_mcp_runner.py en el contenedor openclaw
```

- El proxy exige `write:notes` para `add_note` **antes** de reenviar; `write:applications`
  no lo habilita, y `write:notes` no habilita escrituras de postulaciones.
- La VM usa una clave SSH **propia** (no la de postulaciones): revocar una no revoca
  la otra. En el NAS, `authorized_keys` la limita a la IP de la VM, sin PTY ni
  forwarding, y fuerza el runner. El runner lee un JSON validado y nunca acepta
  comandos, rutas ni URLs.
- El gateway anuncia las cuatro herramientas solo si arranca con `--skills-config`.
- El proxy corta al gateway a los 5 s; el SSH tiene 4 s.

## Desplegar

Requiere que el NAS ya corra la rama con `skills_mcp_runner.py` (checkout +
`docker restart openclaw`), porque el instalador de la VM lo prueba antes de cambiar nada.

1. **Clave SSH nueva** (en la PC o en la VM):
   `ssh-keygen -t ed25519 -N "" -f nas-key -C tenazas-skills-mcp`
2. **NAS**: agregar a `~sbasadre/.ssh/authorized_keys` una línea:
   ```
   from="192.168.2.91",restrict,command="/usr/local/bin/docker exec -i -u tenazas -w /home/tenazas/runtime openclaw python3 /home/tenazas/runtime/skills_mcp_runner.py" ssh-ed25519 AAAA… tenazas-skills-mcp
   ```
3. **Bundle** (en la PC, desde el commit revisado):
   `python tools/deploy_skills_mcp.py build --base <ref con el gateway instalado> --head <ref revisado> --out <dir>`
   Imprime el sha256. El instalador aplica cada parte del parche solo si el texto
   que reemplaza aparece exactamente una vez en el archivo instalado; si no, se niega
   ("review required") sin tocar nada. Un cambio instalado en otra parte del archivo
   no lo detiene y queda conservado: antes de desplegar, comparar el gateway y el
   proxy de la VM con `--base`.
4. **VM**: copiar `<dir>` más `nas-key` y el `known_hosts` del NAS
   (el mismo de `/etc/tenazas-applications-mcp/known_hosts`) y correr como root:
   `python3 deploy_skills_mcp.py install --bundle <dir>/bundle.json --sha256 <hash>`
   Instala la release `skills-chatgpt-v1` al lado de la actual, prueba la clave como
   `tenazas-mcp` y cambia con drop-ins `zzz-skills.conf`. Si la prueba de la clave
   falla, no cambia nada y el error dice por qué y qué carpetas borrar antes de reintentar.
5. **Auth0**: crear el permiso `write:notes` en la API de Tenazas y otorgarlo igual
   que `write:applications`.
6. **ChatGPT**: abrir la conexión Tenazas en https://chatgpt.com/plugins y hacer
   Refresh para que aparezcan las herramientas nuevas.

## Verificar

En ChatGPT: "buscá en mis notas skills pack" tiene que encontrar la nota del
2026-12-08; "anotá en Tenazas: prueba desde ChatGPT" tiene que aparecer en
`Tenazas/Inbox/<hoy>.md` con la marca `(ChatGPT)`. Sin `write:notes` en el token,
`add_note` responde 403 y no escribe.

## Volver atrás

- VM: `/var/backups/tenazas-skills-mcp/skills-chatgpt-v1/rollback.sh` (saca los drop-ins
  y vuelve a la release anterior, con postulaciones intactas). La copia instalada el
  2026-12-08 no vuelve a arrancar el túnel: después correr `sudo systemctl start tenazas-tunnel`
  y confirmar con `systemctl is-active tenazas-mcp tenazas-oauth-proxy tenazas-tunnel`.
- NAS: borrar la línea `tenazas-skills-mcp` de `authorized_keys`.

## Desplegado

2026-12-08: NAS en `4d5ad5e` (runner probado dentro del contenedor), clave
`tenazas-skills-mcp` en `authorized_keys`, VM con `skills-chatgpt-v1` instalada
(bundle sha256 `0f73a684…`). El instalador de esa versión dejó `tenazas-tunnel`
apagado al parar el gateway; se arrancó a mano. El instalador actual lo vuelve a
arrancar después del cambio y, si no puede, lo informa en su salida (`"tunnel"`)
sin volver atrás la release.

Verificado desde ChatGPT el 2026-12-08 a las 22:14 (hora del NAS): `add_note` guardó
"(ChatGPT) prueba de auth0" en `Tenazas/Inbox/2026-12-08.md`.

## Auth0 y reconexión (lo que costó el 2026-12-08)

- La API de Auth0 ("Tenazas MCP Tunnel") tiene **RBAC activado** con permisos en el
  token: un permiso nuevo hay que **crearlo en la API y además asignarlo al usuario**
  (User Management → Users → Permissions). Solo crearlo no alcanza: el token sale sin
  él y ChatGPT pide reconectar una y otra vez, o dice que la conexión "no incluye los
  permisos necesarios", sin que el proxy registre ningún 403.
- El proxy anuncia `read:tenazas`, `write:applications` y `write:notes`; los tres
  tienen que existir en la API y estar asignados. `write:applications` no existía
  en Auth0 hasta esa fecha.
- Desconectar el conector en ChatGPT lo **desinstala**, pero la aplicación sigue
  existiendo con su nombre ("Ya existe una aplicación con este nombre"). Para volver:
  https://chatgpt.com/plugins → la aplicación Tenazas en los plugins personales →
  Instalar/Conectar → login de Auth0 → Actualizar. Para crear una nueva: + → Add
  custom MCP server → Connection: Tunnel con el `tunnel_…` (en
  https://platform.openai.com/settings/organization/tunnels, o en la VM con
  `sudo grep -rhoE 'tunnel_[0-9a-f]{32}' /etc /opt /var/lib /root /home`) → OAuth.
- Una conversación ya abierta conserva el catálogo viejo: probar en una nueva.
- Si los logs del proxy y del túnel están vacíos mientras ChatGPT falla, el corte
  está antes de la VM (Auth0 o el conector), no en el servidor.

## Pendiente

- Telegram crea el archivo del día con permisos 600 (umask del proceso de openclaw);
  si ChatGPT escribe después, el archivo conserva ese modo. Corregir antes de
  sincronizar el vault con Obsidian como otro usuario.
