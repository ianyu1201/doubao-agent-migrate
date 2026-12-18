from __future__ import annotations

from importlib.metadata import version
import tempfile
from pathlib import Path

from . import policy as p
from .runtime import BACKEND, CONTEXT_LIMIT, Runtime


def options(parser):
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("deps", help="列出实际安装的本地运行依赖")
    demo = commands.add_parser("demo", help="用虚构数据演示技能、跨会话记忆和续接")
    demo.add_argument("--out", help="私有演示父目录")
    for name, label in {
        "catalog": "列出当前批次的技能和任务",
        "start": "开启会话并读取已审核的记忆",
        "context": "读取该会话的记忆和旧任务状态",
        "skill-context": "为 Agent 提供批准的技能及参考资料",
        "invoke": "调用本工具提供的离线技能适配",
        "delivery-id": "应用记忆中的编号前缀生成编号",
        "advance": "记录旧任务续接的新进度",
    }.items():
        command = commands.add_parser(name, help=label)
        command.add_argument("--run", required=True)
        if name not in {"catalog", "start"}:
            command.add_argument("--session", required=True)
        if name in {"skill-context", "invoke"}:
            command.add_argument("--skill", required=True)
        if name == "start":
            command.add_argument("--task", help="续接迁移批次中的旧任务资产 ID")
        if name == "invoke":
            command.add_argument("--input", required=True, help="本机 CSV 或 JSON 文件")
        if name == "delivery-id":
            command.add_argument("--sequence", type=int, required=True)
        if name == "advance":
            command.add_argument("--operation-id", required=True)
            command.add_argument("--revision", type=int, required=True)
            command.add_argument("--progress", required=True)
            command.add_argument("--complete", action="store_true")


def demo(out=None):
    from . import handover, pipeline

    parent = p.absolute(out) if out else None
    if parent:
        p.output_scope(Path(__file__).resolve(), parent)
        p.private_dir(parent, create=True)
    base = p.absolute(tempfile.mkdtemp(prefix="wb2doubao-runtime-", dir=parent))
    native = base / ".workbuddy"
    native.mkdir(mode=0o700)
    fixtures = handover.DATA.joinpath("examples")
    plan = pipeline.create_plan(native, base / "runs", target="本地运行验收",
                                agent_scope={"exchanges": [fixtures.joinpath("agent-handover")]})
    run, _ = pipeline.pack(pipeline.save_plan(plan), plan.public["plan_id"])
    engine = Runtime(run)
    [task] = engine.catalog()["tasks"]
    first = engine.start(task["asset_id"])
    result = engine.invoke(first["session_id"], "research-brief",
                           '[{"title":"松石","has_evidence":true}]')
    context = first["task"]
    engine.advance(first["session_id"], "review-songshi", context["revision"],
                   "已核对松石，保留青桔旧结论，剩余队列 0。", True)
    reopened = Runtime(run)
    second = reopened.start(task["asset_id"])
    delivery = reopened.delivery_id(second["session_id"], 1)
    verification = {"skill": result["result"] == {"accepted": ["松石"], "review": [],
                                                   "format": "格式标记：青槐-73"},
                    "memory": first["session_id"] != second["session_id"] and
                              delivery["delivery_id"] == "琥珀-91-001",
                    "task": "青桔" in second["task"]["already_done"] and second["task"]["revision"] == 1
                            and second["task"]["status"] == "completed"}
    if not all(verification.values()):
        raise p.InputError("本地虚构演示有未通过的验收项")
    evidence = {"backend": BACKEND, "verification": verification, "skill_result": result["result"],
                "delivery_id": delivery["delivery_id"], "task": second["task"]}
    p.atomic_file(base / "runtime-result.json", p.json_bytes(evidence))
    return {"stage": "runtime", "run_dir": str(run), "result_file": str(base / "runtime-result.json"),
            **evidence}


def dispatch(args):
    op = args.operation
    if op == "demo":
        return demo(args.out)
    if op == "deps":
        import sqlite3

        return {"stage": "runtime", "backend": BACKEND, "sqlite": sqlite3.sqlite_version,
                "packages": {name: version(name)
                             for name in ("wb2doubao", "PyYAML", "markdown-it-py", "jsonschema")},
                "external_runtime_commands": []}
    runtime = Runtime(args.run)
    if op == "catalog":
        data = runtime.catalog()
    elif op == "start":
        data = runtime.start(args.task)
    elif op == "context":
        data = runtime.context(args.session)
    elif op == "skill-context":
        data = runtime.skill_context(args.session, args.skill)
    elif op == "invoke":
        path = p.absolute(args.input)
        p.check_source_scope(path)
        data = runtime.invoke(args.session, args.skill, p.text(p.read(path, CONTEXT_LIMIT)))
    elif op == "delivery-id":
        data = runtime.delivery_id(args.session, args.sequence)
    else:
        data = runtime.advance(args.session, args.operation_id, args.revision,
                               args.progress, args.complete)
    return {"stage": "runtime", **data}
