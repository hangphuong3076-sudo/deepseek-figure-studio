"""A labelled relation can coexist with a containment edge on the same nodes."""

from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET

import server
from selftest import _selftest_schematic_contract


class FlowContainment(unittest.TestCase):
    def test_label_and_arrow_stay_clear_after_child_move(self):
        contract = _selftest_schematic_contract("selftest-source-flow")
        made = server.tool_figure_schematic(dict(contract=contract, preview=True))
        moved = server.tool_figure_apply_edits(dict(
            doc=made["doc"], ops=[dict(op="move", targets=["self-node-2"], dx=4, dy=3)]
        ))
        for result in (made, moved):
            doc = result["doc"]
            preview = server.tool_figure_render(dict(doc=doc))
            self.assertEqual(preview["rendered_layout"]["status"], "pass", preview["rendered_layout"])
            root = ET.fromstring(preview["svg"])
            line = root.find(".//{*}g[@data-relation-kind='activate']")
            self.assertEqual(line.get("data-source-port-side"), "left")
            self.assertEqual(line.get("data-target-port-side"), "left")
            label = root.find(f".//{{*}}text[@data-fig-id='{line.get('data-fig-id')}.label']")
            self.assertEqual("".join(label.itertext()), "DEMO relation")
            order = list(root.iter())
            self.assertLess(order.index(line), order.index(label))
            child = next(el for el in doc["elements"] if el["id"] == "self-node-2")
            self.assertLess(float(label.get("x")), child["transform"]["x"])
            if result is made:
                self.assertEqual(made["svg"], preview["svg"])
            else:
                self.assertNotEqual(made["svg"], preview["svg"])

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "DEMO-source.txt"
            source.write_text("Synthetic DEMO only; not a paper.\n", encoding="utf-8")
            bundle = server.tool_figure_export_bundle(dict(
                doc=moved["doc"], output_directory=str(Path(tmp) / "flow"),
                case_id="DEMO-not-official", input_source=str(source),
                output_contract=dict(formats=["svg", dict(format="png", dpi=96), dict(format="pdf", dpi=96)]),
            ))
            self.assertEqual(bundle["status"], "ready_for_review", bundle.get("errors"))
            self.assertTrue({"svg", "png", "pdf"}.issubset(
                item["format"] for item in bundle["artifacts"] if item.get("decoded")))
            self.assertIsNone(bundle["human_review"])
