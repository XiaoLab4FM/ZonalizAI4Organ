"""The offline method loader must not expose any fixture observations."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from paper2kb import catalog, rules


class CatalogTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "feature_rules.json"
        self.source = json.loads(path.read_text(encoding="utf-8"))

    def load_modified(self):
        with patch.object(Path, "read_text", return_value=json.dumps(self.source)):
            return catalog.load_catalog()

    def test_traceable_templates_without_sample_data(self):
        report = catalog.load_catalog()
        self.assertEqual(report["catalog_sha256"], rules.candidate_digest(self.source))
        self.assertEqual(report["catalog_version"], "feature-rules.v1")
        self.assertEqual(report["review_status"], "unreviewed")
        self.assertTrue(report["candidate_only"])
        self.assertFalse(report["eligible_for_prediction"])
        self.assertEqual(set(report["rules"]["A"]), {"texture.glcm_contrast.v1"})
        self.assertEqual(set(report["rules"]["B"]), set(rules.IMAGING))
        self.assertEqual(set(report["formulas"]), set(rules.IMAGING))
        self.assertIn("meanₖ(核宽ₖ / 核长ₖ)", report["formulas"]["msc.nucleus_width_length.v1"])
        self.assertIn("nᵢⱼ(i − j)² / Σᵢⱼ nᵢⱼ", report["formulas"]["texture.glcm_contrast.v1"])
        for task, templates in report["rules"].items():
            for rule in templates.values():
                ref = report["references"][rule["claim_id"]]
                self.assertEqual(ref["role"], "measurement")
                self.assertTrue(ref["locator"] and ref["url"] and ref["record_version"])
                self.assertEqual(rule["scope"], rules.SCOPES[task])
                self.assertNotIn("scale_id", rule)
        for example in self.source["examples"]:
            del example["row"], example["expected_value"]
        self.assertEqual(report, self.load_modified())
        self.assertEqual(report, json.loads(json.dumps(report)))

    def test_evaluation_uses_caller_measurement_and_scale(self):
        template = catalog.load_catalog()["rules"]["A"]["texture.glcm_contrast.v1"]
        row = {
            "id": "unit-test", "task": "A", "scope": rules.SCOPES["A"],
            "features": {"brightfield": {
                "source": "unit-test-raster", "unit": "pairs", "scale_id": "unit-test-scale",
                "channel": "brightfield", "day": 0, "mask_source": "none",
                "levels": 16, "distance_px": 1, "valid_pairs_only": True,
                "value": [["h", 0, 2, 2], ["v", 0, 4, 1]],
            }},
        }
        self.assertEqual(rules.evaluate(template, row)["status"], "unknown")
        result = rules.evaluate(dict(template, scale_id="unit-test-scale"), row)
        self.assertEqual(result["value"], (2 * 4 + 16) / 3)
        self.assertFalse(result["eligible_for_prediction"])

    def test_rejects_missing_citations_motivations_and_mismatches_even_if_rehashed(self):
        for change in ({"source": ""}, {"claim_id": "absent"}, {"claim_id": "yang-motivation"},
                       {"claim_id": "haralick-contrast"}, {"scope": rules.SCOPES["A"]},
                       {"op": "glcm_contrast"}, {"feature": "CH3"}):
            with self.subTest(change=change):
                example = self.source["examples"][0]
                with patch.dict(example["rule"], change):
                    self.source["catalog_sha256"] = rules.candidate_digest(self.source)
                    with self.assertRaises(ValueError):
                        self.load_modified()

    def test_rejects_missing_provenance_or_changed_pinned_version(self):
        ref = self.source["references"]["kowal-width-length"]
        for target, changes in ((ref, {"locator": ""}), (ref, {"role": "motivation_only"}),
                                (self.source, {"catalog_version": "other"}),
                                (self.source, {"catalog_sha256": "0" * 64})):
            with self.subTest(changes=changes), patch.dict(target, changes):
                with self.assertRaises(ValueError):
                    self.load_modified()
