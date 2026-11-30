import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import native_viewer


class NativeStartupTests(unittest.TestCase):
    def test_pid_lock_blocks_live_pid_and_replaces_stale_pid(self):
        with tempfile.TemporaryDirectory(prefix="figure-window-lock-") as directory:
            with patch.dict(os.environ, {"FIGURE_DATA_DIR": directory}):
                lock = native_viewer._claim_window_lock()
                self.assertEqual(Path(lock).read_text(encoding="ascii"), str(os.getpid()))
                self.assertIsNone(native_viewer._claim_window_lock())
                exited = subprocess.Popen(
                    [sys.executable, "-B", "-c", "import time; time.sleep(30)"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                exited.kill()
                exited.wait(timeout=5)
                self.assertIsNotNone(exited.returncode)
                Path(lock).write_text(str(exited.pid), encoding="ascii")
                reclaimed = native_viewer._claim_window_lock()
                self.assertEqual(reclaimed, lock)
                self.assertEqual(Path(lock).read_text(encoding="ascii"), str(os.getpid()))


if __name__ == "__main__":
    unittest.main()
