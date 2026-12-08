# Recurring staging refresh preparation

The existing source service uses release `275A180/source` and reads schema 2
from `/volume1/tenazas-mcp-discovery-v2/staging/runtime`. The October 24 manual
refresh passed publication checks and was served through ChatGPT. The original
first-run claim and subsequent refresh claim remain historical evidence.

`tools/mcp_discovery_cadence.py` prepares a recurring runner without starting it.
It requires explicit acceptance of the previously documented image-review
limitations for recurring runs of the pinned image/release. A timer interval
must be selected. The old deployment notes specify TTL 300, but that is not a
verification of the current producer configuration. A 240-second interval leaves
some margin for a typical 30-second quick scan and the source refresh; it cannot
guarantee freshness when scans fail, are skipped, or take longer. Freshness
timestamps and downstream TTL are never rewritten by this runner.

## NAS preparation

Leave DSM task 12 enabled. Wait until its current runtime process exits. Run as
root from the shared checkout, once the interval and recurring risk acceptance
are agreed:

```sh
sudo /usr/local/bin/python3.13 -ISB \
  /volume1/docker/openclaw/tools/mcp_discovery_cadence.py prepare \
  --interval-seconds 240 --accept-reviewed-image-limitations
```

This creates a private `cadence` directory, copies and pins the reviewed refresh
launcher, creates candidate systemd files, and backs up the original legacy
`runtime.py`. It wraps only `_network_scan()` in a shared coordination lock;
the remainder of normal runtime operation continues. It does not start or install
the timer. Preparation refuses to overwrite an existing cadence directory.
If preparation fails after creating that directory, inspect its contents and
backup; do not delete it and repeat blindly.

## Proof cycle, then schedule

```sh
sudo /usr/local/bin/python3.13 -ISB \
  /volume1/tenazas-mcp-discovery-v2/cadence/runner.py run
```

The runner holds both the network-step coordination lock and the existing
legacy discovery lock. A busy lock or active runtime/scanner causes a skip with
no observation timestamp change. Every actual cycle gets a separate private
authorization, launcher, execution claim, and validation report. The launcher
retains the original release hashes, image pin, filesystem checks, Watchtower
proof/configuration gate, and administrative lock. The authorization is retired
after each attempted cycle. Image-review approval records review with accepted
limitations; it is not a claim that sensitive image content is absent.

A failed scan or publication check creates `cadence/blocked.json`. Subsequent
cycles refuse to scan. Do not automatically clear this latch, repair data, or
retry a failed execution claim. Review the failed cycle first.

After one successful cycle, check `/network` for the new observation and confirm
that DSM task 12 is still enabled and running successfully. Then:

```sh
sudo /usr/local/bin/python3.13 -ISB \
  /volume1/tenazas-mcp-discovery-v2/cadence/runner.py schedule
sudo systemctl --no-pager list-timers tenazas-mcp-discovery-refresh.timer
sudo journalctl --no-pager -u tenazas-mcp-discovery-refresh.service -n 30
```

Scheduling starts a timer 30 seconds later, then waits the selected interval
after each service completion. Missed cycles are not caught up. Watch two
successful natural timer cycles, publication timestamps, and task 12 status.
The timer is **not enabled at boot** by this operation. Boot persistence is a
separate decision after natural-cycle verification.

## Stop and restoration

```sh
sudo systemctl stop tenazas-mcp-discovery-refresh.timer
sudo systemctl --no-pager show tenazas-mcp-discovery-refresh.service \
  -p ActiveState -p SubState
```

Wait for any active service to finish. Do not kill the service or its Docker
client to stop scheduling: that could release locks before the container exits.
No changes to task 12 are needed. With no cadence scan holding the gate, its
network step runs normally. Removing the harmless runtime coordination wrapper
is optional and should be done only after comparing the current source against
the recorded installed hash and reviewing any intervening runtime edits.

Private per-cycle evidence accumulates in `cadence/run-*`. Monitor disk usage;
no automatic deletion or retention policy is installed by this tool. No OAuth,
tunnel, exporter, source-service, or snapshot-producer configuration is modified.

## Incident 2026-10-25 → 2026-12-08: `/network` frozen for six weeks

The MCP gateway VM, OAuth proxy and tunnel were healthy throughout. ChatGPT was
served the last successful observation from 2026-10-25 because the cadence was
latched. Three gates fired in sequence; none of them scanned or modified data.

1. **Writer timeout latch.** On 2026-10-25 04:19 UTC a quick scan took ~31 s,
   exceeding `QUICK_SCAN_TIMEOUT = 30` in the 275A180 writer. The result file
   recorded `status: timeout` (previous `last_success` preserved) and the runner
   wrote `cadence/blocked.json`. The timer kept firing every 240 s and exiting
   with `BLOCKED` until 2026-12-08.
2. **Runtime guard.** `config.json` pinned the `runtime.py` hash recorded at
   prepare time. Later edits (commit 266810f and uncommitted gluetun work) changed
   the file; the `_network_scan` coordination wrapper is intact. Re-pinned to the
   current working-copy hash.
3. **Watchtower identity.** `nickfedor/watchtower:latest` self-updated on
   2026-11-30 (new container `2f69f345…`, image `05fa1ac1…`, v1.24.3). The
   launcher pinned the previous container/image and a binary-filter proof for
   the old image only.

### Resolution (2026-12-08)

- Re-ran the Watchtower binary-filter proof against the new image with the
  2026-10-22 harness (bundle `admin-rollback/watchtower-binary-proof-bundle-20261208`,
  only the three identity constants changed plus the harness Docker command
  timeout 15→60 s because of NAS I/O load). Report
  `admin-rollback/watchtower-binary-proof-7c147d0e83bc4f79b1abb261def34c89/report.json`:
  `PASS_SYNTHETIC_BINARY_FILTER_ONLY`, 6/6 cases, no production Watchtower change.
- Created immutable release `releases/275A183`: byte-identical to 275A180 except
  `writer/device_discovery.py` with `QUICK_SCAN_TIMEOUT = 60`. Manifest sha256
  `0dbe4f5f3ed4d8221f6c92954dd3e5147feb96d71778fdbeab509763f8b09330`.
  The source service still uses `275A180/source` (unchanged).
- Repointed `cadence/template.py` (release, manifest hash, Watchtower identity,
  proof path/hash), `cadence/runner.py` (`MANIFEST`) and `cadence/config.json`.
  Script: [tools/mcp_discovery_upgrade_275a183.py](../tools/mcp_discovery_upgrade_275a183.py).
  Backups: `admin-rollback/cadence-upgrade-275A183-20261208T150852Z/`.
  Previous latches archived as `cadence/blocked-archived-*.json` (not deleted).
- Manual cycle and natural timer cycles: validation `PASS`, 54 inventory records.

### Known ways this re-blocks

- Any edit to `workspace/runtime/runtime.py` → `Runtime guard changed`. After
  reviewing that the wrapper is intact, re-pin `runtime_sha256` (backup first).
- Any Watchtower self-update → `Reviewed Watchtower identity…` /
  `Additional Watchtower requires review`. Re-run the proof bundle with the new
  identity and re-pin the template. Pinning Watchtower by digest avoids this.
- A latched cadence is silent from the MCP side: check
  `journalctl -u tenazas-mcp-discovery-refresh.service` and `cadence/blocked.json`
  whenever `/network` looks stale.
