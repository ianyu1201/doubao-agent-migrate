"""Private, local Skill, memory and task runtime for a confirmed migration run."""
from __future__ import annotations

import io
import os
import re
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from . import checks, handover, pipeline, policy as p, skills

BACKEND = "wb2doubao_local"
SESSION_ID = re.compile(r"[0-9a-f]{32}")
OPERATION_ID = re.compile(r"[a-zA-Z0-9-]{1,64}")
CONTEXT_LIMIT = 64 * 1024
PREFIX = re.compile(r"(?m)^ {4}- 交付编号前缀[：:][ \t]*([\w-]{1,32})$")
NO_CONFLICT = re.compile(r"(?m)^ {4}- 冲突[：:][ \t]*无[。.]?[ \t]*$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1), plan_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL,
    progress TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, task_id TEXT, FOREIGN KEY(task_id) REFERENCES tasks(id)
);
CREATE TABLE IF NOT EXISTS events (
    task_id TEXT NOT NULL, operation_id TEXT NOT NULL, revision INTEGER NOT NULL,
    progress TEXT NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY(task_id, operation_id), FOREIGN KEY(task_id) REFERENCES tasks(id)
);
"""


class Runtime:
    def __init__(self, run):
        self.run = p.absolute(run)
        self.manifest = pipeline.read_manifest(self.run)
        pipeline.assert_run(self.run, self.manifest["plan_id"])
        planned = p.json_read(p.read(self.run / "plan.json", p.MAX_TOTAL, private=True))
        if planned.get("scope") != "workbuddy_agent":
            raise p.InputError("本地运行需要整套 Agent 迁移产物")
        packaged = [row for row in self.manifest["assets"] if row["status"] == "packaged"]
        self.skills = {row["skill_name"]: row for row in packaged if
                       (row["target_artifact"] or "").startswith("ready/")}
        self.tasks = {row["asset_id"]: row for row in packaged if row["kind"] == "task"}
        self.memory_paths = sorted({path for row in packaged if row["kind"] == "memory"
                                    for path in [row["target_artifact"], *row["artifacts"]]
                                    if path and path.startswith("handover/个人偏好")})

    def _artifact(self, path):
        return p.read_under(self.run, path, p.MAX_TOTAL, private=True)

    def _memory(self):
        memory = [p.text(self._artifact(path)) for path in self.memory_paths]
        if sum(len(item.encode()) for item in memory) > CONTEXT_LIMIT:
            raise p.InputError("个人记忆上下文超限，请缩小批准范围")
        return memory

    @contextmanager
    def _store(self):
        state = self.run / "runtime"
        p.private_dir(state, create=True)
        database = state / "state.sqlite"
        try:
            p.own_file(database, b"")
        except FileExistsError:
            pass
        with p.directory(state) as fd:
            info = os.stat(database.name, dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise p.PolicyError("本地运行状态文件的类型或权限不符合要求")
        connection = None
        try:
            connection = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=8)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT OR IGNORE INTO profile VALUES (1, ?)",
                               (self.manifest["plan_id"],))
            owner = connection.execute("SELECT plan_id FROM profile WHERE id=1").fetchone()
            if owner["plan_id"] != self.manifest["plan_id"]:
                raise p.PolicyError("本地运行状态属于另一份迁移计划")
            yield connection
            connection.commit()
        except sqlite3.Error as exc:
            raise p.InputError("本地运行状态不可读取或正忙") from exc
        finally:
            if connection is not None:
                connection.close()

    def _task_sections(self, ident):
        row = self.tasks.get(ident)
        if row is None:
            raise p.InputError("任务未在这个批次中批准")
        document = p.text(self._artifact(row["target_artifact"]))
        return {key: "\n".join(line.removeprefix("    ") for line in value.splitlines())
                for key, value in handover.sections(document).items()}

    @staticmethod
    def _session(db, ident):
        if not SESSION_ID.fullmatch(ident):
            raise p.InputError("会话 ID 格式无效")
        row = db.execute("SELECT id, task_id FROM sessions WHERE id = ?", (ident,)).fetchone()
        if row is None:
            raise p.InputError("会话不在这个迁移批次")
        return row

    def catalog(self):
        return {"backend": BACKEND, "run_id": self.run.name,
                "skills": [{"name": name, "version": row["skill_version"],
                            "execution": "built_in" if builtin(row) else "host_context"}
                           for name, row in sorted(self.skills.items())],
                "personal_memory_artifacts": len(self.memory_paths),
                "tasks": [{"asset_id": ident, "name": row["name"]}
                          for ident, row in sorted(self.tasks.items())]}

    def start(self, task=None):
        ident = uuid4().hex
        memory = self._memory()
        with self._store() as db:
            if task is not None:
                fields = self._task_sections(task)
                db.execute("INSERT OR IGNORE INTO tasks VALUES (?, 0, 'in_progress', ?)",
                           (task, fields["进度"]))
            db.execute("INSERT INTO sessions VALUES (?, ?)", (ident, task))
            return {"backend": BACKEND, "session_id": ident, "memory": memory,
                    "task": self._task(db, task) if task is not None else None}

    def context(self, session):
        memory = self._memory()
        with self._store() as db:
            row = self._session(db, session)
            task = row["task_id"]
            return {"backend": BACKEND, "session_id": session, "memory": memory,
                    "task": self._task(db, task) if task is not None else None}

    def delivery_id(self, session, sequence):
        if type(sequence) is not int or not 1 <= sequence <= 999999:
            raise p.InputError("交付编号序号应为 1 至 999999")
        memory = self.context(session)["memory"]
        records = [record for content in memory for record in re.split(r"(?m)^ {4}### ", content)]
        definitions = [(match, record) for record in records for match in PREFIX.findall(record)]
        prefixes = {match for match, _ in definitions}
        if len(prefixes) != 1 or not all(NO_CONFLICT.search(record) for _, record in definitions):
            raise p.InputError("请审核并保留一条明确的个人交付编号前缀")
        return {"backend": BACKEND, "session_id": session,
                "delivery_id": f"{next(iter(prefixes))}-{sequence:03d}", "evidence": "runtime_personal_memory"}

    def _skill(self, session, name):
        with self._store() as db:
            self._session(db, session)
        if name not in self.skills:
            raise p.InputError("技能未在这个批次中批准")
        row = self.skills[name]
        raw = self._artifact(row["target_artifact"])
        with ZipFile(io.BytesIO(raw)) as archive:
            return row, {name: p.zip_read(archive, entry)
                         for name, entry in p.zip_index(archive).items()}

    def skill_context(self, session, name):
        row, files = self._skill(session, name)
        subset = {name: raw for name, raw in files.items() if not name.startswith("samples/")}
        if sum(map(len, subset.values())) > CONTEXT_LIMIT:
            raise p.InputError("技能上下文超限，请缩小批准范围")
        return {"backend": BACKEND, "skill": row["skill_name"], "evidence": "skill_context_for_host",
                "documents": {name: p.text(raw) for name, raw in subset.items()}}

    def invoke(self, session, name, text):
        if len(text.encode()) > CONTEXT_LIMIT or p.unsafe_text(text):
            raise p.PolicyError("技能输入超限或含待审核内容")
        row, files = self._skill(session, name)
        adapter = builtin(row)
        if adapter is None:
            raise p.InputError("该技能需要 Agent 宿主读取 skill-context 执行")
        result = adapter(files, text)
        return {"backend": BACKEND, "skill": name, "artifact_sha256": row["artifact_sha256"],
                "evidence": "local_skill_execution", "result": result}

    def _task(self, db, ident):
        fields = self._task_sections(ident)
        row = db.execute("SELECT revision, status, progress FROM tasks WHERE id = ?", (ident,)).fetchone()
        return {"asset_id": ident, **dict(row), "goal": fields["目标"],
                "already_done": fields["已执行及不得重做"],
                "next_step": fields["下一步"] if row["status"] != "completed" else None,
                "outputs": fields["产物"], "source": fields["来源"]}

    def advance(self, session, operation, revision, progress, completed=False):
        if (not OPERATION_ID.fullmatch(operation) or type(revision) is not int or not 0 <= revision < 1000000
                or not progress.strip() or len(progress.encode()) > 8192 or p.unsafe_text(progress)):
            raise p.InputError("续接记录格式无效或需要审核")
        state = "completed" if completed else "in_progress"
        with self._store() as db:
            task = self._session(db, session)["task_id"]
            if task is None:
                raise p.InputError("这个会话没有绑定旧任务")
            record = self._task(db, task)
            prior = db.execute(
                "SELECT revision, progress, status FROM events WHERE task_id=? AND operation_id=?",
                (task, operation)).fetchone()
            if prior is not None:
                if tuple(prior) != (revision + 1, progress, state):
                    raise p.InputError("该操作 ID 已用于另一份进度")
                return {"backend": BACKEND, "reused": True, "task": record}
            if record["revision"] != revision or record["status"] == "completed":
                raise p.InputError("旧任务状态已变化，请重新读取最新进度")
            db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                       (task, operation, revision + 1, progress, state))
            db.execute("UPDATE tasks SET revision=?, progress=?, status=? WHERE id=?",
                       (revision + 1, progress, state, task))
            return {"backend": BACKEND, "reused": False, "task": self._task(db, task)}


def sales(files, text):
    result = checks.weekly_sales(text.encode())
    if result["status"] == "ok":
        template = p.text(files["references/周报模板.md"]).strip()
        result["report"] = (template.replace("{{count}}", str(result["count"]))
                            .replace("{{amount}}", result["amount"])
                            .replace("{{anomalies}}", "、".join(result["anomalies"]) or "无"))
    return result


def research(files, text):
    try:
        records = p.json_read(text.encode())
        if not isinstance(records, list) or not 1 <= len(records) <= 50:
            raise ValueError
        for record in records:
            if (set(record) != {"title", "has_evidence"}
                    or not isinstance(record["title"], str) or not record["title"].strip()
                    or len(record["title"]) > 100 or type(record["has_evidence"]) is not bool):
                raise ValueError
    except (ValueError, TypeError, RecursionError) as exc:
        raise p.InputError("研究简报输入需要 title、has_evidence 组成的 JSON 数组") from exc
    template = p.text(files["references/简报格式.md"])
    marker = re.search(r"格式标记：[\w-]+", template)
    if marker is None:
        raise p.InputError("已安装的研究简报缺少模板标记")
    return {"accepted": [item["title"] for item in records if item["has_evidence"]],
            "review": [item["title"] for item in records if not item["has_evidence"]],
            "format": marker[0]}


# Bind executable adapters to the exact reviewed fixture payload, including resources.
BUILTIN = {
    "weekly-sales": ("0e56046a2ed7b1dc33200680fcc35c298c958af2434f664f299827b50cf4fd60", sales),
    "research-brief": ("643e4a5d98e498c66d2a7a75f378b251692932cebe652f787d0cd2a83de9eea4", research),
}


def builtin(row):
    entry = BUILTIN.get(row["skill_name"])
    return entry[1] if entry and entry[0] == row["payload_sha256"] else None
