# -*- coding: utf-8 -*-
"""Exercise the real viewer handlers with isolated files and no listening socket."""

import copy
import json
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

import viewer


def document(identity, title):
    return dict(id=identity, schema_version="1.0", title=title, elements=[], anchors=[],
                canvas=dict(width_mm=210, height_mm=297, dpi=300, background="#FFFFFF"),
                meta=dict(created="2026-01-01", updated="2026-01-01"), history=[])


class ViewerStateSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        tabs = root / "tabs"
        scoped = patch.multiple(
            viewer, PROJECT_DIR=root, CURRENT_PROJECT_PATH=root / "current.figureproj.json",
            TABS_DIR=tabs, TABS_INDEX_PATH=tabs / "index.json", TABS_CLOSED_DIR=tabs / "closed",
            _STATE=dict(doc=None, save_token=None, project_path=None),
            _BLOB_STORE=OrderedDict(), _BLOB_DOC_REFS={})
        scoped.start()
        self.addCleanup(scoped.stop)

    def handler(self, name):
        h = object.__new__(viewer.ViewerHandler)
        h.path = "/api/" + name
        h._guard_request = lambda: True

        def capture(body, code=200):
            h.reply = (code, copy.deepcopy(body))

        h._send_json = h._safe_json = capture
        return h

    def get(self, name, status=200):
        h = self.handler(name)
        h._route_api_get(h.path.partition("?")[0])
        self.assertEqual(h.reply[0], status, h.reply)
        return h.reply[1]

    def post(self, name, status=200, **args):
        if "base_token" not in args and name != "doc":
            args["base_token"] = viewer._current_save_token()
        h = self.handler(name)
        h._read_json_body = lambda *a, **kw: args
        h.do_POST()
        self.assertEqual(h.reply[0], status, h.reply)
        return h.reply[1]

    def add(self, key):
        return self.post("tabs/new", doc=document(key, key))

    def test_beacon_allows_only_the_exact_pending_save_to_advance(self):
        build = dict(viewer.BUILD)
        start = self.post("current", doc=document("study", "original"))["save_token"]
        key = "a" * 64
        hidden = document("study", "before-hide")
        a = self.post("current", doc=hidden, base_token=start, reason="pagehide",
                      beacon_id=key, expected_build=build)
        next_save = dict(doc=document("study", "after-return"), base_token=start,
                         after_beacon=key, expected_build=build)
        for change in [dict(base_token=None), dict(after_beacon="b" * 64),
                       dict(doc=document("other", "other tab"))]:
            conflict = self.post("current", 409, **{**next_save, **change})
            self.assertEqual(conflict["save_token"], a["save_token"])
        self.post("current", 412, **{**next_save, "expected_build": {**build, "build_id": "other"}})
        self.post("doc", 409, **next_save)
        self.assertEqual(self.get("current")["doc"], hidden)
        with patch.object(viewer.DOCIO, "save_project", wraps=viewer.DOCIO.save_project) as write:
            saved = self.post("current", **next_save)
            write.assert_called_once()
        self.assertNotEqual(saved["save_token"], a["save_token"])
        self.assertEqual(viewer._load_current_from_disk()["title"], "after-return")
        self.post("current", 409, **next_save)

    def test_beacon_confirmation_does_not_rewrite_or_leak_a_receipt(self):
        doc = document("study", "first save")
        key = "a" * 64
        args = dict(doc=doc, base_token=None, expected_build=dict(viewer.BUILD))
        a = self.post("current", **args, reason="pagehide", beacon_id=key)
        self.assertNotIn(key, json.dumps(self.get("current")))
        self.assertNotIn(key, viewer.CURRENT_PROJECT_PATH.read_text(encoding="utf-8"))
        with patch.object(viewer.DOCIO, "save_project") as write:
            confirmed = self.post("current", **args, after_beacon=key)
            write.assert_not_called()
        self.assertEqual(confirmed["save_token"], a["save_token"])

    def test_beacon_does_not_rebase_across_intervening_save_or_late_delivery(self):
        args = dict(base_token=None, expected_build=dict(viewer.BUILD))
        key = "a" * 64
        hidden = dict(**args, doc=document("study", "hidden"), reason="pagehide", beacon_id=key)
        resumed = dict(**args, doc=document("study", "returned"), after_beacon=key)
        self.post("current", **resumed)
        self.post("current", 409, **hidden)
        self.assertEqual(self.get("current")["doc"]["title"], "returned")
        hidden["base_token"] = resumed["base_token"] = viewer._current_save_token()
        self.post("current", **hidden)
        self.post("current", doc=document("study", "other window"))
        self.post("current", 409, **resumed)
        self.assertEqual(viewer._load_current_from_disk()["title"], "other window")
        # Restoring identical content from a different writer must not revive the receipt.
        self.post("current", doc=hidden["doc"])
        self.post("current", 409, **resumed)

    def test_tab_token_cannot_save_another_open_tab(self):
        self.add("A")
        b = self.add("B")
        conflict = self.post("current", 409, doc=document("A", "late edit"),
                             base_token=b["save_token"])
        self.assertTrue(conflict["save_conflict"])
        self.assertEqual(conflict["save_token"], b["save_token"])
        viewer._load_initial_state()
        self.assertEqual(self.get("current")["doc"]["id"], "B")
        self.assertEqual(self.get("tabs/doc?id=A")["doc"]["title"], "A")
        # A fresh identity (save-as) and explicit MCP replacement remain legal.
        self.post("current", doc=document("copy", "copy"))
        self.post("doc", doc=document("A", "explicit replacement"))
        self.assertEqual(self.get("current")["doc"]["title"], "explicit replacement")
        self.assertEqual(self.get("tabs/doc?id=copy")["doc"]["title"], "copy")

    def test_restarted_service_blocks_all_stale_tab_writes_before_disk_changes(self):
        build = dict(viewer.BUILD)
        self.add("C")
        self.add("A")
        self.add("B")
        self.post("tabs/close", id="C", expected_build=build)
        file = self.get("tabs/closed")["closed"][0]["file"]

        def files():
            return {p: p.read_bytes() for p in viewer.PROJECT_DIR.rglob("*") if p.is_file()}

        original = files()
        with patch.dict(viewer.BUILD, build_id="restarted"):
            for name, args in (("new", dict(doc=document("D", "D"))),
                               ("switch", dict(to_id="A")),
                               ("close", dict(id="B")),
                               ("restore", dict(file=file))):
                with self.subTest(name=name):
                    reply = self.post("tabs/" + name, 412, expected_build=build, **args)
                    self.assertEqual(reply["error_code"], "BUILD_MISMATCH")
                    self.assertEqual(files(), original)
                    self.assertEqual(self.get("current")["doc"]["id"], "B")
        restored = self.post("tabs/restore", file=file, expected_build=build)
        self.assertEqual(restored["active_id"], "C")

    def test_reader_pairs_version_with_doc_and_stale_save_gets_conflict(self):
        for route in ("current", "doc", "tabs"):
            with self.subTest(route=route):
                before = document("study", "old")
                first = self.post("current", doc=before)
                reader = threading.Event()
                resume = threading.Event()
                get_token = viewer._current_save_token()
                original = viewer._current_save_token

                def paused_token():
                    reader.set()
                    self.assertTrue(resume.wait(5))
                    return original()

                def read():
                    if route == "tabs":
                        return self.handler("tabs")._tabs_payload()
                    return self.get(route)

                with ThreadPoolExecutor(max_workers=1) as pool:
                    with patch.object(viewer, "_current_save_token", paused_token):
                        pending = pool.submit(read)
                        try:
                            self.assertTrue(reader.wait(5))
                            # The reader has observed the document. Another thread
                            # must not commit a new token before the same read ends.
                            acquired = viewer._STATE_LOCK.acquire(blocking=False)
                            if acquired:
                                viewer._STATE_LOCK.release()
                            self.assertFalse(acquired)
                        finally:
                            resume.set()
                        snapshot = pending.result(5)
                self.assertEqual(snapshot["doc"], before)
                self.assertEqual(snapshot["save_token"], first["save_token"])
                self.assertEqual(snapshot["save_token"], get_token)
                self.post("current", doc=document("study", "confirmed"), base_token=get_token)
                snapshot["doc"]["canvas"]["width_mm"] = 180
                conflict = self.post("current", 409, doc=snapshot["doc"],
                                     base_token=snapshot["save_token"])
                self.assertTrue(conflict["save_conflict"])
                viewer._load_initial_state()
                self.assertEqual(self.get("current")["doc"]["title"], "confirmed")

    def test_distinct_ids_survive_restart_switch_close_and_restore(self):
        ids = ["doc-a", "试验甲", "试验乙", "Scope", "scope", "a:b", "a/b", "nul", "z" * 300]
        for key in ids:
            reply = self.add(key)
            self.assertEqual(reply["active_id"], key)
            self.assertEqual(reply["save_token"], viewer._save_token(reply["doc"]))
        self.assertEqual(viewer._tab_file("doc-a").name, "doc-a.figureproj.json")
        self.assertEqual(len({viewer._tab_file(k).name.casefold() for k in ids}), len(ids))
        viewer._load_initial_state()
        for key in ids:
            self.assertEqual(self.get("tabs/doc?id=" + quote(key, safe=""))["doc"]["title"], key)
            reply = self.post("tabs/switch", to_id=key)
            self.assertEqual(reply["doc"]["id"], key)
            self.assertEqual(reply["active_id"], key)
        self.assertEqual([t["title"] for t in self.get("tabs")["tabs"]], ids)
        self.post("tabs/close", id="a/b")
        archive, = self.get("tabs/closed")["closed"]
        self.assertEqual(archive["id"], "a/b")
        self.assertEqual(self.post("tabs/restore", file=archive["file"])["doc"]["id"], "a/b")

    def test_old_sanitized_path_only_opens_matching_identity(self):
        self.add("current")
        old = viewer.TABS_DIR / "___.figureproj.json"
        viewer.DOCIO.save_project(document("试验乙", "actual"), str(old))
        data = old.read_bytes()
        viewer._tabs_index_save(dict(order=["试验甲", "current", "试验乙"], active="current"))
        self.assertEqual(self.get("tabs/doc?id=" + quote("试验乙"))["doc"]["title"], "actual")
        self.assertIn("不符", self.get("tabs/doc?id=" + quote("试验甲"), 400)["error"])
        self.post("tabs/switch", 400, to_id="试验甲")
        self.post("tabs/close", 400, id="试验甲")
        tabs = self.get("tabs")
        self.assertEqual(tabs["active_id"], "current")
        self.assertIn("不符", tabs["tabs"][0]["error"])
        self.assertEqual(self.post("tabs/switch", to_id="试验乙")["doc"]["title"], "actual")
        self.post("tabs/switch", to_id="current")
        self.assertTrue(viewer._tab_file("试验乙").is_file())
        self.assertEqual(old.read_bytes(), data)

    def test_different_file_owner_is_not_overwritten_or_used_as_neighbour(self):
        self.add("doc-a")
        self.add("doc-b")
        bad = viewer._tab_file("doc-a")
        viewer.DOCIO.save_project(document("wrong", "preserve"), str(bad))
        before = bad.read_bytes()
        self.post("tabs/close", 400, id="doc-b")
        self.post("doc", 400, doc=document("doc-a", "incoming"))
        self.assertEqual(self.get("current")["doc"]["id"], "doc-b")
        self.assertEqual(bad.read_bytes(), before)

    def test_interrupted_new_allows_original_body_only_after_restart(self):
        self.add("doc-a")
        body = document("doc-b", "initial")
        with patch.object(viewer, "_tabs_index_save", side_effect=OSError("write interrupted")):
            self.post("tabs/new", 500, doc=copy.deepcopy(body))
        staged = viewer._tab_file("doc-b")
        saved = staged.read_bytes()
        viewer._load_initial_state()
        self.post("tabs/new", 400, doc=document("doc-b", "different"))
        self.assertEqual(staged.read_bytes(), saved)
        result = self.post("tabs/new", doc=body)
        self.assertEqual(result["active_id"], "doc-b")
        self.assertEqual(staged.read_bytes(), saved)

    def test_interrupted_close_preserves_active_and_inactive_tabs_until_retry(self):
        self.add("doc-a")
        self.add("doc-b")
        self.add("doc-c")
        viewer.TABS_CLOSED_DIR.mkdir(exist_ok=True)
        old = viewer.TABS_CLOSED_DIR / "doc-a-20230101T000000Z.figureproj.json"
        viewer.DOCIO.save_project(document("doc-a", "historical"), str(old))
        history = old.read_bytes()
        for key in ("doc-a", "doc-c"):
            with self.subTest(tab=key):
                before = self.get("current")
                src = viewer._tab_file(key)
                with patch.object(viewer, "_tabs_index_save", side_effect=OSError("interrupted")):
                    self.post("tabs/close", 500, id=key)
                self.assertEqual(self.get("current")["save_token"], before["save_token"])
                viewer._load_initial_state()
                self.assertEqual(self.get("tabs")["active_id"], "doc-c")
                self.assertEqual(self.get("tabs/doc?id=" + key)["doc"]["id"], key)
                self.assertTrue(src.is_file())
                self.post("tabs/close", id=key)
                self.assertFalse(src.exists())
                self.assertEqual(old.read_bytes(), history)
        self.assertEqual(len(self.get("tabs/closed")["closed"]), 3)
        self.assertEqual(self.get("tabs")["active_id"], "doc-b")

    def test_interrupted_legacy_close_restores_missing_file_in_original_position(self):
        self.add("doc-a")
        self.add("doc-b")
        viewer.TABS_CLOSED_DIR.mkdir(exist_ok=True)
        archive = viewer.TABS_CLOSED_DIR / "doc-a-20230101T000000Z.figureproj.json"
        target = viewer._tab_file("doc-a")
        target.replace(archive)
        saved = archive.read_bytes()
        viewer._load_initial_state()
        result = self.post("tabs/restore", file=archive.name)
        self.assertEqual(result["active_id"], "doc-a")
        self.assertEqual([t["id"] for t in self.get("tabs")["tabs"]], ["doc-a", "doc-b"])
        self.assertEqual(target.read_bytes(), saved)
        self.assertFalse(archive.exists())

    def test_restore_refuses_to_overwrite_an_unregistered_newer_copy(self):
        self.add("doc-a")
        self.add("doc-b")
        self.post("tabs/close", id="doc-b")
        archive, = viewer.TABS_CLOSED_DIR.iterdir()
        saved = archive.read_bytes()
        target = viewer._tab_file("doc-b")
        viewer.DOCIO.save_project(document("doc-b", "other edits"), str(target))
        newer = target.read_bytes()
        self.post("tabs/restore", 400, file=archive.name)
        self.post("tabs/new", 400, doc=document("doc-b", "new"))
        self.post("doc", 400, doc=document("doc-b", "pushed"))
        self.assertEqual(target.read_bytes(), newer)
        self.assertEqual(archive.read_bytes(), saved)
        self.assertEqual(self.get("tabs")["active_id"], "doc-a")

    def test_restore_survives_index_failure_and_retries_without_losing_archive(self):
        self.add("doc-a")
        self.add("doc-b")
        self.post("tabs/close", id="doc-b")
        archive, = viewer.TABS_CLOSED_DIR.iterdir()
        saved = archive.read_bytes()
        with patch.object(viewer, "_tabs_index_save", side_effect=OSError("write interrupted")):
            self.post("tabs/restore", 500, file=archive.name)
        viewer._load_initial_state()
        self.assertEqual(self.get("tabs")["active_id"], "doc-a")
        self.assertEqual(self.get("tabs/closed")["closed"][0]["file"], archive.name)
        self.assertEqual(archive.read_bytes(), saved)
        result = self.post("tabs/restore", file=archive.name)
        self.assertEqual(result["active_id"], "doc-b")
        self.assertEqual(viewer._tab_file("doc-b").read_bytes(), saved)
        self.assertFalse(archive.exists())
        self.assertEqual(json.loads(saved)["doc"]["id"], "doc-b")


if __name__ == "__main__":
    unittest.main()
