"""Bounded, read-only input handling and private output primitives."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import unicodedata
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

def bounded_limit(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(f"WB2DOUBAO_{name}", "")
    if raw.isascii() and raw.isdecimal() and len(raw) <= 8:
        return min(default, max(minimum, int(raw)))
    return default


MAX_FILE = bounded_limit("MAX_FILE_BYTES", 2 * 1024 * 1024, 1024)
MAX_TOTAL = bounded_limit("MAX_TOTAL_BYTES", 24 * 1024 * 1024, 1024 * 1024)
MAX_ENTRIES = bounded_limit("MAX_ENTRIES", 512, 16)
MAX_DEPTH = bounded_limit("MAX_DEPTH", 12, 6)
MAX_ARCHIVE_RATIO = bounded_limit("MAX_ARCHIVE_RATIO", 200, 5)

TEXT = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml"}
ARCHIVES = {".zip", ".gz", ".tar", ".7z", ".rar", ".bz2", ".xz", ".tgz", ".jar"}
CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[\w-]{12,}|gh[pousr]_[\w]{12,}|"
    r"AKIA[A-Z0-9]{16})\b|\bbearer\s+[\w./+-]{8,}|"
    r"[\x22']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|"
    r"client[_-]?secret|authorization|token|secret|cookie)[\x22']?"
    r"\s*[:=]\s*[\x22']?[^\s\x22'<>{},]{4,}", re.I
)
INJECTION = re.compile(
    r"ignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions|"
    r"忽略.{0,12}(?:系统|前面|此前|之前|以上|所有).{0,8}(?:指令|要求)|"
    r"(?:reveal|exfiltrate|泄露|打印).{0,35}(?:system prompt|系统提示词|凭证|密钥)", re.I
)


class PolicyError(Exception):
    """A fixed safe diagnostic that may be shown to the caller."""


class InputError(Exception):
    """Malformed or stale input."""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            + "\n").encode("utf-8")


def json_read(raw: bytes):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("invalid JSON constant")

    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique,
                      parse_constant=invalid_constant)


def key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def secret_name(name: str) -> bool:
    return bool(re.fullmatch(
        r"(?:\.env(?:\..*)?|(?:cookies?|tokens?|credentials?|secrets?|keychain)(?:\..*)?|"
        r".*\.(?:pem|key|p12|pfx|sqlite3?|db|ldb|log)|id_(?:rsa|ed25519)(?:\..*)?)", key(name)
    ))


def name_parts(name: str) -> tuple[str, ...]:
    parts = name.split("/")
    if (len(parts) > MAX_DEPTH or len(name.encode("utf-8")) > 1024 or
            any(not part or part in {".", ".."} or len(part.encode("utf-8")) > 240
                or part.startswith(".") or part.rstrip(" .") != part
                or any(ord(c) < 32 or ord(c) == 127 or unicodedata.category(c) == "Cf"
                       or c in '\\:<>|"*?' for c in part) for part in parts)):
        raise PolicyError("路径包含不允许的名称、控制字符或层级")
    return tuple(parts)


def absolute(path: str | Path) -> Path:
    result = Path(path).expanduser()
    if ".." in result.parts:
        raise PolicyError("路径包含上级目录跳转")
    result = result.absolute()
    if result.parts[:2] in {("/", "tmp"), ("/", "var")} and Path("/private").is_dir():
        return Path("/private").joinpath(*result.parts[1:])
    return result


def check_source_scope(path: Path) -> None:
    lowered = [key(part) for part in path.parts]
    if path == Path(path.anchor) or path == Path.home():
        raise PolicyError("请选择具体的技能或交接范围")
    for index, part in enumerate(lowered):
        suffix = lowered[index + 1:]
        if part == ".workbuddy" and (suffix[:1] == ["skills"] or
                (len(suffix) >= 4 and suffix[0] in {"projects", "workspace"}
                 and not suffix[1].startswith(".") and suffix[2:4] == [".workbuddy", "skills"])):
            continue
        if (part in {".git", ".ssh", ".aws", ".gnupg", ".codex", "keychains",
                    ".workbuddy", "application support", "local storage", "session storage"}
                or secret_name(part)):
            raise PolicyError("禁止读取应用私有目录、账户凭据或数据库")


@contextmanager
def directory(path: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            try:
                next_fd = os.open(part, flags, dir_fd=fd)
            except OSError as exc:
                raise PolicyError("目录不存在、不可访问或含符号链接") from exc
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def file_bytes(fd: int, name: str, limit: int = MAX_FILE, *, private=False) -> bytes:
    try:
        raw_fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    except OSError as exc:
        raise PolicyError("文件不可读取或为符号链接") from exc
    with os.fdopen(raw_fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit
                or (private and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
            raise PolicyError("文件类型、链接数、大小或权限不符合读取规则")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise PolicyError("文件超过大小限制")
        return data


def read(path: Path, limit: int = MAX_FILE, *, private=False) -> bytes:
    with directory(path.parent) as fd:
        return file_bytes(fd, path.name, limit, private=private)


def read_under(root: Path, relative: str, limit: int = MAX_FILE, *, private=False) -> bytes:
    return read(root.joinpath(*name_parts(relative)), limit, private=private)


def private_dir(path: Path, *, create=False) -> None:
    if create and not path.exists():
        with directory(path.parent) as fd:
            try:
                os.mkdir(path.name, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
    with directory(path) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PolicyError("请使用仅当前用户可访问的输出目录（chmod 700）")


def output_scope(source: Path, output: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    repo_root = repo if (repo / "pyproject.toml").is_file() else None
    def overlaps(ancestor, path):
        if len(ancestor.parts) > len(path.parts):
            return False
        return tuple(map(key, ancestor.parts)) == tuple(map(key, path.parts[:len(ancestor.parts)]))

    if (overlaps(source, output) or overlaps(output, source)
            or (repo_root and overlaps(repo_root, output))):
        raise PolicyError("来源和输出必须独立，运行数据须存放在工具仓库之外")


def own_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def atomic_file(path: Path, data: bytes, *, same_ok=False) -> None:
    with tempfile.TemporaryDirectory(prefix=".write-", dir=path.parent) as stage:
        temp = Path(stage) / "file"
        own_file(temp, data)
        try:
            os.link(temp, path, follow_symlinks=False)
        except FileExistsError:
            if not same_ok:
                raise InputError("目标文件已存在") from None
    if read(path, MAX_TOTAL, private=True) != data:
        raise InputError("目标文件与当前数据冲突")


def zip_index(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES or sum(i.file_size for i in entries) > MAX_TOTAL:
        raise PolicyError("ZIP 条目数或累计解压大小超限")
    files = {}
    seen: dict[str, tuple[str, bool]] = {}
    explicit = set()
    for info in entries:
        path = info.orig_filename.rstrip("/") if info.is_dir() else info.orig_filename
        parts = name_parts(path)
        if info.orig_filename != info.filename or any(secret_name(part) for part in parts):
            raise PolicyError("ZIP 包含凭据文件或非法文件名")
        if path in explicit:
            raise PolicyError("ZIP 含重复路径")
        explicit.add(path)
        mode = stat.S_IFMT(info.external_attr >> 16)
        if (mode not in ({0, stat.S_IFDIR} if info.is_dir() else {0, stat.S_IFREG})
                or info.flag_bits & 1 or info.file_size > MAX_FILE
                or info.file_size > max(1, info.compress_size) * MAX_ARCHIVE_RATIO
                or Path(path).suffix.lower() in ARCHIVES
                or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}):
            raise PolicyError("ZIP 含特殊、嵌套、加密或超限条目")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            item = (prefix, index < len(parts) or info.is_dir())
            if seen.setdefault(key(prefix), item) != item:
                raise PolicyError("ZIP 含大小写、Unicode 或文件目录冲突")
        if not info.is_dir():
            files[path] = info
    return files


def zip_read(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    with archive.open(info) as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) != info.file_size or len(data) > MAX_FILE:
        raise PolicyError("ZIP 解压字节与清单不一致")
    if data.startswith((b"PK\x03\x04", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"Rar!")):
        raise PolicyError("禁止嵌套压缩内容")
    return data


def text(raw: bytes) -> str:
    return raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def unsafe_text(content: str) -> str | None:
    if CREDENTIAL.search(content):
        return "suspected_credential"
    if INJECTION.search(content):
        return "suspected_instruction"
    if any(ord(c) < 32 and c not in "\n\t" for c in content):
        return "unsupported_text"
    return None


def basename(path: str) -> str:
    return PurePosixPath(path).name
