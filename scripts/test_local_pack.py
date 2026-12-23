"""Offline archive tests. Fake Git's index so no repository is modified."""

from io import BytesIO
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import local_pack
else:
    import local_pack


class LocalPackTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.spec = dict(name=local_pack.NAME, version="1.2.3", files=["mcp", "!mcp/omit/**"])
        (self.root / "package.json").write_text(json.dumps(self.spec), encoding="utf8")

    def test_reproducible_members_and_isolation(self):
        allowed = {"package.json", "README.md", "LICENSE", "mcp/server.py"}
        excluded = {"AGENTS.md", "mcp/.env", "mcp/token.key", "mcp/credentials.json", "mcp/entry.log",
                    "mcp/projects/current.figureproj.json", "mcp/report.xlsx", "mcp/__pycache__/runtime",
                    "mcp/omit/example.txt", "mcp/node_modules/anything", "mcp/link.py"}
        names = sorted(allowed | excluded)
        for name in names + ["mcp/untracked.txt"]:
            path = self.root / name
            if name != "package.json":
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(name.encode())
        index = b"".join((("120000" if n == "mcp/link.py" else "100644") + " hash 0\t" +
                          n + "\0").encode() for n in names)
        with patch.object(local_pack.subprocess, "check_output", return_value=index) as git:
            first = local_pack.build(self.root, self.root)
            second_dir = self.root / "second"
            second_dir.mkdir()
            second = local_pack.build(self.root, second_dir)
            for call in git.call_args_list:
                self.assertEqual(call.args[0][:2], ["git", "ls-files"])
        self.assertEqual(first, second)
        self.assertEqual({f["path"] for f in first["files"]}, allowed)
        archive, profile = self.root / first["filename"], self.root / "profile"
        local_pack.stage(archive, first, profile)
        for name in allowed:
            actual = profile / "node_modules" / local_pack.NAME / name
            self.assertEqual(actual.read_bytes(), (self.root / name).read_bytes())
        with self.assertRaises(FileExistsError):
            local_pack.stage(archive, first, profile)

    def test_reject_changed_missing_or_unsafe_archive_entries(self):
        for i, name in enumerate(("package/../outside", "package/link", "package/changed", None)):
            with self.subTest(name=name):
                path = self.root / f"{i}.tgz"
                with tarfile.open(path, "w:gz") as archive:
                    if name:
                        entry = tarfile.TarInfo(name)
                        if i == 1:
                            entry.type = tarfile.SYMTYPE
                            entry.linkname = "../outside"
                        archive.addfile(entry, BytesIO())
                expected = dict(files=[dict(path=(name or "missing").removeprefix("package/"), sha256="bad")])
                with self.assertRaises(ValueError):
                    local_pack.stage(path, expected, self.root / f"profile-{i}")
