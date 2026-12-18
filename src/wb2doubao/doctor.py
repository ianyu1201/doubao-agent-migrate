"""Read non-sensitive app metadata and probe the explicitly selected local CLI."""
from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import policy as p

LARK_METHOD = "calendar.calendars.list"
PACKAGED_CODEBUDDY = Path(
    "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"
)
LOCAL = "使用已批准的技能目录、ZIP 或脱敏交接目录"
MANUAL = "在指定测试身份中选择本地技能导入并人工核对"


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def info(path: Path, expected_id: str) -> str | None:
    try:
        meta = plistlib.loads(p.read(path / "Contents/Info.plist"))
        value = meta.get("CFBundleShortVersionString")
        if (meta.get("CFBundleIdentifier") == expected_id and isinstance(value, str)
                and re.fullmatch(r"[\w.+-]{1,40}", value)):
            return value
    except (ValueError, OSError, p.PolicyError, plistlib.InvalidFileException):
        pass
    return None


def _invoke(program: Path, args: list[str], *, timeout=5, runner=None):
    # Fixed, local-only arguments. Isolate configuration and never return raw logs.
    with tempfile.TemporaryDirectory(prefix="wb2doubao-probe-") as scratch:
        environment = {"PATH": f"{program.parent}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
                       "HOME": scratch, "XDG_CONFIG_HOME": scratch, "LANG": "en_US.UTF-8"}
        try:
            with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                argv = [str(program), *args]
                if runner:
                    argv.insert(0, runner)
                result = subprocess.run(argv, cwd=scratch, env=environment,
                                        stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                        timeout=timeout, check=False)
                stdout.seek(0)
                stderr.seek(0)
                out, err = stdout.read(262145), stderr.read(8192)
        except subprocess.TimeoutExpired:
            return "blocked", "进程超时", b""
        except OSError:
            return "blocked", "无法启动程序", b""
    if len(out) > 262144:
        return "blocked", "输出超过限制", b""
    if result.returncode:
        if re.search(rb"login required|not logged in|unauthorized|permission denied|"
                     rb"authentication required", out + err, re.I):
            return "auth_required", "命令报告需要登录或授权", b""
        return "blocked", f"进程退出码 {result.returncode}", b""
    return "verified", "本机进程退出码 0", out


def resolve_lark() -> Path | None:
    match = shutil.which("lark-cli")
    if not match:
        return None
    command = Path(match)
    try:
        executable = command.resolve(strict=True)
        if executable.name == "run.js" and executable.parent.name == "scripts":
            meta = p.json_read(p.read(executable.parent.parent / "package.json"))
            if isinstance(meta, dict) and meta.get("name") == "@larksuite/cli":
                node = command.parent / "node"
                if node.is_file() or any(Path(prefix, "node").is_file()
                                         for prefix in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")):
                    return command
    except (OSError, ValueError, p.PolicyError):
        pass
    return None


def lark_probe(program: Path) -> tuple[str, str | None, str]:
    status, evidence, raw = _invoke(program, ["--version"])
    if status != "verified":
        return status, None, evidence
    match = re.fullmatch(rb"lark-cli version ([0-9]+\.[0-9]+\.[0-9]+(?:[-+][\w.-]+)?)\s*", raw)
    if not match:
        return "blocked", None, "版本输出与飞书 CLI 产品身份不符"
    version = match[1].decode("ascii")
    status, evidence, raw = _invoke(program, ["schema", LARK_METHOD])
    if status != "verified":
        return status, version, evidence
    try:
        value = p.json_read(raw)
        if (not isinstance(value, dict) or value.get("name") != "calendar calendars list"
                or not isinstance(value.get("inputSchema"), dict)
                or not isinstance(value.get("outputSchema"), dict) or value.get("error")
                or value.get("ok") is False or value.get("partial") is True
                or value.get("code", 0) != 0):
            raise ValueError
    except (ValueError, RecursionError):
        return "blocked", version, "命令输出未通过能力结构校验"
    return "verified", version, "已读取本地日历列表 schema，校验输入与输出定义"


def doctor(*, probe_lark=False, probe_codebuddy=False) -> dict:
    checked = timestamp()
    rows = []

    def add(product, version, action, scope, status, evidence, fallback, evidence_type="metadata"):
        rows.append(dict(product=product, version=version, action=action, scope=scope,
                         status=status, evidence=evidence, checked_at=checked,
                         fallback=fallback, evidence_type=evidence_type))

    wb = info(Path("/Applications/WorkBuddy.app"), "com.tencent.workbuddy.mac")
    doubao = info(Path("/Applications/DoubaoWork.app"), "com.work.pc.doubao")
    for product, installed in (("WorkBuddy", wb), ("豆包工作", doubao)):
        add(product, installed, "桌面版本", "本机应用包", "verified" if installed else "unavailable",
            "已匹配应用 Bundle ID" if installed else "标准位置无可识别应用包", "手动核对安装位置")
    candidate = (Path.home() / ".workbuddy/skills").is_dir()
    add("WorkBuddy", wb, "自建技能读取", "本机候选路径", "verified" if candidate else "unavailable",
        "候选路径存在，仅检查存在性" if candidate else "候选路径未找到",
        LOCAL, "candidate_existence")
    for action in ("记忆导出", "历史会话导出", "专家导出", "定时任务导出", "连接器列表"):
        add("WorkBuddy", wb, action, "既有账号资产", "unverified",
            "当前开放接口和本机证据未确认该导出动作", LOCAL)
    for action in ("技能导入", "技能回读", "长期记忆注入", "历史会话恢复", "专家导入",
                   "定时任务写入", "连接器授权", "模型试跑"):
        add("豆包工作", doubao, action, "目标账号及空间", "unverified",
            "需要目标测试身份及客户端证据", MANUAL if action.startswith("技能") else "审核交接产物")
    for product, commands, packaged in (
        ("CodeBuddy Code", ("codebuddy",), PACKAGED_CODEBUDDY.is_file()),
        ("豆包 CLI", ("doubao", "doubao-cli"), False),
        ("豆包 Dev CLI", ("dbx",), False),
        ("飞书 CLI", ("lark-cli",), False),
    ):
        present = any(shutil.which(command) for command in commands)
        evidence = ("PATH 有候选；命令名不证明产品身份" if present else
                    "PATH 未找到；检测到桌面内置候选" if packaged else "PATH 未找到候选")
        add(product, None, "命令定位", "PATH", "unverified" if present or packaged else "unavailable",
            evidence, "核对官方安装和非交互帮助")
    if probe_codebuddy:
        if not wb or not PACKAGED_CODEBUDDY.is_file() or PACKAGED_CODEBUDDY.is_symlink():
            status, code_version, evidence = "unavailable", None, "未匹配可信的内置入口"
        else:
            runner = shutil.which("node")
            if runner:
                status, evidence, raw = _invoke(PACKAGED_CODEBUDDY, ["--version"], runner=runner)
            else:
                status, evidence, raw = "unavailable", "PATH 未找到 CLI 所需的 Node.js", b""
            match = re.fullmatch(rb"([0-9]+\.[0-9]+\.[0-9]+)(?: \(CodeBuddy Code\))?\s*", raw)
            code_version = match[1].decode("ascii") if match else None
            if status == "verified":
                if match:
                    evidence = "已匹配腾讯桌面应用 Bundle ID 和内置入口，读取版本成功"
                else:
                    status, evidence = "blocked", "版本输出与 CodeBuddy Code 产品身份不符"
        add("CodeBuddy Code", code_version, "内置 CLI 版本", "本机", status,
            evidence, LOCAL, "local_process")
    if probe_lark:
        program = resolve_lark()
        if program:
            status, version, evidence = lark_probe(program)
        else:
            status, version, evidence = ("blocked" if shutil.which("lark-cli") else "unavailable",
                                         None, "未匹配可安全调用的官方 npm 安装形态")
        add("飞书 CLI", version, "日历列表 schema", "本机元数据", status, evidence,
            "需要业务访问时在原系统单独授权", "local_process")
    add("厂商 MCP", None, "工具枚举", "显式批准服务", "unverified",
        "未配置可信服务或授权范围", "审核连接器动作清单")
    add("wb2doubao", "0.4.0", "stdio 工具入口", "本地", "unverified",
        "随工具分发，宿主接入需实测", "使用仓库 CLI")
    return {"checked_at": checked, "capabilities": rows}
