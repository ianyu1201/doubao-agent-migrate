"""Install only a confirmed preview using the tested developer CLI contract."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import policy as p
from .doubao_preview import prepare

VERSION = "1.0.4"
SUCCESS = "已上传并安装插件测试版到当前账号"


def resolve(path):
    command = str(p.absolute(path)) if path else shutil.which("dbx")
    if not command:
        raise p.InputError("请安装官方 @doubao-dev/cli@1.0.4，或用 --dbx 指定其入口")
    executable = Path(command).resolve(strict=True)
    if executable.name != "run.js" or executable.parent.name != "bin":
        raise p.PolicyError("指定命令不符合已验证的 npm dbx 安装方式")
    try:
        meta = p.json_read(p.read(executable.parent.parent / "package.json"))
        if (meta["name"] != "@doubao-dev/cli" or meta["version"] != VERSION
                or Path(meta["bin"]["dbx"]).parts != ("bin", "run.js")):
            raise ValueError
    except (KeyError, ValueError, TypeError) as exc:
        raise p.PolicyError("指定命令不是已经验证的 @doubao-dev/cli@1.0.4") from exc
    return executable


def invoke(executable, args, cwd, profile):
    # Use the operator's Node runtime and network configuration. A separate login
    # profile can be selected without writing outside it.
    env = dict(os.environ)
    if profile:
        env.update(HOME=str(profile), XDG_CONFIG_HOME=str(profile))
    with tempfile.TemporaryFile() as output:
        try:
            proc = subprocess.run([str(executable), *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  stdout=output, stderr=subprocess.STDOUT, timeout=90, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise p.InputError("豆包开发 CLI 超时或无法启动，请先核对账号中是否已有测试版") from exc
        output.seek(0)
        return proc.returncode, output.read(128 * 1024).decode("utf-8", errors="replace")


def identity(executable, cwd, profile):
    code, output = invoke(executable, ["auth", "status"], cwd, profile)
    user_id = re.search(r"(?m)^用户 ID[：:]\s*([\w.-]+)\s*$", output)
    account_type = re.search(r"(?m)^账号类型[：:]\s*(个人|企业)[^\n]*$", output)
    if code or not user_id or not account_type:
        raise p.InputError("豆包开发 CLI 当前未登录，或无法验证测试账号身份")
    fingerprint = p.sha(("dbx-account:" + user_id[1]).encode())
    return {"account_fingerprint": fingerprint, "account_type": account_type[1], "dbx_version": VERSION}


def preview(run, scope, *, dbx=None, profile=None, expected_account=None, confirm=None):
    if bool(expected_account) != bool(confirm):
        raise p.InputError("安装测试版须同时确认账号指纹与预览工程 SHA-256")
    prepared = prepare(run, scope)
    project = p.absolute(prepared["project"])
    executable = resolve(dbx)
    profile = p.absolute(profile) if profile else None
    if profile:
        p.private_dir(profile)
    account = identity(executable, project, profile)
    result = {**prepared, **account, "stage": "doubao_preflight"}
    if not confirm:
        return result
    if confirm != prepared["project_sha256"] or expected_account != account["account_fingerprint"]:
        raise p.InputError("预览工程或已登录账号变更，请重新确认")
    if prepare(run, scope)["project_sha256"] != confirm:
        raise p.InputError("预览工程内容已变化，请重新确认")
    evidence = project.parent / "evidence"
    p.private_dir(evidence, create=True)
    operation = p.sha(p.json_bytes([confirm, expected_account, scope]))[:24]
    journal = evidence / f"dbx-preview-{operation}-started.json"
    receipt = evidence / f"dbx-preview-{operation}.json"
    if receipt.is_file():
        data = p.json_read(p.read(receipt, private=True))
        return {**data, "reused": True}
    if journal.exists():
        raise p.InputError("此前预览安装结果未确认，请先在测试账号核对，避免重复安装")
    p.atomic_file(journal, p.json_bytes({"stage": "started", "operation": operation}))
    code, output = invoke(executable, ["preview", "--plugin", "--source", scope,
                                        "--cwd", str(project)], project, profile)
    if code or SUCCESS not in output:
        raise p.InputError("未收到安装成功回执，请核对测试账号与平台日志")
    record = {**result, "stage": "doubao_preview_installed", "target": "installed",
              "evidence": "dbx_preview_account_acknowledgement",
              "skill_invocation": "unverified", "memory": "unverified", "task_resume": "unverified"}
    record.pop("project")
    p.atomic_file(receipt, p.json_bytes(record))
    return record
