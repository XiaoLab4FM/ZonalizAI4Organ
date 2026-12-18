"""Synthetic measurements only; no real images, reviews or medical cutoffs."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from paper2kb.rules import audit_candidates, candidate_digest, evaluate


class CandidateRuleTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "feature_rules.json"
        self.fixture = json.loads(path.read_text(encoding="utf-8"))
        self.cards = json.loads(path.with_name("targets.draft.json").read_text(encoding="utf-8"))
        self.examples = self.fixture["examples"]
        self.nuclei, self.brightfield, self.actin = self.examples

    def unknown(self, rule, row, **kwargs):
        result = evaluate(rule, row, **kwargs)
        self.assertEqual(result["status"], "unknown", result)
        self.assertIsNone(result["value"])
        self.assertTrue(result["reason"])
        self.assertFalse(result["eligible_for_prediction"])

    def test_catalog_version_pins_screening_and_provisional_families(self):
        self.assertEqual(self.fixture["catalog_version"], "feature-rules.v1")
        self.assertEqual(candidate_digest(self.fixture),
                         "02ad0bd00f6be94f51c4053e98101d8f90969f917974584b29dfea1d1d09a8d2")
        refs = self.fixture["references"]
        self.assertEqual(len(refs), 4)
        for ref in refs.values():
            self.assertTrue(ref["family"].startswith("provisional:"))
            self.assertIsNone(ref["publication_version"])
            self.assertTrue(ref["screening"]["A"] and ref["screening"]["B"])
        refs["yang-motivation"]["screening"]["B"] = "changed"
        with self.assertRaisesRegex(ValueError, "catalog"):
            audit_candidates(self.fixture, self.cards)

    def test_catalog_audit_separates_missing_inputs_and_disjoint_endpoint_claims(self):
        report = audit_candidates(self.fixture, self.cards)
        self.assertEqual(report["endpoint_claim_overlap"], "disjoint_by_definition")
        self.assertEqual(report["scope_differences"], ["context", "endpoint", "object", "window"])
        self.assertEqual(report["shared_operators"], ["texture.glcm_contrast.v1"])
        self.assertEqual([row["status"] for row in report["measurements"]], ["missing_measurement"] * 3)
        self.assertFalse(report["frozen"])
        self.assertFalse(report["eligible_for_prediction"])
        # Neither a synthetic example nor a label can fill a missing measurement.
        for item in self.examples:
            del item["row"], item["expected_value"]
        self.cards["samples"] = [{"label": 1, "fraction_detectable_snr3": 0.8}]
        self.cards["tasks"]["B"].pop("label_rule")
        self.assertEqual(audit_candidates(self.fixture, self.cards), report)
        self.cards["tasks"]["B"]["available_fields"].append("DAPI.paired_nucleus_dimensions_px")
        revised = audit_candidates(self.fixture, self.cards)
        self.assertNotEqual(revised["audit_input_sha256"], report["audit_input_sha256"])
        self.assertEqual(revised["measurements"][0]["status"], "declared_only")
        self.assertEqual(revised["endpoint_claim_overlap"], report["endpoint_claim_overlap"])

    def test_examples_compute_auditable_candidates_not_outcomes(self):
        self.assertTrue(self.fixture["synthetic"])
        self.assertEqual(self.fixture["review_status"], "unreviewed")
        for example in self.examples:
            rule, row = example["rule"], example["row"]
            self.assertIn(rule["claim_id"], self.fixture["references"])
            self.assertNotIn("threshold", rule)
            result = evaluate(rule, row)
            self.assertEqual(result["status"], "computed", result)
            self.assertEqual(result["value"], example["expected_value"])
            self.assertTrue(result["candidate_only"])
            self.assertFalse(result["eligible_for_prediction"])
            self.assertEqual(result["trace"]["inputs"], row["features"])
            self.assertEqual(result["trace"]["rule"], rule)

    def test_mean_of_per_nucleus_ratios_not_ratio_of_totals(self):
        rule, row = self.nuclei["rule"], self.nuclei["row"]
        result = evaluate(rule, row)
        self.assertEqual(result["value"], (4 / 8 + 3 / 4) / 2)
        self.assertNotEqual(result["value"], (4 + 3) / (8 + 4))
        row["features"]["DAPI"]["value"].clear()
        self.assertEqual(len(result["trace"]["inputs"]["DAPI"]["value"]), 2)
        self.unknown(rule, row)

    def test_reject_malformed_or_unpaired_nuclei(self):
        for change in ({"width": 0}, {"width": 9}, {"length": 0}, {"length": float("inf")},
                       {"boundary": True}, {"valid": False}, {"id": "n2"}, {"length_scale": 2}):
            with self.subTest(change=change):
                rule, row = self.nuclei["rule"], deepcopy(self.nuclei["row"])
                row["features"]["DAPI"]["value"][0].update(change)
                self.unknown(rule, row)

    def test_reject_mask_channel_scale_and_unknown_provenance(self):
        for change in ({"channel": "Actin"}, {"mask_source": "CH3"}, {"mask_source": "unknown"},
                       {"mask_source": "Ki-67_positive"}, {"isotropic_pixels": False},
                       {"source": ""}, {"source": "unknown"}, {"scale_id": "other"},
                       {"unit": "um"}, {"source": "derived_from_CH-3"}):
            with self.subTest(change=change):
                row = deepcopy(self.nuclei["row"])
                row["features"]["DAPI"].update(change)
                self.unknown(self.nuclei["rule"], row)

    def test_texture_reuses_operator_not_task_or_endpoint(self):
        a, b = self.brightfield, self.actin
        self.assertEqual(a["rule"]["id"], b["rule"]["id"])
        self.assertNotEqual(a["rule"]["scope"], b["rule"]["scope"])
        self.assertEqual(evaluate(a["rule"], a["row"])["value"], (3 * 4 + 1) / 4)
        self.unknown(a["rule"], b["row"])
        self.unknown(b["rule"], a["row"])
        self.unknown(a["rule"], {**a["row"], "scope": b["row"]["scope"]})
        b["row"]["features"]["Actin"]["channel"] = "DAPI"
        self.unknown(b["rule"], b["row"])

    def test_texture_rejects_late_inputs_and_invalid_pairs(self):
        for change in ({"day": 4}, {"day": 10}, {"day": False}, {"channel": "CH3"},
                       {"levels": 8}, {"distance_px": 2}, {"valid_pairs_only": False},
                       {"mask_source": "label"}, {"value": []}, {"value": [["h", 0, 0, 1]]},
                       {"value": [["h", 0, 1, 1], ["v", 1, 16, 1]]},
                       {"value": [["h", 0, 0, 0], ["v", 1, 2, 2]]}):
            with self.subTest(change=change):
                row = deepcopy(self.brightfield["row"])
                row["features"]["brightfield"].update(change)
                self.unknown(self.brightfield["rule"], row)

    def test_field_policy_and_no_promotion_by_flag(self):
        rule, row = self.actin["rule"], self.actin["row"]
        card = {"evidence_scope": rule["scope"], "available_fields": ["Actin"],
                "forbidden_fields": ["CH3"]}
        data = {"tasks": {"B": card}, "mode": "demo", "evidence": {"passed": True}}
        result = evaluate(rule, row, data=data)
        self.assertEqual(result["status"], "computed")
        self.assertFalse(result["eligible_for_prediction"])
        card["forbidden_fields"].append("Actin")
        self.unknown(rule, row, data=data)
        self.unknown({**rule, "threshold": 1}, row)
        self.unknown({**rule, "op": "ratio"}, row)
        self.unknown({**rule, "approved": True}, row)
        self.unknown(rule, {**row, "split": "test"})

    def scalar_case(self):
        scope = self.nuclei["rule"]["scope"]
        rule = {"id": "mock", "claim_id": "fixture", "task": "B", "scope": scope,
                "op": "ratio", "numerator": "a", "denominator": "b", "unit": "px"}
        row = {"id": "mock", "task": "B", "scope": scope, "features": {
            key: {"value": val, "unit": "px", "source": "synthetic-v1"}
            for key, val in (("a", 2), ("b", 8))}}
        return rule, row

    def test_ratio_never_supplies_a_cutoff_or_imputes_a_denominator(self):
        rule, row = self.scalar_case()
        self.assertEqual(evaluate(rule, row)["value"], 0.25)
        self.unknown({**rule, "threshold": 1}, row)
        row["features"]["b"]["channel"] = "CH3"
        self.unknown(rule, row)
        del row["features"]["b"]["channel"]
        for invalid in (None, False, "8", 0, -1, float("nan"), float("inf")):
            row["features"]["b"]["value"] = invalid
            self.unknown(rule, row)
        del row["features"]["b"]
        self.unknown(rule, row)

    def test_fixed_comparisons_only_never_label_or_dynamic_expression(self):
        rule, row = self.scalar_case()
        del rule["numerator"], rule["denominator"]
        rule.update(op=">=", feature="a", threshold=2)
        self.assertEqual(evaluate(rule, row)["status"], "satisfied")
        self.assertEqual(evaluate({**rule, "op": ">"}, row)["status"], "unsatisfied")
        self.unknown({**rule, "op": "a > 0"}, row)
        self.unknown({**rule, "threshold": None}, row)
        for forbidden in ("SNR≥3", "s_n_r", "Ki-67", "CH3", "ever_beat", "标签",
                          "fraction_detectable_snr3", "positive_nuclei", "nucleus_count"):
            row["features"][forbidden] = row["features"]["a"]
            self.unknown({**rule, "feature": forbidden}, row)
        row["features"]["a"]["source"] = "SNR≥3"
        self.unknown(rule, row)
