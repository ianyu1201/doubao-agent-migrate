"""The CLI and MCP share this plan, pack and verification service."""
from __future__ import annotations

import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import checks, handover, policy as p, skills
from .agent_source import AgentSource
from .doctor import doctor, timestamp
from .source import Source

RULES = "1.0.0"
IDENTIFIER = re.compile(r"^[0-9a-f]{16}$")
PLAN_ID = re.compile(r"^[0-9a-f]{64}$")
RUN_ID = re.compile(r"^[0-9a-f]{24}$")
ALIAS = re.compile(r"^[\w .-]{1,64}$")
PARTIAL = {"需适配", "待授权", "需补资料"}
PROMPT_TERMS = {
    "自建技能": "自建技能的名称、触发条件、原业务指令、相对资源和缺失依赖",
    "记忆与会话": "稳定偏好、适用范围、更新时间、来源与冲突",
    "项目进度": "最新决策、进度、已执行及不得重做的动作与下一步",
    "专家与角色": "职责、使用工具、禁做事项、人工确认点和个人或团队范围",
    "连接器": "每个读、写和外发动作的输入、输出、授权范围及替代方式",
    "定时任务": "周期、时区、下次运行、运行位置、依赖、输出对象角色、去重键和负责人",
    "工作模式": "模式名称、每种模式的工作方式、工具与权限、人工确认点和适用范围",
    "旧任务": "目标、最后进度、已执行及不得重做的动作、仍需推进的事项、下一步、产物与来源",
}


@dataclass
class Item:
    public: dict
    formats: dict
    skill_files: dict
    reused_bytes: bytes | None = None


@dataclass
class Plan:
    public: dict
    source: Path
    out: Path
    items: list[Item]
    selectors: dict


def source_inventory(path):
    source = Source(path)
    return [{"asset_id": c.asset_id, "name": c.label, "kind": c.kind, "source_alias": "所选来源",
             "risk": "awaits_content_review", "dependencies": []} for c in source.list()]


def record(c, fingerprint):
    return {"asset_id": c.asset_id, "kind": c.kind, "source_alias": c.source_alias,
            "source_sha256": fingerprint, "name": c.label, "dependencies": [],
            "decision": "可打包", "reason_codes": [], "target_artifact": None,
            "artifact_sha256": None, "status": "planned",
            "verification": {"inspected": {"evidence": "local_selected_snapshot"},
                             "planned": {"evidence": "rule_evaluation"}, "packaged": None,
                             "imported": None, "tested": None, "accepted": None},
            "next_action": "确认计划后生成本地包", "retryable": True}


def validate_options(ids, skips, renames, target):
    if (not isinstance(target, str) or not ALIAS.fullmatch(target) or p.unsafe_text(target)
            or not all(isinstance(i, str) and IDENTIFIER.fullmatch(i) for i in [*ids, *skips, *renames])
            or any(not isinstance(name, str) or len(name) > 64 or not skills.SLUG.fullmatch(name)
                   or p.unsafe_text(name) for name in renames.values())):
        raise p.InputError("选择范围、改名或目标身份别名无效")


def create_plan(path, out, *, selected=(), skips=(), renames=None, target="待指定测试身份",
                previous_run=None, agent_scope=None) -> Plan:
    renames = renames or {}
    validate_options(selected, skips, renames, target)
    source = AgentSource(path, **agent_scope) if agent_scope is not None else Source(path)
    out = p.absolute(out)
    for source_root in source.roots if agent_scope is not None else (source.path,):
        p.output_scope(source_root, out)
    candidates = source.list()
    by_id = {c.asset_id: c for c in candidates}
    ids = set(selected or by_id) - set(skips)
    if ((ids | set(selected) | set(skips) | renames.keys()) - by_id.keys()
            or any(key not in ids or by_id[key].kind != "skill" for key in renames)):
        raise p.InputError("选项中包含未发现或不可改名的资产 ID")
    items = []
    total = 0
    for candidate in candidates:
        if candidate.asset_id not in ids:
            row = record(candidate, None)
            row.update(decision="已排除", verification={"inspected": {"evidence": "name_only"}},
                       status="skipped", reason_codes=["not_selected"], next_action="按需另建计划",
                       retryable=False)
            items.append(Item(row, {}, {}))
            continue
        files, excluded = source.snapshot(candidate, p.MAX_TOTAL - total)
        total += sum(len(value) for value in files.values())
        fingerprint = p.sha(p.json_bytes({key: p.sha(value) for key, value in files.items()}))
        row = record(candidate, fingerprint)
        row["source_rule_flags"] = ["excluded_hidden_or_private_files"] if excluded else []
        formats = {}
        skill_files = {}
        if candidate.kind == "skill":
            meta, skill_files, reasons, dependencies = skills.prepare(
                files, rename=renames.get(candidate.asset_id))
            if excluded:
                reasons.append("excluded_hidden_or_private_files")
            if meta:
                row["skill_name"] = meta["name"]
                row["skill_version"] = skills.version(meta)
            row["dependencies"] = dependencies
            if reasons:
                skill_files = {}
        else:
            formats, reasons, row["dependencies"] = handover.prepare(
                candidate.kind, candidate, next(iter(files.values())))
        row["reason_codes"] = sorted(set(reasons))
        if reasons:
            decision = ("待授权" if "target_authorization_required" in reasons else "需补资料"
                        if any(reason.startswith(("missing_", "unknown_")) for reason in reasons)
                        else "需适配")
            row.update(decision=decision, status="needs_review", next_action="按原因码审核交接或修正依赖")
        if skill_files:
            row["payload_sha256"] = p.sha(p.json_bytes({
                path: p.sha(raw) for path, raw in skill_files.items()}))
        items.append(Item(row, formats, skill_files))

    previous = prior_artifacts(out, previous_run) if previous_run else {}
    skills_by_name = {}
    for item in items:
        row = item.public
        if not item.skill_files:
            if row["kind"] == "skill" and row["reason_codes"] and row["status"] != "skipped":
                make_draft(item)
            continue
        name = row["skill_name"]
        existing = skills_by_name.get(p.key(name))
        if existing and existing.public["payload_sha256"] != row["payload_sha256"]:
            for conflicting in (existing, item):
                make_draft(conflicting, "skill_name_conflict")
                conflicting.public["next_action"] = "使用 --rename ID=新名称，或用 --skip ID 排除冲突项"
            continue
        if existing and not existing.skill_files:
            make_draft(item, "skill_name_conflict")
            continue
        skills_by_name.setdefault(p.key(name), item)
        row["target_artifact"] = f"ready/{name}.zip"
        if existing:
            row["reused_from"] = existing.public["asset_id"]
        old = previous.get(p.key(name))
        if old:
            if old[0] == row["payload_sha256"]:
                item.reused_bytes = old[1]
                row["reused_from"] = previous_run
            else:
                make_draft(item, "previous_skill_name_conflict")
                row["next_action"] = "使用 --rename ID=新名称，或用 --skip ID 排除冲突项"
    check_owners = [item for item in items if "checks/expected.json" in item.formats]
    if len(check_owners) > 1:
        for item in check_owners:
            artifact = item.formats.pop("checks/expected.json")
            row = item.public
            item.formats[f"review/{row['asset_id']}-expected.json"] = artifact
            row.update(decision="需适配", status="needs_review",
                       reason_codes=["multiple_expected_contracts"], next_action="选择一份对照契约后重建预览")
    for item in items:
        if item.formats:
            item.public["planned_artifacts"] = list(item.formats)
    coverage = {}
    original_kinds = {"skill", "memory", "project", "role", "connectors", "schedules"}
    for kind, label in handover.COVERAGE_KIND.items():
        if agent_scope is None and kind not in original_kinds and not any(
                item.public["kind"] == kind for item in items):
            continue
        matches = [item.public for item in items if item.public["kind"] == kind
                   and item.public["status"] != "skipped"]
        coverage[label] = ("未覆盖" if not matches else "待复核"
                           if any(row["decision"] in PARTIAL for row in matches) else "已提供")
    coverage["云端记忆与历史会话"] = "未覆盖，交接摘要可补齐"
    selectors = {"selected": sorted(ids), "skips": sorted(set(skips)), "renames": renames,
                 "target": target, "previous_run": previous_run}
    if agent_scope is not None:
        selectors["agent_scope"] = {"workspaces": list(map(str, source.workspaces)),
                                    "exchanges": list(map(str, source.exchanges))}
    public = {"rules_version": RULES,
              "limits": {"file_bytes": p.MAX_FILE, "total_bytes": p.MAX_TOTAL, "entries": p.MAX_ENTRIES,
                         "depth": p.MAX_DEPTH, "archive_ratio": p.MAX_ARCHIVE_RATIO},
              "target_alias": target, "output_alias": "所选私有输出目录",
              "selected": sorted(ids), "coverage": coverage, "previous_run": previous_run,
              "assets": [item.public for item in items], "external_actions": [],
              "next_action": "核对预览及目标身份别名后确认本地生成"}
    if agent_scope is not None:
        public.update(scope="workbuddy_agent", rules_version="2.0.0", target_delivery={
            "skills": "准备独立 ZIP，目标原生安装等待验证",
            "memory": "准备审阅文本，长期记忆等待目标回读",
            "tasks": "准备新任务续接资料，原任务恢复等待官方导入能力",
            "modes": "准备可核对的模式映射，平台专属能力需适配",
        })
    plan_id = p.sha(p.json_bytes({"source": str(source.path), "output": str(out),
                                  "plan": public, "options": selectors}))
    public.update(plan_id=plan_id, run_id=plan_id[:24], layout=["ready/", "review/", "handover/"])
    return Plan(public, source.path, out, items, selectors)


def make_draft(item, reason=None):
    row = item.public
    if reason:
        row["decision"] = "需适配"
        row["status"] = "needs_review"
        row["reason_codes"] = sorted(set(row["reason_codes"] + [reason]))
    row["target_artifact"] = None
    row.pop("reused_from", None)
    item.skill_files = {}
    item.formats[f"review/{row['asset_id']}.md"] = (
        "# 技能审核草稿\n\n"
        + "该技能需要人工核对原资料及依赖。按相同资产 ID 查阅计划中的原因和依赖。\n\n"
        + "\n".join(f"- `{code}`" for code in row["reason_codes"]) + "\n")


def prior_artifacts(out: Path, run_id: str):
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{24}", run_id):
        raise p.InputError("旧运行 ID 无效")
    run = out / run_id
    inventory = integrity(run)
    if not inventory["passed"]:
        raise p.InputError("旧运行校验未通过")
    result = {}
    for row in read_manifest(run)["assets"]:
        rel = row.get("target_artifact") or ""
        if rel.startswith("ready/"):
            raw = p.read_under(run, rel, p.MAX_TOTAL, private=True)
            result[p.key(row["skill_name"])] = (row["payload_sha256"], raw)
    return result


def save_plan(plan: Plan) -> Path:
    p.private_dir(plan.out, create=True)
    folder = plan.out / ".plans"
    p.private_dir(folder, create=True)
    path = folder / f"{plan.public['plan_id']}.json"
    p.atomic_file(path, p.json_bytes({"plan": plan.public, "source": str(plan.source),
                                     "out": str(plan.out), "selectors": plan.selectors}), same_ok=True)
    return path


def load_plan(path, confirm):
    path = p.absolute(path)
    p.private_dir(path.parent)
    if not isinstance(confirm, str) or not PLAN_ID.fullmatch(confirm):
        raise p.InputError("需要完整 plan_id")
    try:
        data = p.json_read(p.read(path, p.MAX_TOTAL, private=True))
        if path.name != f"{confirm}.json" or data["plan"]["plan_id"] != confirm:
            raise p.InputError("确认值与本地计划不匹配")
        fresh = create_plan(data["source"], data["out"], **data["selectors"])
        if (fresh.public != data["plan"] or path.parent != fresh.out / ".plans"):
            raise p.InputError("来源、选项或目标已变化，请重新生成预览")
        return fresh
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise p.InputError("本地计划格式无效") from exc


def prompt(coverage):
    missing = [PROMPT_TERMS[label] for label, status in coverage.items()
               if status == "未覆盖" and label in PROMPT_TERMS]
    missing.append("能公开为交接摘要的既有决策与长期规则，标明无法访问的部分")
    return ("请只使用本次授权的项目资料整理脱敏交接。请整理以下缺项，并逐项附来源、适用范围和"
            "未知内容。\n\n" + "\n".join(f"- {term}" for term in missing) +
            "\n\n个人和团队资料分别整理。保留业务口径、模板和样例，省略聊天原文、"
            "凭证和内部资源标识。只输出交接资料，保持现有任务，禁止外发。\n")


def report(plan, rows):
    ready = sum(row["kind"] == "skill" and row["status"] == "packaged" for row in rows)
    review = sum(row["decision"] in PARTIAL for row in rows)
    missing = [f"{name}（{status}）" for name, status in plan["coverage"].items()
               if status.startswith("未覆盖")]
    lines = ["# 迁移报告", "",
             f"可继续使用 {ready} 项技能包。技能 ZIP、交接材料和校验文件见下方清单。",
             f"需处理 {review} 项。缺项包括{'、'.join(missing) or '无'}。",
             "下一步请在指定测试身份中核对重名和授权后，选择 ZIP 手动导入并在新会话试跑。",
             "", "本地打包已有证据。客户端导入、运行和用户验收等待各自的证据。",
             "", "| 资产 ID | 类别 | 决策 | 状态 | 产物 | 原因 |",
             "|---|---|---|---|---|---|---|"]
    lines += [f"| {r['asset_id']} | {r['kind']} | {r['decision']} | {r['status']} | "
              f"`{r['target_artifact'] or '—'}` | {', '.join(r['reason_codes']) or '—'} |"
              for r in rows]
    return "\n".join(lines) + "\n"


def agent_index(plan, rows):
    lines = ["# Agent 交接索引", "",
             "先在目标身份审核用途与权限。按资产类型读取对应材料。",
             "续接旧任务时，从任务页的下一步开始，先核对已执行及不得重做的动作。", "",
             "## 本批交付", ""]
    for row in rows:
        if row["status"] == "skipped":
            continue
        artifacts = [row["target_artifact"], *row["artifacts"]]
        paths = "、".join(f"`{item}`" for item in artifacts if item)
        lines.append(f"- {row['asset_id']} · {row['kind']} · {row['decision']} · {paths or '查看报告原因码'}")
    lines += ["", "## 目标环节", ""]
    lines.extend(f"- {item}" for item in plan["target_delivery"].values())
    lines += ["", "## 本地续用", "",
              "用 `wb2doubao runtime catalog --run RUN_DIR` 查看已批准的技能和旧任务。",
              "用 `runtime start` 开新会话读取本批次已审核的个人记忆。"
              "支持 MCP 的宿主可以挂载本批次。"]
    return "\n".join(lines) + "\n"


def _write_run(stage, plan):
    stage = Path(stage)
    tracked = {}
    written = {}
    rows = []

    def write(relative, value):
        payload = value.encode("utf-8") if isinstance(value, str) else value
        path = stage.joinpath(*p.name_parts(relative))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        p.own_file(path, payload)
        tracked[relative] = p.sha(payload)
        return tracked[relative]

    for item in plan.items:
        row = {**item.public, "verification": dict(item.public["verification"])}
        artifacts = dict(item.formats)
        if item.skill_files:
            relative = row["target_artifact"]
            if relative not in written:
                raw = item.reused_bytes or skills.zip_bytes(item.skill_files)
                if skills.check_zip(raw).get("name") != row["skill_name"]:
                    raise p.InputError("技能名称与计划不一致")
                written[relative] = write(relative, raw)
            row["artifact_sha256"] = written[relative]
            row["verification"]["packaged"] = {"evidence": "zip_reopened_and_checked"}
            row["status"] = "packaged"
            row["next_action"] = "在目标身份中核对冲突后手动导入"
        elif artifacts:
            row["target_artifact"] = next(iter(artifacts))
            row["artifact_sha256"] = write(row["target_artifact"], artifacts.pop(row["target_artifact"]))
            row["verification"]["packaged"] = {"evidence": "local_handover_or_review"}
            if row["status"] == "planned":
                row["status"] = "packaged"
        row["artifacts"] = {path: write(path, content) for path, content in artifacts.items()}
        rows.append(row)
    write("capabilities.json", p.json_bytes(doctor()))
    write("plan.json", p.json_bytes(plan.public))
    write("handover/补齐缺项请求.md", prompt(plan.public["coverage"]))
    if plan.public.get("scope") == "workbuddy_agent":
        write("handover/Agent交接索引.md", agent_index(plan.public, rows))
    write("report.md", report(plan.public, rows))
    write("rollback.md", "# 本次运行回退\n\n删除本次运行目录可移除以下本地产物及复核记录。"
          "已在客户端导入的测试技能须按原身份手动移除。\n\n" +
          "\n".join(f"- `{path}`" for path in sorted(tracked)) + "\n- `manifest.json`\n")
    p.own_file(stage / "manifest.json", p.json_bytes({
        "version": 1, "run_id": plan.public["run_id"], "plan_id": plan.public["plan_id"],
        "assets": rows, "files": tracked, "target_alias": plan.public["target_alias"],
        "external_actions": [], "created_at": timestamp()
    }))


def pack(plan_path, confirm):
    import fcntl

    plan = load_plan(plan_path, confirm)
    p.private_dir(plan.out)
    target = plan.out / plan.public["run_id"]
    lock_fd = os.open(plan.out / ".pack.lock",
                      os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CREAT, 0o600)
    with os.fdopen(lock_fd, "rb") as locker:
        stat_info = os.fstat(locker.fileno())
        if (not stat.S_ISREG(stat_info.st_mode) or stat_info.st_nlink != 1
                or stat_info.st_uid != os.getuid() or stat_info.st_mode & 0o077):
            raise p.PolicyError("输出锁文件权限异常")
        fcntl.flock(locker, fcntl.LOCK_EX)
        plan = load_plan(plan_path, confirm)
        if target.exists() or target.is_symlink():
            assert_run(target, confirm)
            return target, False
        journal = plan.out / ".pending"
        p.private_dir(journal, create=True)
        p.atomic_file(journal / (target.name + ".json"),
                      p.json_bytes({"plan_id": confirm}), same_ok=True)
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=plan.out) as temporary:
            stage = Path(temporary) / target.name
            stage.mkdir(mode=0o700)
            _write_run(stage, plan)
            assert_run(stage, confirm)
            if target.exists() or target.is_symlink():
                raise p.InputError("目标运行目录已被占用")
            stage.rename(target)
    return target, True


def read_manifest(run):
    p.private_dir(run)
    try:
        manifest = p.json_read(p.read(run / "manifest.json", p.MAX_TOTAL, private=True))
        if (manifest["version"] != 1 or manifest["run_id"] != run.name
                or not PLAN_ID.fullmatch(manifest["plan_id"])
                or manifest["plan_id"][:24] != run.name
                or not isinstance(manifest["files"], dict)
                or not isinstance(manifest["assets"], list)
                or len(manifest["files"]) > p.MAX_ENTRIES * 3):
            raise ValueError
        return manifest
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise p.InputError("运行清单格式无效") from exc


def integrity(run: Path):
    manifest = read_manifest(run)
    errors = []
    inventory_rows = {}
    artifact_map = manifest["files"]
    for relative, fingerprint in artifact_map.items():
        try:
            raw = p.read_under(run, relative, p.MAX_TOTAL, private=True)
            if p.sha(raw) != fingerprint:
                errors.append("artifact_hash_mismatch")
                continue
            if relative.startswith("ready/"):
                import io
                import zipfile

                metadata = skills.check_zip(raw)
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    fingerprint = p.sha(p.json_bytes({name: p.sha(p.zip_read(archive, item))
                                      for name, item in p.zip_index(archive).items()}))
                inventory_rows[relative] = (metadata.get("name"), skills.version(metadata), fingerprint)
        except (ValueError, TypeError, p.InputError, p.PolicyError, OSError, RuntimeError):
            errors.append("unreadable_or_invalid_artifact")
    try:
        planned = p.json_read(p.read(run / "plan.json", p.MAX_TOTAL, private=True))
        if (planned["plan_id"] != manifest["plan_id"] or planned["run_id"] != manifest["run_id"]
                or {"capabilities.json", "report.md", "rollback.md", "plan.json"} - artifact_map.keys()):
            errors.append("manifest_plan_mismatch")
        referenced_ready = set()
        for row in manifest["assets"]:
            relative = row["target_artifact"]
            if relative and row["artifact_sha256"] != artifact_map.get(relative):
                errors.append("asset_artifact_mismatch")
            if relative and relative.startswith("ready/"):
                referenced_ready.add(relative)
                if inventory_rows.get(relative) != (row["skill_name"], row["skill_version"],
                                                     row["payload_sha256"]):
                    errors.append("skill_metadata_mismatch")
        if referenced_ready != inventory_rows.keys():
            errors.append("untracked_ready_artifact")
        ready = run / "ready"
        if ready.exists() or ready.is_symlink():
            with p.directory(ready) as fd:
                if {"ready/" + name for name in os.listdir(fd)} != referenced_ready:
                    errors.append("unexpected_ready_file")
    except (KeyError, TypeError, ValueError, p.PolicyError, RecursionError):
        errors.append("invalid_manifest")
    return {"passed": not errors, "error_codes": sorted(set(errors)), "files_checked": len(artifact_map),
            "skills_checked": len(inventory_rows), "evidence": "local_artifact_integrity"}


def assert_run(path, plan_id):
    if read_manifest(path)["plan_id"] != plan_id or not integrity(path)["passed"]:
        raise p.InputError("运行目录与计划冲突，或已生成产物损坏；请先保留现场并复核")


def verify(path, *, actual=None):
    run = p.absolute(path)
    result = integrity(run)
    data = {"stage": "verify", "run_id": run.name, "integrity": result, "comparison": None,
            "target_evidence": receipt_summary(run)}
    if actual is not None:
        if not result["passed"]:
            return data
        if "checks/expected.json" not in read_manifest(run)["files"]:
            raise p.InputError("本次运行没有对照契约。请在交换目录 samples/expected.json 补交后重建计划")
        actual_path = p.absolute(actual)
        p.check_source_scope(actual_path)
        observed = p.read(actual_path)
        if p.unsafe_text(p.text(observed)):
            raise p.PolicyError("实际结果含疑似敏感内容或指令")
        expected = p.read(run / "checks/expected.json", private=True)
        comparison = checks.compare(checks.contract(expected), checks.contract(observed),
                                    "user_supplied_output_offline_comparison")
        data["comparison"] = comparison
        folder = run / "checks"
        key = p.sha(p.json_bytes(comparison))[:20]
        p.atomic_file(folder / f"observed-{key}.json", p.json_bytes(comparison), same_ok=True)
    return data


def receipt_summary(run):
    evidence = []
    folder = run / "evidence"
    if folder.exists() or folder.is_symlink():
        p.private_dir(folder)
        manifest = read_manifest(run)
        by_asset = {row["asset_id"]: row for row in manifest["assets"]}
        with p.directory(folder) as fd:
            for name in sorted(os.listdir(fd)):
                if not re.fullmatch(r"[0-9a-f]{16}-(?:imported|tested|accepted)\.json", name):
                    continue
                try:
                    receipt = p.json_read(p.file_bytes(fd, name, private=True))
                    row = by_asset[receipt["asset_id"]]
                    if (receipt["evidence"] == "user_attestation"
                            and receipt["artifact_sha256"] == row["artifact_sha256"]
                            and receipt["target_alias"] == manifest["target_alias"]
                            and name == f"{receipt['asset_id']}-{receipt['phase']}.json"):
                        evidence.append({key: receipt[key] for key in
                                         ("asset_id", "phase", "evidence", "artifact_sha256")})
                except (KeyError, TypeError, ValueError):
                    continue
    return evidence


def attest(path, asset, phase, confirm):
    run = p.absolute(path)
    manifest = read_manifest(run)
    assert_run(run, manifest["plan_id"])
    rows = [row for row in manifest["assets"] if row["asset_id"] == asset and
            (row.get("target_artifact") or "").startswith("ready/")]
    if len(rows) != 1 or rows[0]["artifact_sha256"] != confirm:
        raise p.InputError("人工记录需要匹配资产 ID 和技能 ZIP SHA-256")
    seen = {(entry["asset_id"], entry["phase"]) for entry in receipt_summary(run)}
    required = {"accepted": "tested", "tested": "imported"}.get(phase)
    if required and (asset, required) not in seen:
        raise p.InputError("缺少上一阶段的人工验收记录")
    folder = run / "evidence"
    p.private_dir(folder, create=True)
    entry = {"asset_id": asset, "phase": phase, "evidence": "user_attestation",
             "artifact_sha256": confirm, "target_alias": manifest["target_alias"]}
    p.atomic_file(folder / f"{asset}-{phase}.json", p.json_bytes(entry), same_ok=True)
    return entry


def resume(path):
    run = p.absolute(path)
    manifest = read_manifest(run)
    assert_run(run, manifest["plan_id"])
    return {"stage": "resume", "run_id": run.name,
            "completed": [r["asset_id"] for r in manifest["assets"] if r["status"] == "packaged"],
            "pending": [{"asset_id": r["asset_id"], "reason_codes": r["reason_codes"],
                         "retryable": r["retryable"], "next_action": r["next_action"]}
                        for r in manifest["assets"] if r["decision"] in PARTIAL],
            "target_evidence": receipt_summary(run),
            "next_action": "补交资料后重新预览，并用 --previous-run 本运行 ID 复用已校验技能"}


def resume_incomplete(run):
    p.private_dir(run.parent)
    pending = run.parent / ".pending"
    p.private_dir(pending)
    try:
        journal = p.json_read(p.read(pending / f"{run.name}.json", private=True))
        plan_id = journal["plan_id"]
        if not PLAN_ID.fullmatch(plan_id) or plan_id[:24] != run.name:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise p.InputError("缺少可验证的已确认执行记录") from exc
    return pack(run.parent / ".plans" / f"{plan_id}.json", plan_id)
