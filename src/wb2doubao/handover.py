from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

from jsonschema import Draft202012Validator

from . import policy as p

DATA = files("wb2doubao").joinpath("data")
if not DATA.is_dir():
    DATA = Path(__file__).resolve().parents[2]
MD_REQUIRED = {
    "project": {"目标", "最新决策", "产物", "进度", "已执行及不得重做", "下一步", "来源"},
    "role": {"职责", "工具", "禁做事项", "人工确认", "适用范围"},
    "task": {"目标", "进度", "已执行及不得重做", "下一步", "产物", "来源"},
    "mode": {"模式", "工作方式", "工具与权限", "人工确认", "适用范围"},
}
MEMORY = {"个人偏好", "项目规则", "共享规则"}
MEMORY_FIELDS = {"规则", "来源", "范围", "更新时间", "冲突"}
PROJECT_FIELDS = ("目标", "最新决策", "产物", "进度", "已执行及不得重做", "下一步", "来源")
JSON_KINDS = {"connectors", "schedules", "marketplace"}
COVERAGE = ("自建技能", "记忆与会话", "项目进度", "专家与角色", "连接器", "定时任务")
COVERAGE_KIND = {"skill": "自建技能", "memory": "记忆与会话", "project": "项目进度",
                 "role": "专家与角色", "connectors": "连接器", "schedules": "定时任务",
                 "native_memory": "本机长期记忆候选", "workspace_memory": "工作区记忆候选",
                 "workspace_policy": "工作区规则候选", "task": "旧任务", "mode": "工作模式"}


def validate(kind, value):
    schema = p.json_read(DATA.joinpath("schemas", kind + ".schema.json").read_bytes())
    return Draft202012Validator(schema).is_valid(value)


def sections(content):
    result = {}
    current = None
    for line in content.splitlines():
        if match := re.fullmatch(r"## ([^#]+)", line):
            current = match[1].strip()
            if current in result:
                return {}
            result[current] = []
        elif current:
            result[current].append(line)
        elif line.strip() and not line.startswith("# "):
            return {}
    return {key: "\n".join(lines).strip() for key, lines in result.items()}


def literal(content: str) -> str:
    # Indented Markdown is inert even when input contains links, HTML or fences.
    return "\n".join("    " + line for line in content.splitlines()) + "\n"


def display(label: str) -> str:
    return "".join(ch if ch.isalnum() or ch in " ._-，、" else " " for ch in label)


def sensitive_scope(content: str) -> bool:
    return bool(re.search(r"个人(?:记忆|偏好|规则)|私人|私有|仅本人|personal (?:memory|preference)",
                          content, re.I))


def prepare(kind: str, candidate, raw: bytes):
    try:
        value = p.text(raw)
    except UnicodeError:
        return {}, ["unsupported_text"], []
    asset_id = candidate.asset_id
    if kind in JSON_KINDS:
        return prepare_json(kind, value, f"-{asset_id}" if candidate.namespace else "")
    if reason := p.unsafe_text(value):
        return {}, [reason], []
    review = f"review/{asset_id}-待复核.txt"
    if kind in {"native_memory", "workspace_memory", "workspace_policy"}:
        title = {"native_memory": "本机记忆候选", "workspace_memory": "工作区记忆候选",
                 "workspace_policy": "工作区规则候选"}[kind]
        reason = "workspace_rule_needs_mapping" if kind == "workspace_policy" else "memory_scope_unverified"
        return {f"review/{asset_id}-{title}.md": f"# {title}\n\n"
                "核对适用范围与时效，再将需要的条目整理成目标记忆或项目规则。\n\n" +
                literal(value)}, [reason], []
    if kind == "memory":
        parsed = sections(value)
        if not parsed or parsed.keys() - MEMORY:
            return {review: value}, ["unknown_memory_structure"], []
        result = {}
        reasons = []
        for scope, body in parsed.items():
            if not body:
                continue
            records = re.split(r"\n(?=### )", body)
            if not all(record.startswith("### ") and MEMORY_FIELDS <= set(
                    re.findall(r"^\s*-\s*([^：:]+)[：:]", record, re.M)) for record in records):
                reasons.append("memory_missing_evidence_fields")
                continue
            scopes = re.findall(r"^\s*-\s*范围[：:]\s*(.+)$", body, re.M)
            if (len(scopes) != len(records) or
                    any(item.strip() != scope for item in scopes) or
                    (scope != "个人偏好" and sensitive_scope(body))):
                reasons.append("memory_scope_conflict")
                continue
            suffix = f"-{asset_id}" if candidate.namespace else ""
            result[f"handover/{scope}{suffix}.md"] = f"# {scope}\n\n" + literal(body)
        if not result or reasons:
            result[review] = value
        return result, reasons or ([] if result.keys() - {review} else ["empty_memory"]), []
    if kind in MD_REQUIRED:
        parsed = sections(value)
        required = MD_REQUIRED[kind]
        if (not required <= parsed.keys() or not all(parsed[field] for field in required)):
            return {review: value}, ["unknown_handover_structure"], []
        if kind == "role" and (parsed["适用范围"] not in {"个人", "团队"} or
                               (parsed["适用范围"] == "团队" and sensitive_scope(value))):
            return {review: value}, ["role_scope_conflict"], []
        folder, order = {
            "project": ("项目续接", PROJECT_FIELDS),
            "role": ("角色", ("职责", "工具", "禁做事项", "人工确认", "适用范围")),
            "task": ("旧任务续接", ("目标", "进度", "已执行及不得重做", "下一步", "产物", "来源")),
            "mode": ("工作模式", ("模式", "工作方式", "工具与权限", "人工确认", "适用范围")),
        }[kind]
        content = f"# {display(Path(candidate.label).stem)}\n\n"
        for field in [*order, *(field for field in parsed if field not in required)]:
            content += f"## {display(field)}\n\n{literal(parsed[field])}\n"
        if kind in {"project", "task"}:
            content += ("## 新会话续接指令\n\n请按这份项目交接的最新决策和下一步续接，"
                        "先核对现状与缺项，保留已执行记录并避免重复操作。\n")
        return {f"handover/{folder}/{asset_id}.md": content}, (
            ["workspace_rule_needs_mapping"] if kind == "mode" else []), []
    if kind == "sample" and candidate.label == "expected.json":
        try:
            expected = p.json_read(raw)
            if validate("checks", expected):
                return {"checks/expected.json": p.json_bytes(expected)}, [], []
        except (ValueError, RecursionError):
            pass
        return {review: value}, ["unknown_check_contract"], []
    suffix = Path(candidate.relative).suffix.lower()
    return {f"handover/样例/{asset_id}{suffix}": value}, [], []


def string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from string_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from string_values(item)


def prepare_json(kind, value, suffix):
    try:
        data = p.json_read(value.encode("utf-8"))
        valid = validate(kind, data)
    except (ValueError, RecursionError):
        valid = False
    if not valid:
        # Unknown connector JSON may carry credentials in undocumented fields.
        return {}, ["invalid_exchange_schema"], []
    for item in string_values(data):
        if reason := p.unsafe_text(item):
            return {}, [reason], []
    if kind == "connectors":
        lines = ["# 连接器与授权\n",
                 "以下是待审核的动作和无密配置草稿。由业务系统重新授权后才能调用。\n"]
        dependencies = []
        for connector in data["connectors"]:
            lines.append(f"## {display(connector['name'])}\n")
            for action in connector["actions"]:
                allowed = action["authorization"] == "approved_source_only"
                lines.append(f"### {display(action['name'])} · {action['type']}\n\n" +
                             literal("来源范围：" + action["scope"] + "\n源端授权：" +
                                     ("仅源端已批准" if allowed else "待授权") +
                                     "\n输入：" + action["input"] + "\n输出：" + action["output"] +
                                     "\n目标方式：" + action["fallback"] +
                                     "\n目标状态：阻断，待重新授权"))
                dependencies.append({"ref_id": p.sha(p.json_bytes([connector["name"], action["name"],
                                     action["type"]]))[:12], "relationship": "direct",
                                     "status": "target_authorization_required",
                                     "action": action["type"]})
        files = {f"handover/连接器与授权{suffix}.md": "\n".join(lines),
                 f"handover/连接器定义草案{suffix}.json": p.json_bytes({
                     "version": 1, "target_status": "authorization_required",
                     "connectors": data["connectors"]})}
        return files, ["target_authorization_required"], dependencies
    if kind == "schedules":
        data["state"] = "disabled_draft"
        data["schedules"] = [{**item, "enabled": False} for item in data["schedules"]]
        return {f"handover/定时任务草案{suffix}.json": p.json_bytes(data)}, [], []
    return {f"handover/市场资产重装清单{suffix}.md": "# 市场资产重装清单\n\n" +
            "\n".join(literal(f"{item['name']} | {item['purpose']} | {item['channel']}")
                     for item in data["assets"])}, [], []
