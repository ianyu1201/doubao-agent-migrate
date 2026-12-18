import json
import os
import pty
import select
import shlex
import subprocess
import sys
import time

import pytest

from wb2doubao import doctor, pipeline, policy


def fake_lark(path, version="lark-cli version 1.2.3", command="print('{invalid')"):
    code = ("import sys, time\n"
            f"if sys.argv[1] == '--version': print({version!r})\n"
            f"else: {command}\n")
    path.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) +
                    " -c " + shlex.quote(code) + ' "$@"\n')
    path.chmod(0o700)
    return path


@pytest.mark.parametrize("version, command, status", [
    ("other-cli 1.2.3", "raise SystemExit(90)", "blocked"),
    ("lark-cli version 1.2.3", "sys.stderr.write('unauthorized'); sys.exit(1)", "auth_required"),
    ("lark-cli version 1.2.3", "print('{invalid')", "blocked"),
    ("lark-cli version 1.2.3", "print('{\x22name\x22:\x22calendar calendars list\x22,"
     "\x22inputSchema\x22:{},\x22outputSchema\x22:{},\x22partial\x22:true}')", "blocked"),
    ("lark-cli version 1.2.3", "print('{\x22name\x22:\x22calendar calendars list\x22,"
     "\x22inputSchema\x22:{},\x22outputSchema\x22:{}}')", "verified"),
])
def test_lark_errors_do_not_leak_output(tmp_path, version, command, status):
    probe = fake_lark(tmp_path / "cli", version, command)
    got, _, evidence = doctor.lark_probe(probe)
    assert got == status
    assert "unauthorized" not in evidence and str(tmp_path) not in evidence


def test_lark_timeout(tmp_path):
    path = fake_lark(tmp_path / "cli", command="time.sleep(10)")
    status, evidence, response = doctor._invoke(path, ["schema", doctor.LARK_METHOD], timeout=0.3)
    assert (status, evidence, response) == ("blocked", "进程超时", b"")


def take_line(process):
    assert select.select([process.stdout], [], [], 8)[0], "MCP response timed out"
    return json.loads(process.stdout.readline())


class Client:
    def __init__(self, args):
        self.process = subprocess.Popen([sys.executable, "-m", "wb2doubao.mcp_server", *args],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
        self.identifier = 0

    def message(self, method, params=None, notification=False):
        frame = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notification:
            self.identifier += 1
            frame["id"] = self.identifier
        self.process.stdin.write(json.dumps(frame).encode() + b"\n")
        self.process.stdin.flush()
        if notification:
            return None
        answer = take_line(self.process)
        assert answer["id"] == self.identifier
        return answer

    def initialize(self):
        response = self.message("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "test-client", "version": "1"}})
        assert response["result"]["protocolVersion"] == "2025-06-18"
        self.message("notifications/initialized", notification=True)

    def call(self, name, **args):
        result = self.message("tools/call", {"name": name, "arguments": args})["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def close(self):
        self.process.stdin.close()
        assert self.process.wait(10) == 0
        assert self.process.stderr.read() == b""
        self.process.stdout.close()
        self.process.stderr.close()


def approve_from_terminal(config, plan_id):
    master, slave = pty.openpty()
    command = [sys.executable, "-m", "wb2doubao.cli", "approve-mcp",
               "--config", str(config), "--plan-id", plan_id]
    rejected = subprocess.run(command, input=plan_id + "\n", capture_output=True,
                              text=True, timeout=10, check=False)
    assert rejected.returncode == 4
    try:
        with subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave) as process:
            try:
                os.close(slave)
                slave = None
                deadline = time.monotonic() + 10
                output = b""
                while b"\xe2\x80\xba " not in output and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.2)[0]:
                        output += os.read(master, 65536)
                assert plan_id.encode() in output
                os.write(master, plan_id.encode() + b"\n")
                assert process.wait(10) == 0
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        os.close(master)
        if slave is not None:
            os.close(slave)


def test_real_mcp_stdio(tmp_path):
    source = tmp_path / "demo"
    source.mkdir()
    (source / "SKILL.md").write_text("---\nname: sample\ndescription: 测试\n---\n仅输出草稿。\n")
    control = tmp_path / "control"
    out = tmp_path / "approved"
    for path in (control, out):
        path.mkdir(mode=0o700)
    [item] = pipeline.source_inventory(source)
    config = control / "config.json"
    policy.own_file(config, policy.json_bytes({"version": 1, "out": str(out), "target": "MCP 测试",
                    "sources": {"approved": {"path": str(source), "asset_ids": [item["asset_id"]]}}}))
    client = Client(["--config", str(config)])
    try:
        assert "error" in client.message("tools/list")
        client.initialize()
        tool_list = client.message("tools/list")["result"]["tools"]
        assert {tool["name"] for tool in tool_list} == set(
            ["doctor", "inspect_source", "create_plan", "pack_approved", "verify_run"])
        assert client.call("doctor")[0] is False
        assert client.call("inspect_source", source_id="unknown")[0]
        assert client.call("create_plan", source_id="approved", asset_ids=["0" * 16])[0]
        assert client.call("inspect_source", source_id="approved")[1]["assets"] == [item]
        failed, payload = client.call("create_plan", source_id="approved", asset_ids=[item["asset_id"]])
        assert not failed and str(tmp_path) not in json.dumps(payload)
        planned = payload["plan"]
        plan_id = planned["plan_id"]
        assert client.call("pack_approved", plan_id=plan_id)[0]
        assert not (out / planned["run_id"]).exists()
        approve_from_terminal(config, plan_id)
        assert client.call("pack_approved", plan_id=plan_id)[1]["created"]
        assert not client.call("pack_approved", plan_id=plan_id)[1]["created"]
        assert client.call("verify_run", run_id=planned["run_id"])[1]["integrity"]["passed"]
        raw_path_query = client.message("tools/call", {"name": "verify_run",
                                                       "arguments": {"path": "/etc"}})
        assert raw_path_query["error"]["code"] == -32602
    finally:
        client.close()


def test_default_deny_without_host():
    client = Client([])
    try:
        client.initialize()
        assert client.call("inspect_source", source_id="test")[0]
        assert client.call("verify_run", run_id="0" * 24)[0]
    finally:
        client.close()
