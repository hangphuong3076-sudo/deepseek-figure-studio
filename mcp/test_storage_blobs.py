import os
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
from test_modal_layout import _ViewerServer


def _post(base, path, payload):
    req = urllib.request.Request(
        base + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _doc(doc_id, count=1):
    return {
        "id": doc_id, "schema_version": "1.0", "title": doc_id,
        "canvas": {"width_mm": 120, "height_mm": 90, "dpi": 300,
                   "background": "#FFFFFF"},
        "elements": [{
            "id": "chart-%d" % i, "type": "chart", "parent_id": None,
            "transform": {"x": 10 + i, "y": 10, "w": 50, "h": 30},
            "chart": {"chartType": "line", "mapping": {"x": "x", "y": "y"},
                      "data": {"inline": {"$blob": ""}}}
        } for i in range(count)],
        "anchors": [], "panels": [], "history": [],
        "meta": {"created": "2026-01-01T00:00:00Z",
                 "updated": "2026-01-01T00:00:00Z"},
    }


class AutosaveBlobProtocolTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = tempfile.mkdtemp(prefix="fig-save-blobs-")
        self.server = _ViewerServer(self.data_dir)
        self.server.wait_ready()
        self.base = self.server.base

    def tearDown(self):
        try:
            self.server.stop()
        finally:
            shutil.rmtree(self.data_dir, ignore_errors=True)

    def test_hash_mismatch_unknown_ref_and_retry(self):
        inline = {"columns": ["x", "y"], "rows": [[1, 2]]}
        raw = json.dumps(inline, separators=(",", ":"))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        doc = _doc("blob-test")
        doc["elements"][0]["chart"]["data"]["inline"] = {"$blob": digest}
        status, result = _post(self.base, "/api/current", {
            "doc": doc, "base_token": None, "blobs": {"0" * 64: raw}})
        self.assertEqual(status, 400, result)
        self.assertIn("SHA-256", result["error"])
        status, result = _post(self.base, "/api/current", {
            "doc": doc, "base_token": None})
        self.assertEqual(status, 409, result)
        self.assertEqual(result["missing_blobs"], [digest])
        status, saved = _post(self.base, "/api/current", {
            "doc": doc, "base_token": None, "blobs": {digest: raw}})
        self.assertEqual(status, 200, saved)
        self.assertNotIn("doc", saved)
        with urllib.request.urlopen(self.base + "/api/current", timeout=30) as resp:
            current = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(
            current["doc"]["elements"][0]["chart"]["data"]["inline"], inline)

    def test_shared_inline_and_tabs_new(self):
        inline = {"columns": ["x", "y"], "rows": [[1, 2]]}
        raw = json.dumps(inline, separators=(",", ":"))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        empty = _doc("tab-a", 0)
        _, saved = _post(self.base, "/api/current", {
            "doc": empty, "base_token": None})
        doc = _doc("tab-b", 2)
        for element in doc["elements"]:
            element["chart"]["data"]["inline"] = {"$blob": digest}
        status, result = _post(self.base, "/api/tabs/new", {
            "doc": doc, "base_token": saved["save_token"],
            "blobs": {digest: raw}})
        self.assertEqual(status, 200, result)
        for element in result["doc"]["elements"]:
            self.assertEqual(element["chart"]["data"]["inline"], inline)


class BrowserProjectBlobTests(unittest.TestCase):
    def test_import_restores_compact_history_blobs(self):
        script = r"""
const assert = require('assert');
require('./lib/storage.js');
const value = Array.from({length: 3000}, (_, i) => ({x:i, y:'v'+i}));
const project = {
  format:'figure-project', format_version:'1.0',
  doc:{id:'blob-doc', meta:{history_origin:{rev:0,doc:{}}}, history:[]},
  history:[{rev:1, ops:[{op:'import', value:{$blob:'hash'}}]}],
  assets:{}, blobs:{hash:value}
};
FigStore.importProjectFile({text:async () => JSON.stringify(project)}).then(({doc, project: restored}) => {
  assert.deepStrictEqual(doc.history[0].ops[0].value, value);
  assert.strictEqual(Object.prototype.hasOwnProperty.call(restored, 'blobs'), false);
}).catch(err => { console.error(err); process.exitCode = 1; });
"""
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        subprocess.run(
            ["node", "-e", script], cwd=MCP_DIR, check=True, text=True,
            capture_output=True, encoding="utf-8",
            env=env,
            timeout=30,
        )

    def test_save_retries_missing_server_blob_once(self):
        script = r"""
const assert = require('assert');
require('./viewer_static/app/viewer-boot.js');
const inline = {columns:['x'], rows:[['v'.repeat(70000)]]};
const doc = {id:'retry', elements:[{type:'chart', chart:{data:{inline:inline}}}]};
const requests = [];
let call = 0;
global.fetch = async (url, opts) => {
  const body = JSON.parse(opts.body);
  requests.push(body);
  call++;
  if (call === 2) {
    const hash = Object.keys(requests[0].blobs)[0];
    return {status:409, ok:false, json:async () => ({ok:false, missing_blobs:[hash]})};
  }
  return {status:200, ok:true, json:async () => ({ok:true, save_token:'token'})};
};
(async () => {
  await ViewerBoot.postDocRequest('/api/current', {doc:doc, base_token:null});
  await ViewerBoot.postDocRequest('/api/current', {doc:doc, base_token:'token'});
  assert.strictEqual(call, 3);
  assert.ok(requests[0].blobs);
  assert.strictEqual(requests[1].blobs, undefined);
  assert.ok(requests[2].blobs);
  assert.ok(requests[2].doc.elements[0].chart.data.inline.$blob);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        subprocess.run(
            ["node", "-e", script], cwd=MCP_DIR, check=True, text=True,
            capture_output=True, encoding="utf-8", env=env, timeout=30)


if __name__ == "__main__":
    unittest.main()
