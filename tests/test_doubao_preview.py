import json
import subprocess
from pathlib import Path

import pytest

from wb2doubao import agent_acceptance, doubao_preview, policy, skills

ROOT = Path(__file__).resolve().parents[1]


def test_prepare_official_project_layout_without_private_context(tmp_path):
    result = subprocess.run([ROOT / "wb2doubao", "doubao-prepare", "--demo", "--out", tmp_path,
                             "--json"], capture_output=True, text=True, timeout=20, check=True)
    prepared = json.loads(result.stdout)
    project = Path(prepared["project"])
    assert {item.name for item in (project / "skills").iterdir()} == {"research-brief", "weekly-sales"}
    assert (project / "skills/research-brief/references/简报格式.md").exists()
    info, _ = skills.frontmatter((project / "skills/research-brief/SKILL.md").read_text())
    assert info["metadata"]["display_name"] == "research-brief"
    assert info["metadata"]["display_description"] == info["description"]
    assert json.loads((project / "project.json").read_bytes())["publicationType"] == "PUBLIC"
    assert not any("琥珀-91" in path.read_text() for path in project.rglob("*.md"))
    assert not (project / "handover").exists()
    assert doubao_preview.prepare(prepared["run"])["project_sha256"] == prepared["project_sha256"]
    (project / "skills/research-brief/SKILL.md").write_text("changed")
    with pytest.raises(policy.InputError):
        doubao_preview.prepare(prepared["run"])


def test_batch_evidence_requires_every_distinct_skill(tmp_path):
    built = doubao_preview.demo(tmp_path, "store")
    template = Path(built["observation_template"])
    observed = policy.json_read(template.read_bytes())
    assert agent_acceptance.verify_agent(built["run"], template)["target"]["status"] == "failed"
    checks = observed["checks"]
    for kind, values in checks.items():
        entries = values if kind == "skill" else [values]
        for entry in entries:
            for key in agent_acceptance.REQUIRED[kind]:
                entry[key] = True
    template.write_bytes(policy.json_bytes(observed))
    receipt = agent_acceptance.verify_agent(built["run"], template)
    assert receipt["target"]["evidence"] == "user_observation"
    assert len(receipt["target"]["checks"]["skill"]["batch"]) == 2
    checks["skill"][1] = checks["skill"][0]
    template.write_bytes(policy.json_bytes(observed))
    with pytest.raises(policy.InputError):
        agent_acceptance.verify_agent(built["run"], template)


def test_dbx_preview_confirmation_and_idempotency(tmp_path, monkeypatch):
    from wb2doubao import dbx_adapter

    prepared = doubao_preview.demo(tmp_path, "store")
    calls = []
    monkeypatch.setattr(dbx_adapter, "resolve", lambda _: Path("/fake/approved/dbx"))

    def simulate(program, args, cwd, profile):
        calls.append(args[0])
        if args[0] == "auth":
            return 0, "已登录\n用户 ID：example-account\n账号类型：企业\n"
        assert args[:4] == ["preview", "--plugin", "--source", "store"]
        return 0, dbx_adapter.SUCCESS

    monkeypatch.setattr(dbx_adapter, "invoke", simulate)
    outcome = dbx_adapter.preview(prepared["run"], "store")
    assert outcome["stage"] == "doubao_preflight"
    assert calls == ["auth"]
    with pytest.raises(policy.InputError):
        dbx_adapter.preview(prepared["run"], "store", expected_account="unknown",
                            confirm=outcome["project_sha256"])
    args = {"expected_account": outcome["account_fingerprint"], "confirm": outcome["project_sha256"]}
    result = dbx_adapter.preview(prepared["run"], "store", **args)
    assert result["target"] == "installed" and result["skill_invocation"] == "unverified"
    assert dbx_adapter.preview(prepared["run"], "store", **args)["reused"]
    assert calls.count("preview") == 1
    assert "example-account" not in json.dumps(result)
