"""ChatGPT skills tools: contract, NAS runner, VM client, gateway and proxy scope."""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from workspace.runtime import mcp_skills_contract as contract
from workspace.runtime.mcp_skills_client import SkillsClient

import skills_mcp_runner as runner
from skills_pack import knowledge_graph


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    docs = tmp_path / "docs"
    state = tmp_path / "state"
    for path in (vault, docs, state):
        path.mkdir()
    monkeypatch.setenv("TENAZAS_OBSIDIAN_VAULT", str(vault))
    monkeypatch.setenv("TENAZAS_DOCS_DIR", str(docs))
    monkeypatch.setenv("TENAZAS_SKILLS_PACK_STATE", str(state))
    return SimpleNamespace(vault=vault, docs=docs, state=state, root=tmp_path)


def conforms(value, schema):
    """The subset of JSON Schema the contract uses; enough to hold results to it."""
    kinds = schema.get("type")
    if kinds is not None:
        kinds = kinds if isinstance(kinds, list) else [kinds]
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: type(v) is int,
            "boolean": lambda v: type(v) is bool,
            "null": lambda v: v is None,
        }
        assert any(checks[k](value) for k in kinds), (value, schema)
    if isinstance(value, dict):
        for key in schema.get("required", []):
            assert key in value, (key, value)
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            assert set(value) <= set(props), (set(value) - set(props))
        for key, sub in props.items():
            if key in value:
                conforms(value[key], sub)
    if isinstance(value, list) and "items" in schema:
        for item in value:
            conforms(item, schema["items"])


def output_schema(name):
    return contract.DEFINITIONS[name][5]


# ── contract ───────────────────────────────────────────────────────────────

def test_four_tools_with_titles_descriptions_schemas_and_hints():
    tools = contract.tools()
    assert [t["name"] for t in tools] == ["search_notes", "add_note", "get_knowledge", "search_documents"]
    for tool in tools:
        assert tool["title"] and tool["annotations"]["title"] == tool["title"]
        assert tool["outputSchema"]["type"] == "object"
        assert tool["annotations"]["destructiveHint"] is False
        assert tool["annotations"]["openWorldHint"] is False
        assert tool["inputSchema"]["additionalProperties"] is False
        for spec in tool["inputSchema"]["properties"].values():
            assert spec["description"]
            assert not any(k.startswith("x-") for k in spec)  # internal flags stay internal


def test_only_add_note_writes_and_it_needs_its_own_scope():
    assert {"add_note"} == contract.WRITE_TOOLS
    for tool in contract.tools():
        writes = tool["name"] in contract.WRITE_TOOLS
        assert tool["annotations"]["readOnlyHint"] is not writes
        scopes = tool["securitySchemes"][0]["scopes"]
        assert contract.READ_SCOPE in scopes
        assert (contract.NOTES_WRITE_SCOPE in scopes) is writes
        assert "write:applications" not in scopes


def test_tools_list_size_budget():
    # Every client loads tools/list into the model's context.
    assert len(json.dumps(contract.tools())) < 7000


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("delete_note", {"query": "x"}),
        ("search_notes", {}),
        ("search_notes", {"query": "x", "path": "/etc/passwd"}),
        ("search_notes", {"query": "x", "owner": "someone"}),
        ("search_notes", {"query": "a\nb"}),
        ("search_notes", {"query": "   "}),
        ("search_notes", {"query": "x" * 201}),
        ("search_notes", {"query": 5}),
        ("add_note", {"text": "hola\x00"}),
        ("add_note", {"text": "hola", "file": "../../x.md"}),
        ("add_note", {"text": "x" * 4001}),
        ("get_knowledge", {"name": "a\tb"}),
        ("search_documents", {"query": ""}),
        ("search_notes", "query"),
    ],
)
def test_validation_refuses_paths_owners_controls_and_unknown_tools(name, arguments):
    with pytest.raises(ValueError):
        contract.validate(name, arguments)


def test_add_note_keeps_line_breaks():
    assert contract.validate("add_note", {"text": "línea 1\nlínea 2\tcon tab"})


# ── NAS runner ─────────────────────────────────────────────────────────────

def test_search_notes_finds_lines_and_reports_truncation(isolated):
    folder = isolated.vault / "Proyectos"
    folder.mkdir()
    (folder / "red.md").write_text("# Red\nEl router está en el living\nnada\n", encoding="utf-8")
    result = runner.dispatch("search_notes", {"query": "ROUTER"})
    assert result == {
        "query": "ROUTER",
        "matches": [{"file": "Proyectos/red.md", "line": 2, "text": "El router está en el living"}],
        "truncated": False,
    }
    conforms(result, output_schema("search_notes"))
    (isolated.vault / "muchas.md").write_text("\n".join(f"router {i}" for i in range(15)), encoding="utf-8")
    result = runner.dispatch("search_notes", {"query": "router"})
    assert len(result["matches"]) == 10 and result["truncated"] is True


def test_search_notes_skips_files_linked_from_outside_the_vault(isolated):
    secret = isolated.root / "secret.md"
    secret.write_text("router clave hunter2", encoding="utf-8")
    try:
        os.symlink(secret, isolated.vault / "link.md")
        outside = isolated.root / "outside"
        outside.mkdir()
        (outside / "x.md").write_text("router afuera", encoding="utf-8")
        os.symlink(outside, isolated.vault / "carpeta", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    assert runner.dispatch("search_notes", {"query": "router"})["matches"] == []


def test_add_note_appends_to_inbox_marked_as_chatgpt(isolated):
    result = runner.dispatch("add_note", {"text": "  comprar cable HDMI\nel de 2 m  "})
    conforms(result, output_schema("add_note"))
    assert result["saved_to"].startswith("Tenazas/Inbox/") and result["saved_to"].endswith(".md")
    body = (isolated.vault / result["saved_to"]).read_text(encoding="utf-8")
    assert "(ChatGPT) comprar cable HDMI\n  el de 2 m" in body
    runner.dispatch("add_note", {"text": "segunda"})
    body = (isolated.vault / result["saved_to"]).read_text(encoding="utf-8")
    assert body.count("(ChatGPT)") == 2  # appends, never replaces


def test_get_knowledge_structured_found_and_not_found():
    knowledge_graph.upsert_entity("NAS", "servidor", {"ip": "192.168.2.2"})
    knowledge_graph.add_relation("Plex", "depende de", "NAS")
    result = runner.dispatch("get_knowledge", {"name": "nas"})
    conforms(result, output_schema("get_knowledge"))
    assert result["found"] is True
    entity = result["entity"]
    assert entity["name"] == "NAS" and entity["type"] == "servidor"
    assert entity["attributes"] == {"ip": "192.168.2.2"}
    assert entity["incoming"] == [{"relation": "depende de", "label": knowledge_graph.REL_LABEL.get("depende de", "depende de"), "entity": "Plex"}]
    missing = runner.dispatch("get_knowledge", {"name": "heladera"})
    assert missing == {"found": False, "entity": None}
    conforms(missing, output_schema("get_knowledge"))


def test_get_knowledge_wildcards_match_themselves():
    knowledge_graph.upsert_entity("router living", "dispositivo")
    assert runner.dispatch("get_knowledge", {"name": "%"})["found"] is False
    assert runner.dispatch("get_knowledge", {"name": "r_uter"})["found"] is False
    assert runner.dispatch("get_knowledge", {"name": "living"})["entity"]["name"] == "router living"


def test_describe_text_unchanged_for_telegram():
    knowledge_graph.upsert_entity("NAS", "servidor", {"ip": "192.168.2.2"})
    knowledge_graph.add_relation("Plex", "depende de", "NAS")
    text = knowledge_graph.describe("NAS")
    assert text.splitlines()[0] == "NAS (servidor)"
    assert "• ip: 192.168.2.2" in text and "Plex" in text


def test_search_documents_newest_first_with_truncation(isolated):
    (isolated.docs / "20261101-090000-edenor.md").write_text("# edenor.pdf\n- total: 15.230,50\nEdenor S.A.", encoding="utf-8")
    (isolated.docs / "20261201-090000-edenor.md").write_text("# edenor.pdf\nEdenor S.A.\n", encoding="utf-8")
    result = runner.dispatch("search_documents", {"query": "edenor s.a."})
    conforms(result, output_schema("search_documents"))
    assert [m["document"] for m in result["matches"]] == ["20261201-090000-edenor.md", "20261101-090000-edenor.md"]
    assert result["truncated"] is False
    (isolated.docs / "20261202-000000-big.md").write_text("\n".join(["Edenor S.A."] * 12), encoding="utf-8")
    result = runner.dispatch("search_documents", {"query": "edenor"})
    assert len(result["matches"]) == 10 and result["truncated"] is True


def test_search_documents_skips_links_out_of_the_archive(isolated):
    secret = isolated.root / "secret.md"
    secret.write_text("Edenor clave", encoding="utf-8")
    try:
        os.symlink(secret, isolated.docs / "20261203-link.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    assert runner.dispatch("search_documents", {"query": "edenor"})["matches"] == []


def run_main(monkeypatch, capsys, raw):
    monkeypatch.setattr(runner.sys, "stdin", SimpleNamespace(buffer=SimpleNamespace(read=lambda n: raw[:n])))
    assert runner.main() == 0
    return json.loads(capsys.readouterr().out)


def test_main_answers_one_json_line(monkeypatch, capsys, isolated):
    (isolated.vault / "a.md").write_text("router", encoding="utf-8")
    out = run_main(monkeypatch, capsys, json.dumps({"name": "search_notes", "arguments": {"query": "router"}}).encode())
    assert out["ok"] is True and out["data"]["matches"][0]["file"] == "a.md"


@pytest.mark.parametrize("raw", [b"not json", b'{"name":"search_notes"}', b"[]", b"x" * 20000])
def test_main_refuses_malformed_requests_without_echo(monkeypatch, capsys, raw):
    out = run_main(monkeypatch, capsys, raw)
    assert out["ok"] is False and out["data"]["code"] == "INVALID_REQUEST"
    assert "not json" not in json.dumps(out) and "Expecting" not in json.dumps(out)


def test_main_hides_internal_failures(monkeypatch, capsys):
    def boom(*_a, **_k):
        raise RuntimeError("/home/tenazas/private/path PRIVATE")

    monkeypatch.setattr(runner.notes, "search", boom)
    out = run_main(monkeypatch, capsys, json.dumps({"name": "search_notes", "arguments": {"query": "x"}}).encode())
    assert out == {"ok": False, "data": {"code": "SKILLS_SERVICE_UNAVAILABLE"}}


# ── VM client ──────────────────────────────────────────────────────────────

@pytest.fixture
def client_config(tmp_path):
    key = tmp_path / "key"
    key.write_text("SYNTHETIC_KEY_FIXTURE")
    key.chmod(0o600)
    known = tmp_path / "known_hosts"
    known.write_text("SYNTHETIC_HOST_FIXTURE")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"key_file": str(key), "known_hosts": str(known)}))
    return config


def test_client_ssh_is_fixed_and_validates_before_connecting(client_config, monkeypatch):
    captured = []

    def run(args, **kwargs):
        captured.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=b'{"ok":true,"data":{"query":"x","matches":[],"truncated":false}}')

    monkeypatch.setattr("workspace.runtime.mcp_skills_client.subprocess.run", run)
    client = SkillsClient(client_config)
    assert client.call("search_notes", {"query": "x"})["ok"] is True
    args, kwargs = captured[0]
    assert args[-1] == "sbasadre@192.168.2.2"
    assert "StrictHostKeyChecking=yes" in args and "BatchMode=yes" in args
    assert json.loads(kwargs["input"]) == {"name": "search_notes", "arguments": {"query": "x"}}
    assert "shell" not in kwargs and kwargs["timeout"] <= 4
    with pytest.raises(ValueError):
        client.call("search_notes", {"query": "x", "path": "/etc"})
    assert len(captured) == 1


@pytest.mark.parametrize(
    "outcome",
    [
        SimpleNamespace(returncode=255, stdout=b""),
        SimpleNamespace(returncode=0, stdout=b'{"ok":"yes","data":{}}'),
        SimpleNamespace(returncode=0, stdout=b'{"data":{}}'),
        SimpleNamespace(returncode=0, stdout=b"x" * (1024**2 + 1)),
        subprocess.TimeoutExpired("ssh", 4),
    ],
)
def test_client_failures_become_value_errors(client_config, monkeypatch, outcome):
    def run(*_a, **_k):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("workspace.runtime.mcp_skills_client.subprocess.run", run)
    with pytest.raises(ValueError):
        SkillsClient(client_config).call("search_notes", {"query": "x"})


# ── VM installer ───────────────────────────────────────────────────────────

def test_installer_patch_handles_pure_insertions_and_refuses_drift():
    from tools.deploy_applications_mcp import apply_text
    from tools.deploy_skills_mcp import patch_between

    before = 'A = 1\n\ndef handler():\n    return 1\n'
    after = before + '\n\ndef skill_tools():\n    return []\n'
    patch = patch_between(before, after, "gateway.py")
    assert apply_text(before, patch) == after
    with pytest.raises(ValueError, match="review required"):
        apply_text(before.replace("return 1", "return 3"), patch)


# ── review round 1 ─────────────────────────────────────────────────────────

def link_dir(link, target):
    """A symlink, or a junction where Windows refuses symlinks."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        try:
            import _winapi
        except ImportError:
            pytest.skip("directory links not permitted here")
        _winapi.CreateJunction(str(target), str(link))


def test_add_note_refuses_a_linked_inbox_folder(isolated):
    outside = isolated.root / "outside"
    outside.mkdir()
    (isolated.vault / "Tenazas").mkdir()
    link_dir(isolated.vault / "Tenazas" / "Inbox", outside)
    with pytest.raises(ValueError, match="enlace"):
        runner.dispatch("add_note", {"text": "hola"})
    assert list(outside.iterdir()) == []


def test_add_note_refuses_a_linked_tenazas_folder(isolated):
    outside = isolated.root / "outside"
    (outside / "Inbox").mkdir(parents=True)
    link_dir(isolated.vault / "Tenazas", outside)
    with pytest.raises(ValueError, match="enlace"):
        runner.dispatch("add_note", {"text": "hola"})
    assert list((outside / "Inbox").iterdir()) == []


def test_add_note_refuses_a_linked_day_file(isolated):
    from datetime import datetime

    target = isolated.root / "victim.txt"
    target.write_text("original", encoding="utf-8")
    inbox = isolated.vault / "Tenazas" / "Inbox"
    inbox.mkdir(parents=True)
    try:
        os.symlink(target, inbox / f"{datetime.now():%Y-%m-%d}.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    with pytest.raises(ValueError, match="enlace"):
        runner.dispatch("add_note", {"text": "hola"})
    assert target.read_text(encoding="utf-8") == "original"


def test_a_full_length_note_is_saved_whole(isolated):
    from skills_pack import notes

    assert len(runner.SOURCE_MARK) + 1 + contract.MAX_NOTE_TEXT <= notes.MAX_NOTE
    text = "x" * (contract.MAX_NOTE_TEXT - 10) + "0123456789"
    result = runner.dispatch("add_note", {"text": text})
    body = (isolated.vault / result["saved_to"]).read_text(encoding="utf-8")
    assert "0123456789\n" in body and result["characters"] == len(text)


def test_proxy_write_tools_match_the_contracts():
    from workspace.runtime import mcp_applications_contract as applications
    from workspace.runtime import mcp_oauth_proxy as proxy

    assert proxy.NOTES_WRITE_TOOLS == contract.WRITE_TOOLS
    assert proxy.APPLICATION_WRITE_TOOLS == applications.WRITE_TOOLS
    assert set(proxy.WRITE_SCOPES) == contract.WRITE_TOOLS | applications.WRITE_TOOLS


def test_relations_keep_insertion_order_and_report_truncation():
    knowledge_graph.add_relation("NAS", "usa", "Zeta")
    knowledge_graph.add_relation("NAS", "usa", "Alfa")
    found = knowledge_graph.lookup("NAS")
    assert [r["entity"] for r in found["outgoing"]] == ["Zeta", "Alfa"]
    assert found["truncated"] is False
    for i in range(knowledge_graph.MAX_LOOKUP_RELATIONS):
        knowledge_graph.add_relation(f"svc{i:02d}", "depende de", "NAS")
    result = runner.dispatch("get_knowledge", {"name": "NAS"})
    conforms(result, output_schema("get_knowledge"))
    assert len(result["entity"]["incoming"]) == knowledge_graph.MAX_LOOKUP_RELATIONS
    assert result["entity"]["truncated"] is False
    knowledge_graph.add_relation("svc-extra", "depende de", "NAS")
    assert runner.dispatch("get_knowledge", {"name": "NAS"})["entity"]["truncated"] is True


# ── review round 2 ─────────────────────────────────────────────────────────

def test_creating_writer_never_overwrites_a_concurrent_append(isolated, monkeypatch):
    """The second writer appends between the creator's open and its write."""
    from datetime import datetime

    from skills_pack import notes

    real_fdopen = os.fdopen
    day = isolated.vault / "Tenazas" / "Inbox" / f"{datetime.now():%Y-%m-%d}.md"

    class Interleaved:
        def __init__(self, fh):
            self.fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self.fh.__exit__(*exc)

        def write(self, data):
            with open(day, "a", encoding="utf-8") as other:  # Telegram, mid-creation
                other.write("- 10:00 nota de telegram\n")
            return self.fh.write(data)

    calls = []

    def fdopen(fd, *args, **kwargs):
        fh = real_fdopen(fd, *args, **kwargs)
        calls.append(fd)
        return Interleaved(fh) if len(calls) == 1 else fh

    monkeypatch.setattr(notes.os, "fdopen", fdopen)
    runner.dispatch("add_note", {"text": "nota de chatgpt"})
    body = day.read_text(encoding="utf-8")
    assert "nota de telegram" in body and "(ChatGPT) nota de chatgpt" in body


def test_linked_tenazas_folder_gets_nothing_created_in_its_target(isolated):
    outside = isolated.root / "outside"
    outside.mkdir()
    link_dir(isolated.vault / "Tenazas", outside)
    with pytest.raises(ValueError, match="enlace"):
        runner.dispatch("add_note", {"text": "hola"})
    assert list(outside.iterdir()) == []


def test_full_length_emoji_note_fits_the_client_to_runner_hop(client_config, monkeypatch, capsys, isolated):
    text = "🦀" * contract.MAX_NOTE_TEXT
    contract.validate("add_note", {"text": text})
    sent = []

    def run(args, **kwargs):
        sent.append(kwargs["input"])
        return SimpleNamespace(returncode=0, stdout=b'{"ok":true,"data":{}}')

    monkeypatch.setattr("workspace.runtime.mcp_skills_client.subprocess.run", run)
    SkillsClient(client_config).call("add_note", {"text": text})
    assert len(sent[0]) <= contract.MAX_REQUEST
    out = run_main(monkeypatch, capsys, sent[0])
    assert out["ok"] is True and out["data"]["characters"] == contract.MAX_NOTE_TEXT


def test_telegram_describe_says_when_relations_were_cut():
    for i in range(knowledge_graph.MAX_LOOKUP_RELATIONS + 1):
        knowledge_graph.add_relation(f"svc{i:02d}", "depende de", "NAS")
    text = knowledge_graph.describe("NAS")
    assert text.splitlines()[-1].startswith("• … y más relaciones")


# ── review round 3 ─────────────────────────────────────────────────────────

def test_full_length_escaped_emoji_call_fits_the_proxy_and_gateway_body_limits():
    from workspace.runtime import mcp_oauth_config, mcp_readonly_gateway

    request_limit = mcp_oauth_config.ProxyConfig.__dataclass_fields__["request_limit"].default
    meta = {"openai/userAgent": "ChatGPT/1.2026.340 (iOS 19.1; iPhone17,1)", "openai/locale": "es-AR",
            "openai/userLocation": {"city": "Buenos Aires", "region": "CABA", "country": "AR",
                                    "timezone": "America/Argentina/Buenos_Aires"},
            "openai/subject": "x" * 200, "openai/widgetSessionId": "y" * 64}
    body = json.dumps({"jsonrpc": "2.0", "id": "call_" + "z" * 40, "method": "tools/call",
                       "params": {"name": "add_note", "arguments": {"text": "🦀" * contract.MAX_NOTE_TEXT},
                                  "_meta": meta}}, ensure_ascii=True).encode()
    assert len(body) <= min(request_limit, mcp_readonly_gateway.MAX_BODY)


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
def test_chatgpt_notes_are_readable_by_the_vault_sync(isolated):
    import stat

    previous = os.umask(0o077)  # the runner's own umask
    try:
        result = runner.dispatch("add_note", {"text": "hola"})
    finally:
        os.umask(previous)
    day = isolated.vault / result["saved_to"]
    assert stat.S_IMODE(day.stat().st_mode) == 0o644
    assert stat.S_IMODE(day.parent.stat().st_mode) == 0o755
    assert stat.S_IMODE((isolated.vault / "Tenazas").stat().st_mode) == 0o755


# ── deploy on 2026-12-08: the tunnel stayed down ───────────────────────────

def test_switch_gate_never_includes_the_tunnel():
    from tools.deploy_skills_mcp import TUNNEL, switch_commands

    commands = switch_commands()
    assert [c[1:3] for c in commands[:3]] == [
        ("stop", "tenazas-mcp.service"),
        ("restart", "tenazas-oauth-proxy.service"),
        ("start", "tenazas-mcp.service"),
    ]
    assert all(TUNNEL not in c for c in commands)


def test_restart_tunnel_starts_it_only_if_it_was_running_and_reports_failure():
    from tools.deploy_skills_mcp import TUNNEL, restart_tunnel

    calls = []

    def runner(codes):
        def run(args, check):
            calls.append(tuple(args))
            return SimpleNamespace(returncode=codes.pop(0))
        return run

    assert restart_tunnel(True, runner([0, 0])) == "active"
    assert calls == [("systemctl", "start", TUNNEL), ("systemctl", "is-active", "--quiet", TUNNEL)]
    calls.clear()
    assert restart_tunnel(True, runner([1])).startswith("START FAILED")
    assert restart_tunnel(True, runner([0, 3])).startswith("START FAILED")
    calls.clear()
    assert "left stopped" in restart_tunnel(False, runner([]))
    assert calls == []


def test_rollback_restores_the_tunnel_without_failing_on_it():
    from pathlib import Path

    from tools.deploy_skills_mcp import TUNNEL, rollback_script

    script = rollback_script(Path("/g.conf"), Path("/p.conf"), Path("/b"), tunnel_was_active=True)
    lines = script.strip().splitlines()
    assert lines[-2] == "systemctl start tenazas-mcp.service"
    assert lines[-1].startswith(f"systemctl start {TUNNEL} || ")
    quiet = rollback_script(Path("/g.conf"), Path("/p.conf"), Path("/b"), tunnel_was_active=False)
    assert TUNNEL not in quiet


def test_install_measures_the_tunnel_before_the_switch():
    import inspect

    from tools import deploy_skills_mcp

    source = inspect.getsource(deploy_skills_mcp.install)
    measured = source.index("tunnel_was_active = subprocess.run(")
    assert measured < source.index('run("systemd-analyze"')
    assert measured < source.index("switch_commands()")
    assert source.index("switch_commands()") < source.index("restart_tunnel(tunnel_was_active)")
