"""Optional local stdio entry point. Arguments contain IDs, never host paths."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

from . import pipeline as service, policy as p
from .doctor import doctor

PROTOCOL = "2025-06-18"
SOURCE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
LIMIT = 128 * 1024


def object_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def matching(regex):
    return {"type": "string", "pattern": regex.pattern}


TOOLS = {
    "doctor": ("查看本机非敏感能力状态", object_schema()),
    "inspect_source": ("查看已批准来源的候选名称与类型",
                       object_schema(source_id=matching(SOURCE_ID))),
    "create_plan": ("为已批准的选中范围建立本地预览计划",
                    object_schema(source_id=matching(SOURCE_ID),
                                  asset_ids={"type": "array", "minItems": 1, "maxItems": p.MAX_ENTRIES,
                                             "uniqueItems": True, "items": matching(service.IDENTIFIER)})),
    "pack_approved": ("为本机用户已批准的计划生成技能包",
                      object_schema(plan_id=matching(service.PLAN_ID))),
    "verify_run": ("校验本服务目录中已获批准运行的结构与哈希",
                   object_schema(run_id=matching(service.RUN_ID))),
}


def tool_specs(tools):
    return [{"name": name, "description": description, "inputSchema": schema}
            for name, (description, schema) in tools.items()]


class Host:
    def __init__(self, config=None):
        self.sources = {}
        if not config:
            return
        file = p.absolute(config)
        p.private_dir(file.parent)
        try:
            data = p.json_read(p.read(file, private=True))
            if set(data) != {"version", "out", "target", "sources"} or data["version"] != 1:
                raise ValueError
            self.control = file.parent
            if not Path(data["out"]).is_absolute():
                raise ValueError
            self.out = p.absolute(data["out"])
            self.target = data["target"]
            service.validate_options((), (), {}, self.target)
            if (self.control == self.out or self.control in self.out.parents
                    or self.out in self.control.parents):
                raise ValueError
            for identifier, entry in data["sources"].items():
                if (not SOURCE_ID.fullmatch(identifier) or set(entry) != {"path", "asset_ids"}
                        or not Path(entry["path"]).is_absolute() or not isinstance(entry["asset_ids"], list)
                        or not all(isinstance(i, str) and service.IDENTIFIER.fullmatch(i)
                                   for i in entry["asset_ids"])):
                    raise ValueError
                path = p.absolute(entry["path"])
                p.check_source_scope(path)
                p.output_scope(path, self.out)
                if self.control == path or self.control in path.parents or path in self.control.parents:
                    raise ValueError
                self.sources[identifier] = path, set(entry["asset_ids"])
            p.private_dir(self.out)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise p.PolicyError("本机 MCP 配置格式或路径范围无效") from exc

    def source(self, identifier):
        if identifier not in self.sources:
            raise p.PolicyError("该来源未在宿主中配置并批准")
        return self.sources[identifier]

    def check_selection(self, path, ids):
        if not any(path == allowed_path and ids and ids <= approved
                   for allowed_path, approved in self.sources.values()):
            raise p.PolicyError("所选资产超出宿主批准范围")

    def saved(self, plan_id):
        if not self.sources:
            raise p.PolicyError("未配置可信来源")
        path = self.out / ".plans" / f"{plan_id}.json"
        if not path.is_file():
            raise p.PolicyError("计划未登记")
        try:
            stored = p.json_read(p.read(path, p.MAX_TOTAL, private=True))
            self.check_selection(p.absolute(stored["source"]), set(stored["selectors"]["selected"]))
            if stored["out"] != str(self.out) or stored["selectors"]["target"] != self.target:
                raise p.PolicyError("计划与批准的目标范围不符")
        except (KeyError, TypeError, ValueError) as exc:
            raise p.PolicyError("计划记录无效") from exc
        return path

    def receipt(self, plan_id):
        if not self.sources:
            raise p.PolicyError("未配置可信来源")
        folder = self.control / "approvals"
        if not folder.is_dir():
            raise p.PolicyError("需要本机终端批准该计划")
        p.private_dir(folder)
        path = folder / f"{plan_id}.json"
        if not path.is_file():
            raise p.PolicyError("需要本机终端批准该计划")
        raw = p.read(path, private=True)
        expected = self.approval_bytes(plan_id)
        if raw != expected:
            raise p.PolicyError("批准记录与计划、目标或输出范围不符")

    def approval_bytes(self, plan_id):
        return p.json_bytes({"plan_id": plan_id, "target": self.target,
                             "out_fingerprint": p.sha(str(self.out).encode())})

    def call(self, name, args):
        if name == "doctor":
            return doctor()
        if name == "inspect_source":
            path, approved = self.source(args["source_id"])
            if not approved:
                raise p.PolicyError("来源没有明确批准的资产 ID")
            return {"assets": [row for row in service.source_inventory(path)
                               if row["asset_id"] in approved]}
        if name == "create_plan":
            path, _ = self.source(args["source_id"])
            self.check_selection(path, set(args["asset_ids"]))
            plan = service.create_plan(path, self.out, selected=args["asset_ids"], target=self.target)
            service.save_plan(plan)
            return {"plan": {**plan.public, "assets": [row for row in plan.public["assets"]
                                                       if row["asset_id"] in args["asset_ids"]]},
                    "approval": "在本机终端使用 approve-mcp，按已选计划授权"}
        if name == "pack_approved":
            plan_id = args["plan_id"]
            self.receipt(plan_id)
            path, created = service.pack(self.saved(plan_id), plan_id)
            return {"run_id": path.name, "created": created, "verification": service.verify(path)}
        if not self.sources:
            raise p.PolicyError("未配置可信来源")
        path = self.out / args["run_id"]
        if not path.is_dir():
            raise p.PolicyError("未找到获批准的运行")
        plan_id = service.read_manifest(path)["plan_id"]
        self.receipt(plan_id)
        self.saved(plan_id)
        return service.verify(path)


def approve(config, plan_id):
    if not service.PLAN_ID.fullmatch(plan_id) or not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise p.PolicyError("请本人在交互终端为完整计划 ID 批准")
    host = Host(config)
    plan = service.load_plan(host.saved(plan_id), plan_id)
    from .cli import preview

    preview(plan.public, sys.stderr)
    print(f"输出根目录 {host.out}\n请完整输入预览计划 ID\n{plan_id}\n› ",
          file=sys.stderr, end="", flush=True)
    if input().strip() != plan_id:
        raise p.InputError("未批准该计划")
    folder = host.control / "approvals"
    p.private_dir(folder, create=True)
    p.atomic_file(folder / f"{plan_id}.json", host.approval_bytes(plan_id), same_ok=True)
    return {"plan_id": plan_id, "evidence": "local_terminal_confirmation"}


class Protocol:
    def __init__(self, host, tools=TOOLS):
        self.host = host
        self.tools = tools
        self.state = "new"

    def receive(self, message):
        identifier = None

        def result(value):
            return {"jsonrpc": "2.0", "id": identifier, "result": value}

        def error(code, text):
            return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": text}}

        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or not isinstance(message.get("method"), str)):
            return error(-32600, "Invalid request")
        method = message["method"]
        if "id" not in message:
            if method == "notifications/initialized" and self.state == "negotiated":
                self.state = "ready"
            return None
        identifier = message["id"]
        if type(identifier) not in {str, int}:
            identifier = None
            return error(-32600, "Invalid request ID")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Invalid params")
        if method == "ping":
            return result({})
        if method == "initialize" and self.state == "new":
            if (not isinstance(params.get("protocolVersion"), str)
                    or not isinstance(params.get("capabilities"), dict)
                    or not isinstance(params.get("clientInfo"), dict)):
                return error(-32602, "Invalid initialize params")
            self.state = "negotiated"
            return result({"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                           "serverInfo": {"name": "wb2doubao", "version": "0.4.0"}})
        if self.state != "ready":
            return error(-32002, "Initialize the session first")
        if method == "tools/list":
            if params.get("cursor"):
                return error(-32602, "Invalid cursor")
            return result({"tools": tool_specs(self.tools)})
        if method != "tools/call":
            return error(-32601, "Method not found")
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in self.tools:
            return error(-32602, "Unknown tool")
        if not Draft202012Validator(self.tools[name][1]).is_valid(args):
            return error(-32602, "Invalid tool arguments")
        failed = False
        try:
            data = self.host.call(name, args)
        except (p.PolicyError, p.InputError) as exc:
            failed, data = True, {"error": str(exc)}
        except (OSError, ValueError, RuntimeError):
            failed, data = True, {"error": "本机执行失败，请核对权限与运行目录"}
        return result({"content": [{"type": "text", "text": p.json_bytes(data).decode()}],
                       "isError": failed})


def main():
    parser = argparse.ArgumentParser(prog="wb2doubao-mcp")
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument("--config")
    profiles.add_argument("--runtime-run", help="只挂载明确授权的一份私有迁移批次")
    args = parser.parse_args()
    try:
        if args.runtime_run:
            from .runtime_mcp import RUNTIME_TOOLS, RuntimeHost

            protocol = Protocol(RuntimeHost(args.runtime_run), RUNTIME_TOOLS)
        else:
            protocol = Protocol(Host(args.config))
    except (p.PolicyError, p.InputError, OSError):
        print("MCP 本机配置未通过检查", file=sys.stderr)
        return 4
    buffer = sys.stdin.buffer
    while line := buffer.readline(LIMIT + 1):
        try:
            if len(line) > LIMIT:
                while line and not line.endswith(b"\n"):
                    line = buffer.readline(LIMIT + 1)
                raise ValueError
            response = protocol.receive(p.json_read(line))
        except (ValueError, RecursionError):
            response = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Parse error"}}
        if response is not None:
            print(json.dumps(response, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
