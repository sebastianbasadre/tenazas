# VM `tenazas-mcp-gateway` (Synology VMM, dentro del NAS)

Máquina virtual que corre **dentro del NAS DS923+** vía Synology Virtual Machine
Manager. Aloja la capa MCP expuesta hacia afuera: `tenazas-mcp`,
`tenazas-oauth-proxy` y `tenazas-tunnel` (systemd). No es un host físico aparte
y no tiene nada que ver con el container `openclaw`.

## Datos (verificados 2026-12-04)

| Campo | Valor |
|---|---|
| Nombre VMM | `tenazas-mcp-gateway` |
| Host en ejecución | NAS (192.168.2.2) |
| IP LAN | **192.168.2.91** (DHCP, ver nota) |
| MAC | `02:11:32:26:e7:67` (virtio-net, MTU 9000, sobre `ovs_bond0`) |
| UUID qemu | `f237fdfb-58ae-469a-8df3-87a7c4749c91` |
| CPUs | 2 |
| Memoria | 4 GB |
| Firmware | Legacy BIOS |
| Tipo de máquina | PC, video vga |
| Guest Agent | **No instalado** → VMM muestra IP `-` |
| Inicio automático | **No** |
| Sincronizar hora con host | Sí |
| SSH | puerto 22 abierto; ICMP (ping) no responde |
| Key SSH (Windows) | `~/.ssh/UbuntuMCP.ppk` (formato PuTTY) |

## Servicios en la VM

Paths según [deploy_applications_mcp.py](../tools/deploy_applications_mcp.py) y
[tenazas-mcp-v2-staging.md](tenazas-mcp-v2-staging.md):

- `tenazas-mcp.service` — servidor MCP (`/opt/tenazas-mcp/releases/...`)
- `tenazas-oauth-proxy.service` — proxy OAuth (`/opt/tenazas-oauth-proxy/releases/...`, TLS en `/opt/tenazas-oauth-proxy/tls/`)
- `tenazas-tunnel.service` — túnel de salida hacia el cliente MCP
- `tenazas-mcp-snapshot.timer`

Contrato de seguridad del proxy: [tenazas-oauth-proxy.md](tenazas-oauth-proxy.md).

Las herramientas de notas, grafo y documentos (cuando se instale la release
`skills-chatgpt-v1`) usan su propia clave en `/etc/tenazas-skills-mcp/` y drop-ins
`zzz-skills.conf`: [chatgpt-skills-mcp.md](chatgpt-skills-mcp.md).

## Qué cliente usa el túnel

`tenazas-tunnel` es el **OpenAI Secure MCP Tunnel** (`tunnel-client-runtime`):
hace polling al control plane `api.openai.com:443` y reenvía comandos al MCP
local `https://localhost:8445/mcp` (server `tenazas-readonly-test`). OAuth vía
Auth0. Es el conector que usa el chat de ChatGPT para hablar con Tenazas.
Health local del túnel: `127.0.0.1:8080`.

## Incidente 2026-11-30 → 2026-12-05: el chat devolvía 429

- La VM se detuvo el 30/11 a las 17:53 UTC. Como el inicio automático está en
  **No**, quedó apagada hasta el 05/12 a las 00:55 UTC (boot `ab971bb4…`).
- Mientras tanto no había cliente de túnel conectado. El chat del lado de
  OpenAI respondía con error (429) porque no tenía con quién hablar.
- Cuando se volvió a encender la VM: el túnel se conectó, la sesión MCP se
  inicializó y el discovery fue reenviado. El proxy devolvió 200/202. Hubo un
  413 y dos 405 al arranque, durante el probe inicial; no se repitieron.
- Solución de fondo: activar el inicio automático en VMM.

## Trampas conocidas

- **Parar `tenazas-mcp` o `tenazas-oauth-proxy` apaga el túnel.**
  `tenazas-tunnel` tiene `Requires=` sobre los dos: un `stop` de cualquiera para
  también el túnel, y volver a arrancarlos no lo arranca (`Restart=` no aplica a una
  parada que pidió systemd). Un `systemctl restart` reinicia el túnel junto con el
  servicio, salvo que el túnel ya estuviera parado. Después de un `stop`/`start`:
  `sudo systemctl start tenazas-tunnel`. Pasó el 2026-12-08 con el instalador de
  skills, que ahora lo vuelve a arrancar solo; el `rollback.sh` de esa release
  instalada en la VM no lo hace.

- **El chat responde 429 o "error de túnel"**: lo primero es verificar que la
  VM esté encendida y que `tenazas-tunnel` esté activo.

- **`journalctl -u tenazas-oauth-proxy` en el NAS no devuelve nada**: la unit
  vive en la VM, no en DSM. En el NAS, `systemctl status` da `not-found`.
- **VMM muestra IP `-`** porque no hay qemu-guest-agent. Para encontrar la IP:
  buscar la MAC `02:11:32:26:e7:67` en la tabla ARP (`Get-NetNeighbor` en
  Windows tras un ping sweep, o `/proc/net/arp` en el NAS).
- **No responde ping**: usar un test TCP al 22 para ver si está viva.
- **Inicio automático = No**: después de reiniciar el NAS la VM queda apagada y
  el túnel/chat MCP se cae hasta encenderla a mano en VMM.
- La IP es DHCP: si cambia, actualizar esta doc (o reservarla en el router).

## Diagnóstico rápido

```bash
# Desde la VM (no desde el NAS)
sudo journalctl -u tenazas-oauth-proxy --since '20 minutes ago' --utc -o short-iso --no-pager |
  awk 'match($0, /request status=[0-9][0-9][0-9]/) {print $1, substr($0,RSTART,RLENGTH)}' |
  tail -n 15
systemctl is-active tenazas-mcp tenazas-oauth-proxy tenazas-tunnel
```

```bash
# Desde el NAS: confirmar que la VM corre y su MAC
ps -eo pid,args | grep 'guest=f237fdfb' | grep -v grep
```

## Pendientes recomendados

- Instalar `qemu-guest-agent` en la VM (VMM mostraría IP y permitiría apagado limpio).
- Activar inicio automático en VMM.
- Reservar 192.168.2.91 en DHCP del router.
