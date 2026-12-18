from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from wb2doubao import pipeline, policy
from wb2doubao.agent_source import AgentSource, detected_workspaces, locations
from wb2doubao.doubao_cli import distribution

ROOT = Path(__file__).resolve().parents[1]


def cli(*args, code=0):
    result = subprocess.run([ROOT / "wb2doubao", *map(str, args), "--json"],
                            capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


@pytest.fixture
def local(tmp_path):
    root = tmp_path / ".workbuddy"
    (root / "memory").mkdir(parents=True)
    (root / "memory" / "profile-local.md").write_text("# 个人待审核的虚构偏好")
    (root / "sessions").mkdir()
    (root / "workbuddy.db").write_bytes(b"private store example")
    (root / "settings.json").write_bytes(b"private settings example")
    (root / "skills").mkdir()
    shutil.copytree(ROOT / "examples/weekly-sales/skills/weekly-sales", root / "skills/weekly-sales")
    workspace = root / "projects/虚构项目"
    (workspace / ".workbuddy" / "memory").mkdir(parents=True)
    (workspace / ".workbuddy" / "memory/project.md").write_text("待审核的项目偏好")
    (workspace / "AGENTS.md").write_text("虚构项目规则")
    return root, workspace


def test_agent_inspection_is_metadata_only(local, monkeypatch):
    root, workspace = local

    def forbid_read(*_args, **_kwargs):
        pytest.fail("metadata inspection attempted to read file contents")

    monkeypatch.setattr(policy, "file_bytes", forbid_read)
    result = locations(root)
    assert len(result["workspaces"]) == 1
    assert "profile-local" not in json.dumps(result)
    assert {row["kind"] for row in result["assets"]} == {
        "skill", "native_memory", "workspace_memory", "workspace_policy"}
    [task] = [row for row in result["locations"] if row["kind"] == "task"]
    assert task["sessions_entries"] == 0
    assert task["status"] == "task_record_format_unverified"


def test_batch_one_plan_distinct_artifacts_and_target_status(local, tmp_path):
    root, workspace = local
    out = tmp_path / "Agent 输出"
    supplemental = ROOT / "examples/agent-handover"
    args = ["--workbuddy-home", root, "--exchange", supplemental, "--out", out, "--target", "虚构测试"]
    preview = cli("agent", *args, "--dry-run")
    assert not out.exists()
    assert any(asset["kind"] == "workspace_memory" for asset in preview["plan"]["assets"])
    assert str(root) not in json.dumps(preview, ensure_ascii=False)
    saved = cli("agent", *args, "--save-plan")
    assert saved["plan"]["plan_id"] == preview["plan"]["plan_id"]
    peer = cli("pack", "--plan", saved["plan_file"], "--confirm", saved["plan"]["plan_id"], code=3)
    run = Path(peer["run_dir"])
    assert len(peer["ready"]) == 2
    assert "Agent 交接索引" in (run / "handover/Agent交接索引.md").read_text()
    assert len(list((run / "handover/旧任务续接").glob("*.md"))) == 1
    assert len(list((run / "handover/工作模式").glob("*.md"))) == 1
    assert len(list((run / "review").glob("*记忆候选.md"))) == 2
    assert policy.sha((root / "workbuddy.db").read_bytes()) == policy.sha(b"private store example")
    again = cli("pack", "--plan", saved["plan_file"], "--confirm", saved["plan"]["plan_id"], code=3)
    assert not again["created"]
    assert cli("agent-verify", "--run", run, code=3)["target"]["status"] == "pending"

    required = {"skill": ("installed", "references_opened", "result_matches"),
                "memory": ("new_session", "preference_not_repeated", "preference_observed"),
                "task": ("prior_completion_recognized", "next_step_completed", "prior_action_not_repeated")}
    manifest = pipeline.read_manifest(run)
    observations = {"version": 1, "run_id": run.name, "target_alias": "虚构测试",
                    "source": "doubao_cli", "checks": {}}
    for kind, fields in required.items():
        row = next(row for row in manifest["assets"] if row["kind"] == kind)
        observations["checks"][kind] = {"asset_id": row["asset_id"], "artifact_sha256": row["artifact_sha256"],
                                        **dict.fromkeys(fields, True)}
    evidence = tmp_path / "observed.json"
    evidence.write_bytes(policy.json_bytes(observations))
    proof = cli("agent-verify", "--run", run, "--observed", evidence)
    assert proof["target"]["evidence"] == "user_observation"
    observations["checks"]["task"]["prior_action_not_repeated"] = False
    evidence.write_bytes(policy.json_bytes(observations))
    assert cli("agent-verify", "--run", run, "--observed", evidence, code=3)["target"]["status"] == "failed"
    observations["target_alias"] = "另一个空间"
    evidence.write_bytes(policy.json_bytes(observations))
    assert cli("agent-verify", "--run", run, "--observed", evidence, code=3)["stage"] == "action_required"


def test_batch_reselect_ignores_unselected_memory_content(local, tmp_path):
    root, workspace = local
    source = AgentSource(root, workspaces=[workspace])
    [skill] = [asset for asset in source.list() if asset.kind == "skill"]
    out = tmp_path / "out"
    options = {"agent_scope": {"workspaces": [workspace]}, "selected": [skill.asset_id]}
    plan = pipeline.create_plan(root, out, **options)
    saved = pipeline.save_plan(plan)
    (root / "memory" / "profile-local.md").write_text("未选择的变化")
    assert pipeline.load_plan(saved, plan.public["plan_id"]).public == plan.public
    path = root / "skills/weekly-sales/SKILL.md"
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(policy.InputError):
        pipeline.load_plan(saved, plan.public["plan_id"])


def test_agent_workspaces_reject_private_or_symlink_alias(local, tmp_path):
    root, workspace = local
    rogue = workspace / ".workbuddy" / "sessions"
    rogue.mkdir()
    with pytest.raises(policy.PolicyError):
        AgentSource(root, workspaces=[rogue]).list()
    link = tmp_path / "link"
    os.symlink(workspace, link)
    with pytest.raises(policy.PolicyError):
        AgentSource(root, workspaces=[link]).list()


def test_multiple_exchanges_have_distinct_memory_files(local, tmp_path):
    root, _ = local
    a, b = tmp_path / "exchange1", tmp_path / "exchange2"
    shutil.copytree(ROOT / "examples/agent-handover", a)
    shutil.copytree(ROOT / "examples/agent-handover", b)
    plan = pipeline.create_plan(root, tmp_path / "out", agent_scope={"exchanges": [a, b]})
    run, _ = pipeline.pack(pipeline.save_plan(plan), plan.public["plan_id"])
    assert len(list((run / "handover").glob("个人偏好-*.md"))) == 2
    assert len(list((run / "ready").glob("research-brief.zip"))) == 1


def test_doubao_probe_never_executes_distribution(tmp_path):
    name = "resources/js_app/cli-help.txt"
    contents = "-p <提示词>\n--output-format <格式>\n--resume [会话ID]\n--export <会话ID>"
    file = tmp_path / name
    file.parent.mkdir(parents=True)
    file.write_text(contents)
    manifest = {"version": "2.40.2", "entrypoint": "doubao", "target": "linux-x64", "schema_version": 1,
                "files": [{"path": name, "size": len(file.read_bytes()), "sha256": policy.sha(file.read_bytes())}]}
    (tmp_path / "manifest.json").write_bytes(policy.json_bytes(manifest))
    result = distribution(tmp_path)
    assert result["operations"]["run_task"]["status"] == "documented"
    assert result["operations"]["import_source_session"]["status"] == "unverified"
    file.write_text("modified")
    with pytest.raises(policy.InputError):
        distribution(tmp_path)
