"""Inspect explicit local Doubao CLI release metadata without touching account data."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from . import policy as p


def distribution(path: str | Path, *, probe_version=False):
    root = p.absolute(path)
    try:
        manifest = p.json_read(p.read(root / "manifest.json"))
        version = manifest["version"]
        if (manifest["entrypoint"] != "doubao" or manifest["schema_version"] != 1 or
                manifest["target"] not in {"darwin-arm64", "linux-x64"} or
                not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)):
            raise ValueError
        matches = [item for item in manifest["files"]
                   if item["path"] == "resources/js_app/cli-help.txt"]
        [entry] = matches
        raw = p.read_under(root, entry["path"])
        if len(raw) != entry["size"] or p.sha(raw) != entry["sha256"]:
            raise ValueError
        help_text = p.text(raw)
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise p.InputError("豆包 CLI 发行元数据未通过结构或哈希检查") from exc

    features = {
        "run_task": ("-p <提示词>", "--output-format <格式>"),
        "continue_target_session": ("--resume [会话ID]",),
        "export_target_session": ("--export <会话ID>",),
        "list_target_sessions": ("--list", "--limit"),
        "identity_status": ("auth status",),
    }
    operations = {operation: {"status": "documented" if all(arg in help_text for arg in names)
                              else "unverified", "evidence_type": "distribution_help"}
                  for operation, names in features.items()}
    for operation in ("install_skill", "write_memory", "import_source_session"):
        operations[operation] = {"status": "unverified", "evidence_type": "no_entry_in_distribution_help"}

    signature = "not_checked"
    identity = "unverified"
    if manifest["target"] == "darwin-arm64" and Path("/usr/bin/codesign").is_file():
        # An app distribution must pass platform signature validation before our tool
        # can treat it as a runnable adapter. This command does not execute the binary.
        try:
            check = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(root / "doubao")],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=10, check=False)
            signature = "valid" if check.returncode == 0 else "invalid"
            if signature == "valid" and not (root / "doubao").is_symlink():
                details = subprocess.run(["/usr/bin/codesign", "-dv", str(root / "doubao")],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                         timeout=10, check=False)
                labels = set(details.stderr.splitlines())
                if (details.returncode == 0 and b"Identifier=com.cli.pc.doubao" in labels
                        and b"TeamIdentifier=96L78H6LMH" in labels):
                    identity = "verified"
        except (OSError, subprocess.TimeoutExpired):
            signature = "unverified"
    result = {"product": "Doubao CLI", "version": version, "platform": manifest["target"],
              "binary_signature": signature, "binary_identity": identity, "operations": operations,
              "evidence": "已校验发行目录自带帮助的 SHA-256；账号和运行效果需另行验证"}
    if probe_version:
        result["version_probe"] = {"status": "blocked", "reason": "需要通过签名及发行方检查"}
        if signature == "valid" and identity == "verified":
            result["version_probe"] = run_version(root / "doubao", version)
    return result


def run_version(executable, expected):
    with tempfile.TemporaryDirectory(prefix="wb-doubao-") as scratch:
        (Path(scratch) / "Library/Application Support").mkdir(parents=True)
        try:
            response = subprocess.run([str(executable), "--version"], cwd=scratch, stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=10, check=False,
                                      env={"HOME": scratch, "CFFIXED_USER_HOME": scratch,
                                           "XDG_CONFIG_HOME": scratch, "PATH": "/usr/bin:/bin"})
        except (OSError, subprocess.TimeoutExpired):
            return {"status": "blocked", "reason": "无法启动版本探测或进程超时"}
        if response.returncode or response.stdout.strip() != ("doubao " + expected).encode():
            return {"status": "blocked", "reason": "版本输出与发行清单不一致或进程出错"}
    return {"status": "verified", "version": expected, "evidence": "isolated_official_cli_process"}
