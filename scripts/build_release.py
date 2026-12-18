#!/usr/bin/env python3
"""Build a deterministic public source kit from an explicit project allowlist."""
from __future__ import annotations

import argparse
import hashlib
import re
import stat
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
TOP = ("README.md", "SECURITY.md", "CONTRIBUTING.md", "pyproject.toml", "uv.lock",
       "wb2doubao", ".gitignore", ".github/workflows/ci.yml")
PUBLIC = ("docs", "schemas", "skills/wb2doubao", "src/wb2doubao", "tests", "scripts",
          "examples/weekly-sales", "examples/invalid", "examples/agent-handover")
SUFFIXES = {".md", ".py", ".csv", ".json", ".txt", ".yaml", ".yml"}


def members():
    for name in TOP:
        yield ROOT / name
    for prefix in PUBLIC:
        for path in sorted((ROOT / prefix).rglob("*")):
            relevant = path.relative_to(ROOT / prefix)
            if path.is_symlink():
                raise ValueError(f"symbolic link: {prefix}")
            if (path.is_file() and path.suffix in SUFFIXES
                    and all(not part.startswith(".") and part != "__pycache__" for part in relevant.parts)):
                yield path


def checksum(raw):
    return hashlib.sha256(raw).hexdigest()


def build(out):
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("release version is not a stable three-part string")
    out.mkdir(parents=True, exist_ok=True)
    destination = out / f"wb2doubao-{version}-github-candidate.zip"
    public = {}
    for path in members():
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("unexpected public file type or size")
        relative = path.relative_to(ROOT).as_posix()
        public[relative] = path.read_bytes()
    if not all(any(name.startswith(prefix + "/") for name in public) for prefix in PUBLIC):
        raise ValueError("public release tree is incomplete")
    inventory = "".join(f"{checksum(raw)}  {name}\n" for name, raw in sorted(public.items()))
    public["MANIFEST.sha256"] = inventory.encode()
    temporary = destination.with_suffix(".tmp")
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for name, raw in sorted(public.items()):
                mode = 0o755 if name == "wb2doubao" else 0o644
                info = ZipInfo(f"wb2doubao-{version}/{name}")
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode) << 16
                info.compress_type = ZIP_DEFLATED
                archive.writestr(info, raw, compresslevel=6)
        with ZipFile(temporary) as archive:
            if archive.testzip() is not None or len(archive.namelist()) != len(public):
                raise ValueError("public release ZIP failed verification")
            for name, raw in public.items():
                if archive.read(f"wb2doubao-{version}/{name}") != raw:
                    raise ValueError("public release bytes failed verification")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    digest = destination.with_suffix(".zip.sha256")
    digest.write_text(f"{checksum(destination.read_bytes())}  {destination.name}\n")
    return destination, digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    for path in build(args.out):
        print(path)
