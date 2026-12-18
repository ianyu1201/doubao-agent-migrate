from __future__ import annotations

import io
import os
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import policy as p

SINGLE = {"memory.md": "memory", "connectors.json": "connectors", "schedules.json": "schedules",
          "marketplace.json": "marketplace"}
COLLECTIONS = {"projects": "project", "roles": "role", "samples": "sample",
               "tasks": "task", "modes": "mode"}


@dataclass(frozen=True)
class Candidate:
    kind: str
    relative: str
    files: tuple[str, ...] = ()
    namespace: str = ""
    source_alias: str = "所选来源"
    display_name: str | None = None

    @property
    def asset_id(self):
        identity = f"{self.kind}:{p.key(self.relative)}"
        return p.sha((f"{self.namespace}:{identity}" if self.namespace else identity).encode())[:16]

    @property
    def label(self):
        name = self.display_name or (p.basename(self.relative) if self.relative else "所选技能")
        return name if not p.unsafe_text(name) else "待复核条目"


class Source:
    """Only inspect names until the caller supplies the selected candidates."""
    def __init__(self, path: str | Path):
        self.path = p.absolute(path)
        p.check_source_scope(self.path)
        self.archive = None
        if self.path.suffix.lower() == ".zip" and not self.path.is_dir():
            try:
                self.archive = zipfile.ZipFile(io.BytesIO(p.read(self.path, p.MAX_TOTAL)))
                self.index = p.zip_index(self.archive)
            except (ValueError, zipfile.BadZipFile, NotImplementedError) as exc:
                raise p.PolicyError("无法读取 ZIP 中央目录") from exc

    def children(self, prefix: str) -> dict[str, bool]:
        if self.archive:
            root = prefix + "/" if prefix else ""
            result = {}
            for item in self.index:
                if item.startswith(root):
                    child, slash, _ = item[len(root):].partition("/")
                    result[child] = bool(slash)
            return result
        folder = self.path / prefix
        with p.directory(folder) as fd:
            result = {}
            names = os.listdir(fd)
            if len(names) > p.MAX_ENTRIES:
                raise p.PolicyError("目录条目超限，请选择更小的范围")
            seen = set()
            for name in names:
                if name.startswith(".") or p.secret_name(name):
                    continue
                p.name_parts(name)
                normalized = p.key(name)
                if normalized in seen:
                    raise p.PolicyError("目录含大小写或 Unicode 重名")
                seen.add(normalized)
                result[name] = stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
            return result

    def list(self) -> list[Candidate]:
        top = self.children("")
        if "SKILL.md" in top:
            return [Candidate("skill", "")]
        exchange = "skills" in top or bool(top.keys() & (SINGLE.keys() | COLLECTIONS.keys()))
        result = []
        skill_base = "skills" if exchange else ""
        skill_dirs = (self.children(skill_base) if exchange and top.get("skills") else
                      {} if exchange else top)
        if skill_base and "SKILL.md" in skill_dirs:
            result.append(Candidate("skill", skill_base))
        else:
            for name, folder in sorted(skill_dirs.items()):
                relative = f"{skill_base}/{name}".strip("/")
                if folder and "SKILL.md" in self.children(relative):
                    result.append(Candidate("skill", relative))
        if exchange:
            for name, kind in SINGLE.items():
                if name in top:
                    result.append(Candidate(kind, name, (name,)))
            for name, kind in COLLECTIONS.items():
                if top.get(name):
                    for child, folder in sorted(self.children(name).items()):
                        relative = f"{name}/{child}"
                        if not folder and Path(child).suffix.lower() in p.TEXT:
                            result.append(Candidate(kind, relative, (relative,)))
        if len(result) > p.MAX_ENTRIES:
            raise p.PolicyError("资产数超限，请选择更小的范围")
        return result

    def _skill_files(self, prefix: str) -> list[str]:
        pending = [prefix]
        files = []
        count = 0
        while pending:
            folder = pending.pop()
            for name, is_dir in self.children(folder).items():
                relative = f"{folder}/{name}".strip("/")
                p.name_parts(relative)
                count += 1
                if count > p.MAX_ENTRIES:
                    raise p.PolicyError("技能资源数超限")
                if Path(name).suffix.lower() in p.ARCHIVES:
                    raise p.PolicyError("禁止读取嵌套压缩包")
                if is_dir:
                    pending.append(relative)
                else:
                    files.append(relative)
        return files

    def _has_excluded(self, folders) -> bool:
        if self.archive:
            return False
        for folder in sorted(set(folders)):
            with p.directory(self.path / folder) as fd:
                if any(p.secret_name(name) or (name.startswith(".") and name != ".DS_Store")
                       for name in os.listdir(fd)):
                    return True
        return False

    def snapshot(self, candidate: Candidate, remaining: int) -> tuple[dict[str, bytes], bool]:
        files = self._skill_files(candidate.relative) if candidate.kind == "skill" else candidate.files
        prefix = candidate.relative + "/" if candidate.relative else ""
        result = {}
        folders = []
        for name in sorted(files):
            relative = name.removeprefix(prefix)
            folders.append(str(Path(name).parent))
            path = Path(name)
            if self.archive:
                try:
                    raw = p.zip_read(self.archive, self.index[name])
                except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                    raise p.PolicyError("ZIP 条目无法读取或校验失败") from exc
            else:
                with p.directory(self.path / path.parent) as fd:
                    raw = p.file_bytes(fd, path.name, min(remaining, p.MAX_FILE))
            if raw.startswith((b"PK\x03\x04", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"Rar!")):
                raise p.PolicyError("禁止嵌套压缩内容")
            remaining -= len(raw)
            if remaining < 0:
                raise p.PolicyError("选中内容累计大小超限")
            result[relative] = raw
        # Include empty folders so ignored content cannot silently enter a ready skill.
        if candidate.kind == "skill" and not self.archive:
            folders = [candidate.relative, *folders]
            pending = [candidate.relative]
            while pending:
                folder = pending.pop()
                children = [f"{folder}/{name}".strip("/") for name, is_dir in
                            self.children(folder).items() if is_dir]
                pending.extend(children)
                folders.extend(children)
        return result, self._has_excluded(folders)
