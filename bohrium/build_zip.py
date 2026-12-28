"""Packs this folder into the plugin archive scix-figure-studio-<version>-win-x64.zip.

The Windows run-time libraries (about 100 MB, versions in bohrium/dependencies.json) are not in the repository. Take them from a
released archive first: python build_zip.py --vendor scix-figure-studio-1.16.3-win-x64.zip
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
SKIP_PARTS = {"__pycache__", ".DS_Store", "node_modules", ".git", ".venv", "dist"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp"}

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--vendor", type=Path, help="released archive to take bohrium/vendor from")
parser.add_argument("--output", type=Path, default=ROOT / "dist", help="folder for the archive")
parser.add_argument("--force", action="store_true", help="replace an archive of the same version")
args = parser.parse_args()

if args.vendor:
    with zipfile.ZipFile(args.vendor) as archive:
        archive.extractall(ROOT, [name for name in archive.namelist() if name.startswith("bohrium/vendor/")])
if not (ROOT / "bohrium" / "vendor").is_dir():
    sys.exit("bohrium/vendor is missing. Run again with --vendor <released archive>.")

version = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
out = args.output / f"scix-figure-studio-{version}-win-x64.zip"
if out.exists() and not args.force:
    sys.exit(f"{out.name} already exists. Raise the version in package.json, or use --force.")

# The workbench refuses to start with an incomplete core, so an incomplete list must fail here.
listed = set(json.loads((ROOT / "mcp" / "build-files.json").read_text(encoding="utf-8"))["files"])
modules = {p.relative_to(ROOT).as_posix() for p in (ROOT / "mcp" / "py").rglob("*.py") if "__pycache__" not in p.parts}
problems = [f"missing: {name}" for name in sorted(listed) if not (ROOT / name).is_file()]
problems += [f"not in build-files.json: {name}" for name in sorted(modules - listed)]
if problems:
    sys.exit("\n".join(problems))

files = [(p, p.relative_to(ROOT).as_posix()) for p in sorted(ROOT.rglob("*"))
         if p.is_file() and p != Path(__file__).resolve() and not SKIP_PARTS.intersection(p.relative_to(ROOT).parts) and p.suffix not in SKIP_SUFFIXES]
args.output.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
    for path, name in files:
        info = zipfile.ZipInfo(name, date_time=(2026, 12, 26, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        archive.writestr(info, path.read_bytes())
print(f"{out}\nversion={version} entries={len(files)} bytes={out.stat().st_size} sha256={hashlib.sha256(out.read_bytes()).hexdigest()}")
