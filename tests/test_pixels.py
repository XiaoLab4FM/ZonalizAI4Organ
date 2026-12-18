"""Synthetic patterns and temporary files, never a user image."""

import json
import math
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from paper2kb import pixels, rules


class PixelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "examples" / "feature_rules.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        cls.rules = {e["rule"]["feature"]: e["rule"] for e in catalog["examples"]}

    def evaluate(self, item):
        rule = self.rules[item["channel"]]
        result = rules.evaluate(rule, {"id": "demo", "task": rule["task"], "scope": rule["scope"],
                                       "features": {item["channel"]: item}})
        self.assertTrue(result["candidate_only"])
        self.assertFalse(result["eligible_for_prediction"])
        return result

    def test_vector_and_glcm_from_actual_neighbors(self):
        image = [[0, 16], [32, 48]]
        for task, channel, day in (("A", "brightfield", 3), ("B", "Actin", None)):
            result = pixels.extract(task, channel, image, day=day)
            self.assertEqual(result["vector"], [24, math.sqrt(320)])
            item = result["measurement"]
            self.assertEqual(item.get("day"), day)
            self.assertEqual(item["value"], [["h", 0, 1, 1], ["h", 2, 3, 1],
                                             ["v", 0, 2, 1], ["v", 1, 3, 1]])
            self.assertEqual(self.evaluate(item)["value"], 2.5)
        # A different layout keeps intensity moments but changes the formula input.
        other = pixels.extract("B", "Actin", [[0, 16], [48, 32]])
        self.assertEqual(result["vector"], other["vector"])
        self.assertEqual(self.evaluate(other["measurement"])["value"], 3)
        self.assertIsNone(pixels.extract("B", "Actin", [[0, 255]])["measurement"])

    def test_dapi_components_are_paired_and_boundaries_are_excluded(self):
        image = [[0] * 12 for _ in range(10)]
        for x, y, w, h in ((0, 0, 3, 2), (4, 3, 4, 2), (9, 6, 2, 2), (1, 7, 1, 1)):
            for row in image[y:y+h]:
                row[x:x+w] = [128] * w
        item = pixels.extract("B", "DAPI", image)["measurement"]
        self.assertEqual(len(item["value"]), 2)
        self.assertEqual(item["mask_source"], "DAPI_only")
        self.assertAlmostEqual(self.evaluate(item)["value"], (1 + 1 / math.sqrt(5)) / 2)
        for value in (0, 127, 255):
            empty = pixels.extract("B", "DAPI", [[value] * 4 for _ in range(4)])
            self.assertIsNone(empty["measurement"])
            self.assertEqual(empty["vector"], [value, 0])

    def test_forbidden_inputs_and_ambiguous_rasters_are_rejected(self):
        for task, channel, day in (("A", "brightfield", 4), ("A", "brightfield", True),
                                   ("A", "brightfield", None), ("B", "DAPI", 0),
                                   ("B", "CH3", None), ("B", "Ki67", None), ("A", "Actin", 0)):
            with self.assertRaises(ValueError):
                pixels.extract(task, channel, [[0]], day=day)
        for invalid in ([], [[]], [[1], [2, 3]], [[True]], [[-1]], [[256]], [[1.5]], [[[1, 2, 3]]]):
            with self.assertRaises(ValueError):
                pixels.extract("B", "DAPI", invalid)

    def test_file_defaults_do_not_assume_the_demo_scale(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.pgm"
            path.write_bytes(b"P5\n2 2\n255\n" + bytes([10, 35, 0, 255]))
            image = pixels.read_image(path)
            self.assertEqual(image, [[10, 35], [0, 255]])
            local = pixels.extract("B", "Actin", image)
            self.assertIsNone(local["measurement"])
            synthetic = pixels.extract("B", "Actin", pixels.read_image(path, synthetic=True))
            self.assertEqual(local["vector"], synthetic["vector"])
            self.assertEqual(self.evaluate(synthetic["measurement"])["status"], "computed")
            real = pixels.extract("B", "Actin", pixels.read_image(path, scale_id="test-scale"))
            self.assertEqual(self.evaluate(real["measurement"])["status"], "unknown")
            with self.assertRaises(ValueError):
                pixels.read_image(path, scale_id=pixels.SCALE_IDS["B"])
            path.write_bytes(b"P2\n# comment\n4 4\n255\n0 0 0 0\n0 210 210 0\n0 211 211 0\n0 0 0 0")
            for flag in (False, True):
                plane = pixels.read_image(path, scale_id="test-scale", isotropic_pixels=flag)
                self.assertEqual(pixels.extract("B", "DAPI", plane)["measurement"] is not None, flag)

    def test_invalid_pgm_and_unavailable_codec(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.pgm"
            for raw in (b"P5\n2 1\n255\n0", b"P5\n1 1\n255\n01", b"P2 1 1 65535 9",
                        b"P2 1 1 255 -1", b"P2 1 1 255 256", b"P2 999999 999999 255 1",
                        b"P2 1 1 255 0 1", b"P6 1 1 255 1 1 1"):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    pixels.read_image(path)
            with patch.dict(sys.modules, {"PIL": None}), self.assertRaisesRegex(ValueError, "Pillow"):
                pixels.read_image(path.with_suffix(".jpg"))

    def test_optional_pillow_grayscale_no_multiframe_or_rgb_conversion(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("optional Pillow not installed")
        with TemporaryDirectory() as tmp:
            gray = Image.new("L", (7, 5), 83)
            for suffix in (".png", ".jpg", ".tiff"):
                path = Path(tmp) / ("gray" + suffix)
                gray.save(path)
                self.assertEqual(pixels.read_image(path), [[83] * 7] * 5)
            gray.save(path, save_all=True, append_images=[gray])
            with self.assertRaises(ValueError):
                pixels.read_image(path)
            Image.new("I;16", (7, 5)).save(path)
            with self.assertRaises(ValueError):
                pixels.read_image(path)
            jpeg = path.with_suffix(".jpg")
            gray.convert("RGB").save(jpeg)
            with self.assertRaisesRegex(ValueError, "export"):
                pixels.read_image(jpeg)
