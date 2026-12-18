from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_interfaces import Client
from wb2doubao import pipeline

ROOT = Path(__file__).resolve().parents[1]


def runtime(run, action, *args, code=0):
    command = [ROOT / "wb2doubao", "runtime", action, "--run", run, *args, "--json"]
    result = subprocess.run(list(map(str, command)), capture_output=True, text=True, timeout=20,
                            check=False)
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def build_run(path, *, exchange=None):
    path.mkdir(parents=True)
    native = path / ".workbuddy"
    native.mkdir()
    exchange = exchange or ROOT / "examples/agent-handover"
    plan = pipeline.create_plan(native, path / "out", target="本地验收",
                                agent_scope={"exchanges": [exchange, ROOT / "examples/weekly-sales"]})
    return pipeline.pack(pipeline.save_plan(plan), plan.public["plan_id"])[0]


@pytest.fixture
def run(tmp_path):
    return build_run(tmp_path / "batch")


def test_real_cli_skill_memory_and_task(run, tmp_path):
    catalog = runtime(run, "catalog")
    assert catalog["backend"] == "wb2doubao_local"
    assert set(entry["name"] for entry in catalog["skills"]) == {"research-brief", "weekly-sales"}
    [task] = catalog["tasks"]
    first = runtime(run, "start", "--task", task["asset_id"])
    assert "青桔" in first["task"]["already_done"]
    assert "松石" in first["task"]["next_step"]
    csv = ROOT / "examples/weekly-sales/skills/weekly-sales/samples/normal.csv"
    sale = runtime(run, "invoke", "--session", first["session_id"],
                   "--skill", "weekly-sales", "--input", csv)
    assert sale["result"]["count"] == 1 and sale["result"]["amount"] == "100.00"
    assert sale["result"]["report"] == "单数：1 单\n金额：100.00 元\n异常：无"
    research = tmp_path / "new-material.json"
    research.write_text(json.dumps([{"title": "松石", "has_evidence": True}], ensure_ascii=False))
    result = runtime(run, "invoke", "--session", first["session_id"],
                     "--skill", "research-brief", "--input", research)
    assert result["result"] == {"accepted": ["松石"], "review": [], "format": "格式标记：青槐-73"}
    update = ["--session", first["session_id"], "--operation-id", "review-songshi", "--revision", "0",
              "--progress", "只核对松石，剩余队列 0。保留青桔既有结论。", "--complete"]
    assert not runtime(run, "advance", *update)["reused"]
    assert runtime(run, "advance", *update)["reused"]
    second = runtime(run, "start", "--task", task["asset_id"])
    assert second["session_id"] != first["session_id"]
    assert second["task"]["revision"] == 1 and second["task"]["status"] == "completed"
    assert "青桔" in second["task"]["already_done"] and "剩余队列 0" in second["task"]["progress"]
    assert runtime(run, "delivery-id", "--session", second["session_id"], "--sequence", "7")[
        "delivery_id"] == "琥珀-91-007"
    assert (run / "runtime/state.sqlite").stat().st_mode & 0o777 == 0o600


def test_runtime_rejects_changed_skill_and_conflicted_memory(tmp_path):
    source = tmp_path / "exchange"
    shutil.copytree(ROOT / "examples/agent-handover", source)
    skill = source / "skills/research-brief/references/简报格式.md"
    skill.write_text(skill.read_text().replace("青槐-73", "另一种格式"))
    memory = source / "memory.md"
    memory.write_text(memory.read_text().replace("冲突：无。", "冲突：两个部门口径待确认。"))
    run = build_run(tmp_path / "new", exchange=source)
    session = runtime(run, "start")["session_id"]
    catalog = runtime(run, "catalog")
    assert {"name": "research-brief", "execution": "host_context", "version": "1.0.0"} in catalog["skills"]
    data = tmp_path / "input.json"
    data.write_text("[]")
    runtime(run, "invoke", "--session", session, "--skill", "research-brief", "--input", data, code=3)
    result = runtime(run, "skill-context", "--session", session, "--skill", "research-brief")
    assert "另一种格式" in result["documents"]["references/简报格式.md"]
    runtime(run, "delivery-id", "--session", session, "--sequence", "1", code=3)


def test_live_mcp_reads_and_runs_an_approved_batch(run):
    client = Client(["--runtime-run", str(run)])
    try:
        client.initialize()
        assert len(client.message("tools/list")["result"]["tools"]) == 6
        assert "error" in client.message("tools/call", {"name": "pack_approved"})
        _, catalog = client.call("agent_catalog")
        [task] = catalog["tasks"]
        _, started = client.call("agent_session_start", task_id=task["asset_id"])
        ident = started["session_id"]
        assert "青桔" in started["task"]["already_done"]
        code, result = client.call("agent_skill_invoke", session_id=ident, skill="research-brief",
                                   text='[{"title":"靛蓝","has_evidence":false}]')
        assert not code and result["result"]["review"] == ["靛蓝"]
        _, context = client.call("agent_skill_context", session_id=ident, skill="research-brief")
        assert "references/简报格式.md" in context["documents"]
        _, new = client.call("agent_session_start")
        assert new["session_id"] != ident
        assert client.call("agent_delivery_id", session_id=new["session_id"], sequence=2)[1][
            "delivery_id"] == "琥珀-91-002"
        assert client.call("agent_session_context", session_id="0" * 32)[0]
    finally:
        client.close()
