"""End-to-end fixture properties, without any fitted or hard-coded scores."""

import math
import unittest
from collections import Counter
from random import Random

from paper2kb import imaging, pixels, synthetic


class SyntheticTests(unittest.TestCase):
    def test_fixed_protocol_repeats_across_seeds(self):
        first = synthetic.demo(42)
        self.assertEqual(first, synthetic.demo())
        second = synthetic.demo(7)
        for task in ("A", "B"):
            for key in (("lineage",) if task == "A" else ("spot", "batch")):
                mapping = {}
                for row in first[task]:
                    self.assertEqual(mapping.setdefault(row[key], row["fold"]), row["fold"])
                self.assertEqual([(r["id"], r[key], r["fold"]) for r in first[task]],
                                 [(r["id"], r[key], r["fold"]) for r in second[task]])
            self.assertEqual(len({r["id"] for r in first[task]}), len(first[task]))
        a = first["A"]
        self.assertEqual(Counter(r["fold"] for r in a), dict(enumerate(imaging.WELLS_PER_FOLD)))
        self.assertEqual(Counter({r["lineage"]: r["fold"] for r in a}.values()),
                         dict(enumerate(imaging.LINEAGES_PER_FOLD)))
        for i in range(4):
            self.assertEqual({r["label"] for r in a if r["fold"] == i}, {0, 1})
        self.assertNotEqual(first["B"][0]["DAPI"], second["B"][0]["DAPI"])
        self.assertEqual(len({r["batch"] for r in first["B"]}), 8)
        self.assertEqual(len({r["spot"] for r in first["B"]}), 16)
        with self.assertRaises(ValueError):
            synthetic.demo(True)

    def test_target_noise_does_not_change_any_pixels_or_missing_days(self):
        for generate in (synthetic._wells, synthetic._fields):
            first = generate(Random(11), Random(12), Random(13))
            second = generate(Random(11), Random(12), Random(14))
            self.assertNotEqual([r.pop("label") for r in first], [r.pop("label") for r in second])
            self.assertEqual(first, second)

    def test_visible_rasters_generate_finite_and_variable_measurements(self):
        data = synthetic.demo()
        values = {channel: set() for channel in ("brightfield", "Actin", "DAPI")}

        def measure(task, channel, image, day=None):
            result = pixels.extract(task, channel, image, day=day)
            self.assertTrue(all(map(math.isfinite, result["vector"])))
            self.assertGreater(result["vector"][1], 0)
            item = result["measurement"]
            self.assertEqual(item["channel"], channel)
            if channel == "DAPI":
                values[channel].add(item["value"][0]["width"] / item["value"][0]["length"])
            else:
                pairs = 2 * synthetic.SIZE * (synthetic.SIZE - 1)
                self.assertEqual(sum(c for _, _, _, c in item["value"]), pairs)
                values[channel].add(sum((i - j)**2 * c for _, i, j, c in item["value"]))

        masks = set()
        for row in data["A"]:
            self.assertEqual(set(row), {"id", "lineage", "fold", "label", "brightfield"})
            self.assertEqual(len(row["brightfield"]), 4)
            masks.add(tuple(image is not None for image in row["brightfield"]))
            for day, image in enumerate(row["brightfield"]):
                if image is not None:
                    measure("A", "brightfield", image, day)
        self.assertGreater(len(masks), 1)
        self.assertIn((True,) * 4, masks)
        for row in data["B"]:
            self.assertEqual(set(row), {"id", "spot", "batch", "fold", "label", "DAPI", "Actin"})
            self.assertTrue(0 <= row["label"] <= 100)
            for channel in ("DAPI", "Actin"):
                measure("B", channel, row[channel])
        for candidates in values.values():
            self.assertGreater(len(candidates), 1)
