from __future__ import annotations

import io
import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt

from . import policy as p

SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
INLINE_REF = re.compile(r"(?<![\w@])@((?:[\w.-]+/)+[^\s`\x22'<>，。；、）)\]]+)")
PLAIN_REF = re.compile(r"(?<![\w./@])((?:(?:references|assets|templates|scripts|samples)/)[^\s`\x22'<>，。；、）)\]]+)")
PLAIN_EXTERNAL = re.compile(r"(?:https?://|ftp://|javascript:|file://|data:(?:text/html|application/))"
                            r"[^\s`\x22'<>）)\]]*", re.I)
MISSING_ACTION = re.compile(
    r"(?:\bmcp__[a-z0-9_-]+|\b(?:lark-cli|wecom-cli|codebuddy|dbx|curl|wget|osascript|"
    r"bash|sh|python3?|npm|pip)\b|"
    r"(?:调用|执行)\s*[`\x22']?[\w.-]+_(?:read|write|send|query)[\w]*|"
    r"(?:发送|发到|推送|外发|提交|删除|写入|发布|上传|更新).{0,12}(?:飞书|企微|企业微信|消息|邮件|链接|数据)|"
    r"(?:飞书|企微|企业微信).{0,12}(?:发送|删除|写入|发布|上传|更新))", re.I
)
DENY = re.compile(r"^(?:禁止|不得|不(?:要|得|可|能)?|严禁|切勿|请勿|never\b|do not\b)", re.I)
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")
MARKDOWN = MarkdownIt("commonmark")


class Frontmatter(yaml.SafeLoader):
    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise yaml.YAMLError("YAML aliases and anchors are disabled")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for raw_key, raw_value in node.value:
            key = self.construct_object(raw_key, deep=deep)
            if not isinstance(key, str) or key in result:
                raise yaml.YAMLError("invalid or repeated YAML mapping key")
            result[key] = self.construct_object(raw_value, deep=deep)
        return result


def frontmatter(content: str) -> tuple[dict, str]:
    if not content.startswith("---\n"):
        raise p.InputError("缺少 YAML frontmatter")
    header, marker, body = content[4:].partition("\n---\n")
    if not marker or len(header) > 16_384 or not body.strip():
        raise p.InputError("技能元数据或正文不完整")
    try:
        data = yaml.load(header, Loader=Frontmatter)
    except (yaml.YAMLError, RecursionError) as exc:
        raise p.InputError("技能 YAML 无效") from exc
    if not isinstance(data, dict):
        raise p.InputError("技能 YAML 须为映射")
    name, description = data.get("name"), data.get("description")
    if (not isinstance(name, str) or len(name) > 64 or not SLUG.fullmatch(name)
            or not isinstance(description, str) or not description.strip() or len(description) > 1024):
        raise p.InputError("技能名称或描述不符合包规范")
    return data, body


def version(meta: dict) -> str | None:
    metadata = meta.get("metadata")
    value = meta.get("version") or (metadata.get("version") if isinstance(metadata, dict) else None)
    return value if isinstance(value, str) and VERSION.fullmatch(value) else None


def references(content: str):
    yield from INLINE_REF.findall(content)
    yield from PLAIN_REF.findall(content)
    yield from PLAIN_EXTERNAL.findall(content)
    for token in MARKDOWN.parse(content):
        if token.type in {"html_block", "fence", "code_block"}:
            if token.type == "html_block" or token.info.split()[:1] in [
                ["bash"], ["sh"], ["python"], ["javascript"], ["zsh"], ["shell"], ["powershell"]
            ]:
                yield None
        for inline in token.children or ():
            if inline.type in {"link_open", "image"}:
                yield inline.attrGet("href" if inline.type == "link_open" else "src")
            elif inline.type == "html_inline":
                yield None


def ref_status(source: str, target: str | None, files: dict) -> str:
    if target is None:
        return "embedded_action"
    try:
        details = urlsplit(target)
    except ValueError:
        return "invalid_reference"
    if details.scheme or details.netloc:
        return "external_reference"
    if not details.path:
        return "internal_anchor"
    decoded = unquote(details.path)
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source), decoded))
    try:
        p.name_parts(resolved)
    except p.PolicyError:
        return "reference_outside_skill"
    if decoded.startswith("/") or resolved == "..":
        return "reference_outside_skill"
    return "included" if resolved in files else "missing_reference"


def prepare(files: dict[str, bytes], *, rename=None):
    """Normalize supported text, validate dependency closure and return safe diagnostics."""
    reasons = set()
    contents = {}
    metadata = {}
    dependencies = {}
    for name, raw in files.items():
        if (Path(name).suffix.lower() not in p.TEXT or name.startswith(("scripts/", "bin/"))):
            reasons.add("script_or_unsupported_resource")
            dependencies[(p.sha(name.encode())[:12], "manual_review")] = {
                "ref_id": p.sha(name.encode())[:12], "status": "manual_review",
                "relationship": "direct"}
            continue
        try:
            content = p.text(raw)
        except UnicodeError:
            reasons.add("unsupported_text")
            continue
        unsafe = p.unsafe_text(content)
        if unsafe:
            reasons.add(unsafe)
            continue
        contents[name] = content

    if "SKILL.md" in contents:
        try:
            metadata, body = frontmatter(contents["SKILL.md"])
            if set(metadata) - {"name", "description", "license", "compatibility",
                                "metadata", "version"}:
                reasons.add("unknown_frontmatter_fields")
            if rename:
                metadata["name"] = rename
            if metadata.get("version") is not None and version(metadata):
                version_metadata = metadata.get("metadata") or {}
                if isinstance(version_metadata, dict):
                    metadata["metadata"] = {**version_metadata, "version": metadata.pop("version")}
            if not all(isinstance(metadata.get(field, ""), str)
                       for field in ("license", "compatibility", "version")):
                reasons.add("unsupported_metadata")
            if "version" in metadata:
                reasons.add("unsupported_version")
            if "metadata" in metadata and (not isinstance(metadata["metadata"], dict)
                    or not all(isinstance(value, str) for value in metadata["metadata"].values())):
                reasons.add("unsupported_metadata")
            contents["SKILL.md"] = ("---\n" + yaml.safe_dump(metadata, allow_unicode=True,
                                    sort_keys=False, width=1000) + "---\n" + body)
        except p.InputError:
            reasons.add("invalid_frontmatter")
    else:
        reasons.add("missing_skill_definition")
    for name, content in contents.items():
        if Path(name).suffix.lower() not in {".md", ".txt", ".yaml", ".yml", ".json"}:
            continue
        for target in set(references(content)):
            state = ref_status(name, target, contents)
            if state == "internal_anchor":
                continue
            ref_id = p.sha(f"{name}:{target}".encode())[:12]
            entry = {"ref_id": ref_id, "status": state,
                     "relationship": "direct" if name == "SKILL.md" else "indirect"}
            if state == "included":
                entry["resource"] = posixpath.normpath(posixpath.join(
                    posixpath.dirname(name), unquote(urlsplit(target).path)))
            else:
                reasons.add(state)
            dependencies[(ref_id, state)] = entry
        for line in content.splitlines():
            for clause in re.split(r"[。；;，,！？\n]", line):
                clean = clause.strip(" -#*>\t")
                if MISSING_ACTION.search(clean) and not DENY.match(clean):
                    reasons.add("external_action_requires_review")
                    ref_id = p.sha(f"{name}:{clean}".encode())[:12]
                    dependencies[(ref_id, "tool_review")] = {
                        "ref_id": ref_id, "status": "tool_review",
                        "relationship": "direct" if name == "SKILL.md" else "indirect"}
    return metadata, {name: value.encode("utf-8") for name, value in contents.items()}, sorted(reasons), [
        dependencies[key] for key in sorted(dependencies)
    ]


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def check_zip(raw: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        index = p.zip_index(archive)
        files = {name: p.zip_read(archive, item) for name, item in index.items()}
    metadata, _, reasons, _ = prepare(files)
    if reasons:
        raise p.InputError("技能 ZIP 结构、依赖或内容校验失败")
    return metadata
