"""Prepare a private DBX preview project without performing a remote write."""
from __future__ import annotations

import io
import stat
import struct
import tempfile
import zlib
from pathlib import Path
from zipfile import ZipFile

import yaml

from . import agent_acceptance, handover, pipeline, policy as p, skills

MODES = {"store": "PUBLIC", "enterprise": "ENTERPRISE"}


def icon():
    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload)))

    def row(y):
        base = bytes((32, 65, 105))
        foreground = bytes((207, 229, 245))
        strips = 136 <= y < 176 or 236 <= y < 276 or 336 <= y < 376
        return b"\0" + (base * 112 + foreground * 288 + base * 112 if strips else base * 512)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(row(y) for y in range(512)))) + chunk(b"IEND", b""))


def write_project(project, contents):
    for relative, raw in sorted(contents.items()):
        path = project.joinpath(*p.name_parts(relative))
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        p.own_file(path, raw)


def existing_project(project, contents):
    p.private_dir(project)
    actual = set()
    for path in project.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        relative = path.relative_to(project).as_posix()
        if (not stat.S_ISREG(mode) or relative not in contents
                or p.read_under(project, relative, p.MAX_FILE, private=True) != contents[relative]):
            raise p.InputError("预览工程已有变更，请比对后使用原工程继续或重新生成批次")
        actual.add(relative)
    if actual != contents.keys():
        raise p.InputError("预览工程不完整")


def prepare(path, scope="store"):
    run = p.absolute(path)
    manifest = pipeline.read_manifest(run)
    pipeline.assert_run(run, manifest["plan_id"])
    name = f"wb2doubao-preview-{run.name[:12]}"
    project = run / ("doubao-preview-" + scope)
    contents = {"project.json": p.json_bytes({"publicationType": MODES[scope], "resourceType": "plugin"}),
                "plugin.json": p.json_bytes({
                    "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                    "name": name, "description": "在豆包工作测试账号中预览已审核的迁移技能",
                    "extensions": {"com.doubao": {"icon": "./com.doubao/assets/icon.png",
                                                  "displayName": {"zh": "迁移技能测试",
                                                                  "en": "Migration Skill Test"}}}}),
                "com.doubao/assets/icon.png": icon()}
    packaged = {}
    for row in manifest["assets"]:
        relative = row["target_artifact"] or ""
        if row["status"] != "packaged" or not relative.startswith("ready/"):
            continue
        if relative in packaged:
            continue
        raw = p.read_under(run, relative, p.MAX_TOTAL, private=True)
        metadata = skills.check_zip(raw)
        if metadata["name"] != row["skill_name"]:
            raise p.InputError("预览技能名称与迁移清单不符")
        with ZipFile(io.BytesIO(raw)) as archive:
            files = {member: p.zip_read(archive, info) for member, info in p.zip_index(archive).items()}
        metadata, body = skills.frontmatter(p.text(files["SKILL.md"]))
        platform_metadata = dict(metadata.get("metadata") or {})
        for field, fallback in (("display_name", metadata["name"]),
                                ("display_description", metadata["description"])):
            if not platform_metadata.get(field, "").strip():
                platform_metadata[field] = fallback
        metadata["metadata"] = platform_metadata
        files["SKILL.md"] = ("---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False,
                                                      width=1000) + "---\n" + body).encode()
        for member, payload in files.items():
            contents[f"skills/{metadata['name']}/{member}"] = payload
        packaged[relative] = {"name": metadata["name"], "asset_id": row["asset_id"],
                              "zip_sha256": row["artifact_sha256"],
                              "preview_skill_sha256": p.sha(files["SKILL.md"])}
    if not packaged:
        raise p.InputError("没有已审核并通过校验的独立技能包")
    if not project.exists():
        with tempfile.TemporaryDirectory(prefix=".preview-", dir=run) as temporary:
            stage = Path(temporary) / "project"
            stage.mkdir(mode=0o700)
            write_project(stage, contents)
            # Unrelated callers may have already produced the identical project.
            try:
                stage.rename(project)
            except OSError:
                if not project.exists():
                    raise
    existing_project(project, contents)
    evidence = {"stage": "doubao_preview_prepared", "run_id": run.name,
                "target_alias": manifest["target_alias"], "project": str(project),
                "skills": list(packaged.values()), "files": len(contents),
                "project_sha256": p.sha(p.json_bytes({k: p.sha(v) for k, v in contents.items()})),
                "target": "pending", "source": scope}
    return evidence


def demo(out, scope):
    parent = p.absolute(out) if out else None
    if parent:
        p.output_scope(Path(__file__).resolve(), parent)
        p.private_dir(parent, create=True)
    base = p.absolute(tempfile.mkdtemp(prefix="wb2doubao-doubao-e2e-", dir=parent))
    native = base / ".workbuddy"
    native.mkdir(mode=0o700)
    examples = handover.DATA.joinpath("examples")
    plan = pipeline.create_plan(native, base / "runs", target="豆包测试账号",
                                agent_scope={"exchanges": [examples.joinpath("weekly-sales"),
                                                           examples.joinpath("agent-handover")]})
    run, _ = pipeline.pack(pipeline.save_plan(plan), plan.public["plan_id"])
    evidence = prepare(run, scope)
    rows = pipeline.read_manifest(run)["assets"]
    by_id = {row["asset_id"]: row for row in rows}

    def record(kind, row):
        return {"asset_id": row["asset_id"], "artifact_sha256": row["artifact_sha256"],
                **dict.fromkeys(agent_acceptance.REQUIRED[kind], False)}

    observed = {"version": 2, "run_id": run.name, "target_alias": plan.public["target_alias"],
                "source": "doubao_work_desktop", "checks": {
                    "skill": [record("skill", by_id[item["asset_id"]]) for item in evidence["skills"]],
                    **{kind: record(kind, next(row for row in rows if row["kind"] == kind))
                       for kind in ("memory", "task")}}}
    template = base / "observed.template.json"
    p.own_file(template, p.json_bytes(observed))
    return {**evidence, "run": str(run), "synthetic": True, "observation_template": str(template)}
