"""Local protocol checks only. No fixture response is retained or used as a human rating."""

import base64
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import blind_review as blind


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")
    return path


class BlindReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "deck"
        self.key_path = self.out / "private/key.json"
        self.png = self.root / "her_raman/A/figure.png"
        cases = {}
        for case in blind.CASES:
            info = {}
            for arm, width in (("A", 30), ("B", 31)):
                image = self.root / case / arm / "figure.png"
                image.parent.mkdir(parents=True)
                metadata = PngImagePlugin.PngInfo()
                metadata.add_text("Software", "do-not-share-" + arm)
                Image.new("RGBA", (width, 12), (10, 22, width)).save(image, pnginfo=metadata)
                info[arm] = dict(
                    ok=True,
                    px=[width, 12],
                    sha256=dict(png=sha256(image.read_bytes()).hexdigest()),
                )
            cases[case] = dict(ok=True, trials=[info], layout=dict(status="pass"), **info)
        cases["her_raman"]["metrics"] = dict(D=1300, G=1590, raw_ratio=0.70, corrected_ratio=0.68)
        cases["kinetics_dsf"]["metrics"] = dict(
            order=["<script>bad()", "r"],
            tm={"r": 60, "<script>bad()": 57},
            delta_tm=-3,
            n={"r": 3},
        )
        self.summary = dict(mode="synthetic", cases=cases)
        write(self.root / "summary.json", self.summary)

    def test_blinded_self_contained_and_balanced(self):
        blind.create(self.root, self.out, 2)
        key = blind.load(self.key_path)
        self.assertEqual(len(key["polls"]), 2)
        for case in blind.CASES:
            self.assertEqual({dict(x)[case] for x in key["polls"].values()}, {"AB", "BA"})
        for file in (self.out / "send").glob("*.html"):
            page = file.read_text(encoding="utf8")
            self.assertIn("模拟数据", page)
            self.assertNotIn("<script>bad()", page)
            self.assertIn("&lt;script&gt;bad()", page)
            for identifier in (
                "Matplotlib",
                "插件",
                "her_raman",
                "kinetics_dsf",
                "summary.json",
                "private/",
                "figure.png",
                "http://",
                "https://",
            ):
                self.assertNotIn(identifier, page)
            pngs = re.findall(r'data:image/png;base64,([^"]+)"', page)
            self.assertEqual(len(pngs), 4)
            for png in pngs:
                with Image.open(io.BytesIO(base64.b64decode(png))) as im:
                    self.assertEqual(im.size, (31, 12))
                    self.assertEqual(im.info, {})
            poll = re.search(r'const poll = "([^"]+)"', page)[1]
            arms = [arm for _, order in key["polls"][poll] for arm in order]
            for arm, png in zip(arms, pngs):
                with Image.open(io.BytesIO(base64.b64decode(png))) as im:
                    self.assertEqual(im.getpixel((0, 0))[2], 30 if arm == "A" else 31)
        with self.assertRaises(FileExistsError):
            blind.create(self.root, self.out)

    def test_mismatched_image(self):
        self.png.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "首轮"):
            blind.create(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_failed_automatic_checks(self):
        self.summary["cases"]["kinetics_dsf"]["ok"] = False
        write(self.root / "summary.json", self.summary)
        with self.assertRaisesRegex(ValueError, "自动验收"):
            blind.create(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_vote_decoding_and_rejection(self):
        blind.create(self.root, self.out)
        key = blind.load(self.key_path)
        poll, mapping = next(iter(key["polls"].items()))
        record = self.root / "response.json"
        answers = {}
        for i, _ in enumerate(mapping):
            for item, choice in zip(blind.RUBRIC, ("first", "second", "tie", "na")):
                answers[f"{i}-{item}"] = choice
            answers[f"{i}-notes"] = ""
        valid = dict(version=blind.SCHEMA, poll=poll, answers=answers, final=True)
        write(record, valid)
        result = blind.reveal(self.key_path, [record])
        for case, order in mapping:
            row = result["votes"][case]
            self.assertEqual(row["科学表达"][order[0]], 1)
            self.assertEqual(row["标注可读"][order[1]], 1)
            self.assertEqual(row["遮挡与裁切"]["tie"], 1)
            self.assertEqual(row["交付质量"]["na"], 1)
        with self.assertRaisesRegex(ValueError, "重复"):
            blind.reveal(self.key_path, [record, record])
        invalid = dict(answers)
        del invalid["0-meaning"]
        for patch in [
            dict(poll="other"),
            dict(final=False),
            dict(answers=invalid),
            dict(answers={**answers, "0-meaning": "wrong"}),
        ]:
            with self.assertRaises(ValueError):
                blind.reveal(self.key_path, [write(record, {**valid, **patch})])


if __name__ == "__main__":
    unittest.main()
