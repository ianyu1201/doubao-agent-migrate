"""Discover WorkBuddy file candidates and combine selected roots in one plan."""
from __future__ import annotations

import os
import stat
from dataclasses import replace
from pathlib import Path

from . import policy as p
from .source import Candidate, Source

DEFAULT_ROOT = Path.home() / ".workbuddy"


def names(folder):
    with p.directory(folder) as fd:
        entries = sorted(os.listdir(fd), key=p.key)
        if len(entries) > p.MAX_ENTRIES:
            raise p.PolicyError("候选目录条目超限，请选更小的项目范围")
        visible = [(name, os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode) for name in entries
                   if (not name.startswith(".") and not p.secret_name(name))]
    if len({p.key(name) for name, _ in visible}) != len(visible):
        raise p.PolicyError("候选目录含大小写或 Unicode 重名")
    return visible


def present(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def detected_workspaces(root):
    """Look one level deep using marker existence only."""
    result = []
    seen = set()
    standard = (Path.home() / "Workbuddy", Path.home() / "WorkBuddy AI") if root == DEFAULT_ROOT else ()
    for parent in (*standard, root / "workspace", root / "projects"):
        marker = present(parent)
        if marker is None or not stat.S_ISDIR(marker.st_mode):
            continue
        for name, mode in names(parent):
            if not stat.S_ISDIR(mode):
                continue
            candidate = parent / name
            flags = [present(candidate / item) for item in (".workbuddy", "MEMORY.md", "AGENTS.md")]
            if any(flag and not stat.S_ISLNK(flag.st_mode) for flag in flags):
                identity = candidate.lstat()
                marker_id = (identity.st_dev, identity.st_ino)
                if marker_id not in seen:
                    seen.add(marker_id)
                    result.append(candidate)
    return result


class AgentSource:
    def __init__(self, root, *, workspaces=(), exchanges=()):
        self.path = p.absolute(root)
        if self.path.name != ".workbuddy":
            raise p.PolicyError("WorkBuddy 数据根应为明示的 .workbuddy 目录")
        p.check_source_scope(self.path / "skills")
        with p.directory(self.path):
            pass
        self.workspaces = tuple(sorted({p.absolute(item) for item in workspaces}))
        self.exchanges = tuple(sorted({p.absolute(item) for item in exchanges}))
        self.roots = (self.path, *self.workspaces, *self.exchanges)
        self._lookup = {}
        self.locations = {}

    def _alias(self, folder, title):
        return title + "-" + p.sha(str(folder).encode())[:8]

    def _add(self, candidate, origin, owner, alias, label=None):
        public = replace(candidate, namespace=self._alias(owner, "source"),
                         source_alias=alias, display_name=label)
        if public.asset_id in self._lookup:
            raise p.PolicyError("资产来源重叠，请每个来源只选择一次")
        self._lookup[public.asset_id] = public, origin, candidate
        return public

    def _source(self, path, owner, alias):
        if not present(path):
            return []
        source = Source(path)
        return [self._add(item, source, owner, alias) for item in source.list()]

    def _native_text(self, folder, owner, alias, kind, label, fixed=None):
        if not present(folder):
            return []
        result = []
        for name, mode in names(folder):
            if fixed is not None and name != fixed:
                continue
            if Path(name).suffix.lower() != ".md" or not stat.S_ISREG(mode):
                continue
            p.name_parts(name)
            candidate = Candidate(kind, name, (name,))
            result.append(self._add(candidate, folder, owner, alias, label))
        return result

    def list(self):
        self._lookup.clear()
        found = self._source(self.path / "skills", self.path / "skills", "WorkBuddy 本机技能")
        found += self._native_text(self.path / "memory", self.path / "memory", "WorkBuddy 本机记忆",
                                   "native_memory", "本机记忆候选")
        for workspace in self.workspaces:
            # WorkBuddy project/workspace roots are selected explicitly. Children are narrowly scoped.
            if workspace.parent in {self.path / "projects", self.path / "workspace"}:
                p.name_parts(workspace.name)
                if p.secret_name(workspace.name):
                    raise p.PolicyError("禁止选择私有内部目录")
            else:
                p.check_source_scope(workspace)
            with p.directory(workspace):
                pass
            alias = self._alias(workspace, "工作区")
            self.locations[alias] = workspace
            marker = workspace / ".workbuddy"
            found += self._source(marker / "skills", marker / "skills", alias)
            found += self._native_text(marker / "memory", marker / "memory", alias,
                                       "workspace_memory", "工作区记忆候选")
            found += self._native_text(marker, marker, alias, "workspace_memory",
                                       "工作区记忆候选", "MEMORY.md")
            found += self._native_text(workspace, workspace, alias, "workspace_memory",
                                       "工作区记忆候选", "MEMORY.md")
            found += self._native_text(workspace, workspace, alias, "workspace_policy",
                                       "工作区规则候选", "AGENTS.md")
        for exchange in self.exchanges:
            if not present(exchange):
                raise p.InputError("指定的交接来源不存在")
            alias = self._alias(exchange, "已审核交接来源")
            self.locations[alias] = exchange
            found += self._source(exchange, exchange, alias)
        if len(found) > p.MAX_ENTRIES:
            raise p.PolicyError("合集条目超限，请选更小的项目范围")
        return found

    def snapshot(self, candidate, remaining):
        _, source, origin = self._lookup[candidate.asset_id]
        if isinstance(source, Source):
            return source.snapshot(origin, remaining)
        return {origin.relative: p.read_under(source, origin.relative, min(remaining, p.MAX_FILE))}, False


def locations(root=DEFAULT_ROOT):
    root = p.absolute(root)
    agent = AgentSource(root, workspaces=detected_workspaces(root))
    items = agent.list()
    workspace_memories = {item.source_alias for item in items if item.kind == "workspace_memory"}
    return {"stage": "agent_inventory", "evidence": "local_metadata_only",
            "locations": [
                {"kind": "skill", "location": "~/.workbuddy/skills", "status": "located",
                 "candidates": sum(item.kind == "skill" and item.source_alias == "WorkBuddy 本机技能" for item in items)},
                {"kind": "native_memory", "location": "~/.workbuddy/memory", "status": "candidate_scope_unverified",
                 "candidates": sum(item.kind == "native_memory" for item in items)},
                {"kind": "workspace_memory", "location": "候选工作区/.workbuddy/memory 或工作区 MEMORY.md",
                 "status": "located", "workspaces": len(workspace_memories)},
                {"kind": "mode", "location": "客户端模式配置，需通过公开入口或已审核交接",
                 "status": "source_format_unverified", "settings_present": bool(present(root / "settings.json"))},
                {"kind": "task", "location": "~/.workbuddy/{projects,workspace,sessions} 和本机工作区",
                 "status": "task_record_format_unverified", "sessions_present": bool(present(root / "sessions")),
                 "sessions_entries": len(names(root / "sessions")) if present(root / "sessions") else None,
                 "private_store_present": bool(present(root / "workbuddy.db"))},
            ],
            "workspaces": sorted(agent.locations),
            "assets": [{"asset_id": item.asset_id, "kind": item.kind, "source_alias": item.source_alias,
                        "name": item.label} for item in items]}
