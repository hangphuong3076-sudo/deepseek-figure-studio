"""Build a reproducible local TGZ from this project's tracked package allowlist."""

from base64 import b64encode
from fnmatch import fnmatchcase
import gzip
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
import subprocess
import tarfile


NAME = "dsh-figure-studio"


def _safe_name(name):
    return all(part not in ("", ".", "..") for part in name.split("/")) and not re.search(r"[:\\]", name)


def _tracked_files(root, patterns):
    # Only literal files / directory roots appear in the project's positive list.
    roots = {"package.json", "README.md", "LICENSE"}
    exclude = []
    for pattern in patterns:
        if pattern.startswith("!"):
            exclude.append(pattern[1:])
        elif _safe_name(pattern) and not any(c in pattern for c in "*?["):
            roots.add(pattern)
        else:
            raise ValueError(f"不支持的本地打包范围 {pattern!r}")
    entries = subprocess.check_output(["git", "ls-files", "-z", "--stage"], cwd=root)
    for record in entries.decode("utf8").split("\0"):
        if not record:
            continue
        info, name = record.split("\t", 1)
        mode, _, stage = info.split()
        if stage != "0":
            raise ValueError("存在未合并的 Git 文件")
        if mode not in ("100644", "100755") or not _safe_name(name):
            continue
        if not any(name == r or name.startswith(r + "/") for r in roots):
            continue
        if any(fnmatchcase(name, p) or fnmatchcase("/" + name, p) for p in exclude):
            continue
        path = PurePosixPath(name.lower())
        if any(p.startswith(".") or p in {"__pycache__", "node_modules", "projects", "dist", "secrets"}
               for p in path.parts):
            continue
        if path.suffix in (".log", ".pyc", ".pyo", ".tmp", ".bak", ".env", ".key", ".pem", ".p12", ".pfx"):
            continue
        if path.stem in ("credentials", "secrets", "secret", "id_rsa", "id_ed25519"):
            continue
        if path.name.endswith(".figureproj.json") and not name.startswith("examples/teaching/teaching-c0"):
            continue
        if path.suffix in (".xls", ".xlsx", ".xlsm", ".csv", ".tsv") and not (
            name.startswith("mcp/fixtures/instruments/") or name == "examples/sample.csv"
        ):
            continue
        source = root / name
        if source.is_symlink() or source.resolve() != source or not source.is_file():
            raise ValueError(f"工作区文件缺失或指向链接 {name}")
        yield name, source, int(mode[-3:], 8)


def build(root, dest):
    root = root.resolve()
    manifest = root / "package.json"
    if manifest.is_symlink():
        raise ValueError("package.json 不能是链接")
    spec = json.loads(manifest.read_bytes())
    if spec["name"] != NAME or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", spec["version"]):
        raise ValueError("插件名称或版本不符合本地包格式")
    target = dest / f"{NAME}-{spec['version']}.tgz"
    files = []
    with target.open("xb") as stream, gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for name, source, mode in _tracked_files(root, spec["files"]):
                data = source.read_bytes()
                entry = tarfile.TarInfo("package/" + name)
                entry.mode, entry.size = mode, len(data)
                archive.addfile(entry, BytesIO(data))
                files.append(dict(path=name, sha256=hashlib.sha256(data).hexdigest()))
    digest = b64encode(hashlib.sha512(target.read_bytes()).digest()).decode("ascii")
    return dict(filename=target.name, integrity="sha512-" + digest, files=files)


def stage(tar, package, profile):
    """Write only files verified against the just-built manifest into a fresh profile."""
    if not profile.resolve().is_relative_to(tar.parent.resolve()):
        raise ValueError("本地测试目录不属于本次打包目录")
    expected = {"package/" + f["path"]: f["sha256"] for f in package["files"]}
    profile.mkdir(parents=True, exist_ok=False)
    plugin = profile / "node_modules" / NAME
    plugin.mkdir(parents=True)
    with tarfile.open(tar, "r:gz") as archive:
        for entry in archive:
            if entry.name not in expected or not _safe_name(entry.name) or not entry.isfile():
                raise ValueError(f"归档存在非预期文件 {entry.name!r}")
            data = archive.extractfile(entry).read()
            if hashlib.sha256(data).hexdigest() != expected.pop(entry.name):
                raise ValueError(f"归档内容不一致 {entry.name}")
            out = plugin / entry.name.removeprefix("package/")
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("xb") as stream:
                stream.write(data)
    if expected:
        raise ValueError(f"归档缺少 {len(expected)} 个预期文件")
