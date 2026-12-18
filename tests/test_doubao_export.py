from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import time
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
WB_CLI = ROOT / "wb2doubao"
SKILL_DIR = ROOT / "skills" / "workbuddy-to-doubao"
STANDALONE_SCRIPT = SKILL_DIR / "scripts" / "wb_export.py"


def write_item(path: Path, content) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, (dict, list)):
        path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    elif isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def run_wb_cli(*args: str | Path, expected: int | None = 0):
    proc = subprocess.run(
        [str(WB_CLI), "doubao-export", *map(str, args), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if expected is not None:
        assert proc.returncode == expected, (proc.returncode, proc.stdout, proc.stderr)
    return proc.returncode, json.loads(proc.stdout), proc.stderr


@pytest.fixture
def fake_wb(tmp_path: Path):
    wb = tmp_path / ".workbuddy"
    out = tmp_path / "export-out"
    guid1 = "00000000-1111-2222-3333-444444444444"

    # 会话数据库与会话事件流（哨兵文件，导出器严禁读取或拷贝）
    write_item(wb / "workbuddy.db", b"\x00SQLITE_PRIVATE_SESSION_DO_NOT_READ_SECRET_991")
    write_item(
        wb / "projects" / "demo-proj" / "chat.jsonl",
        '{"chat":"SESSION_SECRET_DO_NOT_EXPORT"}\n',
    )

    # 用户技能（包含 scripts、.DS_Store、__MACOSX 垃圾文件）
    write_item(
        wb / "skills" / "buddy-alpha" / "SKILL.md",
        "---\nname: buddy-alpha\ndescription: 测试技能A\n---\n# Alpha\n",
    )
    write_item(wb / "skills" / "buddy-alpha" / "scripts" / "helper.py", "print('ok')\n")
    write_item(wb / "skills" / "buddy-alpha" / ".DS_Store", b"FinderJunk")
    write_item(wb / "skills" / "buddy-alpha" / "__MACOSX" / "._SKILL.md", b"MacJunk")

    # 连接器技能 + GUID HTTP MCP（附带敏感 headers/token 以验证剥离）
    write_item(
        wb / "connectors" / "skills" / "connector-westock-mcp" / "SKILL.md",
        "---\nname: ignored-internal-name\ndescription: 连接器技能\n---\n",
    )
    write_item(
        wb / "connectors" / guid1 / "mcp.json",
        {
            "mcpServers": {
                "connector:westock-mcp": {
                    "url": "https://mcp.example.invalid/westock/sse",
                    "headers": {"Authorization": "Bearer TOP_SECRET_TOKEN_888"},
                    "token": " raw_token_777 ",
                }
            }
        },
    )

    # 经验记忆（多文件排序、空文件跳过、非小写 .MD 与 .md.bak 排除、保留换行空白）
    write_item(wb / "memory" / "b_second.md", "  经验B第一行\r\n经验B第二行  ")
    write_item(wb / "memory" / "a_first.md", "经验A内容_PRIVATE_MEM_TEXT")
    write_item(wb / "memory" / "c_empty.md", "")
    write_item(wb / "memory" / "d_whitespace.md", "   \n")
    write_item(wb / "memory" / "ignored.MD", "大写扩展名不收")
    write_item(wb / "memory" / "ignored.md.bak", "备份文件不收")
    write_item(wb / "memory" / "nested" / "sub.md", "子目录不递归")

    # 偏好记忆 SOUL.md 与自定义指令 customPrompt
    write_item(wb / "SOUL.md", "偏好正文_PRIVATE_SOUL_TEXT\n保持简洁")
    write_item(
        wb / "app" / "app-config.json",
        {
            "locale": "zh-CN",
            "otherPrompt": "不得从其他字段推断",
            "personalization": {"customPrompt": "自定义指令_PRIVATE_PROMPT_TEXT"},
        },
    )
    return wb, out, guid1


def test_full_export_exact_schema_privacy_and_zip_layout(fake_wb):
    wb, out, _ = fake_wb

    disc_code, disc, _ = run_wb_cli("discover", "--source", wb)
    assert disc_code == 0
    assert disc["source_product"] == 105
    assert disc["memory_experience_count"] == 4  # a_first, b_second, c_empty, d_whitespace
    assert disc["preference_soul_exists"] is True
    assert disc["handbook"] == {"status": "present", "chars": len("自定义指令_PRIVATE_PROMPT_TEXT")}
    assert "PRIVATE_" not in json.dumps(disc, ensure_ascii=False)

    # 先测 dry-run 不落盘
    dry_code, dry, _ = run_wb_cli("export", "--source", wb, "--out", out, "--dry-run")
    assert dry_code == 0
    assert not out.exists()

    # 正式全量导出
    code, report, stderr = run_wb_cli("export", "--source", wb, "--out", out)
    assert code == 0, stderr
    assert report["source_product"] == 105
    assert report["records"] == {
        "memory_experience": 3,
        "memory_preference": 1,
        "agents_md": 1,
        "mcp": 1,
    }

    # 报告与输出不得泄露任何正文、URL、凭证或会话内容
    report_raw = (out / "export-report.json").read_text(encoding="utf-8")
    for secret in (
        "PRIVATE_MEM_TEXT",
        "PRIVATE_SOUL_TEXT",
        "PRIVATE_PROMPT_TEXT",
        "https://mcp.example.invalid",
        "TOP_SECRET_TOKEN_888",
        "raw_token_777",
        "SESSION_SECRET_DO_NOT_EXPORT",
        "a_first.md",  # 记录中也不应泄漏经验内容，仅空文件跳过可在 skipped 说明
    ):
        assert secret not in report_raw
        assert secret not in json.dumps(report, ensure_ascii=False)

    # 校验 JSONL 字节级编码规范（无 BOM、无 CR、末尾单 LF）
    jsonl_path = out / "workbuddy-import.jsonl"
    raw_bytes = jsonl_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw_bytes
    assert raw_bytes.endswith(b"\n")
    lines = raw_bytes.decode("utf-8")[:-1].split("\n")
    assert len(lines) == 6  # 3 经验 + 1 偏好 + 1 agents_md + 1 mcp（不含 skill 记录）

    records = [json.loads(line) for line in lines]
    assert not any(r["item_type"] == "skill" for r in records)

    # 经验记忆精确排序、不裁剪、保留原换行、不带源文件名
    exps = [
        r for r in records
        if r["item_type"] == "memory" and r["memory_config"]["type"] == 2
    ]
    assert len(exps) == 3
    assert [e["memory_config"]["experience"]["content"] for e in exps] == [
        "经验A内容_PRIVATE_MEM_TEXT",
        "  经验B第一行\r\n经验B第二行  ",
        "   \n",
    ]
    for e in exps:
        cfg = e["memory_config"]
        assert set(cfg.keys()) == {"unique_id", "type", "experience"}
        assert cfg["unique_id"].isdigit()
        assert cfg["experience"]["name"] == "workbuddy"
        assert cfg["experience"]["description"] == ""

    # 偏好记忆
    [pref] = [
        r for r in records
        if r["item_type"] == "memory" and r["memory_config"]["type"] == 1
    ]
    assert set(pref["memory_config"].keys()) == {"unique_id", "type", "preference"}
    assert pref["memory_config"]["preference"] == {
        "content": "偏好正文_PRIVATE_SOUL_TEXT\n保持简洁"
    }

    # 自定义指令单例
    [agents_md] = [r for r in records if r["item_type"] == "agents_md"]
    assert agents_md == {
        "item_type": "agents_md",
        "agents_md_config": {"content": "自定义指令_PRIVATE_PROMPT_TEXT"},
    }

    # MCP 记录（由目录名推导而非 SKILL.md 内部 name，且完全剥离 headers/token）
    [mcp] = [r for r in records if r["item_type"] == "mcp"]
    assert mcp == {
        "item_type": "mcp",
        "mcp_config": {
            "unique_id": "westock-mcp",
            "name": "westock-mcp",
            "transport_type": 2,
            "streamable_http": {"url": "https://mcp.example.invalid/westock/sse"},
        },
    }

    # ZIP 结构与排除校验
    zip_path = out / "workbuddy-skills.zip"
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "buddy-alpha/SKILL.md" in names
        assert "buddy-alpha/scripts/helper.py" in names
        assert "connector-westock-mcp/SKILL.md" in names
        assert not any(".DS_Store" in n or "__MACOSX" in n for n in names)
        assert not any(n.startswith("workbuddy/") or n.startswith("/") for n in names)

    # validate 通过
    v_code, v_res, _ = run_wb_cli("validate", "--dir", out)
    assert v_code == 0 and v_res["ok"] is True


def test_conflict_without_overwrite_and_partition_isolation(fake_wb):
    wb, out, _ = fake_wb
    run_wb_cli("export", "--source", wb, "--out", out, expected=0)

    jsonl_path = out / "workbuddy-import.jsonl"
    zip_path = out / "workbuddy-skills.zip"
    before_jsonl = jsonl_path.read_bytes()
    before_zip = zip_path.read_bytes()

    # 不加 --overwrite 重跑：返回 3，原文件字节级不变
    c_code, c_rep, _ = run_wb_cli("export", "--source", wb, "--out", out, expected=3)
    assert c_code == 3
    assert len(c_rep["errors"]) >= 2
    assert jsonl_path.read_bytes() == before_jsonl
    assert zip_path.read_bytes() == before_zip

    # 加 --overwrite 全量幂等替换：记录数仍为 6，不重复
    run_wb_cli("export", "--source", wb, "--out", out, "--overwrite", expected=0)
    lines_after_full = jsonl_path.read_text("utf-8").splitlines()
    assert len(lines_after_full) == 6

    # 记录非 type=2 分区的原始物理行（包括 type=1 偏好、agents_md、mcp）
    preserved_before = [
        line for line in lines_after_full
        if not (
            json.loads(line)["item_type"] == "memory"
            and json.loads(line)["memory_config"]["type"] == 2
        )
    ]

    # 修改经验记忆文件，仅覆盖 experience 分区
    write_item(wb / "memory" / "a_first.md", "更新后的经验A")
    (wb / "memory" / "b_second.md").unlink()
    (wb / "memory" / "d_whitespace.md").unlink()
    run_wb_cli(
        "export",
        "--source", wb,
        "--out", out,
        "--only", "memory",
        "--memory-partition", "experience",
        "--overwrite",
        expected=0,
    )

    updated_lines = jsonl_path.read_text("utf-8").splitlines()
    assert len(updated_lines) == 4  # 1 经验 + 1 偏好 + 1 agents_md + 1 mcp
    preserved_after = [
        line for line in updated_lines
        if not (
            json.loads(line)["item_type"] == "memory"
            and json.loads(line)["memory_config"]["type"] == 2
        )
    ]
    # 另一记忆分区（type=1）与其他资产类型物理行字节级一字未变
    assert preserved_after == preserved_before

    # 单独修改 SOUL.md，仅覆盖 preference 分区，验证 experience 分区同样不受影响
    exp_lines_before = [
        line for line in updated_lines
        if json.loads(line)["item_type"] == "memory"
        and json.loads(line)["memory_config"]["type"] == 2
    ]
    write_item(wb / "SOUL.md", "全新的偏好设置")
    run_wb_cli(
        "export",
        "--source", wb,
        "--out", out,
        "--only", "memory",
        "--memory-partition", "preference",
        "--overwrite",
        expected=0,
    )
    final_lines = jsonl_path.read_text("utf-8").splitlines()
    exp_lines_after = [
        line for line in final_lines
        if json.loads(line)["item_type"] == "memory"
        and json.loads(line)["memory_config"]["type"] == 2
    ]
    assert exp_lines_after == exp_lines_before
    run_wb_cli("validate", "--dir", out, expected=0)


def test_mcp_guid_priority_fallback_ambiguity_and_stdio_isolation(fake_wb):
    wb, out, guid1 = fake_wb
    guid2 = "11111111-2222-3333-4444-555555555555"

    # 新增第二个连接器技能 east，仅配置在 default/mcp.json；同时 default 里也有低优先级的 westock-mcp
    write_item(
        wb / "connectors" / "skills" / "connector-east" / "SKILL.md",
        "---\nname: east\ndescription: east\n---\n",
    )
    write_item(
        wb / "connectors" / "default" / "mcp.json",
        {
            "mcpServers": {
                "connector:westock-mcp": {"url": "https://default-fallback.invalid/west"},
                "connector:east": {"url": "https://default-fallback.invalid/east"},
            }
        },
    )

    _, rep, _ = run_wb_cli("export", "--source", wb, "--out", out, expected=0)
    assert rep["mcp_names"] == ["east", "westock-mcp"]
    mcps = {
        r["mcp_config"]["name"]: r["mcp_config"]["streamable_http"]["url"]
        for line in (out / "workbuddy-import.jsonl").read_text("utf-8").splitlines()
        if (r := json.loads(line))["item_type"] == "mcp"
    }
    # GUID 唯一命中优先于 default；未命中 GUID 回退 default
    assert mcps["westock-mcp"] == "https://mcp.example.invalid/westock/sse"
    assert mcps["east"] == "https://default-fallback.invalid/east"

    # 多 GUID 同时命中同一键 -> 报歧义错误且不产出半成品
    out_amb = out.parent / "out-ambiguous"
    write_item(
        wb / "connectors" / guid2 / "mcp.json",
        {"mcpServers": {"connector:westock-mcp": {"url": "https://dup.invalid/west"}}},
    )
    _, amb_rep, _ = run_wb_cli("export", "--source", wb, "--out", out_amb, expected=3)
    assert any(e["asset"] == "mcp" and "多个 GUID" in e["reason"] for e in amb_rep["errors"])
    amb_records = [
        json.loads(line)
        for line in (out_amb / "workbuddy-import.jsonl").read_text("utf-8").splitlines()
    ]
    assert not any(r["item_type"] == "mcp" for r in amb_records)
    # 其余资产（memory / agents_md）与技能 ZIP 依然完好并可通过校验
    assert any(r["item_type"] == "memory" for r in amb_records)
    run_wb_cli("validate", "--dir", out_amb, expected=0)

    # 移除歧义 GUID，将 east 改为 stdio 本地命令型 -> MCP 集合整体不写入半成品（连 westock-mcp 也不写）
    (wb / "connectors" / guid2 / "mcp.json").unlink()
    write_item(
        wb / "connectors" / "default" / "mcp.json",
        {
            "mcpServers": {
                "connector:east": {"command": "npx", "args": ["-y", "local-mcp"]},
            }
        },
    )
    out_stdio = out.parent / "out-stdio"
    _, stdio_rep, _ = run_wb_cli("export", "--source", wb, "--out", out_stdio, expected=3)
    assert any(e["asset"] == "mcp" and "stdio" in e["reason"] for e in stdio_rep["errors"])
    stdio_records = [
        json.loads(line)
        for line in (out_stdio / "workbuddy-import.jsonl").read_text("utf-8").splitlines()
    ]
    assert not any(r["item_type"] == "mcp" for r in stdio_records)
    assert (out_stdio / "workbuddy-skills.zip").exists()
    run_wb_cli("validate", "--dir", out_stdio, expected=0)


def test_missing_optional_assets_skip_vs_invalid_custom_prompt_and_skill_duplicates(tmp_path):
    wb = tmp_path / ".workbuddy"
    out = tmp_path / "minimal-out"

    # 仅包含跨根大小写重名技能 + 1 条经验记忆，无 SOUL.md、无 customPrompt、无连接器 MCP
    write_item(wb / "skills" / "SharedSkill" / "SKILL.md", "---\nname: s1\ndescription: u\n---\nuser")
    write_item(
        wb / "connectors" / "skills" / "sharedskill" / "SKILL.md",
        "---\nname: s2\ndescription: c\n---\nconn",
    )
    write_item(wb / "memory" / "only.md", "单条经验")
    write_item(wb / "app" / "app-config.json", {"locale": "zh-CN", "personalization": None})

    # 跨根大小写重名未指定 --skill-root -> 技能报错返回 3，但经验记忆正常导出
    _, dup_rep, _ = run_wb_cli("export", "--source", wb, "--out", out, expected=3)
    assert any(e["asset"] == "skill" and "重名" in e["reason"] for e in dup_rep["errors"])

    # 指定 --skill-root user 消歧后全流程返回 0，缺失资产全部进入 skipped
    out_ok = tmp_path / "minimal-ok"
    _, ok_rep, _ = run_wb_cli(
        "export", "--source", wb, "--out", out_ok, "--skill-root", "user", expected=0
    )
    assert ok_rep["skills"]["names"] == ["SharedSkill"]
    assert ok_rep["records"] == {"memory_experience": 1}
    skipped_assets = {item["asset"] for item in ok_rep["skipped"]}
    assert {"memory_preference", "handbook", "mcp"} <= skipped_assets
    run_wb_cli("validate", "--dir", out_ok, expected=0)

    # customPrompt 为非字符串（例如数字或数组）时必须报错返回 3，不能静默跳过
    write_item(wb / "app" / "app-config.json", {"personalization": {"customPrompt": ["bad"]}})
    out_bad_cp = tmp_path / "bad-cp"
    _, bad_rep, _ = run_wb_cli(
        "export", "--source", wb, "--out", out_bad_cp, "--only", "handbook", expected=3
    )
    assert any(e["asset"] == "handbook" and "字符串" in e["reason"] for e in bad_rep["errors"])


def test_policy_denies_repo_output_symlinks_and_validate_catches_bad_packages(tmp_path):
    wb = tmp_path / ".workbuddy"
    write_item(wb / "memory" / "m.md", "正常记忆")

    # 1. 禁止把输出写进 wb2doubao 仓库目录内（返回退出码 4）
    run_wb_cli("export", "--source", wb, "--out", ROOT / "tmp-inside-repo", expected=4)
    assert not (ROOT / "tmp-inside-repo").exists()

    # 2. 禁止把输出写进源目录内（返回退出码 4）
    run_wb_cli("export", "--source", wb, "--out", wb / "out", expected=4)

    # 3. 禁止源目录包含符号链接（防止越界读取本机敏感文件，返回退出码 4）
    outside_secret = tmp_path / "outside-secret.txt"
    outside_secret.write_text("SSH_PRIVATE_KEY_MOCK", encoding="utf-8")
    os.symlink(outside_secret, wb / "SOUL.md")
    run_wb_cli("export", "--source", wb, "--out", tmp_path / "sym-out", expected=4)
    (wb / "SOUL.md").unlink()

    # 4. validate 拒绝空目录、空 zip_url 的伪造 skill 记录、多包一层父目录的 ZIP 与重复单例
    empty_dir = tmp_path / "empty-dir"
    empty_dir.mkdir()
    run_wb_cli("validate", "--dir", empty_dir, expected=3)

    bad_dir = tmp_path / "bad-pkg"
    bad_dir.mkdir()
    (bad_dir / "workbuddy-import.jsonl").write_text(
        '{"item_type":"skill","skill_config":{"unique_id":"1700000000000","zip_url":""}}\n'
        '{"item_type":"agents_md","agents_md_config":{"content":"a"}}\n'
        '{"item_type":"agents_md","agents_md_config":{"content":"b"}}\n',
        encoding="utf-8",
    )
    with zipfile.ZipFile(bad_dir / "workbuddy-skills.zip", "w") as zf:
        zf.writestr("workbuddy/wrapped-skill/SKILL.md", "---\nname: x\n---\n")
    _, v_bad, _ = run_wb_cli("validate", "--dir", bad_dir, expected=3)
    assert not v_bad["ok"]
    assert len(v_bad["problems"]) >= 2


def test_standalone_skill_bundle_release_and_system_python_execution(tmp_path):
    # 断言核心模块与独立技能脚本字节完全同步
    assert (ROOT / "src" / "wb2doubao" / "doubao_export.py").read_bytes() == STANDALONE_SCRIPT.read_bytes()

    # 调用 scripts/build_release.py 到临时目录，不触碰仓库 dist/ 历史文件
    spec = importlib.util.spec_from_file_location("build_release", ROOT / "scripts" / "build_release.py")
    assert spec and spec.loader
    build_release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_release)

    release_out = tmp_path / "release"
    repo_zip, repo_sha, skill_zip, skill_sha = build_release.build(release_out)
    assert repo_zip.is_file() and repo_sha.is_file()
    assert skill_zip.is_file() and skill_sha.is_file()

    # 解压独立 Skill 包，验证顶层直接具备豆包 Skill 结构：SKILL.md + scripts/ + references/
    unpacked_skill = tmp_path / "unpacked-doubao-skill"
    with zipfile.ZipFile(skill_zip, "r") as zf:
        names = set(zf.namelist())
        assert {"SKILL.md", "scripts/wb_export.py", "references/contract.md"} <= names
        zf.extractall(unpacked_skill)

    # 优先用 macOS 系统自带 /usr/bin/python3（零第三方依赖环境）直接执行解压后的脚本
    python_bin = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
    wb = tmp_path / ".workbuddy"
    out = tmp_path / "standalone-out"
    write_item(wb / "skills" / "demo-skill" / "SKILL.md", "---\nname: demo-skill\ndescription: d\n---\n")
    write_item(wb / "memory" / "exp.md", "独立脚本导出的经验")

    script = unpacked_skill / "scripts" / "wb_export.py"
    exp_proc = subprocess.run(
        [python_bin, str(script), "--source", str(wb), "export", "--out", str(out), "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    exp_data = json.loads(exp_proc.stdout)
    assert exp_data["records"] == {"memory_experience": 1}
    assert exp_data["skills"]["names"] == ["demo-skill"]

    val_proc = subprocess.run(
        [python_bin, str(script), "validate", "--dir", str(out), "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert json.loads(val_proc.stdout)["ok"] is True

    # 测试云上传后原子写入 skill 记录且输出不回显敏感 URL
    secret_upload_url = "https://cloud-upload.example.invalid/signed/skills-999.zip"
    rec_proc = subprocess.run(
        [
            python_bin,
            str(script),
            "record-skill-url",
            "--dir",
            str(out),
            "--zip-url",
            secret_upload_url,
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert secret_upload_url not in rec_proc.stdout
    assert secret_upload_url not in (out / "export-report.json").read_text("utf-8")
    val_after = subprocess.run(
        [python_bin, str(script), "validate", "--dir", str(out), "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    val_payload = json.loads(val_after.stdout)
    assert val_payload["ok"] is True
    assert val_payload["summary"]["item_counts"]["skill"] == 1

    guide_proc = subprocess.run(
        [python_bin, str(script), "guide"],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert "AI资产导入豆包" in guide_proc.stdout and "数据导入与同步" in guide_proc.stdout


def test_argument_error_exit_code_and_corrupted_singleton_protection(tmp_path):
    wb = tmp_path / ".workbuddy"
    out = tmp_path / "out"
    write_item(wb / "app" / "app-config.json", {"personalization": {"customPrompt": "新指令"}})

    # 非法 --only 参数应返回退出码 2，且 --json 输出单个 JSON 对象
    code, err_obj, _ = run_wb_cli("export", "--source", wb, "--out", out, "--only", "session", expected=2)
    assert code == 2 and err_obj["stage"] == "argument_error"

    # 顶层 --json 位置与 --source 放在子命令前均兼容
    top_proc = subprocess.run(
        [str(WB_CLI), "--json", "doubao-export", "--source", str(wb), "discover"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert json.loads(top_proc.stdout)["source_product"] == 105

    # 原 JSONL 已损坏（含多条重复 agents_md 单例）时，即使传 --overwrite 也拒绝写入并保留现场
    out.mkdir(parents=True)
    broken_content = (
        '{"item_type":"agents_md","agents_md_config":{"content":"old1"}}\n'
        '{"item_type":"agents_md","agents_md_config":{"content":"old2"}}\n'
    )
    (out / "workbuddy-import.jsonl").write_text(broken_content, encoding="utf-8")
    _, rep, _ = run_wb_cli("export", "--source", wb, "--out", out, "--overwrite", expected=3)
    assert any("损坏" in e["reason"] for e in rep["errors"])
    assert (out / "workbuddy-import.jsonl").read_text("utf-8") == broken_content


def test_interactive_tty_requires_yes_confirmation(tmp_path):
    wb = tmp_path / ".workbuddy"
    out = tmp_path / "tty-out"
    write_item(wb / "memory" / "m.md", "交互确认测试记忆")

    def run_in_pty(answer: bytes) -> int:
        master, slave = pty.openpty()
        cmd = [str(WB_CLI), "doubao-export", "export", "--source", str(wb), "--out", str(out)]
        try:
            with subprocess.Popen(cmd, cwd=ROOT, stdin=slave, stdout=slave, stderr=slave) as proc:
                os.close(slave)
                slave_closed = True
                deadline = time.monotonic() + 10
                buf = b""
                while "› ".encode("utf-8") not in buf and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.2)[0]:
                        buf += os.read(master, 65536)
                os.write(master, answer)
                return proc.wait(10)
        finally:
            os.close(master)
            if not locals().get("slave_closed"):
                os.close(slave)

    assert run_in_pty(b"no\n") == 3
    assert not out.exists()

    assert run_in_pty(b"yes\n") == 0
    assert (out / "workbuddy-import.jsonl").is_file()


def test_install_local_fallback_safe_non_overwrite_and_handover(fake_wb, tmp_path):
    wb, out, _ = fake_wb
    run_wb_cli("export", "--source", wb, "--out", out, expected=0)

    target_skills = tmp_path / "DoubaoWork" / "skills"
    # 预先放一个已有技能目录，验证默认跳过不覆盖
    existing_skill = target_skills / "buddy-alpha"
    write_item(existing_skill / "SKILL.md", "EXISTING_KEEP_ME")

    # 1. 禁止安装到 macOS Application Support、Windows AppData 或代码仓库内（退出码 4）
    run_wb_cli(
        "install-local",
        "--dir", out,
        "--target-skills-dir", tmp_path / "Library" / "Application Support" / "DoubaoWork" / "skills",
        expected=4,
    )
    run_wb_cli(
        "install-local",
        "--dir", out,
        "--target-skills-dir", tmp_path / "AppData" / "Local" / "DoubaoWork" / "skills",
        expected=4,
    )
    run_wb_cli(
        "install-local",
        "--dir", out,
        "--target-skills-dir", ROOT / "tmp-skills-dest",
        expected=4,
    )

    # 2. 默认安装：已有 buddy-alpha 保留跳过，新技能 connector-westock-mcp 成功安装
    code, res, _ = run_wb_cli(
        "install-local",
        "--dir", out,
        "--target-skills-dir", target_skills,
        expected=0,
    )
    assert code == 0
    assert res["installed_skills"] == ["connector-westock-mcp"]
    assert res["skipped_existing_skills"] == ["buddy-alpha"]
    assert (existing_skill / "SKILL.md").read_text("utf-8") == "EXISTING_KEEP_ME"
    assert (target_skills / "connector-westock-mcp" / "SKILL.md").is_file()
    assert res["memory_and_handbook_count"] == 5  # 3 经验 + 1 偏好 + 1 指令
    # stdout JSON 绝不泄露记忆或指令正文，也不再生成多余的 Markdown 交接文档
    res_dump = json.dumps(res, ensure_ascii=False)
    assert "PRIVATE_MEM_TEXT" not in res_dump
    assert "PRIVATE_SOUL_TEXT" not in res_dump
    assert "PRIVATE_PROMPT_TEXT" not in res_dump
    assert not (out / "handover-memory-and-handbook.md").exists()

    # 3. 显式 --overwrite 才替换已有同名技能
    _, res_ov, _ = run_wb_cli(
        "install-local",
        "--dir", out,
        "--target-skills-dir", target_skills,
        "--overwrite",
        expected=0,
    )
    assert set(res_ov["installed_skills"]) == {"buddy-alpha", "connector-westock-mcp"}
    assert "Alpha" in (existing_skill / "SKILL.md").read_text("utf-8")


def test_skill_export_excludes_runtime_caches_and_supports_business_templates(tmp_path):
    wb = tmp_path / ".workbuddy"
    out = tmp_path / "cache-test-out"
    skill_dir = wb / "skills" / "quote-and-browser-skill"
    write_item(skill_dir / "SKILL.md", "---\nname: quote\ndescription: d\n---\n# Quote\n")
    # 模拟 2.6 MiB 正常业务 Word 模板（超过旧 2 MiB 限制、小于新 16 MiB 限制）
    write_item(skill_dir / "templates" / "quote.docx", b"PK" + b"\x00" * (2_600_000))
    # 模拟 18 MiB 浏览器运行态缓存 .edge-profile/BrowserMetrics-spare.pma 及 node_modules 符号链接
    write_item(
        skill_dir / "scripts" / ".edge-profile" / "BrowserMetrics-spare.pma",
        b"X" * (18 * 1024 * 1024),
    )
    write_item(skill_dir / "scripts" / ".cache" / "media" / "img.bin", b"cached")
    write_item(skill_dir / "scripts" / "__pycache__" / "mod.cpython-312.pyc", b"pyc")
    write_item(skill_dir / "scripts" / "GPUCache" / "data_0", b"gpu")
    (skill_dir / "scripts" / "node_modules" / ".bin").mkdir(parents=True)
    os.symlink(tmp_path, skill_dir / "scripts" / "node_modules" / ".bin" / "broken-link")

    code, rep, stderr = run_wb_cli("export", "--source", wb, "--out", out, "--only", "skill", expected=0)
    assert code == 0, stderr
    assert rep["skills"]["excluded_cache_entries"] >= 5
    with zipfile.ZipFile(out / "workbuddy-skills.zip", "r") as zf:
        names = set(zf.namelist())
        assert "quote-and-browser-skill/SKILL.md" in names
        assert "quote-and-browser-skill/templates/quote.docx" in names
        assert not any(".edge-profile" in n or ".cache" in n or "node_modules" in n or ".pyc" in n or "GPUCache" in n for n in names)
    run_wb_cli("validate", "--dir", out, expected=0)



