"""Bridge lifecycle with real OS pipes and disposable, offline Python children."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import server


# Echo a marker, never the large request. The fallback exit bounds a regression
# where the caller blocks writing to the pipe before it starts its timeout.
CHILD = """
import json, sys, time
mode = sys.argv[1]
if mode == "stall":
    time.sleep(6)
    sys.exit(73)
for count, line in enumerate(sys.stdin, 1):
    req = json.loads(line)
    if mode == "eof":
        continue
    if req["fn"] == "invalid":
        print(json.dumps(dict(id=req["id"], ok=False, error="bad options")))
    else:
        print(json.dumps(dict(id=req["id"], ok=True,
                              result=[req["args"]["tag"], count])))
"""


class BridgeRecoveryTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="fig-bridge-test-")
        self.addCleanup(sandbox.cleanup)
        self.env = dict(os.environ, FIGURE_DATA_DIR=sandbox.name, PYTHONUTF8="1")
        for key in ("ELECTRON_RUN_AS_NODE", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
            self.env.pop(key, None)
        self.bridge = server.Bridge(Path(server.__file__).parent)
        self.children = []
        self.addCleanup(self.reap)
        self.addCleanup(self.bridge.close)

    def reap(self):
        for proc in self.children:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                stream.close()

    def child(self, mode="ok"):
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-u", "-c", CHILD, mode],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE,
            stdout=subprocess.DEVNULL if mode == "eof" else subprocess.PIPE,
            text=True, encoding="utf8", env=self.env, cwd=self.env["FIGURE_DATA_DIR"],
        )
        self.children.append(proc)
        if mode == "eof":
            # Disconnect only the reply channel. The child still reads requests.
            reader, writer = os.pipe()
            os.close(writer)
            proc.stdout = os.fdopen(reader, encoding="utf8")
        return proc

    def test_write_deadline_recovers_without_waiting_for_stalled_reader(self):
        stalled, healthy = self.child("stall"), self.child()
        self.bridge.attach(stalled)
        with patch.object(self.bridge, "_spawn", side_effect=lambda: self.bridge.attach(healthy)) as spawn:
            answer = self.bridge.call("echo", {"tag": "large", "pad": "x" * (2 << 20)}, timeout=1)
            self.assertEqual(answer, ["large", 1])
            self.assertIsNotNone(stalled.poll())
            self.assertNotEqual(stalled.returncode, 73, "child reached its safety exit")
            self.assertEqual(self.bridge.call("echo", {"tag": "next"}, timeout=2), ["next", 2])
            spawn.assert_called_once_with()

    def test_live_child_with_disconnected_stdout_retries_on_a_new_generation(self):
        broken, healthy = self.child("eof"), self.child()
        self.bridge.attach(broken)
        with patch.object(self.bridge, "_spawn", side_effect=lambda: self.bridge.attach(healthy)) as spawn:
            self.assertEqual(self.bridge.call("echo", {"tag": "recovered"}, timeout=2), ["recovered", 1])
            self.assertIsNotNone(broken.poll())
            spawn.assert_called_once_with()

    def test_two_failures_stop_then_next_explicit_request_can_recover(self):
        first, second, healthy = self.child("eof"), self.child("eof"), self.child()
        self.bridge.attach(first)
        replacements = iter((second, healthy))
        with patch.object(self.bridge, "_spawn", side_effect=lambda: self.bridge.attach(next(replacements))) as spawn:
            with self.assertRaises(server.BridgeError):
                self.bridge.call("echo", {"tag": "lost"}, timeout=2)
            self.assertEqual(spawn.call_count, 1)
            self.assertIsNotNone(first.poll())
            self.assertIsNotNone(second.poll())
            self.assertEqual(self.bridge.call("echo", {"tag": "later"}, timeout=2), ["later", 1])
            with self.assertRaisesRegex(server.BridgeCallError, "bad options"):
                self.bridge.call("invalid", {}, timeout=2)
            self.assertEqual(self.bridge.call("echo", {"tag": "valid"}, timeout=2), ["valid", 3])
            self.assertEqual(spawn.call_count, 2)

    def test_failed_termination_blocks_reuse_until_cleanup_succeeds(self):
        proc = self.child()
        self.bridge.attach(proc)
        with patch.object(proc, "kill", side_effect=PermissionError("simulated")), \
                patch.object(self.bridge, "_spawn") as spawn:
            with self.assertRaises(server.BridgeError):
                self.bridge.close()
            self.assertFalse(self.bridge._alive())
            with self.assertRaises(server.BridgeError):
                self.bridge.call("echo", {"tag": "unsafe"})
            spawn.assert_not_called()
        self.bridge.close()
        self.assertIsNotNone(proc.poll())

    def test_close_releases_workers_before_or_after_first_call(self):
        workers = []

        def worker(**kwargs):
            thread = threading.Thread(**kwargs)
            workers.append(thread)
            return thread

        with patch.object(server, "threading", wraps=threading) as threads:
            threads.Thread.side_effect = worker
            for used in (False, True):
                proc = self.child()
                self.bridge.attach(proc)
                if used:
                    self.assertEqual(self.bridge.call("echo", {"tag": "ready"}, timeout=2), ["ready", 1])
                self.bridge.close()
                self.bridge.close()
                self.assertIsNotNone(proc.poll())
                self.assertTrue(all(pipe.closed for pipe in (proc.stdin, proc.stdout, proc.stderr)))
                for thread in workers:
                    thread.join(timeout=2)
                    self.assertFalse(thread.is_alive())
                workers.clear()
