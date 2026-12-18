"""In-memory synthetic imaging features only. No study files are loaded."""

import json
import math
import unittest
from copy import deepcopy

from paper2kb import imaging, predictions
from tests.test_predictions import demo


def wells(images=True):
    folds, rows = {}, []
    # Unequal numbers of lineages and wells per fold; no real identifiers.
    for fold, sizes in enumerate(((4, 4), (2, 2, 2), (4, 3, 2, 2), (2, 2, 1))):
        for n in sizes:
            i = len(folds)
            group = f"l{i}"
            folds[group] = fold
            for j in range(n):
                mask = [1, j % 2, 1, 1]
                row = {"id": f"w{i}:{j}", "lineage": group, "mask": mask, "label": (fold + j) % 2}
                if images:
                    row["daily_vectors"] = [[i, day] if bit else None for day, bit in enumerate(mask)]
                rows.append(row)
    return {"task": "A", "synthetic": True, "fixed_folds": folds, "samples": rows,
            "encoder": {"frozen": True, "name": "test-only", "version": "v1"}}


def spots():
    return {
        "task": "B", "synthetic": True, "group_by": "batch",
        "fixed_folds": {"b0": 1, "b1": 0},
        "samples": [
            {"id": f"r{i}", "spot": f"s{i//2}", "batch": f"b{i//4}", "label": 10 + 5*(i//4),
             "dapi": [i, i + 1], "actin": [i * 2]} for i in range(8)
        ],
    }


class ImagingTests(unittest.TestCase):
    def blocked(self, data):
        result = imaging.run(data)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["blockers"])
        self.assertFalse(result["oof"])

    def test_paired_wells_and_complete_day_subset(self):
        data = wells()
        result = imaging.run(data)
        self.assertEqual(result["status"], "synthetic", result["blockers"])
        self.assertEqual(result["protocol"]["threshold"], 0.5)
        self.assertIsNone(result["protocol"]["primary_metric"])
        self.assertEqual(result["protocol"]["lineages_per_fold"], [2, 3, 4, 3])
        self.assertEqual(result["protocol"]["solver"], "Newton")
        self.assertEqual(result["protocol"]["C"], 1)
        self.assertEqual(result["protocol"]["seed"], 42)
        self.assertEqual(len(result["oof"]), 30)
        arms = {"train_prevalence", "d3_lr", "mask_lr", "image_lr", "mask_image_lr"}
        for row in result["oof"]:
            self.assertEqual(row["fold"], data["fixed_folds"][row["group"]])
            self.assertEqual(set(row["scores"]), arms)
            self.assertTrue(all(0 <= p <= 1 for p in row["scores"].values()))
        for arm in arms:
            metrics = result["metrics"][arm]
            self.assertEqual(metrics["overall"]["n"], 30)
            self.assertEqual([m["n"] for m in metrics["folds"].values()], [8, 6, 11, 5])
            complete = metrics["complete_days"]
            self.assertEqual(complete["overall"], imaging._binary([
                (r["y"], r["scores"][arm]) for r in result["oof"] if r["complete_days"]
            ]))
            self.assertEqual(complete["overall"]["n"], 14)
            self.assertEqual(complete["folds"]["0"]["status"], "not_estimable")
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        data["samples"].reverse()
        self.assertEqual(result, imaging.run(data))

    def test_pooled_complete_well_auc_can_reflect_fold_offsets_only(self):
        # Constant per-fold scores, but the fold with more positives has a
        # lower score. Pooled AUC differs from either within-fold AUC.
        rows = [
            {"fold": fold, "scores": {"mask_lr": score}, "y": y, "complete_days": True}
            for fold, score, labels in ((0, 0.2, [1, 1, 1, 0]), (1, 0.8, [1, 0, 0, 0]))
            for y in labels
        ]
        subset = imaging._summarize(rows, "mask_lr", True)["complete_days"]
        self.assertEqual(subset["overall"]["roc_auc"], 0.25)
        self.assertIn("between-fold", subset["interpretation"])
        for metrics in subset["folds"].values():
            self.assertEqual(metrics["distinct_scores"], 1)
            self.assertEqual(metrics["roc_auc"], 0.5)

    def test_mask_only_is_not_fabricated_imagery(self):
        data = wells(False)
        del data["encoder"]
        data["samples"][0]["label"] = 1
        result = imaging.run(data)
        self.assertEqual(set(result["metrics"]), {"mask_lr", "d3_lr", "train_prevalence"})
        self.assertEqual(result["protocol"]["imagery"], "not_evaluated")
        self.assertEqual(result["protocol"]["post_hoc"], ["d3_lr"])
        self.assertTrue(result["descriptive"]["d3_mask"]["post_hoc"])
        self.assertEqual(result["descriptive"]["d3_mask"]["counts"]["0"], {"0": 0, "1": 0})
        for row in result["oof"]:
            train = [r["label"] for r in data["samples"]
                     if data["fixed_folds"][r["lineage"]] != row["fold"]]
            expected = sum(train) / len(train)
            self.assertEqual(row["scores"]["train_prevalence"], expected)
            self.assertAlmostEqual(row["scores"]["d3_lr"], expected)  # constant D3

    def test_newton_scores_satisfy_unweighted_summed_logloss_gradient(self):
        # Recover the actual fitted coefficient from two probabilities. Check
        # both score equations independently of how the Newton system is solved.
        train = [{"v": v, "constant": 1} for v in (2, 2, 2, 5, 5)]
        labels = [0, 1, 0, 1, 1]
        scores = imaging._logistic(train, labels, train + [{"v": 2, "constant": 99}])
        self.assertEqual(scores[0], scores[-1])
        z = [(r["v"] - 3.2) / math.sqrt(2.16) for r in train]
        logits = [math.log(p / (1 - p)) for p in scores]
        coefficient = (logits[3] - logits[0]) / (z[3] - z[0])
        errors = [p - y for p, y in zip(scores, labels)]
        self.assertLess(abs(sum(errors)), 1e-10)  # no intercept penalty
        self.assertLess(abs(coefficient + sum(x * err for x, err in zip(z, errors))), 1e-10)

    def test_unfitted_d3_rule_is_descriptive_only(self):
        data = wells(False)
        for row in data["samples"]:
            row["mask"][3] = 1 - row["label"]
        result = imaging.run(data)
        rule = result["descriptive"]["d3_mask"]
        self.assertTrue(rule["post_hoc"])
        self.assertFalse(rule["fitted"])
        self.assertEqual(rule["metrics"]["brier"], 0)
        self.assertGreater(result["metrics"]["d3_lr"]["overall"]["brier"], 0)
        self.assertNotIn("d3_mask", result["metrics"])

    def test_only_visible_days_and_never_metadata(self):
        row = wells()["samples"][0]
        row.update(after_d3="ignored", label=1)
        features = imaging._well(row, {}, True)
        self.assertEqual(features["image_lr"], {"image:0": 0, "image:1": 5/3})
        self.assertEqual(features["d3_lr"], {"mask:3": 1})
        self.assertEqual(features["mask_lr"], {"mask:0": 1, "mask:1": 0, "mask:2": 1, "mask:3": 1})
        row.update(id="other", lineage="other", label=0, after_d3=99)
        self.assertEqual(features, imaging._well(row, {}, True))

    def test_held_out_labels_do_not_affect_own_fold(self):
        data = wells()
        first = imaging.run(data)
        data["samples"][0]["label"] = 1
        second = imaging.run(data)
        self.assertEqual([r["scores"] for r in first["oof"] if r["fold"] == 0],
                         [r["scores"] for r in second["oof"] if r["fold"] == 0])

    def test_auc_ties_threshold_single_class_and_empty(self):
        scores = imaging._binary([(0, 0.2), (1, 0.5), (0, 0.5), (1, 0.9)])
        self.assertEqual(scores["roc_auc"], 0.875)
        self.assertEqual(scores["sensitivity"], 1)
        self.assertEqual(scores["specificity"], 0.5)
        self.assertEqual(scores["balanced_accuracy"], 0.75)
        self.assertAlmostEqual(scores["brier"], 0.1375)
        positives = imaging._binary([(1, 0.1), (1, 0.5)])
        self.assertIsNone(positives["roc_auc"])
        self.assertIsNone(positives["balanced_accuracy"])
        self.assertIsNone(positives["specificity"])
        self.assertEqual(positives["sensitivity"], 0.5)
        self.assertAlmostEqual(positives["brier"], 0.53)
        negatives = imaging._binary([(0, 0.5)])
        self.assertEqual(negatives["specificity"], 0)
        self.assertIsNone(negatives["sensitivity"])
        self.assertEqual(imaging._binary([])["reason"], "empty")
        data = wells()
        for row in data["samples"]:
            row["label"] = 1
        self.blocked(data)

    def test_refuse_protocol_substitutions(self):
        for field, value in (("fixed_folds", {}), ("encoder", {"frozen": False}),
                             ("overlap", {}), ("synthetic", None)):
            self.blocked(dict(wells(), **{field: value}))
        data = wells()
        data["fixed_folds"]["l0"] = 2
        self.blocked(data)
        data = wells()
        # Swap one four-well lineage for two two-well lineages: the well
        # counts still match, but the fixed lineage counts no longer do.
        data["fixed_folds"].update(l0=1, l2=0, l3=0)
        self.blocked(data)
        for key, value in (("mask", [1] * 5), ("daily_vectors", [[0, 1]] * 4),
                           ("daily_vectors", [[0, 1], None, [2], [3]]), ("split", "test"),
                           ("fold", 1), ("id", "w1:0")):
            data = wells()
            data["samples"][0][key] = value
            self.blocked(data)

    def test_b_percentage_points_and_group_isolation(self):
        data = spots()
        result = imaging.run(data)
        self.assertEqual(result["status"], "synthetic", result["blockers"])
        self.assertEqual(result["protocol"]["endpoint"], "concurrent_ki67_positive_percent")
        metrics = result["metrics"]["dapi_actin_ridge"]
        self.assertEqual(metrics["overall"]["mae_percentage_points"], 5)
        for fold in metrics["folds"].values():
            self.assertEqual(fold["n"], 4)
        by_spot = dict(data, group_by="spot", fixed_folds={f"s{i}": i % 2 for i in range(4)})
        self.assertEqual(imaging.run(by_spot)["status"], "synthetic")
        for key, value in (("spot", "s3"), ("label", 100.1), ("actin", []),
                           ("dapi", [float("nan"), 1])):
            case = deepcopy(data)
            case["samples"][0][key] = value
            self.blocked(case)

    def test_generic_controls_obey_explicit_folds_or_refuse(self):
        data = demo()
        data["fixed_folds"] = {"g1": 3, "g2": 1, "g3": 0, "g4": 2}
        result = predictions.run(data)
        self.assertEqual(result["status"], "synthetic")
        for task in result["tasks"].values():
            for row in task["oof"]:
                self.assertEqual(row["fold"], data["fixed_folds"][row["group"]])
        data["fixed_folds"].pop("g2")
        self.assertEqual(predictions.run(data)["status"], "blocked")
        del data["fixed_folds"]
        data["samples"][0]["fold"] = 3
        self.assertEqual(predictions.run(data)["status"], "blocked")

    def test_generic_mask_score_is_fit_on_identical_folds_without_other_inputs(self):
        data = demo()
        card = data["tasks"]["A"]
        card["available_fields"].append("visible")
        card["mask_fields"] = ["visible"]
        data["fixed_folds"] = {"g1": 3, "g2": 1, "g3": 0, "g4": 2}
        for sample in data["samples"]:
            if sample["task"] == "A":
                sample["features"]["visible"] = 1
        result = predictions.run(data)
        for row in result["tasks"]["A"]["oof"]:
            self.assertAlmostEqual(row["scores"]["mask"], (2 - row["y"]) / 3)
        for row in result["tasks"]["B"]["oof"]:
            self.assertNotIn("mask", row["scores"])
        data["samples"][0]["features"]["visible"] = 0.1
        self.assertEqual(predictions.run(data)["status"], "blocked")
