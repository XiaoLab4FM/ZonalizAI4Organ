import hashlib
import json
import unittest

from paper2kb import decision


class BootstrapTests(unittest.TestCase):
    def test_tied_ap_and_single_class_draws(self):
        rows = [
            ("a", 1, {"K": 1, "X": 0.5}),
            ("b", 0, {"K": 0, "X": 0.5}),
        ]
        result = decision._bootstrap("AP", rows, [("K", "X")])
        self.assertEqual(result["scores"], {"K": 1, "X": 0.5})
        self.assertEqual(result["prevalence"], 0.5)
        self.assertEqual(result["positive_units"], 1)
        self.assertTrue(0 < result["valid_draws"] < 2000)
        self.assertEqual(result["comparisons"]["K-X"]["ci95"], [0.5, 0.5])
        self.assertEqual(decision._bootstrap("AP", rows[:1], [("K", "X")])["valid_draws"], 0)

    def test_paired_mae_clusters_and_reproducibility(self):
        rows = [(str(i), 0, {"K": i, "X": i + 1, "R": 0}) for i in range(8)]
        pairs = [("K", "X"), ("K", "R")]
        result = decision._bootstrap("MAE", rows, pairs)
        self.assertEqual(result["valid_draws"], 2000)
        self.assertEqual(result["comparisons"]["K-X"], {"gain": 1, "ci95": [1, 1]})
        self.assertEqual(result["comparisons"]["K-R"]["gain"], -3.5)
        # Duplicate measurements in every group cannot narrow the intervals.
        repeat = decision._bootstrap("MAE", rows[::-1] * 3, pairs)
        self.assertEqual(repeat["n_units"], 8)
        self.assertEqual(repeat["comparisons"], result["comparisons"])


def bind_samples(data):
    data["samples"] = [
        {"id": row["id"], "task": name, "group": row["group"], "fold": row["fold"],
         "split": "dev", "features": {"x": 1}, "label": row["y"],
         "subgroups": row["subgroups"].copy()}
        for name, task in data["predictions"]["tasks"].items() for row in task["oof"]
    ]
    folds = {row["group"]: row["fold"] for row in data["samples"]}
    data["fixed_folds"] = folds
    encoded = json.dumps(folds, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    data["predictions"]["protocol"] = {
        "split": "fixed_grouped_dev_oof",
        "fixed_folds_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
    }


def fixture():
    """Idealized upstream outputs to exercise real-mode branches, not study data."""
    data = {
        "mode": "real", "synthetic": False, "tasks": {},
        "targets": {"status": "passed", "valid": True},
        "overlap": {"status": "passed", "shared_ids": ["e1"]},
        "evidence": {"passed": True, "snapshot": "v1", "cost": {
            "kind": "measured", "verified": True,
            "separate_review_hours": 5, "shared_review_hours": 3,
            "task_review_hours": {"A": 1, "B": 2},
        }},
        "predictions": {"status": "passed", "synthetic": False, "tasks": {}},
    }
    for task in ("A", "B"):
        data["tasks"][task] = {
            "metric": "MAE", "delta": 1, "min_units": 8, "max_ci_width": 1,
            "max_subgroup_harm": 0.5, "max_review_hours": 2,
            "available_fields": ["x"], "n_units": 8,
            "metric_preregistered": True, "conditions_confirmed": True,
        }
        data["predictions"]["tasks"][task] = {
            "metric": "mae", "controls": {"permutation_valid": True, "removal_valid": True},
            "oof": [
                {"id": f"{task}{i}", "group": f"g{i}", "fold": i % 2, "y": 0,
                 "subgroups": ["left" if i < 4 else "right"],
                 "scores": {"X": 4, "R": 2, "K": 0, "P": 3, "S": 2, "S_random": 1, "counts": 3}}
                for i in range(8)
            ],
        }
    bind_samples(data)
    return data


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.tasks = self.data["predictions"]["tasks"]

    def test_best_possible_result_is_internal_only(self):
        report = decision.run(self.data)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["action"], "independent_validation")
        self.assertEqual(report["cost"]["saved_review_hours"], 2)
        self.assertEqual(report["tasks"]["B"]["comparisons"]["S_random-S"]["gain"], 1)
        self.assertEqual(report["validation"], "development_oof_only")
        for flag in ("expand_shared_kb", "joint_training", "hardware_upgrade"):
            self.assertFalse(report[flag])

    def test_empty_demo_or_unverified_inputs_never_decide(self):
        self.assertEqual(decision.run({})["action"], "hold")
        for key in ("targets", "overlap", "evidence", "predictions", "synthetic"):
            with self.subTest(key=key):
                result = decision.run({k: v for k, v in self.data.items() if k != key})
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["action"], "hold")
                self.assertEqual(result["tasks"]["A"]["status"], "hold")
        self.data["predictions"]["synthetic"] = True
        result = decision.run(self.data)
        self.assertEqual(result["status"], "synthetic")
        self.assertEqual(result["action"], "hold")
        self.assertEqual(result["tasks"]["A"]["status"], "hold")

    def test_missing_preregistration_or_unconfirmed_conditions(self):
        for field in ("metric_preregistered", "conditions_confirmed", "metric"):
            with self.subTest(field=field):
                data = fixture()
                del data["tasks"]["A"][field]
                result = decision.run(data)
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["knowledge_evidence"], "insufficient")
                self.assertEqual(result["tasks"]["B"]["status"], "hold")
        self.data["tasks"]["B"]["conditions_confirmed"] = "unknown"
        self.assertIn("B:unconfirmed_conditions", decision.run(self.data)["blockers"])

    def test_repeated_rows_cannot_inflate_the_independent_unit_count(self):
        # A generic repeated-measures MAE fixture; no real endpoint is assigned.
        self.data["tasks"]["A"].update(n_units=12, min_units=13)
        prototype = self.tasks["A"]["oof"][0]
        self.tasks["A"]["oof"] = [
            dict(prototype, id=f"r{i}", group=f"u{i % 12}", fold=i % 4) for i in range(30)
        ]
        bind_samples(self.data)
        result = decision.run(self.data)
        report = result["tasks"]["A"]
        self.assertEqual((report["n_rows"], report["n_units"], report["n_folds"]), (30, 12, 4))
        self.assertIn("A:too_few_units", result["blockers"])
        # Relabeling units in the prediction output must not manufacture sample size.
        for row in self.tasks["A"]["oof"]:
            row["group"] = row["id"]
        self.assertIn("A:development_row_mismatch", decision.run(self.data)["blockers"])

    def test_mismatched_fold_or_changed_protocol_is_not_a_knowledge_gain(self):
        for sample in self.data["samples"]:
            del sample["fold"]  # the frozen group map remains authoritative
        self.tasks["B"]["oof"][0]["fold"] = 1
        result = decision.run(self.data)
        self.assertIn("B:missing_or_changed_fold", result["blockers"])
        self.assertEqual(result["tasks"]["A"]["status"], "hold")
        self.data["fixed_folds"]["g0"] = 1
        self.assertIn("B:unverified_fold_protocol", decision.run(self.data)["blockers"])

    def test_single_class_mask_stratum_blocks_even_with_perfect_pooled_ap(self):
        self.data["tasks"]["B"].update(metric="AP", min_events=4, delta=0.02, mask_fields=["x"])
        self.tasks["B"]["metric"] = "ap"
        for i, row in enumerate(self.tasks["B"]["oof"]):
            row["y"] = i % 2
            row["scores"] = dict.fromkeys(row["scores"], 0.5)
            row["scores"].update(K=row["y"], S_random=row["y"], mask=0.5)
        bind_samples(self.data)
        for sample in self.data["samples"]:
            if sample["task"] == "B":
                sample["features"]["x"] = 1 - sample["label"]
        result = decision.run(self.data)
        self.assertIn("B:single_class_mask_stratum", result["blockers"])
        self.assertEqual(result["action"], "hold")
        self.assertEqual(result["tasks"]["B"]["scores"]["K"], 1)

    def test_optional_mask_control_must_be_complete_paired_and_outperformed(self):
        self.data["tasks"]["A"]["mask_fields"] = ["x"]
        for row in self.tasks["A"]["oof"]:
            row["scores"]["mask"] = 3
        result = decision.run(self.data)
        self.assertEqual(result["action"], "independent_validation")
        self.assertEqual(result["tasks"]["A"]["comparisons"]["K-mask"]["ci95"], [3, 3])
        self.assertNotIn("K-mask", result["tasks"]["B"]["comparisons"])
        for row in self.tasks["A"]["oof"]:
            row["scores"].update(K_auto=1, mask=1)
        self.assertIn("A:manual_only", decision.run(self.data)["blockers"])
        for row in self.tasks["A"]["oof"]:
            row["scores"]["mask"] = row["scores"]["K"]
        self.assertIn("A:mask_gain_not_established", decision.run(self.data)["blockers"])
        del self.tasks["A"]["oof"][0]["scores"]["mask"]
        self.assertIn("A:same_fold_mask_control_required", decision.run(self.data)["blockers"])

    def test_missing_nonmask_field_does_not_require_a_mask_protocol(self):
        self.data["samples"][0]["features"] = {}
        self.assertEqual(decision.run(self.data)["action"], "independent_validation")
        self.data["tasks"]["A"]["mask_fields"] = ["x"]
        self.assertIn("A:invalid_mask_values", decision.run(self.data)["blockers"])

    def test_standalone_mask_results_cannot_substitute_for_paired_knowledge_arms(self):
        for row in self.tasks["A"]["oof"]:
            row["scores"] = {"mask_lr": 0.5}
        result = decision.run(self.data)
        self.assertEqual(result["knowledge_evidence"], "insufficient")
        self.assertEqual(result["action"], "hold")
        self.assertNotIn("comparisons", result["tasks"]["A"])
        self.data["predictions"] = {
            "status": "passed", "task": "A", "synthetic": False,
            "protocol": {"knowledge_comparison": "unsupported"}, "oof": self.tasks["A"]["oof"],
        }
        self.assertEqual(decision.run(self.data)["knowledge_evidence"], "insufficient")

    def test_cost_or_snapshot_cannot_be_assumed(self):
        for change in ({"shared_review_hours": 5}, {"verified": False},
                       {"kind": "estimated"}, {"verified": None},
                       {"task_review_hours": {"A": 3, "B": 1}}, {"task_review_hours": {}}):
            with self.subTest(change=change):
                data = fixture()
                data["evidence"]["cost"].update(change)
                result = decision.run(data)
                self.assertEqual(result["action"], "hold")
                self.assertTrue(result["cost"]["blockers"])
        del self.data["evidence"]["snapshot"]
        self.assertIn("missing_frozen_snapshot", decision.run(self.data)["blockers"])

    def test_null_or_unmatched_shared_removal(self):
        for row in self.tasks["A"]["oof"]:
            row["scores"]["S"] = row["scores"]["S_random"]
        self.assertEqual(decision.run(self.data)["action"], "keep_single_task")
        self.tasks["A"]["controls"]["removal_valid"] = False
        result = decision.run(self.data)
        self.assertEqual(result["action"], "hold")
        self.assertIn("A:unmatched_removal", result["blockers"])

    def test_single_task_then_stop_both_when_upper_bound_below_delta(self):
        for task in ("A", "B"):
            for row in self.tasks[task]["oof"]:
                row["scores"]["X"] = 0.5
            result = decision.run(self.data)
            self.assertEqual(result["tasks"][task]["reason"], "manual_below_delta")
            self.assertEqual(result["action"], "keep_single_task" if task == "A" else "stop")

    def test_subgroup_harm_stops_even_with_overall_gain(self):
        for row in self.tasks["B"]["oof"][:4]:
            row["scores"]["K"] = 3
        report = decision.run(self.data)
        self.assertEqual(report["tasks"]["B"]["reason"], "subgroup_harm")
        self.assertEqual(report["tasks"]["B"]["subgroup_harm"], {"left": 1, "right": 0})
        self.assertEqual(report["action"], "keep_single_task")

    def test_retrieval_or_permutation_explains_gain(self):
        for arm in ("P", "R"):
            data = fixture()
            for task in data["predictions"]["tasks"].values():
                for row in task["oof"]:
                    row["scores"][arm] = row["scores"]["K"]
            self.assertEqual(decision.run(data)["action"], "keep_retrieval")

    def test_automatic_only_failure_is_not_manual_futility(self):
        for row in self.tasks["B"]["oof"]:
            row["scores"]["K_auto"] = 2
        report = decision.run(self.data)
        self.assertEqual(report["action"], "hold")
        self.assertEqual(report["tasks"]["B"]["status"], "repair_extraction")
        for row in self.tasks["B"]["oof"]:
            row["scores"]["K_auto"] = 3 if "left" in row["subgroups"] else 0
        self.assertIn("B:automatic_subgroup_harm", decision.run(self.data)["blockers"])

    def test_point_gain_at_delta_does_not_override_zero_lower_bound(self):
        self.data["tasks"]["A"]["max_ci_width"] = 10
        for i, row in enumerate(self.tasks["A"]["oof"]):
            row["scores"]["X"] = 8 if i == 0 else 0
        result = decision.run(self.data)
        diff = result["tasks"]["A"]["comparisons"]["K-X"]
        self.assertEqual(diff["gain"], 1)
        self.assertEqual(diff["ci95"][0], 0)
        self.assertIn("A:benefit_not_established", result["blockers"])

    def test_undefined_or_wide_is_not_futility(self):
        for row in self.tasks["A"]["oof"][:4]:
            row["scores"]["X"] = 0
        result = decision.run(self.data)
        self.assertIn("A:wide_interval", result["blockers"])
        del self.tasks["B"]["oof"][0]["scores"]["R"]
        result = decision.run(self.data)
        self.assertEqual(result["action"], "hold")
        self.assertIn("B:invalid_or_unpaired_predictions", result["blockers"])

    def test_event_gate_counts_units_not_repeated_rows(self):
        self.data["tasks"]["A"].update(metric="AP", min_events=5, delta=0.02)
        self.tasks["A"]["metric"] = "ap"
        for i, row in enumerate(self.tasks["A"]["oof"]):
            row["y"] = i % 2
            row["scores"] = dict.fromkeys(row["scores"], 0.5)
            row["scores"]["K"] = row["y"]
        repeated = [dict(row, id=row["id"] + "x") for row in self.tasks["A"]["oof"]]
        self.tasks["A"]["oof"].extend(repeated)
        bind_samples(self.data)
        report = decision.run(self.data)
        self.assertIn("A:too_few_events", report["blockers"])
        self.assertEqual(report["tasks"]["A"]["positive_units"], 4)
        self.assertEqual(report["tasks"]["A"]["calibration"]["K"]["brier"], 0)

    def test_mixed_metrics_are_never_averaged(self):
        self.data["tasks"]["A"].update(metric="AP", min_events=4, delta=0.02)
        self.tasks["A"]["metric"] = "ap"
        for i, row in enumerate(self.tasks["A"]["oof"]):
            row["y"] = i % 2
            row["scores"] = dict.fromkeys(row["scores"], 0.5)
            row["scores"].update(K=row["y"], S_random=row["y"])
        bind_samples(self.data)
        result = decision.run(self.data)
        self.assertEqual(result["action"], "independent_validation")
        self.assertEqual(result["tasks"]["A"]["comparisons"]["K-R"]["gain"], 0.5)
        self.assertEqual(result["tasks"]["B"]["comparisons"]["K-R"]["gain"], 2)
