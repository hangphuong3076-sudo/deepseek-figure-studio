import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from py import applog, figpaths


class AppLogTests(unittest.TestCase):
    def test_jsonl_redacts_secrets_and_prunes_old_files(self):
        with tempfile.TemporaryDirectory(prefix="figure-applog-") as directory:
            with patch.dict(os.environ, {"FIGURE_DATA_DIR": directory}):
                logs = figpaths.logs_dir()
                logs.mkdir(parents=True, exist_ok=True)
                old = logs / "events-20000101.jsonl"
                old.write_text("{}\n", encoding="utf-8")
                applog.cleanup()
                self.assertFalse(old.exists())
                applog.log("client.test", proc="client", api_key="never-write-this",
                           note="Bearer secret-value", count=2)
                line = (logs / ("events-%s.jsonl" %
                                datetime.now(timezone.utc).strftime("%Y%m%d"))
                        ).read_text(encoding="utf-8").splitlines()[-1]
                item = json.loads(line)
                self.assertEqual(item["proc"], "client")
                self.assertEqual(item["event"], "client.test")
                self.assertEqual(item["api_key"], "[REDACTED]")
                self.assertNotIn("never-write-this", line)
                self.assertNotIn("secret-value", line)


if __name__ == "__main__":
    unittest.main()
