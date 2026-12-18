"""Check the public protocol draft and synthetic inputs, including real-mode failures."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from paper2kb import __main__ as cli
from paper2kb import targets


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SMOKE = EXAMPLES / "smoke.json"
TEMPLATE = EXAMPLES / "real.template.json"


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(SMOKE.read_text(encoding="utf-8"))

    def test_draft_is_not_a_runnable_registration(self):
        draft = json.loads((EXAMPLES / "targets.draft.json").read_text(encoding="utf-8"))
        a, b = draft["tasks"]["A"], draft["tasks"]["B"]
        counts = a["well_counts"]
        self.assertEqual(sum(a["fixed_fold_well_counts"]), counts["total"])
        self.assertEqual(sum(a["fixed_fold_lineage_counts"]), a["n_units"])
        self.assertIsNone(counts["positive"])
        self.assertIsNone(counts["negative"])
        self.assertIsNone(a["metric"])
        self.assertEqual(a["available_fields"], a["mask_fields"])
        self.assertEqual(len(a["mask_fields"]), 4)
        self.assertEqual(b["target"], "同期 Ki-67 阳性比例")
        self.assertEqual(b["available_fields"], ["DAPI", "Actin"])
        for field in ("n_fields_of_view", "n_recomputable_fractions", "n_fields_with_batch",
                      "n_known_batches", "n_missing_donor_or_batch"):
            self.assertIsNone(b[field], field)
        self.assertNotEqual(a["evidence_scope"], b["evidence_scope"])
        for card in (a, b):
            self.assertFalse(card["metric_preregistered"])
            self.assertFalse(card["conditions_confirmed"])
            self.assertIsNone(card["delta"])
            self.assertIsNone(card["max_review_hours"])
        self.assertIsNone(b["metric"])
        self.assertEqual(draft["fm"]["kind"], "formal_model")
        self.assertNotIn("samples", draft)
        self.assertNotIn("fixed_folds", draft)
        with self.assertRaisesRegex(ValueError, "mode"):
            cli.run(draft)

    def test_required_card_fields_for_both_tasks(self):
        template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        for task, card in self.data["tasks"].items():
            real_only = {"evidence_scope", "metric_preregistered", "conditions_confirmed"}
            self.assertEqual(card.keys() | real_only, template["tasks"][task].keys())
            for key in card:
                with self.subTest(task=task, key=key):
                    changed = deepcopy(self.data)
                    del changed["tasks"][task][key]
                    with self.assertRaisesRegex(ValueError, f"tasks.{task}"):
                        targets.run(changed)

    def test_explicit_mode_and_definition(self):
        for change in ({"mode": None}, {"synthetic": 1}, {"mode": "real"},
                       {"fm": {"kind": "demo", "definition": "待确认"}},
                       {"tasks": {"A": self.data["tasks"]["A"]}},
                       {"tasks": dict.fromkeys("AB", self.data["tasks"]["A"])},
                       {"mode": "real", "synthetic": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                targets.run(self.data | change)

    def test_thresholds_counts_and_forbidden_features(self):
        card = self.data["tasks"]["A"]
        for key, value in (
            ("n_units", 8), ("n_positive", 1), ("n_external", -1),
            ("min_units", True), ("min_events", 0), ("horizon_days", 1.5),
            ("max_subgroup_harm", -0.1), ("max_review_hours", float("inf")),
            ("delta", 0), ("delta", 1.01), ("max_ci_width", float("nan")),
            ("example", {"label": 1}), ("available_fields", ["x", "id"]),
            ("forbidden_fields", ["x"]), ("group_key", "id"),
            ("link_fields", {"concepts": ["label"], "context": ["x"]}),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.data["tasks"]["A"] = card | {key: value}
                targets.run(self.data)

    def test_mae_has_no_event_threshold(self):
        card = self.data["tasks"]["B"]
        card.update(metric="MAE", baseline="ridge")
        with self.assertRaisesRegex(ValueError, "min_events"):
            targets.run(self.data)
        card.update(min_events=None, n_positive=None)
        self.data["samples"][-1]["label"] = -3.5
        self.assertEqual(targets.run(self.data)["status"], "synthetic")

    def test_temporal_and_sample_integrity(self):
        for field, value in (("cutoff", "2024-02-31"), ("cutoff", "2024-01-03"),
                             ("labels_as_of", "2024-01-03"), ("samples", [])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                targets.run(self.data | {field: value})
        sample = self.data["samples"][0]
        for field, value in (("label", True), ("label", 3), ("id", "b1"),
                             ("features", {"undeclared": 1}), ("subgroups", "u"),
                             ("concepts", [None]), ("group", " "), ("group", "g1 ")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.data["samples"][0] = sample | {field: value}
                targets.run(self.data)

    def test_group_is_global_and_counted_once(self):
        self.data["samples"].append(dict(self.data["samples"][1], id="repeat"))
        held_out = {"id": "held", "task": "B", "group": "new", "split": "test"}
        self.data["samples"].append(held_out)
        self.assertTrue(targets.run(self.data)["valid"])
        held_out["group"] = "g2"
        with self.assertRaisesRegex(ValueError, "group"):
            targets.run(self.data)

    def test_empty_template_stops_before_overlap(self):
        with patch.object(cli.overlap, "run") as audit, redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as error:
                cli.main([str(TEMPLATE)])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("fm", errors.getvalue())
        audit.assert_not_called()

    def test_cli_demo_is_not_a_real_pass(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main([str(SMOKE)]), 0)
        reports = json.loads(output.getvalue())
        self.assertEqual(tuple(reports), cli.STAGES)
        self.assertEqual(reports["targets"]["status"], "synthetic")
        self.assertEqual(reports["predictions"]["status"], "synthetic")
        self.assertEqual(reports["decision"]["action"], "hold")
        self.assertFalse(reports["decision"]["expand_shared_kb"])

    def _incomplete_real_input(self):
        self.data.update(mode="real", synthetic=False, fm={"kind": "test", "definition": "test only"})
        for task, card in self.data["tasks"].items():
            card.update(name=f"test {task}", metric_preregistered=True, conditions_confirmed=True,
                        evidence_scope={"context": "C", "object": "Y", "endpoint": "test", "window": "test"})
        for name in cli.STAGES:
            self.data[name] = {"status": "passed", "passed": True, "forged": True}

    def test_real_registration_cannot_infer_missing_confirmations(self):
        self._incomplete_real_input()
        card = self.data["tasks"]["B"]
        for key, value in (("metric_preregistered", False), ("conditions_confirmed", 1),
                           ("evidence_scope", {}), ("mask_fields", ["label"])):
            self.data["tasks"]["B"] = card | {key: value}
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                targets.run(self.data)

    def test_no_supplied_stage_can_approve_missing_reviews(self):
        self._incomplete_real_input()
        reports = cli.run(self.data)
        for report in reports.values():
            self.assertNotIn("forged", report)
        self.assertIsNone(reports["evidence"]["snapshot"])
        self.assertEqual(reports["predictions"]["status"], "blocked")
        self.assertEqual(reports["predictions"]["tasks"], {})
        self.assertEqual(reports["decision"]["action"], "hold")

    def test_missing_review_after_valid_targets_and_overlap(self):
        self._incomplete_real_input()
        audit = {"status": "passed", "blockers": [], "manifest_sha256": "test"}
        with patch.object(Path, "read_text", return_value=json.dumps(self.data)):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(["--check-targets", str(SMOKE)]), 0)
                self.assertEqual(set(json.loads(output.getvalue())), {"targets"})
            with patch.object(cli.overlap, "run", return_value=audit), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main([str(SMOKE)]), 1)
        reports = json.loads(output.getvalue())
        self.assertFalse(reports["evidence"]["passed"])
        self.assertIsNone(reports["evidence"]["snapshot"])
        self.assertEqual(reports["predictions"]["tasks"], {})
        self.assertEqual(reports["decision"]["action"], "hold")

    def test_duplicate_json_key_rejected(self):
        with patch.object(Path, "read_text", return_value='{"mode":"real","mode":"demo"}'):
            with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
                cli.main([str(SMOKE)])
        self.assertIn("重复", errors.getvalue())
