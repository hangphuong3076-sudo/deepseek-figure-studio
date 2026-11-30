import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import server


class StartupResolutionTests(unittest.TestCase):
    def test_python_launcher_resolution_order(self):
        launcher = (ROOT / "scripts" / "launch-python.mjs").as_uri()
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            path_dir = base / "path"
            path_dir.mkdir()
            if os.name == "nt":
                relative = [
                    Path(".venv/Scripts/python.exe"),
                    Path("runtime/python/python.exe"),
                    Path("path/python.exe"),
                ]
            else:
                relative = [
                    Path(".venv/bin/python"),
                    Path("runtime/python/bin/python"),
                    Path("path/python"),
                ]
            candidates = [base / item for item in relative]
            for candidate in candidates:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.touch()
            code = (
                f"import {{ resolvePython }} from {json.dumps(launcher)};"
                "const base=process.argv[1], pathValue=process.argv[2];"
                "const run=(env={})=>console.log(resolvePython(base,"
                "{PATH:pathValue,...env}));"
                "run({FIGURE_PYTHON:'explicit-python'});"
                "run();"
                "const fs=await import('node:fs');"
                f"fs.unlinkSync({json.dumps(str(candidates[0]))});run();"
                f"fs.unlinkSync({json.dumps(str(candidates[1]))});run();"
            )
            result = subprocess.run(
                ["node", "--input-type=module", "-e", code, str(base), str(path_dir)],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(result.stdout.splitlines(), [
                "explicit-python", str(candidates[0]), str(candidates[1]),
                str(candidates[2]),
            ])

    def test_server_node_resolution_order(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mcp_dir = root / "mcp"
            runtime = root / "runtime" / "node" / "node.exe"
            tools = root / ".tools" / "node" / "node.exe"
            runtime.parent.mkdir(parents=True)
            tools.parent.mkdir(parents=True)
            runtime.touch()
            tools.touch()
            with mock.patch.object(server, "PLUGIN_DIR", mcp_dir), \
                    mock.patch.dict(os.environ, {"FIGURE_NODE": "explicit-node"}, clear=True), \
                    mock.patch.object(server.shutil, "which", return_value="path-node"):
                self.assertEqual(server._resolve_node(), "explicit-node")
            with mock.patch.object(server, "PLUGIN_DIR", mcp_dir), \
                    mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(server.shutil, "which", return_value="path-node"):
                self.assertEqual(server._resolve_node(), str(runtime))
                runtime.unlink()
                self.assertEqual(server._resolve_node(), str(tools))
                tools.unlink()
                self.assertEqual(server._resolve_node(), "path-node")


if __name__ == "__main__":
    unittest.main()
