from __future__ import annotations

import argparse
import shlex
import sys
import tempfile
from pathlib import Path

from . import checks, handover, pipeline as service, policy as p
from .doctor import doctor
from .agent_source import AgentSource, DEFAULT_ROOT, detected_workspaces, locations

DEFAULT_OUT = Path.home() / "wb2doubao-private"


def plan_options(arguments):
    rename = {}
    for entry in arguments.rename:
        asset, equals, name = entry.partition("=")
        if not equals or asset in rename:
            raise p.InputError("请使用 --rename 资产ID=新名称，且每项只改名一次")
        rename[asset] = name
    return {"selected": arguments.select, "skips": arguments.skip, "renames": rename,
            "target": arguments.target, "previous_run": arguments.previous_run}


def parser():
    root = argparse.ArgumentParser(prog="wb2doubao", description="WorkBuddy 到豆包工作的本地交接工具")
    root.add_argument("--version", action="version", version="wb2doubao 0.4.0")
    root.add_argument("--json", action="store_true", help="输出单个 JSON 对象，可用于任意子命令")
    commands = root.add_subparsers(dest="command", required=True, title="命令")
    probe = commands.add_parser("doctor", help="只读探测产品能力")
    probe.add_argument("--probe-lark", action="store_true", help="执行飞书本地版本和 schema 探测")
    probe.add_argument("--probe-codebuddy", action="store_true", help="读取腾讯内置 CLI 版本")
    probe.add_argument("--out", help="将能力快照写到指定私有目录")
    probe.add_argument("--doubao-dist", help="校验明确指定的豆包 CLI 发行目录帮助及本机签名")
    probe.add_argument("--probe-doubao-version", action="store_true",
                       help="签名和发行方通过后，在隔离配置中执行 --version")
    inventory = commands.add_parser("inspect", help="只看候选名称和类型")
    inventory.add_argument("--source", required=True)
    demo = commands.add_parser("demo", help="打包虚构销售周报并完成离线对照")
    demo.add_argument("--out", help="私有演示父目录，默认为系统临时目录")
    for name, description in (("migrate", "交互向导或只读预览"), ("plan", "保存受保护的预览计划")):
        command = commands.add_parser(name, help=description)
        command.add_argument("--source", required=name == "plan")
        command.add_argument("--out", required=name == "plan")
        command.add_argument("--select", action="append", default=[], metavar="ID")
        command.add_argument("--skip", action="append", default=[], metavar="ID")
        command.add_argument("--rename", action="append", default=[], metavar="ID=NAME")
        command.add_argument("--target", default="待指定测试身份", help="目标个人或企业测试身份的非敏感别名")
        command.add_argument("--previous-run", help="同一输出根下已验证的运行 ID")
        if name == "migrate":
            command.add_argument("--dry-run", action="store_true")
            command.add_argument("--live-test", action="store_true", help="检查当前是否有已验证试跑通道")
    native = commands.add_parser("agent-inspect", help="只读定位 WorkBuddy Agent 的资产")
    native.add_argument("--workbuddy-home", default=str(DEFAULT_ROOT))
    agent = commands.add_parser("agent", help="预览并一次确认 WorkBuddy Agent 的批量交接")
    agent.add_argument("--workbuddy-home", default=str(DEFAULT_ROOT))
    agent.add_argument("--workspace", action="append", default=[], help="已确认的工作区路径，可重复")
    agent.add_argument("--discover-workspaces", action=argparse.BooleanOptionalAction, default=True,
                       help="纳入本机已发现工作区候选，默认启用")
    agent.add_argument("--exchange", action="append", default=[], help="已审核的交接目录，不会访问私有数据库")
    agent.add_argument("--out")
    agent.add_argument("--target", default="待指定测试身份")
    agent.add_argument("--select", action="append", default=[], metavar="ID")
    agent.add_argument("--skip", action="append", default=[], metavar="ID")
    agent.add_argument("--rename", action="append", default=[], metavar="ID=NAME")
    agent.add_argument("--previous-run")
    mode = agent.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--save-plan", action="store_true", help="为脚本保存计划，随后使用 pack")
    runtime = commands.add_parser("runtime", help="在已确认的整套 Agent 批次运行本地技能、记忆及任务")
    from .runtime_cli import options as runtime_options

    runtime_options(runtime)
    preview_project = commands.add_parser("doubao-prepare", help="生成豆包开发 CLI 的私有技能预览工程")
    project_input = preview_project.add_mutually_exclusive_group(required=True)
    project_input.add_argument("--run")
    project_input.add_argument("--demo", action="store_true", help="生成仅含虚构资料的双技能测试工程")
    preview_project.add_argument("--out", help="虚构演示的私有父目录")
    preview_project.add_argument("--source", choices=["store", "enterprise"], default="store")
    target_preview = commands.add_parser("doubao-preview", help="核对测试账号，或经确认安装临时测试版")
    target_preview.add_argument("--run", required=True)
    target_preview.add_argument("--source", choices=["store", "enterprise"], default="store")
    target_preview.add_argument("--dbx", help="官方 dbx npm 安装入口")
    target_preview.add_argument("--profile", help="已登录的隔离账号目录")
    target_preview.add_argument("--account", help="核对后确认的账号指纹")
    target_preview.add_argument("--confirm", help="核对后确认的预览工程 SHA-256")
    contract_export = commands.add_parser("doubao-export", help="按豆包官方迁移契约本地导出非会话资产包")
    contract_export.add_argument("--source", dest="_top_source", metavar="DIR", default=None,
                                 help="WorkBuddy 根目录（默认 ~/.workbuddy）")
    from .doubao_export import register_subcommands as export_options

    export_options(contract_export, standalone=False)
    pack = commands.add_parser("pack", help="按确认的计划生成私有包")
    pack.add_argument("--plan", required=True)
    pack.add_argument("--confirm", required=True, metavar="PLAN_ID")
    verify = commands.add_parser("verify", help="校验本地产物和用户提供的结果")
    verify.add_argument("--run", required=True)
    verify.add_argument("--actual", help="按 checks.schema.json 整理的实际结果")
    agent_verify = commands.add_parser("agent-verify", help="检查整套 Agent 本地与目标端证据")
    agent_verify.add_argument("--run", required=True)
    agent_verify.add_argument("--observed", help="按契约录入的技能、记忆和续接实测观察")
    resume = commands.add_parser("resume", help="核对已有运行和可继续的步骤")
    resume.add_argument("--run", required=True)
    apply = commands.add_parser("apply", help="检查当前是否有已验证的官方自动导入通道")
    apply.add_argument("--run", required=True)
    attest = commands.add_parser("attest", help="按技能哈希记录本人确认的客户端验收")
    attest.add_argument("--run", required=True)
    attest.add_argument("--asset", required=True)
    attest.add_argument("--phase", required=True, choices=["imported", "tested", "accepted"])
    attest.add_argument("--confirm", required=True, metavar="ZIP_SHA256")
    approval = commands.add_parser("approve-mcp", help="在真实终端中批准一个 MCP 计划")
    approval.add_argument("--config", required=True)
    approval.add_argument("--plan-id", required=True)
    return root


def prompt(text):
    print(text, end="", file=sys.stderr, flush=True)
    return input().strip()


def preview(plan, stream):
    print(f"目标身份 {plan['target_alias']}  ·  私有目录下 {plan['run_id']}", file=stream)
    for item in plan["assets"]:
        reasons = f"（{'、'.join(item['reason_codes'])}）" if item["reason_codes"] else ""
        print(f"  {item['asset_id']}  {item['decision']}  {item['name']}{reasons}", file=stream)
        if paths := ([item["target_artifact"]] if item["target_artifact"]
                     else item.get("planned_artifacts", [])):
            print("    输出 " + "、".join(paths), file=stream)
        for dependency in item["dependencies"]:
            print(f"    {dependency['relationship']} {dependency['status']} "
                  f"{dependency.get('resource', dependency['ref_id'])}", file=stream)
    print("覆盖情况 " + " / ".join(f"{name} {state}" for name, state in plan["coverage"].items()),
          file=stream)


def wizard(args):
    interactive = sys.stdin.isatty()
    if not args.source:
        if not interactive:
            return 3, {"stage": "selection_required", "message": "请用终端向导或提供 --source"}
        print("请选择单个技能、技能父目录、技能 ZIP 或已审核的交接目录。", file=sys.stderr)
        candidate = Path.home() / ".workbuddy/skills"
        hint = "，回车选用 WorkBuddy 自建技能候选目录" if candidate.is_dir() else ""
        value = prompt(f"来源路径{hint} › ")
        if not value and not hint:
            raise p.InputError("需要来源路径")
        args.source = value or str(candidate)
        options = service.source_inventory(args.source)
        for number, row in enumerate(options, 1):
            print(f"  {number}. {row['name']} [{row['kind']}] / {row['asset_id']}", file=sys.stderr)
        selection = prompt("输入要读取的序号（空格分隔），或输入 all 选择全部 › ")
        if selection != "all":
            try:
                indexes = [int(piece) for piece in selection.split()]
                if not indexes or any(index < 1 or index > len(options) for index in indexes):
                    raise ValueError
                args.select = [options[index - 1]["asset_id"] for index in indexes]
            except ValueError as exc:
                raise p.InputError("未选择有效资产") from exc
    elif interactive and not args.dry_run and not args.select:
        print("已按明确指定的来源预览全部候选。可用 --select 指定单项。", file=sys.stderr)
    if interactive and not args.dry_run and not args.out:
        args.out = prompt("私有输出目录（回车使用 ~/wb2doubao-private） › ") or str(DEFAULT_OUT)
    if interactive and not args.dry_run and args.target == "待指定测试身份":
        args.target = prompt("目标测试身份别名（回车待定） › ") or args.target
    output = args.out or DEFAULT_OUT
    options = plan_options(args)
    plan = service.create_plan(args.source, output, **options)
    if args.dry_run:
        return 0, {"stage": "preview", "plan": plan.public}
    if not interactive:
        return 3, {"stage": "confirmation_required", "plan": plan.public,
                   "message": "请用 plan 保存计划，再用 pack --confirm 确认"}
    conflicts = [row for row in plan.public["assets"]
                 if {"skill_name_conflict", "previous_skill_name_conflict"} & set(row["reason_codes"])]
    for row in conflicts:
        value = prompt(f"{row['name']} 重名（{row['asset_id']}）。回车保留草稿、输入 skip 跳过、或输入新名称 › ")
        if value == "skip":
            options["skips"].append(row["asset_id"])
        elif value:
            options["renames"][row["asset_id"]] = value
    if conflicts:
        plan = service.create_plan(args.source, output, **options)
    preview(plan.public, sys.stderr)
    print(f"输出根目录 {p.absolute(output)}", file=sys.stderr)
    if prompt("输入 yes 确认选中范围并生成私有包 › ") != "yes":
        return 3, {"stage": "confirmation_required", "message": "生成待确认"}
    path = service.save_plan(plan)
    path_run, created = service.pack(path, plan.public["plan_id"])
    return pack_result(path_run, created)


def agent_wizard(args):
    root = p.absolute(args.workbuddy_home)
    workspaces = [p.absolute(item) for item in args.workspace]
    if args.discover_workspaces:
        workspaces.extend(detected_workspaces(root))
    exchanges = [p.absolute(item) for item in args.exchange]
    scope = {"workspaces": workspaces, "exchanges": exchanges}
    interactive = sys.stdin.isatty() and not (args.dry_run or args.save_plan)
    if interactive and not args.select:
        candidates = AgentSource(root, **scope).list()
        for index, item in enumerate(candidates, 1):
            print(f"  {index}. {item.source_alias} · {item.kind} · {item.label}", file=sys.stderr)
        selection = prompt("一次选择：输入资产序号（空格分隔），或输入 all 选择所列全部 › ")
        if selection != "all":
            try:
                indexes = [int(value) for value in selection.split()]
                if not indexes or any(index < 1 or index > len(candidates) for index in indexes):
                    raise ValueError
                args.select = [candidates[index - 1].asset_id for index in indexes]
            except ValueError as exc:
                raise p.InputError("未选择有效资产") from exc
    if interactive:
        if not args.out:
            args.out = prompt("私有输出目录（回车使用 ~/wb2doubao-private） › ") or str(DEFAULT_OUT)
        if args.target == "待指定测试身份":
            args.target = prompt("豆包工作目标身份别名（回车待定） › ") or args.target
    if args.save_plan and not args.out:
        raise p.InputError("保存计划需要指定 --out")
    if not interactive and not args.select and not args.dry_run and not args.save_plan:
        return 3, {"stage": "selection_required", "message": "使用交互终端，或先用 --save-plan 生成预览"}
    plan = service.create_plan(root, args.out or DEFAULT_OUT, agent_scope=scope, **plan_options(args))
    if args.dry_run:
        return 0, {"stage": "agent_preview", "plan": plan.public}
    if args.save_plan:
        saved = service.save_plan(plan)
        return 0, {"stage": "agent_planned", "plan": plan.public, "plan_file": str(saved),
                   "pack_command": f"./wb2doubao pack --plan {shlex.quote(str(saved))} --confirm {plan.public['plan_id']}"}
    if not interactive:
        return 3, {"stage": "confirmation_required", "plan": plan.public,
                   "message": "请用 --save-plan 保存，再用 pack --confirm 确认"}
    preview(plan.public, sys.stderr)
    print(f"输出根目录 {plan.out}", file=sys.stderr)
    if prompt("输入 yes 确认这批 Agent 交接产物 › ") != "yes":
        return 3, {"stage": "confirmation_required", "message": "生成待确认"}
    saved = service.save_plan(plan)
    return pack_result(*service.pack(saved, plan.public["plan_id"]))


def pack_result(path, created):
    manifest = service.read_manifest(path)
    code = 3 if any(row["decision"] in service.PARTIAL for row in manifest["assets"]) else 0
    return code, {"stage": "packaged", "run_id": path.name, "run_dir": str(path),
                  "created": created, "report": str(path / "report.md"),
                  "ready": [str(path / name) for name in manifest["files"] if name.startswith("ready/")],
                  "review_count": sum(row["decision"] in service.PARTIAL for row in manifest["assets"]),
                  "message": "本地包已校验，客户端导入与任务验收待提供证据"}


def demo(out):
    if out:
        parent = p.absolute(out)
        p.output_scope(Path(__file__).resolve(), parent)
        p.private_dir(parent, create=True)
    else:
        parent = None
    base = p.absolute(tempfile.mkdtemp(prefix="wb2doubao-demo-", dir=parent))
    source = base / "示例 销售周报"
    source.mkdir(mode=0o700)
    example = handover.DATA.joinpath("examples", "weekly-sales")

    def copy(origin, destination):
        for item in origin.iterdir():
            target = destination / item.name
            if item.is_dir():
                target.mkdir(mode=0o700)
                copy(item, target)
            elif item.is_file():
                p.own_file(target, item.read_bytes())

    copy(example, source)
    plan = service.create_plan(source, base / "runs", target="豆包工作本地演示")
    saved = service.save_plan(plan)
    run, created = service.pack(saved, plan.public["plan_id"])
    expected = p.read(run / "checks/expected.json", private=True)
    baseline = checks.baseline(source, expected)
    integrity = service.verify(run)["integrity"]
    manifest = service.read_manifest(run)
    failed_example = any(row["decision"] in service.PARTIAL and "missing_reference" in row["reason_codes"]
                         for row in manifest["assets"])
    result = {"passed": baseline["passed"] and integrity["passed"] and failed_example,
              "integrity": integrity, "baseline": baseline, "review_example_isolated": failed_example}
    p.atomic_file(run / "checks/result.json", p.json_bytes(result), same_ok=True)
    _, output = pack_result(run, created)
    output.update(stage="demo", verification=result, checks=str(run / "checks/result.json"),
                  verify_command=f"./wb2doubao verify --run {shlex.quote(str(run))}")
    return (0 if result["passed"] else 5), output


def dispatch(args, *, machine=False):
    if args.command == "doubao-export":
        from . import doubao_export

        try:
            return doubao_export.dispatch_action(args, machine=machine)
        except doubao_export.ArgumentValueError as exc:
            return 2, {"stage": "argument_error", "error": str(exc)}
        except doubao_export.ContractPolicyError as exc:
            raise p.PolicyError(str(exc)) from exc
        except doubao_export.ExportError as exc:
            raise p.InputError(str(exc)) from exc
    if args.command == "doctor":
        result = doctor(probe_lark=args.probe_lark, probe_codebuddy=args.probe_codebuddy)
        if args.probe_doubao_version and not args.doubao_dist:
            raise p.InputError("版本实测需要明确的 --doubao-dist 发行目录")
        if args.doubao_dist:
            from .doubao_cli import distribution

            result["doubao_distribution"] = distribution(args.doubao_dist,
                                                           probe_version=args.probe_doubao_version)
        if args.out:
            path = p.absolute(args.out)
            p.output_scope(Path(__file__).resolve(), path)
            p.private_dir(path, create=True)
            capture = path / "capabilities.json"
            p.atomic_file(capture, p.json_bytes(result))
            result["capture"] = str(capture)
        return 0, {"stage": "doctor", **result}
    if args.command == "agent-inspect":
        return 0, locations(args.workbuddy_home)
    if args.command == "agent":
        return agent_wizard(args)
    if args.command == "inspect":
        return 0, {"stage": "inventory", "assets": service.source_inventory(args.source)}
    if args.command == "demo":
        return demo(args.out)
    if args.command == "migrate":
        if args.live_test:
            return 3, {"stage": "model_test_unverified", "message": "当前无已验证的豆包试跑通道。可按 Mac 验收说明在测试会话运行样例"}
        return wizard(args)
    if args.command == "plan":
        plan = service.create_plan(args.source, args.out, **plan_options(args))
        saved = service.save_plan(plan)
        return 0, {"stage": "planned", "plan": plan.public, "plan_file": str(saved),
                   "pack_command": f"./wb2doubao pack --plan {shlex.quote(str(saved))} --confirm {plan.public['plan_id']}"}
    if args.command == "pack":
        return pack_result(*service.pack(args.plan, args.confirm))
    if args.command == "verify":
        result = service.verify(args.run, actual=args.actual)
        comparison = result["comparison"]
        return (0 if result["integrity"]["passed"] and
                (comparison is None or comparison["passed"]) else 3), result
    if args.command == "agent-verify":
        from .agent_acceptance import verify_agent

        result = verify_agent(args.run, args.observed)
        return (0 if result["integrity"]["passed"] and result["target"]["status"] == "passed"
                else 3), result
    if args.command == "doubao-prepare":
        from .doubao_preview import demo as doubao_demo, prepare

        if args.out and not args.demo:
            raise p.InputError("--out 只用于虚构演示")
        return 0, doubao_demo(args.out, args.source) if args.demo else prepare(args.run, args.source)
    if args.command == "doubao-preview":
        from .dbx_adapter import preview

        return 0, preview(args.run, args.source, dbx=args.dbx, profile=args.profile,
                          expected_account=args.account, confirm=args.confirm)
    if args.command == "runtime":
        from .runtime_cli import dispatch as runtime_dispatch

        return 0, runtime_dispatch(args)
    if args.command == "resume":
        path = p.absolute(args.run)
        if not path.exists() and service.RUN_ID.fullmatch(path.name):
            recovered = service.resume_incomplete(path)
            return pack_result(*recovered)
        result = service.resume(path)
        return (3 if result["pending"] else 0), result
    if args.command == "apply":
        result = service.verify(args.run)
        return 3, {"stage": "manual_import_required", "run_id": result["run_id"],
                   "integrity": result["integrity"],
                   "message": "当前无已验证的官方自动导入通道。按 docs/mac-acceptance.md 操作"}
    if args.command == "attest":
        return 0, {"stage": "user_attestation",
                   **service.attest(args.run, args.asset, args.phase, args.confirm)}
    from .mcp_server import approve

    return 0, {"stage": "mcp_authorized", **approve(args.config, args.plan_id)}


def human(output):
    if "error" in output:
        print(output["error"], file=sys.stderr)
        return
    if str(output.get("stage", "")).startswith("doubao_contract_"):
        from . import doubao_export

        print(doubao_export.format_human(output), end="")
        for err in output.get("errors", []):
            print(f"错误 [{err.get('asset')}]：{err.get('reason')}", file=sys.stderr)
        for prob in output.get("problems", []):
            print(f"问题：{prob}", file=sys.stderr)
        if output.get("errors"):
            print("存在未完成资产，退出码 3；已生成且通过结构校验的文件仍可使用。", file=sys.stderr)
        return
    if "plan" in output:
        preview(output["plan"], sys.stdout)
    if output.get("stage") == "doctor":
        if "doubao_distribution" in output:
            print(p.json_bytes(output["doubao_distribution"]).decode(), end="")
        for row in output["capabilities"]:
            print(f"{row['product']} {row['version'] or '—'} · {row['action']} · {row['status']} · "
                  f"{row['evidence']}。{row['fallback']}")
    if output.get("stage") in {"inventory", "agent_inventory", "verify", "agent_acceptance", "doubao_preview_prepared", "doubao_preflight", "doubao_preview_installed", "runtime", "resume", "user_attestation", "mcp_authorized"}:
        print(p.json_bytes(output).decode(), end="")
    for key in ("message", "capture", "plan_file", "pack_command", "run_dir", "report", "checks",
                "verify_command"):
        if key in output:
            print(output[key])
    for filename in output.get("ready", []):
        print(filename)


def main():
    arguments = sys.argv[1:]
    machine = "--json" in arguments
    argument_parser = parser()
    if machine:
        def error(message):
            print(p.json_bytes({"stage": "argument_error", "error": "命令参数无效，请查看 --help"}).decode(), end="")
            raise SystemExit(2)
        argument_parser.error = error
    args = argument_parser.parse_args([arg for arg in arguments if arg != "--json"])
    try:
        code, output = dispatch(args, machine=machine)
    except p.PolicyError as exc:
        code, output = 4, {"stage": "policy_denied", "error": str(exc)}
    except p.InputError as exc:
        code, output = 3, {"stage": "action_required", "error": str(exc)}
    except (KeyboardInterrupt, EOFError):
        code, output = 3, {"stage": "interrupted", "error": "操作中断，可以使用原计划继续"}
    except (OSError, ValueError, RuntimeError):
        code, output = 5, {"stage": "execution_failed", "error": "执行失败，请检查输入格式、目录权限和空间"}
    if machine:
        print(p.json_bytes(output).decode(), end="")
    else:
        human(output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
