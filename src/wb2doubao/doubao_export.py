#!/usr/bin/env python3
"""
WorkBuddy -> 豆包工作标准迁移包本地导出器（纯标准库实现，兼容独立脚本与 CLI 模块调用）。

对齐豆包官方迁移契约（source_product=105），只读导出非会话资产：
  - workbuddy-skills.zip     用户技能与连接器技能（ZIP 根目录直接为 <技能名>/SKILL.md）
  - workbuddy-import.jsonl   记忆（type=1 偏好 / type=2 经验）、自定义指令（agents_md）、HTTP MCP
  - export-report.json       导出清单、SHA-256、计数与跳过/错误原因（不含正文、URL 与凭证）

安全边界：
  - 只读访问 ~/.workbuddy 下的固定非会话路径，不修改、不删除任何源数据。
  - 严禁读取 workbuddy.db、sessions/、projects/**/*.jsonl 等历史会话数据，不处理会话游标。
  - 拒绝符号链接、上级目录跳转、非常规文件，禁止将导出包写入源目录或 wb2doubao 代码仓库内。
  - 不联网、不上传、不逆向或调用豆包内部接口，不伪造 skill 记录的 zip_url。
  - 终端、日志与报告绝不输出记忆正文、指令正文、MCP URL、Headers 或任何 Token。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import unicodedata
import zipfile

TOOL_NAME = "wb2doubao"
TOOL_VERSION = "0.4.0"
SOURCE_PRODUCT = 105

ASSET_TYPE_IDS = {
    "skill": 1,
    "mcp": 2,
    "handbook": 3,
    "memory": 4,
    "project": 5,
    "session": 6,
}
SUPPORTED_ASSETS = ("skill", "memory", "handbook", "mcp")
MEMORY_PARTITIONS = ("all", "experience", "preference")

IMPORT_JSONL_NAME = "workbuddy-import.jsonl"
SKILL_ZIP_NAME = "workbuddy-skills.zip"
REPORT_NAME = "export-report.json"
MEMORY_HANDOVER_NAME = "handover-memory-and-handbook.md"

ALLOWED_ITEM_TYPES = {"skill", "mcp", "agents_md", "memory", "project"}
SINGLETON_ITEM_TYPES = {"agents_md", "skill"}

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _bounded_limit(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(f"WB2DOUBAO_{name}", "")
    if raw.isascii() and raw.isdecimal() and len(raw) <= 8:
        return min(default, max(minimum, int(raw)))
    return default


MAX_FILE_BYTES = _bounded_limit("MAX_FILE_BYTES", 2 * 1024 * 1024, 1024)
MAX_TOTAL_BYTES = _bounded_limit("MAX_TOTAL_BYTES", 24 * 1024 * 1024, 1024 * 1024)
MAX_ENTRIES = _bounded_limit("MAX_ENTRIES", 512, 16)


class ContractPolicyError(Exception):
    """安全策略拒绝（符号链接、越界路径、写入仓库内等，对应退出码 4）。"""


class ExportError(Exception):
    """可预期的导出或校验错误（源格式错误、消歧、校验失败等，对应退出码 3）。"""


class ConflictError(ExportError):
    """目标文件或 JSONL 分区已存在且未显式指定 --overwrite（对应退出码 3）。"""


# ---------------------------------------------------------------------------
# 路径安全、权限与编码基础工具
# ---------------------------------------------------------------------------

def now_ms() -> int:
    return int(datetime.now().timestamp() * 1000)


def _casefold_key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def safe_path(raw: str | Path) -> Path:
    expanded = Path(raw).expanduser()
    if ".." in expanded.parts:
        raise ContractPolicyError("路径包含上级目录跳转")
    result = expanded.absolute()
    if result.parts[:2] in {("/", "tmp"), ("/", "var")} and Path("/private").is_dir():
        return Path("/private").joinpath(*result.parts[1:])
    return result


def _overlaps(ancestor: Path, target: Path) -> bool:
    if len(ancestor.parts) > len(target.parts):
        return False
    return tuple(map(_casefold_key, ancestor.parts)) == tuple(
        map(_casefold_key, target.parts[: len(ancestor.parts)])
    )


def _detect_repo_root() -> Path | None:
    current = Path(__file__).resolve()
    for parent in current.parents:
        pyproject = parent / "pyproject.toml"
        if pyproject.is_file() and (parent / "src" / "wb2doubao").is_dir():
            try:
                content = pyproject.read_text(encoding="utf-8")
            except OSError:
                continue
            if 'name = "wb2doubao"' in content:
                return safe_path(parent)
    return None


def assert_no_symlink_chain(path: Path) -> None:
    """检查目标路径及其所有已存在父级分量均不是符号链接。"""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(st.st_mode):
            raise ContractPolicyError(f"拒绝访问符号链接路径：{current.name}")


def check_output_scope(source_root: Path, out_dir: Path) -> None:
    repo_root = _detect_repo_root()
    if _overlaps(source_root, out_dir) or _overlaps(out_dir, source_root):
        raise ContractPolicyError("导出目录与 WorkBuddy 源目录不得重叠")
    if repo_root is not None and (
        _overlaps(repo_root, out_dir) or _overlaps(out_dir, repo_root)
    ):
        raise ContractPolicyError("导出目录必须位于 wb2doubao 代码仓库之外")
    assert_no_symlink_chain(out_dir)


def ensure_private_dir(path: Path) -> None:
    assert_no_symlink_chain(path)
    if not path.exists():
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    if not path.is_dir() or path.is_symlink():
        raise ContractPolicyError("输出路径不是常规目录")


def read_regular_bytes(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    assert_no_symlink_chain(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ContractPolicyError(f"文件无法安全读取或为符号链接：{path.name}") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ContractPolicyError(f"非常规文件或含异常硬链接：{path.name}")
        if info.st_size > limit:
            raise ContractPolicyError(f"文件超过安全大小上限：{path.name}")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ContractPolicyError(f"文件超过安全大小上限：{path.name}")
        return data


def read_strict_utf8(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    raw = read_regular_bytes(path, limit=limit)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExportError(f"文件不是合法 UTF-8 编码：{path.name}") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    raw = read_regular_bytes(path, limit=MAX_TOTAL_BYTES)
    digest.update(raw)
    return digest.hexdigest()


def json_dumps_compact(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def parse_json_object(text: str, label: str) -> dict:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExportError(f"{label} 不是合法 JSON（第 {exc.lineno} 行）") from exc
    if not isinstance(value, dict):
        raise ExportError(f"{label} 顶层必须是 JSON 对象")
    return value


def write_private_atomic(target: Path, payload: bytes, validate_fn=None) -> None:
    ensure_private_dir(target.parent)
    if target.is_symlink():
        raise ContractPolicyError(f"拒绝覆盖符号链接：{target.name}")
    tmp_path = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    if tmp_path.exists() or tmp_path.is_symlink():
        tmp_path.unlink()
    try:
        fd = os.open(
            tmp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        if validate_fn is not None:
            validate_fn(tmp_path)
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists() or tmp_path.is_symlink():
            try:
                tmp_path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# JSONL 共享契约：无 BOM UTF-8、LF、单例/集合/分区冲突与回读校验原子替换
# ---------------------------------------------------------------------------

def parse_jsonl_package(path: Path) -> list[tuple[str, dict]]:
    """解析现有 JSONL 包，返回 [(raw_line, obj)]。文件不存在返回 []；任何损坏行报错。"""
    path = Path(path)
    if not path.is_symlink() and not path.exists():
        return []
    raw_bytes = read_regular_bytes(path, limit=MAX_TOTAL_BYTES)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ExportError(f"{path.name} 含有 UTF-8 BOM，契约要求无 BOM UTF-8")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExportError(f"{path.name} 不是合法 UTF-8 编码") from exc
    if text == "":
        return []
    if "\r" in text:
        raise ExportError(f"{path.name} 含有 CR 字符，JSONL 必须使用 LF 结尾")
    if not text.endswith("\n"):
        raise ExportError(f"{path.name} 最后一行缺少 LF 结尾")

    body = text[:-1]
    if body == "":
        raise ExportError(f"{path.name} 第 1 行为空")

    records: list[tuple[str, dict]] = []
    singleton_counts: dict[str, int] = {}
    for index, raw in enumerate(body.split("\n"), start=1):
        if raw == "":
            raise ExportError(f"{path.name} 第 {index} 行为空")
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ExportError(f"{path.name} 第 {index} 行不是合法 JSON") from exc
        if not isinstance(obj, dict):
            raise ExportError(f"{path.name} 第 {index} 行不是 JSON 对象")
        item_type = obj.get("item_type")
        if not isinstance(item_type, str) or not item_type:
            raise ExportError(f"{path.name} 第 {index} 行缺少非空字符串 item_type")
        if item_type in SINGLETON_ITEM_TYPES:
            singleton_counts[item_type] = singleton_counts.get(item_type, 0) + 1
            if singleton_counts[item_type] > 1:
                raise ExportError(
                    f"{path.name} 已损坏：单例类型 {item_type} 出现重复记录"
                )
        records.append((raw, obj))
    return records


def _memory_type(obj: dict) -> int | None:
    cfg = obj.get("memory_config")
    if isinstance(cfg, dict):
        value = cfg.get("type")
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    return None


def inspect_partition_action(
    path: Path,
    item_type: str,
    *,
    partition=None,
    overwrite: bool = False,
) -> str:
    """只读预判指定分区在目标 JSONL 上的写入动作：created / appended / replaced / conflict。"""
    records = parse_jsonl_package(path)
    if partition is None:
        matched = [i for i, (_, obj) in enumerate(records) if obj.get("item_type") == item_type]
    else:
        expected_value, getter = partition
        matched = [
            i
            for i, (_, obj) in enumerate(records)
            if obj.get("item_type") == item_type and getter(obj) == expected_value
        ]
    if matched:
        return "replaced" if overwrite else "conflict"
    return "created" if not records else "appended"


def upsert_partition(
    path: Path,
    item_type: str,
    new_records: list[dict],
    *,
    partition=None,
    singleton: bool = False,
    overwrite: bool = False,
) -> tuple[str, int]:
    """
    向 JSONL 包写入一个单例、集合或分区集合：
      - 若已存在同类型/同分区记录且未显式 overwrite，抛 ConflictError。
      - overwrite=True 时，在首条旧记录位置整体替换该集合/分区，其余原始行字节级不变。
    """
    if not new_records:
        raise ExportError(f"内部错误：{item_type} 待写入记录为空")
    if singleton and len(new_records) != 1:
        raise ExportError(f"内部错误：单例类型 {item_type} 只能写入 1 条记录")

    path = Path(path)
    records = parse_jsonl_package(path)

    if partition is None:
        expected_value = None

        def in_target(obj: dict) -> bool:
            return obj.get("item_type") == item_type
    else:
        expected_value, getter = partition

        def in_target(obj: dict) -> bool:
            return obj.get("item_type") == item_type and getter(obj) == expected_value

    match_indexes = [i for i, (_, obj) in enumerate(records) if in_target(obj)]
    if singleton and len(match_indexes) > 1:
        raise ExportError(f"{path.name} 中单例 {item_type} 已存在多条重复记录")

    if match_indexes and not overwrite:
        part_label = f"（分区={expected_value!r}）" if expected_value is not None else ""
        raise ConflictError(
            f"{path.name} 中已存在 {item_type}{part_label} 记录（{len(match_indexes)} 条）；"
            "确认用当前源数据整体替换请加 --overwrite"
        )

    new_lines = [json_dumps_compact(record) for record in new_records]
    for line in new_lines:
        if "\n" in line or "\r" in line:
            raise ExportError("内部错误：序列化后的 JSONL 行包含物理换行")
        parsed = json.loads(line)
        if parsed.get("item_type") != item_type or not in_target(parsed):
            raise ExportError(f"内部错误：新记录未落在目标分区 {item_type}")

    raw_lines = [raw for raw, _ in records]
    if match_indexes:
        old_set = set(match_indexes)
        rebuilt: list[str] = []
        inserted = False
        for idx, line in enumerate(raw_lines):
            if idx in old_set:
                if not inserted:
                    rebuilt.extend(new_lines)
                    inserted = True
            else:
                rebuilt.append(line)
        action = "replaced"
    else:
        rebuilt = raw_lines + new_lines
        action = "created" if not raw_lines else "appended"

    candidate_text = "\n".join(rebuilt) + "\n"
    candidate_bytes = candidate_text.encode("utf-8")
    old_other = [raw for raw, obj in records if not in_target(obj)]

    def _verify_tmp(tmp_path: Path) -> None:
        reread = parse_jsonl_package(tmp_path)
        if len(reread) != len(rebuilt):
            raise ExportError(f"临时包回读行数不一致：{path.name}")
        for raw, _ in reread:
            if "\n" in raw or "\r" in raw:
                raise ExportError(f"临时包存在物理换行：{path.name}")
        new_other = [raw for raw, obj in reread if not in_target(obj)]
        if old_other != new_other:
            raise ExportError(f"替换分区时意外改动了其他记录：{path.name}")
        new_target_objs = [obj for _, obj in reread if in_target(obj)]
        if new_target_objs != new_records:
            raise ExportError(f"临时包回读目标记录与源数据不一致：{path.name}")

    write_private_atomic(path, candidate_bytes, validate_fn=_verify_tmp)
    return action, len(new_records)


# ---------------------------------------------------------------------------
# WorkBuddy 源目录只读发现（严格限定非会话路径）
# ---------------------------------------------------------------------------

class WorkBuddyContractSource:
    """只读访问 ~/.workbuddy 下的非会话契约路径；绝不读取会话库或事件流。"""

    def __init__(self, root: str | Path):
        self.root = safe_path(root)
        assert_no_symlink_chain(self.root)

    @property
    def user_skills_dir(self) -> Path:
        return self.root / "skills"

    @property
    def connector_skills_dir(self) -> Path:
        return self.root / "connectors" / "skills"

    @property
    def memory_dir(self) -> Path:
        return self.root / "memory"

    @property
    def soul_path(self) -> Path:
        return self.root / "SOUL.md"

    @property
    def app_config_path(self) -> Path:
        return self.root / "app" / "app-config.json"

    @property
    def connectors_dir(self) -> Path:
        return self.root / "connectors"

    def _iter_dir_sorted(self, directory: Path) -> list[Path]:
        assert_no_symlink_chain(directory)
        if not directory.exists():
            return []
        if not directory.is_dir():
            raise ExportError(f"预期为目录但实际不是：{directory.name}")
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
        if len(entries) > MAX_ENTRIES:
            raise ContractPolicyError(f"目录条目数超过安全上限：{directory.name}")
        for entry in entries:
            if entry.is_symlink():
                raise ContractPolicyError(f"拒绝读取源目录中的符号链接：{entry.name}")
        return entries

    def discover_skills(self) -> list[dict]:
        """扫描用户技能与连接器技能，返回 [{name, path, kind}]。"""
        found: list[dict] = []
        for kind, directory in (
            ("user", self.user_skills_dir),
            ("connector", self.connector_skills_dir),
        ):
            entries = self._iter_dir_sorted(directory)
            seen_in_root: set[str] = set()
            for child in entries:
                if not child.is_dir():
                    continue
                skill_md = child / "SKILL.md"
                if skill_md.is_symlink():
                    raise ContractPolicyError(f"拒绝读取符号链接 SKILL.md：{child.name}")
                if skill_md.is_file():
                    folded = _casefold_key(child.name)
                    if folded in seen_in_root:
                        raise ExportError(f"同一技能根目录下存在大小写或 Unicode 重名：{child.name}")
                    seen_in_root.add(folded)
                    found.append({"name": child.name, "path": child, "kind": kind})
        return found

    def duplicate_skill_names(self) -> list[str]:
        grouped: dict[str, list[dict]] = {}
        for item in self.discover_skills():
            grouped.setdefault(_casefold_key(item["name"]), []).append(item)
        return sorted(
            items[0]["name"] for items in grouped.values() if len(items) > 1
        )

    def discover_experience_files(self) -> list[Path]:
        """仅选择 memory/ 下的直接常规文件，扩展名精确小写 .md，按文件名排序。"""
        entries = self._iter_dir_sorted(self.memory_dir)
        files = [
            item
            for item in entries
            if item.is_file() and item.name.endswith(".md")
        ]
        return sorted(files, key=lambda item: item.name)

    def discover_connector_skill_dirs(self) -> list[Path]:
        entries = self._iter_dir_sorted(self.connector_skills_dir)
        result: list[Path] = []
        for child in entries:
            if not (child.is_dir() and child.name.startswith("connector-")):
                continue
            if len(child.name) <= len("connector-"):
                continue
            skill_md = child / "SKILL.md"
            if skill_md.is_symlink():
                raise ContractPolicyError(f"拒绝读取符号链接 SKILL.md：{child.name}")
            if skill_md.is_file():
                result.append(child)
        return result

    def guid_mcp_configs(self) -> list[tuple[str, Path, dict]]:
        entries = self._iter_dir_sorted(self.connectors_dir)
        configs: list[tuple[str, Path, dict]] = []
        for child in entries:
            if not (child.is_dir() and UUID_RE.match(child.name)):
                continue
            mcp_path = child / "mcp.json"
            if mcp_path.is_symlink():
                raise ContractPolicyError(f"拒绝读取符号链接 mcp.json：{child.name}")
            if not mcp_path.exists():
                continue
            data = parse_json_object(read_strict_utf8(mcp_path), f"{child.name}/mcp.json")
            servers = data.get("mcpServers")
            if not isinstance(servers, dict):
                raise ExportError(f"{child.name}/mcp.json 的 mcpServers 必须是对象")
            configs.append((child.name, mcp_path, servers))
        return configs

    def default_mcp_config(self) -> dict | None:
        default_dir = self.connectors_dir / "default"
        assert_no_symlink_chain(default_dir)
        path = default_dir / "mcp.json"
        if path.is_symlink():
            raise ContractPolicyError("拒绝读取符号链接 default/mcp.json")
        if not path.exists():
            return None
        data = parse_json_object(read_strict_utf8(path), "default/mcp.json")
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            raise ExportError("default/mcp.json 的 mcpServers 必须是对象")
        return servers


# ---------------------------------------------------------------------------
# 各资产转换与打包构建器
# ---------------------------------------------------------------------------

def build_memory_records(
    source: WorkBuddyContractSource,
    partition: str = "all",
) -> tuple[list[dict], list[dict]]:
    if partition not in MEMORY_PARTITIONS:
        raise ExportError(f"未知记忆分区：{partition}")
    records: list[dict] = []
    skipped: list[dict] = []
    base_ms = now_ms()
    offset = 0

    if partition in ("all", "experience"):
        exp_files = source.discover_experience_files()
        if not exp_files:
            skipped.append(
                {"asset": "memory_experience", "reason": "memory/ 下没有 .md 经验文件"}
            )
        for path in exp_files:
            content = read_strict_utf8(path)
            if content == "":
                skipped.append(
                    {
                        "asset": "memory_experience",
                        "name": path.name,
                        "reason": "文件内容为空，已跳过",
                    }
                )
                continue
            records.append(
                {
                    "item_type": "memory",
                    "memory_config": {
                        "unique_id": str(base_ms + offset),
                        "type": 2,
                        "experience": {
                            "name": "workbuddy",
                            "description": "",
                            "content": content,
                        },
                    },
                }
            )
            offset += 1

    if partition in ("all", "preference"):
        soul = source.soul_path
        assert_no_symlink_chain(soul)
        if soul.exists():
            content = read_strict_utf8(soul)
            if content != "":
                records.append(
                    {
                        "item_type": "memory",
                        "memory_config": {
                            "unique_id": str(base_ms + offset),
                            "type": 1,
                            "preference": {"content": content},
                        },
                    }
                )
            else:
                skipped.append(
                    {"asset": "memory_preference", "reason": "SOUL.md 为空，已跳过"}
                )
        else:
            skipped.append(
                {"asset": "memory_preference", "reason": "不存在 SOUL.md 用户偏好文件"}
            )

    return records, skipped


def build_handbook_record(
    source: WorkBuddyContractSource,
) -> tuple[dict | None, dict | None]:
    path = source.app_config_path
    assert_no_symlink_chain(path)
    if not path.exists():
        return None, {"asset": "handbook", "reason": "不存在 app/app-config.json"}
    cfg = parse_json_object(read_strict_utf8(path), "app-config.json")
    if "personalization" not in cfg or cfg["personalization"] is None:
        return None, {"asset": "handbook", "reason": "personalization.customPrompt 缺失"}
    personalization = cfg["personalization"]
    if not isinstance(personalization, dict):
        raise ExportError("app-config.json 的 personalization 必须是对象")
    if "customPrompt" not in personalization or personalization["customPrompt"] is None:
        return None, {"asset": "handbook", "reason": "personalization.customPrompt 缺失"}
    custom_prompt = personalization["customPrompt"]
    if not isinstance(custom_prompt, str):
        raise ExportError("personalization.customPrompt 必须是字符串")
    if custom_prompt == "":
        return None, {"asset": "handbook", "reason": "customPrompt 为空字符串，已跳过"}
    return {
        "item_type": "agents_md",
        "agents_md_config": {"content": custom_prompt},
    }, None


def build_mcp_records(
    source: WorkBuddyContractSource,
    selected_names: list[str] | None = None,
) -> tuple[list[dict], list[dict], list[str]]:
    """
    仅导出契约支持的 streamable HTTP MCP。
    解析优先级：唯一命中 GUID 目录 mcp.json > default/mcp.json。
    多 GUID 命中报歧义；缺少 url（如 stdio）时整个 MCP 集合报错，不产出半成品。
    """
    connector_dirs = source.discover_connector_skill_dirs()
    if selected_names:
        wanted: list[str] = []
        for item in selected_names:
            if item not in wanted:
                wanted.append(item)
        matched: list[Path] = []
        missing: list[str] = []
        for name in wanted:
            found_dirs = [
                d
                for d in connector_dirs
                if d.name == name or d.name[len("connector-") :] == name
            ]
            if not found_dirs:
                missing.append(name)
            else:
                for directory in found_dirs:
                    if directory not in matched:
                        matched.append(directory)
        if missing:
            raise ExportError("未找到指定的连接器技能：%s" % ", ".join(missing))
        connector_dirs = sorted(matched, key=lambda d: d.name)

    if not connector_dirs:
        return (
            [],
            [{"asset": "mcp", "reason": "connectors/skills 下没有 connector-* 技能"}],
            [],
        )

    guid_configs = source.guid_mcp_configs()
    default_servers: dict | None = None
    default_loaded = False
    records: list[dict] = []
    names: list[str] = []

    for skill_dir in connector_dirs:
        suffix = skill_dir.name[len("connector-") :]
        server_key = "connector:" + suffix
        output_name = server_key[len("connector:") :]

        hits = [
            (guid, mcp_path, servers[server_key])
            for guid, mcp_path, servers in guid_configs
            if server_key in servers
        ]
        if len(hits) > 1:
            guids = ", ".join(guid for guid, _, _ in hits)
            raise ExportError(
                f"MCP 键 {server_key} 在多个 GUID 配置中出现，无法自动消歧：{guids}"
            )
        if len(hits) == 1:
            entry = hits[0][2]
        else:
            if not default_loaded:
                default_servers = source.default_mcp_config()
                default_loaded = True
            if default_servers is None or server_key not in default_servers:
                raise ExportError(
                    f"MCP 键 {server_key} 既不在 GUID 配置也不在 default/mcp.json 中"
                )
            entry = default_servers[server_key]

        if not isinstance(entry, dict):
            raise ExportError(f"MCP 条目 {output_name} 必须是 JSON 对象")
        url = entry.get("url")
        if not isinstance(url, str) or not url:
            kind = (
                "stdio/本地命令"
                if ("command" in entry or "args" in entry)
                else "缺少有效 url"
            )
            raise ExportError(
                f"MCP 服务 {output_name} 不是可导出的 HTTP 类型（{kind}）；"
                "豆包契约仅支持 streamable HTTP url，已停止 MCP 集合导出"
            )

        records.append(
            {
                "item_type": "mcp",
                "mcp_config": {
                    "unique_id": output_name,
                    "name": output_name,
                    "transport_type": 2,
                    "streamable_http": {"url": url},
                },
            }
        )
        names.append(output_name)

    return records, [], names


def select_skill_dirs(
    source: WorkBuddyContractSource,
    selected_names: list[str] | None = None,
    skill_root: str | None = None,
) -> list[dict]:
    skills = source.discover_skills()
    by_folded: dict[str, list[dict]] = {}
    for item in skills:
        by_folded.setdefault(_casefold_key(item["name"]), []).append(item)

    if selected_names:
        wanted: list[str] = []
        for name in selected_names:
            if name not in wanted:
                wanted.append(name)
        chosen: list[dict] = []
        missing: list[str] = []
        seen_keys: set[str] = set()
        for name in wanted:
            exact = [item for item in skills if item["name"] == name]
            if not exact:
                missing.append(name)
                continue
            folded = _casefold_key(name)
            group = by_folded.get(folded, exact)
            if folded in seen_keys:
                continue
            seen_keys.add(folded)
            chosen.extend(_resolve_duplicate_skill(name, group, skill_root))
        if missing:
            raise ExportError("未找到指定技能：%s" % ", ".join(missing))
        return chosen

    chosen = []
    for _, group in sorted(by_folded.items(), key=lambda pair: pair[0]):
        chosen.extend(_resolve_duplicate_skill(group[0]["name"], group, skill_root))
    return sorted(chosen, key=lambda item: _casefold_key(item["name"]))


def _resolve_duplicate_skill(
    name: str,
    candidates: list[dict],
    skill_root: str | None,
) -> list[dict]:
    if len(candidates) == 1:
        return candidates
    kinds = sorted({item["kind"] for item in candidates})
    if skill_root in ("user", "connector"):
        picked = [item for item in candidates if item["kind"] == skill_root]
        if len(picked) == 1:
            return picked
    raise ExportError(
        f"技能 {name} 在多个来源根目录重名（{'/'.join(kinds)}）；"
        "请用 --skill-root user 或 --skill-root connector 指定来源"
    )


def _collect_skill_files(skill_item: dict, remaining_budget: int) -> tuple[list[tuple[Path, str, bytes]], int]:
    """收集单个技能目录下的所有常规文件（拒绝符号链接，排除 .DS_Store 与 __MACOSX）。"""
    base: Path = skill_item["path"]
    root_name: str = skill_item["name"]
    collected: list[tuple[Path, str, bytes]] = []
    entry_count = 0

    pending = [base]
    while pending:
        current = pending.pop(0)
        assert_no_symlink_chain(current)
        children = sorted(current.iterdir(), key=lambda p: p.name)
        for child in children:
            rel_parts = child.relative_to(base).parts
            if any(part == "__MACOSX" for part in rel_parts):
                continue
            if child.name == ".DS_Store":
                continue
            if child.is_symlink():
                raise ContractPolicyError(
                    f"技能 {root_name} 内含符号链接，已拒绝打包：{child.name}"
                )
            entry_count += 1
            if entry_count > MAX_ENTRIES:
                raise ContractPolicyError(f"技能 {root_name} 文件条目数超过安全上限")
            if child.is_dir():
                pending.append(child)
            elif child.is_file():
                data = read_regular_bytes(child, limit=min(MAX_FILE_BYTES, remaining_budget))
                remaining_budget -= len(data)
                if remaining_budget < 0:
                    raise ContractPolicyError("选中技能累计文件大小超过安全上限")
                arcname = PurePosixPath(root_name).joinpath(*rel_parts).as_posix()
                collected.append((child, arcname, data))
            else:
                raise ContractPolicyError(f"技能 {root_name} 含非常规文件：{child.name}")

    collected.sort(key=lambda row: row[1])
    return collected, remaining_budget


def build_skill_zip(
    chosen_skills: list[dict],
    zip_path: Path,
    *,
    overwrite: bool = False,
) -> dict | None:
    zip_path = Path(zip_path)
    if zip_path.is_symlink():
        raise ContractPolicyError(f"拒绝覆盖符号链接：{zip_path.name}")
    if zip_path.exists() and not overwrite:
        raise ConflictError(f"{zip_path.name} 已存在；确认替换请加 --overwrite")
    if not chosen_skills:
        return None

    remaining = MAX_TOTAL_BYTES
    all_entries: list[tuple[str, bytes]] = []
    for item in chosen_skills:
        files, remaining = _collect_skill_files(item, remaining)
        for _, arcname, payload in files:
            all_entries.append((arcname, payload))

    ensure_private_dir(zip_path.parent)
    tmp_path = zip_path.with_name(f".{zip_path.name}.tmp.{os.getpid()}")
    if tmp_path.exists() or tmp_path.is_symlink():
        tmp_path.unlink()
    try:
        fd = os.open(
            tmp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "wb") as raw_stream:
            with zipfile.ZipFile(raw_stream, "w", zipfile.ZIP_DEFLATED) as zf:
                for arcname, payload in all_entries:
                    info = zipfile.ZipInfo(arcname)
                    info.create_system = 3
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(info, payload)

        problems = validate_skill_zip_file(
            tmp_path, expected_skills=[item["name"] for item in chosen_skills]
        )
        if problems:
            raise ExportError("；".join(problems))
        os.replace(tmp_path, zip_path)
    finally:
        if tmp_path.exists() or tmp_path.is_symlink():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return {
        "archive": zip_path.name,
        "count": len(chosen_skills),
        "names": [item["name"] for item in chosen_skills],
        "sources": [{"name": item["name"], "kind": item["kind"]} for item in chosen_skills],
        "sha256": sha256_file(zip_path),
    }


def validate_skill_zip_file(
    zip_path: Path,
    expected_skills: list[str] | None = None,
) -> list[str]:
    problems: list[str] = []
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                problems.append(f"ZIP 损坏条目：{bad}")
            names = zf.namelist()
            if not names:
                problems.append("ZIP 归档为空")
                return problems
            top_dirs: set[str] = set()
            skill_markers: set[str] = set()
            for member in names:
                if member.startswith("/") or "\\" in member:
                    problems.append(f"ZIP 包含非法绝对路径或反斜杠：{member}")
                    continue
                posix = PurePosixPath(member)
                parts = posix.parts
                if not parts or any(part in {".", "..", "__MACOSX", ".DS_Store"} for part in parts):
                    problems.append(f"ZIP 包含禁止的条目：{member}")
                    continue
                if len(parts) == 1 and not member.endswith("/"):
                    problems.append(f"ZIP 根目录存在未归属技能目录的孤立文件：{member}")
                    continue
                top_dirs.add(parts[0])
                if len(parts) == 2 and parts[1] == "SKILL.md" and not member.endswith("/"):
                    skill_markers.add(parts[0])
            missing_top = sorted(top_dirs - skill_markers)
            for folder in missing_top:
                problems.append(f"ZIP 顶层目录 {folder} 缺少顶层 SKILL.md（禁止多套外层父目录）")
            if not skill_markers:
                problems.append("ZIP 中未找到任何顶层 <技能名>/SKILL.md")
            if expected_skills is not None:
                for expected in expected_skills:
                    if expected not in skill_markers:
                        problems.append(f"ZIP 缺少预期技能顶层 {expected}/SKILL.md")
    except zipfile.BadZipFile:
        problems.append("ZIP 文件格式无效，无法打开")
    return problems


# ---------------------------------------------------------------------------
# 四个子动作：discover / export / validate / guide
# ---------------------------------------------------------------------------

def _handbook_status(source: WorkBuddyContractSource) -> dict:
    path = source.app_config_path
    assert_no_symlink_chain(path)
    if not path.exists():
        return {"status": "missing", "reason": "app/app-config.json 不存在"}
    try:
        cfg = parse_json_object(read_strict_utf8(path), "app-config.json")
    except ExportError as exc:
        return {"status": "invalid", "reason": str(exc)}
    if "personalization" not in cfg or cfg["personalization"] is None:
        return {"status": "missing", "reason": "personalization.customPrompt 缺失"}
    pers = cfg["personalization"]
    if not isinstance(pers, dict):
        return {"status": "invalid", "reason": "personalization 不是 JSON 对象"}
    if "customPrompt" not in pers or pers["customPrompt"] is None:
        return {"status": "missing", "reason": "personalization.customPrompt 缺失"}
    cp = pers["customPrompt"]
    if not isinstance(cp, str):
        return {"status": "invalid", "reason": "personalization.customPrompt 不是字符串"}
    if cp == "":
        return {"status": "empty", "reason": "customPrompt 为空字符串"}
    return {"status": "present", "chars": len(cp)}


def discover_assets(source_dir: str | Path) -> dict:
    source = WorkBuddyContractSource(source_dir)
    root_exists = source.root.is_dir()
    skills = source.discover_skills() if root_exists else []
    duplicates = source.duplicate_skill_names() if root_exists else []
    exp_files = source.discover_experience_files() if root_exists else []
    soul_exists = False
    if root_exists:
        assert_no_symlink_chain(source.soul_path)
        soul_exists = source.soul_path.is_file()
    connector_skills = [d.name for d in source.discover_connector_skill_dirs()] if root_exists else []
    guid_count = 0
    guid_error = None
    if root_exists:
        try:
            guid_count = len(source.guid_mcp_configs())
        except ExportError as exc:
            guid_error = str(exc)
    default_mcp_exists = False
    if root_exists:
        default_mcp = source.connectors_dir / "default" / "mcp.json"
        assert_no_symlink_chain(default_mcp)
        default_mcp_exists = default_mcp.is_file()

    result = {
        "stage": "doubao_contract_discover",
        "source_product": SOURCE_PRODUCT,
        "root": str(source.root),
        "root_exists": root_exists,
        "skills": [{"name": item["name"], "kind": item["kind"]} for item in skills],
        "duplicate_skill_names": duplicates,
        "memory_experience_count": len(exp_files),
        "preference_soul_exists": soul_exists,
        "handbook": _handbook_status(source) if root_exists else {"status": "missing"},
        "mcp_connector_skills": connector_skills,
        "guid_mcp_config_count": guid_count,
        "default_mcp_exists": default_mcp_exists,
    }
    if guid_error:
        result["guid_mcp_error"] = guid_error
    return result


def parse_only_assets(only_raw: str | None) -> tuple[str, ...]:
    if not only_raw:
        return SUPPORTED_ASSETS
    parts = [piece.strip() for piece in only_raw.split(",") if piece.strip()]
    if not parts:
        raise ValueError("--only 不能为空")
    unknown = sorted(set(parts) - set(SUPPORTED_ASSETS))
    if unknown:
        raise ValueError("未知资产类型：%s（仅支持 %s）" % (", ".join(unknown), ",".join(SUPPORTED_ASSETS)))
    ordered: list[str] = []
    for item in SUPPORTED_ASSETS:
        if item in parts:
            ordered.append(item)
    return tuple(ordered)


def preview_export_plan(
    source: WorkBuddyContractSource,
    out_dir: Path,
    *,
    only: tuple[str, ...],
    memory_partition: str = "all",
    select_skill: list[str] | None = None,
    select_mcp: list[str] | None = None,
    skill_root: str | None = None,
    overwrite: bool = False,
) -> dict:
    """只读评估导出计划，不创建目录或写入任何文件。"""
    jsonl_path = out_dir / IMPORT_JSONL_NAME
    zip_path = out_dir / SKILL_ZIP_NAME
    planned: dict = {
        "stage": "doubao_contract_preview",
        "source_product": SOURCE_PRODUCT,
        "out_dir": str(out_dir),
        "only": list(only),
        "overwrite": overwrite,
        "planned_actions": {},
        "skills": [],
        "mcp_names": [],
        "skipped": [],
        "errors": [],
    }

    if "skill" in only:
        try:
            chosen = select_skill_dirs(source, select_skill, skill_root)
            if chosen:
                planned["skills"] = [
                    {"name": item["name"], "kind": item["kind"]} for item in chosen
                ]
                if zip_path.exists():
                    planned["planned_actions"]["skill_zip"] = (
                        "replaced" if overwrite else "conflict"
                    )
                else:
                    planned["planned_actions"]["skill_zip"] = "created"
            else:
                planned["skipped"].append(
                    {"asset": "skill", "reason": "没有符合条件的技能目录"}
                )
        except ExportError as exc:
            planned["errors"].append({"asset": "skill", "reason": str(exc)})

    if "memory" in only:
        try:
            records, skipped = build_memory_records(source, partition=memory_partition)
            planned["skipped"].extend(skipped)
            exp = [r for r in records if r["memory_config"]["type"] == 2]
            pref = [r for r in records if r["memory_config"]["type"] == 1]
            if exp:
                planned["planned_actions"]["memory_experience"] = {
                    "count": len(exp),
                    "action": inspect_partition_action(
                        jsonl_path, "memory", partition=(2, _memory_type), overwrite=overwrite
                    ),
                }
            if pref:
                planned["planned_actions"]["memory_preference"] = {
                    "count": len(pref),
                    "action": inspect_partition_action(
                        jsonl_path, "memory", partition=(1, _memory_type), overwrite=overwrite
                    ),
                }
        except ExportError as exc:
            planned["errors"].append({"asset": "memory", "reason": str(exc)})

    if "handbook" in only:
        try:
            record, skipped = build_handbook_record(source)
            if skipped:
                planned["skipped"].append(skipped)
            if record:
                planned["planned_actions"]["agents_md"] = {
                    "count": 1,
                    "action": inspect_partition_action(
                        jsonl_path, "agents_md", overwrite=overwrite
                    ),
                }
        except ExportError as exc:
            planned["errors"].append({"asset": "handbook", "reason": str(exc)})

    if "mcp" in only:
        try:
            records, skipped, names = build_mcp_records(source, select_mcp)
            planned["skipped"].extend(skipped)
            if records:
                planned["mcp_names"] = names
                planned["planned_actions"]["mcp"] = {
                    "count": len(records),
                    "action": inspect_partition_action(
                        jsonl_path, "mcp", overwrite=overwrite
                    ),
                }
        except ExportError as exc:
            planned["errors"].append({"asset": "mcp", "reason": str(exc)})

    return planned


def export_assets(
    source_dir: str | Path,
    *,
    out: str | Path | None = None,
    only: tuple[str, ...] = SUPPORTED_ASSETS,
    memory_partition: str = "all",
    select_skill: list[str] | None = None,
    select_mcp: list[str] | None = None,
    skill_root: str | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
    yes: bool = False,
    interactive: bool = False,
) -> tuple[int, dict]:
    source = WorkBuddyContractSource(source_dir)
    if not source.root.is_dir():
        raise ExportError(f"WorkBuddy 根目录不存在：{source.root}")

    if out:
        out_dir = safe_path(out)
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = safe_path(Path.home() / "Downloads" / f"wb2doubao-export-{stamp}")
    check_output_scope(source.root, out_dir)

    if dry_run:
        plan = preview_export_plan(
            source,
            out_dir,
            only=only,
            memory_partition=memory_partition,
            select_skill=select_skill,
            select_mcp=select_mcp,
            skill_root=skill_root,
            overwrite=overwrite,
        )
        has_conflict = any(
            (v == "conflict" if isinstance(v, str) else v.get("action") == "conflict")
            for v in plan["planned_actions"].values()
        )
        code = 3 if (plan["errors"] or has_conflict or not plan["planned_actions"]) else 0
        return code, plan

    if interactive and not yes:
        plan = preview_export_plan(
            source,
            out_dir,
            only=only,
            memory_partition=memory_partition,
            select_skill=select_skill,
            select_mcp=select_mcp,
            skill_root=skill_root,
            overwrite=overwrite,
        )
        print(format_human(plan), file=sys.stderr)
        prompt_msg = (
            "警告：已启用 --overwrite，将整体替换同分区旧记录。输入 yes 确认导出 › "
            if overwrite
            else "确认将上述所选非会话资产导出到本地目录？输入 yes 继续 › "
        )
        print(prompt_msg, end="", file=sys.stderr, flush=True)
        try:
            answer = input().strip()
        except EOFError:
            answer = ""
        if answer != "yes":
            return 3, {
                "stage": "confirmation_required",
                "out_dir": str(out_dir),
                "message": "导出未确认，未写入任何文件",
            }

    ensure_private_dir(out_dir)
    jsonl_path = out_dir / IMPORT_JSONL_NAME
    zip_path = out_dir / SKILL_ZIP_NAME

    report: dict = {
        "stage": "doubao_contract_export",
        "tool": TOOL_NAME,
        "version": TOOL_VERSION,
        "source_product": SOURCE_PRODUCT,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "out_dir": str(out_dir),
        "files": [],
        "skills": None,
        "records": {},
        "actions": {},
        "skipped": [],
        "errors": [],
    }
    exit_code = 0

    # 1. 技能合集 ZIP（本地阶段不写入 skill JSONL 记录，绝不伪造 zip_url）
    if "skill" in only:
        try:
            chosen = select_skill_dirs(
                source,
                selected_names=select_skill or None,
                skill_root=skill_root,
            )
            if chosen:
                had_zip = zip_path.exists()
                zip_info = build_skill_zip(chosen, zip_path, overwrite=overwrite)
                assert zip_info is not None
                report["skills"] = zip_info
                report["actions"]["skill_zip"] = "replaced" if had_zip else "created"
                report["files"].append(
                    {"name": zip_info["archive"], "sha256": zip_info["sha256"]}
                )
            else:
                report["skipped"].append(
                    {"asset": "skill", "reason": "没有符合条件的技能目录"}
                )
        except ExportError as exc:
            report["errors"].append({"asset": "skill", "reason": str(exc)})
            exit_code = 3

    # 2. 记忆（type=2 经验 与 type=1 偏好，独立分区替换）
    if "memory" in only:
        try:
            records, skipped = build_memory_records(source, partition=memory_partition)
            report["skipped"].extend(skipped)
            exp = [r for r in records if r["memory_config"]["type"] == 2]
            pref = [r for r in records if r["memory_config"]["type"] == 1]
            if exp:
                try:
                    action, count = upsert_partition(
                        jsonl_path,
                        "memory",
                        exp,
                        partition=(2, _memory_type),
                        overwrite=overwrite,
                    )
                    report["records"]["memory_experience"] = count
                    report["actions"]["memory_experience"] = action
                except ExportError as exc:
                    report["errors"].append({"asset": "memory_experience", "reason": str(exc)})
                    exit_code = 3
            if pref:
                try:
                    action, count = upsert_partition(
                        jsonl_path,
                        "memory",
                        pref,
                        partition=(1, _memory_type),
                        overwrite=overwrite,
                    )
                    report["records"]["memory_preference"] = count
                    report["actions"]["memory_preference"] = action
                except ExportError as exc:
                    report["errors"].append({"asset": "memory_preference", "reason": str(exc)})
                    exit_code = 3
        except ExportError as exc:
            report["errors"].append({"asset": "memory", "reason": str(exc)})
            exit_code = 3

    # 3. 自定义指令（agents_md 单例）
    if "handbook" in only:
        try:
            record, skipped_item = build_handbook_record(source)
            if skipped_item:
                report["skipped"].append(skipped_item)
            if record:
                action, count = upsert_partition(
                    jsonl_path,
                    "agents_md",
                    [record],
                    singleton=True,
                    overwrite=overwrite,
                )
                report["records"]["agents_md"] = count
                report["actions"]["agents_md"] = action
        except ExportError as exc:
            report["errors"].append({"asset": "handbook", "reason": str(exc)})
            exit_code = 3

    # 4. 连接器 MCP（整体集合，仅 streamable HTTP）
    if "mcp" in only:
        try:
            records, skipped, names = build_mcp_records(
                source, selected_names=select_mcp or None
            )
            report["skipped"].extend(skipped)
            if records:
                action, count = upsert_partition(
                    jsonl_path,
                    "mcp",
                    records,
                    overwrite=overwrite,
                )
                report["records"]["mcp"] = count
                report["mcp_names"] = names
                report["actions"]["mcp"] = action
        except ExportError as exc:
            report["errors"].append({"asset": "mcp", "reason": str(exc)})
            exit_code = 3

    # 汇总实际存在于目标目录且通过解析的产物（如果是冲突未改动的既有文件，也记录当前快照哈希）
    if zip_path.exists() and not any(f["name"] == SKILL_ZIP_NAME for f in report["files"]):
        report["files"].append({"name": SKILL_ZIP_NAME, "sha256": sha256_file(zip_path)})
    if jsonl_path.exists():
        try:
            parsed_lines = parse_jsonl_package(jsonl_path)
            report["files"].append(
                {
                    "name": IMPORT_JSONL_NAME,
                    "sha256": sha256_file(jsonl_path),
                    "lines": len(parsed_lines),
                }
            )
        except ExportError as exc:
            report["errors"].append({"asset": "jsonl", "reason": str(exc)})
            exit_code = 3

    if not report["files"] and exit_code == 0:
        report["errors"].append(
            {"asset": "all", "reason": "没有可导出的非空资产，未生成迁移包"}
        )
        exit_code = 3

    report_path = out_dir / REPORT_NAME
    write_private_atomic(
        report_path, (json_dumps_compact(report) + "\n").encode("utf-8")
    )
    return exit_code, report


def validate_package(directory_raw: str | Path) -> tuple[int, dict]:
    directory = safe_path(directory_raw)
    assert_no_symlink_chain(directory)
    if not directory.is_dir():
        return 3, {
            "stage": "doubao_contract_validate",
            "ok": False,
            "dir": str(directory),
            "summary": {},
            "problems": [f"导出目录不存在：{directory}"],
        }

    jsonl_path = directory / IMPORT_JSONL_NAME
    zip_path = directory / SKILL_ZIP_NAME
    report_path = directory / REPORT_NAME
    problems: list[str] = []
    summary: dict = {}

    if not jsonl_path.exists() and not zip_path.exists():
        problems.append(
            f"目录中未找到 {IMPORT_JSONL_NAME} 或 {SKILL_ZIP_NAME}，不是有效的导出目录"
        )

    if jsonl_path.exists():
        try:
            records = parse_jsonl_package(jsonl_path)
        except (ExportError, ContractPolicyError) as exc:
            problems.append(f"JSONL 校验失败：{exc}")
            records = []

        if records or not problems:
            type_counts: dict[str, int] = {}
            agents_count = 0
            skill_count = 0
            memory_parts = {1: 0, 2: 0}
            mcp_names: set[str] = set()
            memory_ids: set[str] = set()

            for index, (_, obj) in enumerate(records, start=1):
                item_type = obj["item_type"]
                type_counts[item_type] = type_counts.get(item_type, 0) + 1
                if item_type == "agents_md":
                    agents_count += 1
                    cfg = obj.get("agents_md_config")
                    if (
                        not isinstance(cfg, dict)
                        or set(cfg.keys()) != {"content"}
                        or not isinstance(cfg.get("content"), str)
                        or cfg["content"] == ""
                    ):
                        problems.append(f"第 {index} 行 agents_md_config 结构非法")
                elif item_type == "memory":
                    cfg = obj.get("memory_config")
                    if not isinstance(cfg, dict):
                        problems.append(f"第 {index} 行缺少 memory_config 对象")
                        continue
                    uid = cfg.get("unique_id")
                    if not isinstance(uid, str) or not uid.isdigit():
                        problems.append(f"第 {index} 行 memory_config.unique_id 须为毫秒时间戳数字字符串")
                    elif uid in memory_ids:
                        problems.append(f"第 {index} 行 memory_config.unique_id 重复")
                    else:
                        memory_ids.add(uid)
                    mtype = cfg.get("type")
                    if mtype == 1 and not isinstance(mtype, bool):
                        pref = cfg.get("preference")
                        if (
                            set(cfg.keys()) != {"unique_id", "type", "preference"}
                            or not isinstance(pref, dict)
                            or set(pref.keys()) != {"content"}
                            or not isinstance(pref.get("content"), str)
                            or pref["content"] == ""
                        ):
                            problems.append(f"第 {index} 行偏好记忆 preference 结构非法")
                        memory_parts[1] += 1
                    elif mtype == 2 and not isinstance(mtype, bool):
                        exp = cfg.get("experience")
                        if (
                            set(cfg.keys()) != {"unique_id", "type", "experience"}
                            or not isinstance(exp, dict)
                            or set(exp.keys()) != {"name", "description", "content"}
                            or exp.get("name") != "workbuddy"
                            or not isinstance(exp.get("description"), str)
                            or not isinstance(exp.get("content"), str)
                            or exp["content"] == ""
                        ):
                            problems.append(f"第 {index} 行经验记忆 experience 结构非法")
                        memory_parts[2] += 1
                    else:
                        problems.append(f"第 {index} 行 memory_config.type 必须是整数 1 或 2")
                elif item_type == "mcp":
                    cfg = obj.get("mcp_config")
                    if not isinstance(cfg, dict):
                        problems.append(f"第 {index} 行缺少 mcp_config 对象")
                        continue
                    name = cfg.get("name")
                    http_cfg = cfg.get("streamable_http")
                    if (
                        set(cfg.keys()) != {"unique_id", "name", "transport_type", "streamable_http"}
                        or not isinstance(name, str)
                        or not name
                        or cfg.get("unique_id") != name
                        or cfg.get("transport_type") != 2
                        or not isinstance(http_cfg, dict)
                        or set(http_cfg.keys()) != {"url"}
                        or not isinstance(http_cfg.get("url"), str)
                        or not http_cfg["url"]
                    ):
                        problems.append(f"第 {index} 行 mcp_config 结构非法或包含未授权额外字段")
                    if isinstance(name, str) and name:
                        if name in mcp_names:
                            problems.append(f"第 {index} 行 MCP 名称重复：{name}")
                        mcp_names.add(name)
                elif item_type == "skill":
                    skill_count += 1
                    cfg = obj.get("skill_config")
                    if (
                        not isinstance(cfg, dict)
                        or set(cfg.keys()) != {"unique_id", "zip_url"}
                        or not isinstance(cfg.get("unique_id"), str)
                        or not cfg["unique_id"]
                        or not isinstance(cfg.get("zip_url"), str)
                        or not cfg["zip_url"].strip()
                    ):
                        problems.append(
                            f"第 {index} 行 skill 记录缺少有效 zip_url（须来自豆包客户端云上传，禁止空占位）"
                        )
                elif item_type == "project":
                    pass
                else:
                    problems.append(f"第 {index} 行存在未知 item_type：{item_type}")

            if agents_count > 1:
                problems.append(f"agents_md 是单例，却出现 {agents_count} 条")
            if skill_count > 1:
                problems.append(f"skill 是单例，却出现 {skill_count} 条")
            summary["jsonl_lines"] = len(records)
            summary["item_counts"] = type_counts
            summary["memory_partitions"] = memory_parts

    if zip_path.exists():
        try:
            assert_no_symlink_chain(zip_path)
            zip_problems = validate_skill_zip_file(zip_path)
            problems.extend(zip_problems)
            with zipfile.ZipFile(zip_path, "r") as zf:
                top_skills = sorted(
                    {
                        PurePosixPath(member).parts[0]
                        for member in zf.namelist()
                        if len(PurePosixPath(member).parts) == 2
                        and PurePosixPath(member).parts[1] == "SKILL.md"
                    }
                )
                summary["zip_skills"] = top_skills
        except (ContractPolicyError, zipfile.BadZipFile) as exc:
            problems.append(f"ZIP 校验失败：{exc}")

    if report_path.exists():
        try:
            rep = parse_json_object(read_strict_utf8(report_path), REPORT_NAME)
            for file_entry in rep.get("files", []):
                if not isinstance(file_entry, dict):
                    continue
                fname = file_entry.get("name")
                expected_sha = file_entry.get("sha256")
                if fname in {IMPORT_JSONL_NAME, SKILL_ZIP_NAME} and isinstance(expected_sha, str):
                    target = directory / fname
                    if not target.exists():
                        problems.append(f"报告记录的产物缺失：{fname}")
                    elif sha256_file(target) != expected_sha:
                        problems.append(f"产物哈希与 export-report.json 不一致：{fname}")
        except (ExportError, ContractPolicyError) as exc:
            problems.append(f"报告文件校验失败：{exc}")

    result = {
        "stage": "doubao_contract_validate",
        "ok": not problems,
        "dir": str(directory),
        "summary": summary,
        "problems": problems,
    }
    return (0 if not problems else 3), result


GUIDE_TEXT = """\
后续导入指引（WorkBuddy -> 豆包工作，非会话资产契约包）
======================================================

重要说明：本地导出成功 ≠ 已导入豆包工作。本工具仅在本地生成并校验：
  1. workbuddy-skills.zip    —— 技能合集归档（根目录直接为 <技能名>/SKILL.md）
  2. workbuddy-import.jsonl  —— 记忆 / 自定义指令 / HTTP MCP 扩展资产包
  3. export-report.json      —— 无敏感正文的哈希与计数回执

路径 A：豆包工作原生「数据导入与同步」（官方 UI 优先）
  打开豆包工作 -> 设置 -> 数据管理 -> 数据导入与同步：
  - 若当前版本已支持 WorkBuddy 原生扫描，优先通过界面按需选择并导入；
  - 若列表仅显示「导入其他 AI 应用 -> 去对话中导入」，点击进入官方导入对话。

路径 B：豆包客户端「AI资产导入豆包」插件（契约原生收尾）
  若你的豆包客户端会话环境中已安装并启用「AI资产导入豆包」插件：
  1. 预检插件存在且可用（若未安装，请先安装该插件，工具绝不伪造插件调用）；
  2. 在豆包客户端会话中通过官方云文件上传能力分别上传：
     - 先上传 workbuddy-skills.zip，将返回的非空 URL 写入 workbuddy-import.jsonl 的
       skill 单例记录（skill_config.zip_url，unique_id 为毫秒时间戳字符串）；
     - 校验更新后的 workbuddy-import.jsonl 并上传，取得 asset_url；
  3. 由豆包客户端上下文解析本机 pc_uuid，以 source_product=105、对应 asset_types
     调用「AI资产导入豆包」完成最终落库。

路径 C：手动兜底迁移（无插件或离线环境可用）
  - 自建技能：将 workbuddy-skills.zip 解压出单个技能子目录，或使用本仓库的
    `./wb2doubao migrate` 生成单技能 ZIP 后，在豆包「插件·技能·连接器」中本地导入；
  - 记忆与自定义指令：由你本人打开本地 workbuddy-import.jsonl 审阅确认后，复制到
    豆包的记忆或自定义指令设置中；
  - MCP 服务：在豆包连接器/MCP 设置中重新填入 HTTP 服务地址并完成业务系统授权。

当前边界（明确不做）：
  - 不读取 workbuddy.db 或 projects/ 会话流，不导出历史会话（6）与项目（5），不处理游标；
  - 不导出 stdio/本地命令型 MCP，不导出任何 Headers、Token 或密钥；
  - 不直接写入本地豆包 Profile/数据库，不携带 Cookie 调用未公开内部接口。
"""


def guide_payload() -> dict:
    return {
        "stage": "doubao_contract_guide",
        "source_product": SOURCE_PRODUCT,
        "local_export_is_not_imported": True,
        "guide": GUIDE_TEXT,
    }


def format_human(output: dict) -> str:
    stage = output.get("stage")
    lines: list[str] = []
    if stage == "doubao_contract_discover":
        state = "存在" if output["root_exists"] else "不存在"
        lines.append(f"WorkBuddy 根目录：{output['root']}（{state}，source_product={output['source_product']}）")
        skill_items = output.get("skills", [])
        skill_desc = (
            "、".join(f"{item['name']}[{item['kind']}]" for item in skill_items)
            if skill_items
            else "无"
        )
        lines.append(f"技能（{len(skill_items)} 个）：{skill_desc}")
        if output.get("duplicate_skill_names"):
            lines.append(
                "跨根目录重名技能（需 --skill-root 消歧）："
                + "、".join(output["duplicate_skill_names"])
            )
        soul_desc = "有" if output.get("preference_soul_exists") else "无"
        lines.append(
            f"经验记忆文件：{output.get('memory_experience_count', 0)} 个；SOUL.md 偏好：{soul_desc}"
        )
        hb = output.get("handbook", {})
        hb_extra = f"（{hb['chars']} 字符）" if "chars" in hb else (
            f"（{hb['reason']}）" if "reason" in hb else ""
        )
        lines.append(f"自定义指令：{hb.get('status', 'unknown')}{hb_extra}")
        conn_desc = "、".join(output.get("mcp_connector_skills", [])) or "无"
        lines.append(
            f"连接器技能：{conn_desc}（GUID MCP 配置 {output.get('guid_mcp_config_count', 0)} 个，"
            f"default/mcp.json {'有' if output.get('default_mcp_exists') else '无'}）"
        )
        return "\n".join(lines) + "\n"

    if stage == "doubao_contract_preview":
        lines.append(f"导出预览目录：{output['out_dir']}（仅预览，未写入文件）")
        if output.get("skills"):
            names = "、".join(f"{s['name']}[{s['kind']}]" for s in output["skills"])
            act = output["planned_actions"].get("skill_zip", "skip")
            lines.append(f"  技能归档（{act}）：{names}")
        for key, label in (
            ("memory_experience", "经验记忆"),
            ("memory_preference", "偏好记忆"),
            ("agents_md", "自定义指令"),
            ("mcp", "HTTP MCP"),
        ):
            if key in output.get("planned_actions", {}):
                info = output["planned_actions"][key]
                lines.append(f"  {label}（{info['action']}）：{info['count']} 条")
        for item in output.get("skipped", []):
            lines.append(f"  跳过 [{item.get('asset')}]：{item.get('reason')}")
        for err in output.get("errors", []):
            lines.append(f"  错误 [{err.get('asset')}]：{err.get('reason')}")
        return "\n".join(lines) + "\n"

    if stage == "doubao_contract_export":
        lines.append(f"导出目录：{output['out_dir']}（本地迁移包已生成，尚未导入豆包）")
        if output.get("skills"):
            s = output["skills"]
            lines.append(
                f"技能 ZIP：{s['archive']}（{s['count']} 个：{'、'.join(s['names'])}）"
            )
        labels = {
            "memory_experience": "经验记忆",
            "memory_preference": "偏好记忆",
            "agents_md": "自定义指令",
            "mcp": "MCP 服务",
        }
        for key, label in labels.items():
            if key in output.get("records", {}):
                lines.append(f"{label}：{output['records'][key]} 条")
        for item in output.get("skipped", []):
            lines.append(f"跳过 [{item.get('asset')}]：{item.get('reason')}")
        lines.append(f"清单：{REPORT_NAME}")
        return "\n".join(lines) + "\n"

    if stage == "doubao_contract_validate":
        summary = output.get("summary", {})
        lines.append(f"校验目录：{output.get('dir')}")
        lines.append(f"JSONL 记录：{summary.get('jsonl_lines', 0)}")
        lines.append(f"类型分布：{json_dumps_compact(summary.get('item_counts', {}))}")
        if "zip_skills" in summary:
            lines.append("ZIP 技能：" + ("、".join(summary["zip_skills"]) or "无"))
        if output.get("ok"):
            lines.append("结构校验通过。")
        return "\n".join(lines) + "\n"

    if stage == "doubao_contract_skill_recorded":
        return (
            f"已将客户端云上传的技能包 URL 写入 {output['jsonl']}（动作：{output['action']}，"
            f"unique_id={output['unique_id']}，URL 已按契约隐藏）。\n"
        )

    if stage == "doubao_contract_local_installed":
        lines.append(f"本地技能目标目录：{output['target_skills_dir']}")
        if output.get("installed_skills"):
            lines.append(
                f"已安装技能（{len(output['installed_skills'])} 个）："
                + "、".join(output["installed_skills"])
            )
        if output.get("skipped_existing_skills"):
            lines.append(
                "已存在跳过（未覆盖）：" + "、".join(output["skipped_existing_skills"])
            )
        if output.get("handover_file"):
            lines.append(
                f"记忆/指令可粘贴文档：{output['handover_file']}（共 {output.get('memory_and_handbook_count', 0)} 条，正文未在终端打印）"
            )
        return "\n".join(lines) + "\n"

    if stage == "doubao_contract_guide":
        return output["guide"]

    if "message" in output:
        return output["message"] + "\n"
    return json_dumps_compact(output) + "\n"


# ---------------------------------------------------------------------------
# CLI 参数配置与分派（供 wb2doubao 主 CLI 与独立 wb_export.py 共用）
# ---------------------------------------------------------------------------

def record_uploaded_skill_url(
    directory_raw: str | Path,
    zip_url: str,
    *,
    overwrite: bool = False,
) -> tuple[int, dict]:
    """在豆包客户端完成 workbuddy-skills.zip 云上传后，将真实非空 zip_url 原子写入 skill 单例记录。"""
    directory = safe_path(directory_raw)
    assert_no_symlink_chain(directory)
    if not directory.is_dir():
        raise ExportError(f"导出目录不存在：{directory}")
    zip_path = directory / SKILL_ZIP_NAME
    if not zip_path.is_file():
        raise ExportError(f"导出目录缺少 {SKILL_ZIP_NAME}，无法登记 skill 记录")
    zip_problems = validate_skill_zip_file(zip_path)
    if zip_problems:
        raise ExportError("；".join(zip_problems))
    if not isinstance(zip_url, str) or not zip_url.strip():
        raise ExportError("zip_url 不能为空（必须来自豆包客户端云文件上传返回的真实 URL）")
    if zip_url != zip_url.strip() or "\n" in zip_url or "\r" in zip_url:
        raise ExportError("zip_url 包含非法空白或换行符")
    if not (zip_url.startswith("https://") or zip_url.startswith("http://")):
        raise ExportError("zip_url 必须是客户端云上传返回的 http(s) URL，禁止写入本地路径或占位符")

    uid = str(now_ms())
    record = {
        "item_type": "skill",
        "skill_config": {
            "unique_id": uid,
            "zip_url": zip_url,
        },
    }
    jsonl_path = directory / IMPORT_JSONL_NAME
    action, _ = upsert_partition(
        jsonl_path,
        "skill",
        [record],
        singleton=True,
        overwrite=overwrite,
    )
    # 同步刷新 export-report.json 中的 JSONL 哈希，绝不写入 zip_url
    report_path = directory / REPORT_NAME
    if report_path.is_file():
        rep = parse_json_object(read_strict_utf8(report_path), REPORT_NAME)
        parsed_lines = parse_jsonl_package(jsonl_path)
        files = [f for f in rep.get("files", []) if isinstance(f, dict) and f.get("name") != IMPORT_JSONL_NAME]
        files.append(
            {
                "name": IMPORT_JSONL_NAME,
                "sha256": sha256_file(jsonl_path),
                "lines": len(parsed_lines),
            }
        )
        rep["files"] = files
        rep.setdefault("records", {})["skill"] = 1
        rep.setdefault("actions", {})["skill"] = action
        write_private_atomic(report_path, (json_dumps_compact(rep) + "\n").encode("utf-8"))

    return 0, {
        "stage": "doubao_contract_skill_recorded",
        "dir": str(directory),
        "jsonl": IMPORT_JSONL_NAME,
        "action": action,
        "unique_id": uid,
    }


def _detect_default_doubao_skills_dir() -> Path:
    """优先定位独立豆包工作企业端的 ~/DoubaoWork/skills，其次 ~/Doubao/skills。"""
    home = Path.home()
    for candidate in (home / "DoubaoWork" / "skills", home / "Doubao" / "skills"):
        if candidate.parent.is_dir():
            return safe_path(candidate)
    return safe_path(home / "DoubaoWork" / "skills")


def install_local_fallback(
    directory_raw: str | Path,
    *,
    target_skills_dir: str | Path | None = None,
    overwrite: bool = False,
) -> tuple[int, dict]:
    """
    外部企业租户无法使用字节内部云端落库插件时的本地安全降级收尾：
      1. 校验 workbuddy-skills.zip，将各技能目录原子安装到用户公开技能目录（默认 ~/DoubaoWork/skills），
         默认跳过已存在的同名目录（绝不静默覆盖，绝不触碰 Application Support 私有数据库）；
      2. 若存在记忆或自定义指令记录，在私有导出目录内生成 handover-memory-and-handbook.md（0600），
         绝不在 stdout 或报告中打印正文内容。
    """
    import shutil
    import tempfile

    directory = safe_path(directory_raw)
    assert_no_symlink_chain(directory)
    if not directory.is_dir():
        raise ExportError(f"导出目录不存在：{directory}")

    skills_dest = (
        safe_path(target_skills_dir)
        if target_skills_dir
        else _detect_default_doubao_skills_dir()
    )
    repo_root = _detect_repo_root()
    if repo_root is not None and (
        _overlaps(repo_root, skills_dest) or _overlaps(skills_dest, repo_root)
    ):
        raise ContractPolicyError("目标技能安装目录不得位于 wb2doubao 代码仓库内")
    if any(_casefold_key(part) == "application support" for part in skills_dest.parts):
        raise ContractPolicyError("禁止直接写入 Application Support 私有配置目录")
    assert_no_symlink_chain(skills_dest)

    zip_path = directory / SKILL_ZIP_NAME
    jsonl_path = directory / IMPORT_JSONL_NAME
    installed_skills: list[str] = []
    skipped_existing: list[str] = []

    if zip_path.exists():
        assert_no_symlink_chain(zip_path)
        zip_problems = validate_skill_zip_file(zip_path)
        if zip_problems:
            raise ExportError("；".join(zip_problems))
        skills_dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = zf.namelist()
            skill_names = sorted(
                {
                    PurePosixPath(name).parts[0]
                    for name in members
                    if len(PurePosixPath(name).parts) == 2
                    and PurePosixPath(name).parts[1] == "SKILL.md"
                }
            )
            for skill_name in skill_names:
                dest_skill = skills_dest / skill_name
                if dest_skill.is_symlink():
                    raise ContractPolicyError(f"目标技能位置是符号链接，拒绝写入：{skill_name}")
                if dest_skill.exists() and not overwrite:
                    skipped_existing.append(skill_name)
                    continue
                with tempfile.TemporaryDirectory(
                    prefix=f".install-{skill_name}-", dir=skills_dest
                ) as stage_dir:
                    stage_skill = Path(stage_dir) / skill_name
                    stage_skill.mkdir(parents=True, exist_ok=True)
                    prefix = skill_name + "/"
                    for member in members:
                        if not member.startswith(prefix) or member.endswith("/"):
                            continue
                        rel_parts = PurePosixPath(member).parts[1:]
                        target_file = stage_skill.joinpath(*rel_parts)
                        target_file.parent.mkdir(parents=True, exist_ok=True)
                        target_file.write_bytes(zf.read(member))
                    if not (stage_skill / "SKILL.md").is_file():
                        raise ExportError(f"解压后缺少顶层 {skill_name}/SKILL.md")
                    if dest_skill.exists():
                        backup = skills_dest / f".backup-{skill_name}-{os.getpid()}"
                        if backup.exists():
                            shutil.rmtree(backup)
                        os.replace(dest_skill, backup)
                        try:
                            os.replace(stage_skill, dest_skill)
                        except Exception:
                            os.replace(backup, dest_skill)
                            raise
                        shutil.rmtree(backup, ignore_errors=True)
                    else:
                        os.replace(stage_skill, dest_skill)
                installed_skills.append(skill_name)

    handover_file: str | None = None
    mem_handbook_count = 0
    if jsonl_path.exists():
        records = parse_jsonl_package(jsonl_path)
        exp_items: list[str] = []
        pref_items: list[str] = []
        handbook_items: list[str] = []
        for _, obj in records:
            item_type = obj.get("item_type")
            if item_type == "memory":
                cfg = obj.get("memory_config") or {}
                if cfg.get("type") == 2 and isinstance(cfg.get("experience"), dict):
                    content = cfg["experience"].get("content", "")
                    if content:
                        exp_items.append(content)
                elif cfg.get("type") == 1 and isinstance(cfg.get("preference"), dict):
                    content = cfg["preference"].get("content", "")
                    if content:
                        pref_items.append(content)
            elif item_type == "agents_md":
                cfg = obj.get("agents_md_config") or {}
                content = cfg.get("content", "")
                if content:
                    handbook_items.append(content)

        mem_handbook_count = len(exp_items) + len(pref_items) + len(handbook_items)
        if mem_handbook_count > 0:
            md_sections = [
                "# WorkBuddy 记忆与自定义指令交接清单",
                "",
                "本文件由本地导出包自动整理生成（仅存放在本机私有目录，未上传或打印至日志）。",
                "当云端自动导入通道受租户权限限制时，可通过豆包内置记忆能力写入，或由本人直接粘贴至豆包「记忆 / 自定义指令」设置中。",
                "",
            ]
            if pref_items:
                md_sections.append("## 一、个人偏好记忆（SOUL.md）")
                md_sections.append("")
                for idx, text in enumerate(pref_items, start=1):
                    md_sections.append(f"### 偏好 {idx}")
                    md_sections.append("")
                    md_sections.append(text)
                    md_sections.append("")
            if exp_items:
                md_sections.append("## 二、经验记忆（memory/*.md）")
                md_sections.append("")
                for idx, text in enumerate(exp_items, start=1):
                    md_sections.append(f"### 经验 {idx}")
                    md_sections.append("")
                    md_sections.append(text)
                    md_sections.append("")
            if handbook_items:
                md_sections.append("## 三、自定义指令（customPrompt）")
                md_sections.append("")
                for text in handbook_items:
                    md_sections.append(text)
                    md_sections.append("")
            handover_path = directory / MEMORY_HANDOVER_NAME
            write_private_atomic(
                handover_path, ("\n".join(md_sections).rstrip() + "\n").encode("utf-8")
            )
            handover_file = str(handover_path)

    return 0, {
        "stage": "doubao_contract_local_installed",
        "dir": str(directory),
        "target_skills_dir": str(skills_dest),
        "installed_skills": installed_skills,
        "skipped_existing_skills": skipped_existing,
        "handover_file": handover_file,
        "memory_and_handbook_count": mem_handbook_count,
    }


def register_subcommands(parent_parser: argparse.ArgumentParser, *, standalone: bool = False) -> None:
    default_source = str(Path.home() / ".workbuddy")
    if standalone:
        parent_parser.add_argument(
            "--source",
            default=None,
            help="WorkBuddy 根目录（默认 ~/.workbuddy）",
        )
        parent_parser.add_argument(
            "--json",
            action="store_true",
            dest="top_json",
            help="输出单个 JSON 对象",
        )

    sub = parent_parser.add_subparsers(dest="export_action", required=True)

    p_discover = sub.add_parser("discover", help="只读盘点可导出的 WorkBuddy 非会话资产")
    p_discover.add_argument("--source", default=None, help="WorkBuddy 根目录（默认 ~/.workbuddy）")
    if standalone:
        p_discover.add_argument("--json", action="store_true")

    p_export = sub.add_parser("export", help="按豆包官方契约导出本地 ZIP 与 JSONL 包")
    p_export.add_argument("--source", default=None, help="WorkBuddy 根目录（默认 ~/.workbuddy）")
    p_export.add_argument("--out", help="输出目录（默认 ~/Downloads/wb2doubao-export-时间戳）")
    p_export.add_argument(
        "--only",
        help="逗号分隔的资产范围：skill,memory,handbook,mcp（默认全部）",
    )
    p_export.add_argument(
        "--memory-partition",
        choices=list(MEMORY_PARTITIONS),
        default="all",
        help="限制记忆导出分区：all（默认）、experience（type=2）、preference（type=1）",
    )
    p_export.add_argument(
        "--select-skill",
        action="append",
        help="只导出指定技能目录名，可重复指定",
    )
    p_export.add_argument(
        "--select-mcp",
        action="append",
        help="只导出指定 connector-* 技能或推导后的 MCP 名称，可重复指定",
    )
    p_export.add_argument(
        "--skill-root",
        choices=["user", "connector"],
        help="跨 skills/ 与 connectors/skills/ 重名时指定来源根目录",
    )
    p_export.add_argument(
        "--overwrite",
        action="store_true",
        help="允许整体替换已存在的同名 ZIP 或 JSONL 同类型/同分区记录",
    )
    p_export.add_argument(
        "--dry-run",
        action="store_true",
        help="只读预览导出计划与冲突情况，不创建或修改任何文件",
    )
    p_export.add_argument(
        "--yes",
        action="store_true",
        help="跳过交互终端的二次确认提示",
    )
    if standalone:
        p_export.add_argument("--json", action="store_true")

    p_validate = sub.add_parser("validate", help="校验已生成的豆包契约导出目录")
    p_validate.add_argument("--dir", required=True, help="待校验的导出目录")
    if standalone:
        p_validate.add_argument("--json", action="store_true")

    p_record = sub.add_parser(
        "record-skill-url",
        help="将豆包客户端云上传 workbuddy-skills.zip 返回的真实 URL 原子写入 JSONL skill 记录",
    )
    p_record.add_argument("--dir", required=True, help="已生成 workbuddy-skills.zip 的导出目录")
    p_record.add_argument("--zip-url", required=True, help="豆包客户端云上传返回的真实非空 URL")
    p_record.add_argument("--overwrite", action="store_true", help="替换已存在的 skill 单例记录")
    if standalone:
        p_record.add_argument("--json", action="store_true")

    p_install = sub.add_parser(
        "install-local",
        help="将已校验的技能包安全安装到 ~/DoubaoWork/skills（不覆盖已有同名目录）并整理记忆交接文件",
    )
    p_install.add_argument("--dir", required=True, help="已生成并校验通过的导出目录")
    p_install.add_argument(
        "--target-skills-dir",
        default=None,
        help="目标本地技能目录（默认自动选用 ~/DoubaoWork/skills 或 ~/Doubao/skills）",
    )
    p_install.add_argument("--overwrite", action="store_true", help="替换目标目录中已存在的同名技能")
    if standalone:
        p_install.add_argument("--json", action="store_true")

    p_guide = sub.add_parser("guide", help="查看后续导入豆包的官方路径与手动兜底说明")
    if standalone:
        p_guide.add_argument("--json", action="store_true")

    parent_parser.set_defaults(_default_wb_source=default_source)


def dispatch_action(args: argparse.Namespace, *, machine: bool = False) -> tuple[int, dict]:
    action = args.export_action
    source_dir = (
        getattr(args, "source", None)
        or getattr(args, "_top_source", None)
        or getattr(args, "_default_wb_source", str(Path.home() / ".workbuddy"))
    )
    if action == "discover":
        return 0, discover_assets(source_dir)
    if action == "guide":
        return 0, guide_payload()
    if action == "validate":
        return validate_package(args.dir)
    if action == "record-skill-url":
        return record_uploaded_skill_url(args.dir, args.zip_url, overwrite=args.overwrite)
    if action == "install-local":
        return install_local_fallback(
            args.dir,
            target_skills_dir=args.target_skills_dir,
            overwrite=args.overwrite,
        )
    if action == "export":
        try:
            only = parse_only_assets(args.only)
        except ValueError as exc:
            raise ArgumentValueError(str(exc)) from exc
        interactive = (not machine) and sys.stdin.isatty() and sys.stderr.isatty()
        return export_assets(
            source_dir,
            out=args.out,
            only=only,
            memory_partition=args.memory_partition,
            select_skill=args.select_skill,
            select_mcp=args.select_mcp,
            skill_root=args.skill_root,
            overwrite=args.overwrite,
            dry_run=args.dry_run,
            yes=args.yes,
            interactive=interactive,
        )
    raise ArgumentValueError(f"未知操作：{action}")


class ArgumentValueError(Exception):
    """命令行参数值非法（对应退出码 2）。"""


def build_standalone_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wb_export.py",
        description="WorkBuddy -> 豆包迁移契约本地导出器（不包含会话落库）",
    )
    register_subcommands(parser, standalone=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    machine = "--json" in raw_args
    parser = build_standalone_parser()
    if machine:
        def _arg_error(message: str) -> None:
            print(
                json_dumps_compact(
                    {"stage": "argument_error", "error": f"命令参数无效：{message}"}
                )
            )
            raise SystemExit(2)

        parser.error = _arg_error

    # 允许 --source 出现在子命令前或子命令后
    top_source = None
    cleaned: list[str] = []
    idx = 0
    seen_sub = False
    subcommands = {"discover", "export", "validate", "record-skill-url", "install-local", "guide"}
    while idx < len(raw_args):
        token = raw_args[idx]
        if token in subcommands:
            seen_sub = True
            cleaned.append(token)
            idx += 1
            continue
        if not seen_sub and token == "--source" and idx + 1 < len(raw_args):
            top_source = raw_args[idx + 1]
            idx += 2
            continue
        if not seen_sub and token.startswith("--source="):
            top_source = token.partition("=")[2]
            idx += 1
            continue
        cleaned.append(token)
        idx += 1

    args = parser.parse_args(cleaned)
    if top_source is not None and getattr(args, "source", None) is None:
        args._top_source = top_source
    machine = machine or bool(getattr(args, "json", False)) or bool(getattr(args, "top_json", False))

    try:
        code, output = dispatch_action(args, machine=machine)
    except ArgumentValueError as exc:
        code, output = 2, {"stage": "argument_error", "error": str(exc)}
    except ContractPolicyError as exc:
        code, output = 4, {"stage": "policy_denied", "error": str(exc)}
    except ConflictError as exc:
        code, output = 3, {"stage": "conflict", "error": str(exc)}
    except ExportError as exc:
        code, output = 3, {"stage": "action_required", "error": str(exc)}
    except KeyboardInterrupt:
        code, output = 3, {"stage": "interrupted", "error": "操作已中断"}
    except (OSError, RuntimeError) as exc:
        code, output = 5, {"stage": "execution_failed", "error": f"执行失败：{exc}"}

    if machine:
        print(json_dumps_compact(output))
    else:
        if "error" in output:
            print(output["error"], file=sys.stderr)
        else:
            print(format_human(output), end="")
            for err in output.get("errors", []):
                print(f"错误 [{err.get('asset')}]：{err.get('reason')}", file=sys.stderr)
            for prob in output.get("problems", []):
                print(f"问题：{prob}", file=sys.stderr)
            if output.get("errors"):
                print(
                    "存在未完成资产，退出码 3；已生成且通过结构校验的文件仍可使用。",
                    file=sys.stderr,
                )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
