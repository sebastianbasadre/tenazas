"""Root-only, hash-pinned VM extension: the ChatGPT skills tools (notes, graph, documents).

Same shape as deploy_applications_mcp.py, which it reuses: copy the installed
MCP and OAuth releases, apply reviewed contextual patches, add the two skills
modules, give the gateway its own restricted SSH capability, and switch with
drop-ins that sort after the applications ones. TLS, OAuth configuration,
tunnel and boot settings are left as installed. Installs no NAS password.

Two modes:
  build    (on the PC)  python tools/deploy_skills_mcp.py build --base <git-ref> [--head <git-ref>] --out <dir>
  install  (on the VM, as root)  python3 deploy_skills_mcp.py install --bundle <dir>/bundle.json --sha256 <hash>
The install directory must also hold nas-key and known_hosts (see docs/chatgpt-skills-mcp.md).
"""

import argparse
import base64
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deploy_applications_mcp import apply_text, copy_python, new_file, property, run  # noqa: E402

RELEASE = "skills-chatgpt-v1"
FILES = ("mcp_skills_contract.py", "mcp_skills_client.py")
PATCHED = {
    "gateway_patch": "workspace/runtime/mcp_readonly_gateway.py",
    "proxy_patch": "workspace/runtime/mcp_oauth_proxy.py",
}
CONFIG = Path("/etc/tenazas-skills-mcp")
DROPIN = "zzz-skills.conf"  # sorts after zzz-applications.conf, so its ExecStart wins


TUNNEL = "tenazas-tunnel.service"


def switch_commands():
    """The systemctl calls that switch releases, in order; any failure rolls back.

    The old proxy must never front add_note (it would not check write:notes),
    so the gateway stops before the proxy restarts. The tunnel is not part of
    this gate: see restart_tunnel.
    """
    return [
        ("systemctl", "stop", "tenazas-mcp.service"),
        ("systemctl", "restart", "tenazas-oauth-proxy.service"),
        ("systemctl", "start", "tenazas-mcp.service"),
        ("systemctl", "is-active", "tenazas-mcp.service", "tenazas-oauth-proxy.service"),
    ]


def restart_tunnel(was_active, runner=subprocess.run):
    """Start the tunnel again after the switch, if it was running before.

    tenazas-tunnel declares Requires= on the gateway and the proxy, so the
    switch's `stop tenazas-mcp` stops it too, and starting the services does
    not start it (Restart= never applies to a stop systemd queued itself). On
    2026-12-08 that left ChatGPT without Tenazas until it was started by hand.
    A tunnel failure is reported, not rolled back: the new release is up, and
    the old one would not bring the tunnel back either.
    """
    if not was_active:
        return "not running before the install; left stopped"
    started = runner(["systemctl", "start", TUNNEL], check=False).returncode == 0
    if started and runner(["systemctl", "is-active", "--quiet", TUNNEL], check=False).returncode == 0:
        return "active"
    return "START FAILED: run `sudo systemctl start tenazas-tunnel` and check its journal"


def rollback_script(gateway_dropin, proxy_dropin, backup, tunnel_was_active):
    # Stopping the gateway stops the tunnel (Requires=); bring it back if it ran,
    # without making a tunnel problem look like a failed rollback.
    tunnel = (
        f'systemctl start {TUNNEL} || echo "rollback done; start {TUNNEL} by hand" >&2\n'
        if tunnel_was_active
        else ""
    )
    return f"""#!/bin/sh
set -eu
systemctl stop tenazas-mcp.service
mv {gateway_dropin} {backup}/disabled-gateway.conf
mv {proxy_dropin} {backup}/disabled-proxy.conf
systemctl daemon-reload
systemctl restart tenazas-oauth-proxy.service
systemctl start tenazas-mcp.service
{tunnel}"""


def patch_between(before, after, name):
    # Context lines are required: apply_text refuses a hunk with no "before" text.
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True), name, name, n=3
        )
    )


def build(base, head, out):
    """Both sides come from git objects, never the working tree: a Windows
    checkout has CRLF there, and the VM's installed files are LF."""
    repo = Path(__file__).resolve().parent.parent

    def show(ref, relative):
        return subprocess.check_output(["git", "show", f"{ref}:{relative}"], cwd=repo)

    payload = {"files": {}}
    for key, relative in PATCHED.items():
        before, after = show(base, relative).decode(), show(head, relative).decode()
        if "\r" in before or "\r" in after:
            raise ValueError(f"{relative} has CR line endings in git")
        patch = patch_between(before, after, relative)
        if apply_text(before, patch) != after:
            raise ValueError(f"Patch for {relative} does not reproduce {head}")
        payload[key] = patch
    for name in FILES:
        data = show(head, "workspace/runtime/" + name)
        if b"\r" in data:
            raise ValueError(f"{name} has CR line endings in git")
        compile(data, name, "exec")
        payload["files"][name] = base64.b64encode(data).decode()
    out.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True).encode()
    (out / "bundle.json").write_bytes(raw)
    for tool in ("deploy_skills_mcp.py", "deploy_applications_mcp.py"):
        (out / tool).write_bytes(show(head, "tools/" + tool))
    digest = hashlib.sha256(raw).hexdigest()
    print(json.dumps({"bundle": str(out / "bundle.json"), "sha256": digest, "base": base, "head": head}))
    return digest


def install(bundle, expected):
    import grp
    import pwd

    if os.geteuid() != 0:
        raise ValueError("Root required")
    raw = bundle.read_bytes()
    if len(raw) > 2**20 or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Bundle hash mismatch")
    payload = json.loads(raw)
    if set(payload) != {"gateway_patch", "proxy_patch", "files"} or set(payload["files"]) != set(FILES):
        raise ValueError("Bundle layout mismatch")
    gateway_base = Path(property("tenazas-mcp.service", "WorkingDirectory"))
    proxy_base = Path(property("tenazas-oauth-proxy.service", "WorkingDirectory"))
    if not str(gateway_base).startswith("/opt/tenazas-mcp/releases/") or not str(
        proxy_base
    ).startswith("/opt/tenazas-oauth-proxy/releases/"):
        raise ValueError("Unexpected installed releases")
    gateway_new = Path("/opt/tenazas-mcp/releases") / RELEASE
    proxy_new = Path("/opt/tenazas-oauth-proxy/releases") / RELEASE / "app"
    backup = Path("/var/backups/tenazas-skills-mcp") / RELEASE
    if any(p.exists() for p in (gateway_new, proxy_new.parent, backup, CONFIG)):
        raise ValueError("Refuse release overwrite")
    uid, gid = pwd.getpwnam("tenazas-mcp").pw_uid, grp.getgrnam("tenazas-mcp").gr_gid
    oauth_group = property("tenazas-oauth-proxy.service", "Group")
    oauth_gid = (
        grp.getgrnam(oauth_group).gr_gid
        if oauth_group
        else pwd.getpwnam(property("tenazas-oauth-proxy.service", "User")).pw_gid
    )
    backup.mkdir(parents=True, mode=0o700)
    for service in ("tenazas-mcp.service", "tenazas-oauth-proxy.service"):
        new_file(backup / (service + ".before"), run("systemctl", "cat", service), 0o600)
    copy_python(gateway_base, gateway_new, gid)
    copy_python(proxy_base, proxy_new, oauth_gid)
    gateway_path = gateway_new / PATCHED["gateway_patch"]
    proxy_path = proxy_new / PATCHED["proxy_patch"]
    gateway_path.write_text(apply_text(gateway_path.read_text(), payload["gateway_patch"]))
    proxy_path.write_text(apply_text(proxy_path.read_text(), payload["proxy_patch"]))
    for name, value in payload["files"].items():
        data = base64.b64decode(value, validate=True)
        compile(data, name, "exec")
        path = gateway_new / "workspace/runtime" / name
        new_file(path, data)
        os.chown(path, 0, gid)
    CONFIG.mkdir(mode=0o750)
    os.chown(CONFIG, 0, gid)
    for name in ("nas-key", "known_hosts"):
        source = bundle.parent / name
        if source.is_symlink() or not source.is_file():
            raise ValueError("SSH capability missing")
        new_file(CONFIG / name, source.read_bytes(), 0o400)
        os.chown(CONFIG / name, uid, gid)
    new_file(
        CONFIG / "config.json",
        json.dumps({"key_file": str(CONFIG / "nas-key"), "known_hosts": str(CONFIG / "known_hosts")}),
    )
    os.chown(CONFIG / "config.json", 0, gid)
    # Check the fixed SSH capability as the restricted service account before switching.
    preflight = (
        "from workspace.runtime.mcp_skills_client import SkillsClient; "
        f"r=SkillsClient('{CONFIG}/config.json').call('search_notes',{{'query':'tenazas'}}); "
        "assert r['ok'], r; print('SKILLS_SSH_OK')"
    )
    checked = subprocess.run(
        [
            "runuser", "-u", "tenazas-mcp", "--", "/usr/bin/env", "PYTHONPATH=" + str(gateway_new),
            "/usr/bin/python3", "-B", "-c", preflight,
        ],
        capture_output=True,
        timeout=15,
        text=True,
    )
    if checked.returncode or "SKILLS_SSH_OK" not in checked.stdout:
        # Nothing is switched yet; say why, and what to remove before a retry.
        tail = (checked.stderr or checked.stdout).strip()[-400:]
        raise ValueError(
            f"Preflight failed: {tail} | before retrying remove {gateway_new}, {proxy_new.parent}, {CONFIG}, {backup}"
        )
    effective = property("tenazas-mcp.service", "ExecStart")
    match = re.search(r"argv\[\]=(.*?);", effective)
    if not match:
        raise ValueError("Gateway argv unavailable")
    arguments = match[1].strip().split()
    if (
        arguments[:3] != ["/usr/bin/python3", "-m", "workspace.runtime.mcp_readonly_gateway"]
        or any(not re.fullmatch(r"[A-Za-z0-9_./:=+%-]+", a) for a in arguments)
        or "--skills-config" in arguments
    ):
        raise ValueError("Gateway argv changed")
    arguments += ["--skills-config", str(CONFIG / "config.json")]
    gateway_dropin = Path("/etc/systemd/system/tenazas-mcp.service.d") / DROPIN
    proxy_dropin = Path("/etc/systemd/system/tenazas-oauth-proxy.service.d") / DROPIN
    new_file(
        gateway_dropin,
        f"[Service]\nWorkingDirectory={gateway_new}\nEnvironment=PYTHONPATH={gateway_new}\nExecStart=\nExecStart={' '.join(arguments)}\n",
        0o644,
    )
    new_file(
        proxy_dropin,
        f"[Service]\nWorkingDirectory={proxy_new}\nEnvironment=PYTHONPATH={proxy_new}\n",
        0o644,
    )
    # Measured before anything stops it: the switch below takes it down.
    tunnel_was_active = subprocess.run(
        ["systemctl", "is-active", "--quiet", TUNNEL], check=False
    ).returncode == 0
    new_file(
        backup / "rollback.sh",
        rollback_script(gateway_dropin, proxy_dropin, backup, tunnel_was_active),
        0o700,
    )
    try:
        run("systemd-analyze", "verify", "tenazas-mcp.service", "tenazas-oauth-proxy.service")
    except Exception:
        # Not switched yet: take the drop-ins away so no later reload activates them.
        gateway_dropin.unlink(missing_ok=True)
        proxy_dropin.unlink(missing_ok=True)
        raise
    run("systemctl", "daemon-reload")
    try:
        for command in switch_commands():
            run(*command)
    except Exception:
        run("/bin/sh", str(backup / "rollback.sh"))
        raise
    tunnel = restart_tunnel(tunnel_was_active)
    print(
        json.dumps(
            {"status": "INSTALLED", "release": RELEASE, "write_scope_required": "write:notes", "tunnel": tunnel}
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    b = sub.add_parser("build")
    b.add_argument("--base", required=True, help="git ref whose gateway/proxy match the VM's installed ones")
    b.add_argument("--head", default="HEAD", help="git ref holding the reviewed skills release")
    b.add_argument("--out", type=Path, required=True)
    i = sub.add_parser("install")
    i.add_argument("--bundle", type=Path, required=True)
    i.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.mode == "build":
        build(args.base, args.head, args.out)
        return 0
    try:
        install(args.bundle, args.sha256)
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "INSTALL_FAILED",
                    "type": type(error).__name__,
                    "reason": str(error) if type(error) is ValueError else "Details suppressed",
                }
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
