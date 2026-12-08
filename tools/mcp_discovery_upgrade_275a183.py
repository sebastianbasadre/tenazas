"""Create release 275A183 (quick timeout 60s) and repoint cadence to it + new Watchtower proof."""
import hashlib, json, os, shutil, subprocess, sys
from datetime import UTC, datetime
from pathlib import Path

B = Path("/volume1/tenazas-mcp-discovery-v2")
OLD_REL, NEW_REL = B / "releases/275A180", B / "releases/275A183"
C = B / "cadence"
PROOF_DIR = "watchtower-binary-proof-7c147d0e83bc4f79b1abb261def34c89"
PROOF = B / "admin-rollback" / PROOF_DIR / "report.json"
OLD_PROOF_DIR = "watchtower-binary-proof-295c58c5ed584d4ab69e7912eb3f733a"
OLD_PROOF_SHA = "d53b46eea348dd16b0f61784c2355060344af7a00c97725934bfbee76bd501dc"
OLD_MANIFEST = "af36ef7d712d94c07d9c527351b22ca1252669c8568a8522387f1f7c09f3d4fa"
OLD_WT_ID = "467f8b1416b37c7353efe03e505e517cc6d20a3741bfbfb28d1e51850f852c42"
NEW_WT_ID = "2f69f34508dff5f75c1813b75827cc6755349c727ed600e3fc335bd22b949fbc"
OLD_WT_IMG = "sha256:5245f689657a0599fdd59c015ef02f691de48f80278e5ddba11230dd6240ef08"
NEW_WT_IMG = "sha256:05fa1ac1bfb2e06791cd9e9e6eb5291e1e2b274039399960f9ffcd7f7dd27adc"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def need(ok, msg):
    if not ok:
        raise SystemExit("ABORT: " + msg)


def replace_once(text, old, new, what):
    need(text.count(old) == 1, f"{what}: expected exactly one match")
    return text.replace(old, new, 1)


def write_atomic(path, raw, mode):
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(raw); f.flush(); os.fsync(f.fileno())
    os.chown(tmp, 0, 0); os.chmod(tmp, mode)
    os.replace(tmp, path)


need(os.geteuid() == 0, "root required")
st = subprocess.run(["systemctl", "is-active", "tenazas-mcp-discovery-refresh.timer"],
                    capture_output=True, text=True).stdout.strip()
need(st != "active", "timer is active")

# Proof sanity
proof_raw = PROOF.read_bytes()
proof = json.loads(proof_raw)
need(proof["status"] == "PASS_SYNTHETIC_BINARY_FILTER_ONLY" and proof["image"] == NEW_WT_IMG
     and len(proof["cases"]) == 6, "proof not PASS for new image")
proof_sha = sha(proof_raw)

# 1. New immutable release
need(not NEW_REL.exists(), "275A183 already exists")
shutil.copytree(OLD_REL, NEW_REL, copy_function=shutil.copy2, symlinks=True)
dd = NEW_REL / "writer/device_discovery.py"
text = replace_once(dd.read_text(), "QUICK_SCAN_TIMEOUT = 30\n", "QUICK_SCAN_TIMEOUT = 60\n", "timeout")
write_atomic(dd, text.encode(), 0o644)
manifest = json.loads((OLD_REL / "release-manifest.json").read_bytes())
need(sha((OLD_REL / "release-manifest.json").read_bytes()) == OLD_MANIFEST, "old manifest hash")
manifest["step"] = "275A.183"
manifest["origin"] = "275A.182 writer with QUICK_SCAN_TIMEOUT 30->60 (2026-10-25 31s timeout); no other changes"
manifest["writer_files"]["device_discovery.py"] = sha(dd.read_bytes())
for name, h in manifest["writer_files"].items():
    need(sha((NEW_REL / "writer" / name).read_bytes()) == h, f"writer hash {name}")
mraw = (json.dumps(manifest, indent=2) + "\n").encode()
write_atomic(NEW_REL / "release-manifest.json", mraw, 0o644)
sums = "".join(f"{h}  writer/{n}\n" for n, h in sorted(manifest["writer_files"].items()))
write_atomic(NEW_REL / "WRITER-SHA256SUMS", sums.encode(), 0o644)
for p in [NEW_REL, *NEW_REL.rglob("*")]:
    os.lchown(p, 0, 0)
new_manifest = sha(mraw)

# 2. Backups
ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
bk = B / "admin-rollback" / f"cadence-upgrade-275A183-{ts}"
bk.mkdir(mode=0o700)
for n in ("template.py", "runner.py", "config.json", "blocked.json"):
    if (C / n).exists():
        shutil.copy2(C / n, bk / n)

# 3. Template
t = (C / "template.py").read_text()
t = replace_once(t, 'RELEASE = ROOT / "releases/275A180"', 'RELEASE = ROOT / "releases/275A183"', "release")
t = replace_once(t, f'MANIFEST_HASH = "{OLD_MANIFEST}"', f'MANIFEST_HASH = "{new_manifest}"', "manifest")
t = replace_once(t, OLD_WT_ID, NEW_WT_ID, "wt id")
t = replace_once(t, f'expected_image = "{OLD_WT_IMG}"', f'expected_image = "{NEW_WT_IMG}"', "wt image")
t = replace_once(t, OLD_PROOF_DIR, PROOF_DIR, "proof dir")
t = replace_once(t, OLD_PROOF_SHA, proof_sha, "proof sha")
compile(t, "template.py", "exec")
traw = t.encode()
write_atomic(C / "template.py", traw, 0o600)

# 4. Runner
r = (C / "runner.py").read_text()
r = replace_once(r, f'MANIFEST = "{OLD_MANIFEST}"', f'MANIFEST = "{new_manifest}"', "runner manifest")
compile(r, "runner.py", "exec")
rraw = r.encode()
write_atomic(C / "runner.py", rraw, 0o600)

# 5. Config
cfg = json.loads((C / "config.json").read_bytes())
cfg["manifest_sha256"] = new_manifest
cfg["runner_sha256"] = sha(rraw)
cfg["template_sha256"] = sha(traw)
write_atomic(C / "config.json", (json.dumps(cfg, indent=2, sort_keys=True) + "\n").encode(), 0o600)

# 6. Archive preflight latch from 2026-12-08 attempt
if (C / "blocked.json").exists():
    os.rename(C / "blocked.json", C / f"blocked-archived-{ts}.json")

print(json.dumps({"release": str(NEW_REL), "manifest_sha256": new_manifest, "proof_sha256": proof_sha,
                  "runner_sha256": cfg["runner_sha256"], "template_sha256": cfg["template_sha256"],
                  "backup": str(bk)}, indent=2))
