"""Real core round trips. Corrections always start from the unchanged revision."""

from copy import deepcopy
from unittest.mock import patch
import unittest

import server


class EditRecoveryTests(unittest.TestCase):
    def test_idle_bridge_releases_consumed_reply(self):
        import io
        import queue
        import weakref
        from types import SimpleNamespace

        class Reply(dict):
            pass

        replies = queue.Queue()
        observed = []

        class Requests:
            first = True

            def get(self):
                if self.first:
                    self.first = False
                    return 1, "request\n"
                # No next request. The receiver consumes the completed reply.
                observed.append(weakref.ref(replies.get_nowait()))
                observed.append(observed[0]() is None)
                return None

        proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO('{"id":1}\n'))
        with patch.object(server.json, "loads", side_effect=lambda _: Reply(id=1)):
            server.Bridge._exchange_loop(None, proc, Requests(), replies)
        self.assertTrue(observed[1])
        self.assertEqual(replies.get_nowait(), {"__bridge_eof__": True})

    def setUp(self):
        self.doc = server.tool_figure_create({"title": "Test"})["doc"]

    def edit(self, *ops, doc=None):
        return server.tool_figure_apply_edits({"doc": doc or self.doc, "ops": list(ops)})

    def assert_history_digest(self, doc):
        # The former two-call path hashed the JSON returned by apply_all,
        # before filling the newest digest. Keep it as an independent oracle.
        before_fill = deepcopy(doc)
        before_fill["history"][-1]["doc_sha256"] = None
        self.assertEqual(doc["history"][-1]["doc_sha256"],
                         server.bcall("doc.sha256", doc=before_fill))

    def test_canvas_wrong_units_and_keys_do_not_commit_a_partial_batch(self):
        original = deepcopy(self.doc)
        first = {"op": "set_doc_title", "title": "New"}
        for op in [
            {"op": "set_canvas", "canvas": {"width": 183, "height": 86}},
            {"op": "update_canvas", "canvas": {"width_mm": 183, "height_px": 980}},
            {"op": "update_canvas", "width_mm": 183},
            {"op": "set_canvas", "canvas": {"width_mm": "183"}},
            {"op": "set_canvas", "canvas": {"height_mm": -1}},
        ]:
            with self.subTest(op=op):
                failed = self.edit(first, op)
                self.assertFalse(failed["ok"])
                self.assertEqual(failed["error_code"], "EDIT_INVALID")
                self.assertEqual(failed["field"], "ops[1]")
                self.assertEqual(failed["next_action"], "correct_edit_parameters")
                self.assertIn("width_mm", failed["usage"])
                self.assertFalse(failed["retry_unchanged"])
                self.assertEqual(failed["doc"], original)
                self.assertEqual(self.doc, original)
        result = self.edit(first, {"op": "update_canvas", "canvas": {"width_mm": 183, "height_mm": 86}})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["applied"], 2)
        self.assertEqual(result["doc"]["canvas"]["width_mm"], 183)
        self.assertEqual(result["doc"]["title"], "New")
        self.assertEqual(len(result["doc"]["history"]), 1)

    def test_unknown_operation_lists_real_choices_and_preserves_indices(self):
        out = self.edit({"op": "change_canvas"})
        self.assertIn("set_canvas", out["usage"])
        self.assertIn("ops[0]", out["error"])
        self.assertEqual(self.edit({})["field"], "ops[0]")

    def test_do_not_prune_a_return_to_the_original_data_in_one_batch(self):
        made = server.tool_figure_create_chart({
            "doc": self.doc, "data": {"csv": "x,y\n1,3\n2,4\n"}, "chart_type": "line",
            "mapping": {"x": "x", "y": "y"},
        })
        def current(doc):
            return next(e for e in doc["elements"] if e["type"] == "chart")

        el = current(made["doc"])
        original = el["chart"]["data"]
        a = {"op": "set_chart_data", "targets": [el["id"]], "approved": True,
             "data": original["inline"], "source_ref": original["source_ref"], "version": "v1"}
        initial = self.edit(a, doc=made["doc"])["doc"]
        b = dict(a, version="v2", data={"columns": ["x", "y"], "rows": [[1, 30], [2, 40]]})
        result = self.edit(b, a, doc=initial)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(current(result["doc"])["chart"]["data"]["inline"], a["data"])
        self.assertEqual(result["applied"], 2)
        self.assert_history_digest(result["doc"])
        blocked = self.edit(b, dict(a, approved=False), doc=initial)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["doc"], initial)
        self.assertEqual(blocked["field"], "ops[1]")

    def test_edit_sends_doc_once_and_validates_before_application(self):
        bridge = server._get_bridge()
        with patch.object(bridge, "call", wraps=bridge.call) as observe:
            result = self.edit({"op": "set_canvas", "canvas": {"dpi": 600}})
        self.assertEqual(result["doc"]["canvas"]["dpi"], 600)
        self.assertEqual(result["doc"]["history"][-1]["source"], "ai")
        ops_calls = [(call.args[0], call.args[1]) for call in observe.call_args_list
                     if call.args[0].startswith("ops.") or call.args[0] == "doc.sha256"]
        self.assertEqual([name for name, _ in ops_calls], ["ops.apply_all"])
        self.assertNotIn("doc", ops_calls[0][1]["opts"])
        self.assertNotIn("ops", ops_calls[0][1]["opts"])
        self.assert_history_digest(result["doc"])

    def test_checkpoint_digest_matches_round_trip_with_provenance_and_floats(self):
        chart = server.tool_figure_create_chart({
            "doc": self.doc, "chart_type": "line", "mapping": {"x": "x", "y": "信号"},
            "data": {"csv": "x,信号\n1,-0.0\n2,1.23e-11\n3,0.10000000000000002\n"},
        })["doc"]
        self.assert_history_digest(chart)
        op = {"op": "set_doc_title", "title": "重复组 μ (ΔT)"}
        bridge = server._get_bridge()
        with patch.object(bridge, "call", wraps=bridge.call) as observe:
            updated = server._record_history(chart, [op], "手工复核", source="user",
                                             checkpoint=True, pre_doc=chart)
        self.assertEqual([call.args[0] for call in observe.call_args_list], ["ops.apply_all"])
        self.assertEqual(updated["history"][:-1], chart["history"])
        self.assertTrue(updated["history"][-1]["checkpoint"])
        self.assertEqual(updated["elements"], chart["elements"])
        self.assert_history_digest(updated)

    def test_history_digest_absent_for_noop_invalid_or_unrequested_edits(self):
        op = {"op": "set_doc_title", "title": "new title"}
        result = server.bcall("ops.apply_all", doc=self.doc, ops=[op])
        self.assertNotIn("history_digest", result)
        doc = result["doc"]
        self.assertIsNone(doc["history"][-1]["doc_sha256"])
        noop = server.bcall("ops.apply_all", doc=doc, ops=[op], returnHistoryDigest=True)
        self.assertNotIn("history_digest", noop)
        self.assertEqual(noop["doc"], doc)
        invalid = server.bcall("ops.apply_all", doc=doc, ops=[{"op": "invalid"}],
                               returnHistoryDigest=True, returnValidation=True)
        self.assertIn("validation", invalid)
        self.assertNotIn("history_digest", invalid)

    def test_legacy_bridge_falls_back_but_failed_digest_is_not_retried(self):
        doc = {"history": [{"rev": 7, "doc_sha256": None}]}
        with patch.object(server, "bcall", return_value="a" * 64) as call:
            server._fill_sha256(doc, 7, {"history_digest": None})
            call.assert_not_called()
            self.assertIsNone(doc["history"][-1]["doc_sha256"])
            server._fill_sha256(doc, 7, {})
            call.assert_called_once_with("doc.sha256", doc=doc)
            self.assertEqual(doc["history"][-1]["doc_sha256"], "a" * 64)
