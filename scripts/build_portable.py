#!/usr/bin/env python3
"""Build the Windows x64, self-contained portable ZIP."""

import hashlib
import json
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist"
PYTHON_VERSION = "3.13.7"
NODE_VERSION = "22.19.0"
NODE_ARCHIVE = f"node-v{NODE_VERSION}-win-x64.zip"


def command(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def download(url, path):
    print("GET", url)
    urllib.request.urlretrieve(url, path)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_node_archive(path):
    source = f"https://nodejs.org/dist/v{NODE_VERSION}/"
    with urllib.request.urlopen(source + "SHASUMS256.txt") as response:
        lines = response.read().decode("ascii").splitlines()
    expected = next(line.split()[0] for line in lines if line.split()[-1] == NODE_ARCHIVE)
    actual = sha256(path)
    if actual.lower() != expected.lower():
        raise RuntimeError(f"Node SHA-256 mismatch: expected {expected}, got {actual}")
    print(f"Node {NODE_VERSION} SHA-256 verified: {actual}")


def app_files():
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    paths = {Path(name) for name in raw.decode("utf-8").split("\0") if name}
    paths.update(Path(name) for name in (
        "LICENSE", "THIRD_PARTY_NOTICES.md", "host-log.js", "install.bat",
        "mcp/py/applog.py", "scripts/launch-python.mjs"))
    for rel in sorted(paths, key=lambda item: item.as_posix()):
        name = rel.as_posix()
        parts = rel.parts
        if not (ROOT / rel).is_file():
            continue
        if parts[0] in ("AGENTS.md", ".gitignore", ".gitattributes", ".git", ".archify", ".venv", ".tools", "dist", "runtime",
                        "tests", "示例数据"):
            continue
        if name == "docs/changes-2026-11-12-to-v1.2.0.md":
            continue
        if parts[0] == "docs" and (len(parts) > 1 and
                                  (parts[1] == "optimization" or parts[1].startswith("review-"))):
            continue
        if parts[0] == "scripts" and len(parts) > 1 and parts[1] == "ai_eval":
            continue
        if parts[0] == "mcp" and rel.name.startswith("test_") and rel.suffix == ".py":
            continue
        if rel.suffix in (".pyc", ".pyo", ".log", ".tmp", ".bak"):
            continue
        if "__pycache__" in parts or "projects" in parts or "fixtures" in parts:
            continue
        yield rel


def make_launcher():
    return r"""@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "FIGURE_PYTHON=%~dp0runtime\python\python.exe"
set "FIGURE_NODE=%~dp0runtime\node\node.exe"
"%FIGURE_PYTHON%" mcp\native_viewer.py --serve
if errorlevel 1 (
  echo [错误] 工作台启动失败。请运行 runtime\python\python.exe scripts\doctor.py 检查依赖。
  pause
  exit /b 1
)
endlocal
"""


def build():
    package_version = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
    name = f"DeepSeekFigureStudio-{package_version}-win64-portable"
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="portable-stage-", dir=OUT) as temp:
        stage = Path(temp) / name
        runtime = stage / "runtime"
        python_dir = runtime / "python"
        node_dir = runtime / "node"
        stage.mkdir()
        python_dir.mkdir(parents=True)
        node_dir.mkdir(parents=True)

        for rel in app_files():
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, target)

        (stage / "启动工作台.bat").write_text(make_launcher(), encoding="utf-8")
        plugin_path = stage / "plugin.json"
        plugin = json.loads(plugin_path.read_text(encoding="utf-8"))
        plugin["mcpServers"]["figure"] = {
            "command": "./runtime/node/node.exe",
            "args": ["./scripts/launch-python.mjs", "./mcp/server.py"],
        }
        plugin["viewer"] = {
            "command": "./runtime/node/node.exe",
            "args": ["./scripts/launch-python.mjs", "./mcp/viewer.py", "--port", "8770"],
            "url": "http://127.0.0.1:8770/",
        }
        plugin_path.write_text(json.dumps(plugin, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")

        uv = shutil.which("uv")
        if not uv:
            local_uv = ROOT / ".tools" / "uv" / "uv.exe"
            if local_uv.is_file():
                uv = str(local_uv)
        if not uv:
            raise RuntimeError("uv is required on PATH or in .tools/uv/uv.exe")
        python_store = Path(temp) / "managed-python"
        command(uv, "python", "install", PYTHON_VERSION, "--install-dir", str(python_store),
                "--no-bin")
        interpreters = list(python_store.rglob("python.exe"))
        if not interpreters:
            raise RuntimeError("uv did not install a Windows python.exe")
        shutil.copytree(interpreters[0].parent, python_dir, dirs_exist_ok=True)

        requirements = Path(temp) / "requirements.txt"
        command(uv, "--quiet", "export", "--frozen", "--extra", "desktop", "--no-emit-project",
                "--format", "requirements.txt", "--output-file", str(requirements))
        command(uv, "pip", "install", "--quiet", "--python", str(python_dir / "python.exe"),
                "--require-hashes", "--break-system-packages", "-r", str(requirements))

        node_zip = Path(temp) / NODE_ARCHIVE
        download(f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE}", node_zip)
        verify_node_archive(node_zip)
        with zipfile.ZipFile(node_zip) as archive:
            for member, target_name in (("node.exe", "node.exe"), ("LICENSE", "LICENSE.txt")):
                path = f"node-v{NODE_VERSION}-win-x64/{member}"
                with archive.open(path) as source, (node_dir / target_name).open("wb") as target:
                    shutil.copyfileobj(source, target)

        zip_path = OUT / f"{name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as archive:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    archive.write(path, f"{name}/{path.relative_to(stage).as_posix()}")
        digest = sha256(zip_path)
        checksum_path = zip_path.with_suffix(zip_path.suffix + ".sha256")
        checksum_path.write_text(f"{digest}  {zip_path.name}\n", encoding="ascii")
        print(json.dumps({
            "zip": str(zip_path),
            "sha256_file": str(checksum_path),
            "sha256": digest,
            "bytes": zip_path.stat().st_size,
            "python": PYTHON_VERSION,
            "node": NODE_VERSION,
        }, ensure_ascii=False))


if __name__ == "__main__":
    build()
