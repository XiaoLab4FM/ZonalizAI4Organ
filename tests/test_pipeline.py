"""In-memory contract test, not an experiment.

All records, attestations, encoder vectors and costs are test doubles. The
real-mode flags exercise admission checks; no review or report is exported.
"""

import hashlib
import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path

from paper2kb import __main__ as cli


ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def fixture(*, with_mask=False):
    """Raw inputs only. Keep mock votes outside the first, unreviewed request."""
    data = json.loads((ROOT / "examples" / "real.template.json").read_text(encoding="utf-8"))
    demo = json.loads((ROOT / "examples" / "smoke.json").read_text(encoding="utf-8"))
    data.update(fm={"kind": "test-only", "definition": "仅用于接口测试"},
                cutoff=demo["cutoff"], labels_as_of=demo["labels_as_of"],
                vocabulary_date="2023-01-01",
                fixed_folds={f"g{i:02}": (i // 2) % 4 for i in range(50)},
                search={"query": "fixture only", "searched_at": "2023-11-01T09:00:00+08:00"})
    data["encoder"].update(name="mock", version="v1", frozen=True, training_cutoff="2022-01-01")
    plan = data["evidence_input"]
    plan.update(extractor_version="mock", vocabulary_version="mock", numeric_rule="none",
                automatic={}, cost={"kind": "measured", "separate_review_hours": 9,
                                    "shared_review_hours": 7, "task_review_hours": {"A": 3, "B": 4},
                                    "gpu_hours": 2, "price_per_gpu_hour": 5})

    # Four shared concepts, each paired with a task-only concept of equal
    # frequency and opposite direction. The last 20 blind passages are negatives.
    linked = {base + j for base in (0, 10, 20) for j in range(4)}
    scope = {"context": "C", "object": "Y", "window": "test-window", "endpoint": "test-endpoint"}
    votes = {}
    for i in range(160):
        pid, eid, rid = f"p{i // 10}", f"e{i}", f"r{i}"
        if i % 10 == 0:
            paper = {"id": pid, "doi": f"fixture/{pid}", "family": f"family-{pid}",
                     "license": "fixture-only", "version": "v1", "date": "2020-01-01",
                     "retracted": False, "screening_reason": "test only", "text": ""}
            data["papers"].append(paper)
        direction = 1 if i < 10 else -1
        text = f"Mock concept x{i}: direction {direction} for Y in C." if i < 140 else f"No hit {i}."
        start = len(paper["text"])
        paper["text"] += text + "\n"
        span = {"paper_id": pid, "start": start, "end": start + len(text)}
        plan["passages"].append(dict(span, id=rid, split="dev" if i < 40 else "blind"))
        votes[rid] = {"supported": [eid] if i < 140 else [], "missed": []}
        if i < 140:
            data["claims"].append(dict(span, id=eid, concept=f"x{i}", **scope,
                                       direction=direction, is_answer=False))
        if i in linked:
            plan["automatic"][eid] = {"direction": -direction, "object": "test-extraction"}
            data["encoder"]["passages"][eid] = {
                "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "vector": [i, direction],
            }

    for task, offset in (("A", 10), ("B", 20)):
        card = data["tasks"][task] = demo["tasks"][task]
        card.update(name=f"fixture-{task}", n_units=50, n_positive=25, max_review_hours=5,
                    evidence_scope=scope.copy(), metric_preregistered=True, conditions_confirmed=True)
        if task == "A" and with_mask:
            card.update(available_fields=["x", "mock_mask"], mask_fields=["mock_mask"])
        if task == "B":
            card.update(metric="MAE", target_unit="mock units", baseline="ridge",
                        n_positive=None, min_events=None, label_rule="mock continuous outcome")
        for i in range(50):
            sid, j = f"{task}{i}", i % 4
            features = {"x": i}
            if task == "A" and with_mask:
                features["mock_mask"] = (i // 2) % 2
            data["samples"].append({
                "id": sid, "task": task, "group": f"g{i:02}", "split": "dev",
                "date": "2024-01-02", "features": features, "context": "C",
                "concepts": [f"x{j}", f"x{offset+j}"], "subgroups": [f"s{i // 25}"],
                "label": i % 2 if task == "A" else (i % 7) / 10,
            })
            plan["link_sample"].append({"id": sid, "task": task, "sample_id": sid, "claim_id": f"e{j}"})
    return data, votes


def invoke(data):
    """Exercise the installed interpreter's module entry, without a report file."""
    result = subprocess.run([sys.executable, "-B", "-m", "paper2kb", "-"], cwd=ROOT,
                            input=json.dumps(data), capture_output=True, text=True, timeout=60)
    if result.returncode not in (0, 1) or result.stderr:
        raise AssertionError(f"CLI failed ({result.returncode}): {result.stderr}")
    return result.returncode, json.loads(result.stdout)


def review_fixture(*, with_mask=False):
    data, votes = fixture(with_mask=with_mask)
    first_code, pending = invoke(data)
    plan = data["evidence_input"]
    plan["reviews"] = [
        {"reviewer": f"mock-only-{i}", "human": True, "independent": True,
         "binding_sha256": pending["evidence"]["binding_sha256"],
         "passages": deepcopy(votes), "links": {row["id"]: True for row in plan["link_sample"]}}
        for i in range(2)
    ]
    return data, first_code, pending


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data, cls.first_code, cls.pending = review_fixture()
        cls.code, cls.report = invoke(cls.data)

    def assert_blocked(self, code, report):
        self.assertEqual(code, 1)
        self.assertEqual(report["predictions"]["status"], "blocked")
        self.assertFalse(report["predictions"]["tasks"])
        self.assertEqual(report["decision"]["action"], "hold")

    def test_zero_or_one_review_cannot_authorize_comparisons(self):
        self.assert_blocked(self.first_code, self.pending)
        self.assertTrue(self.pending["evidence"]["binding_sha256"])
        self.assertIsNone(self.pending["evidence"]["snapshot"])
        data = deepcopy(self.data)
        data["evidence_input"]["reviews"].pop()
        # Inject the last complete run. These are outputs, never inputs.
        code, report = invoke(data | self.report)
        self.assert_blocked(code, report)
        self.assertFalse(report["evidence"]["passed"])
        self.assertIsNone(report["evidence"]["snapshot"])

    def test_frozen_review_and_cost_propagation(self):
        self.assertFalse(set(cli.STAGES) & self.data.keys())
        for card in self.data["tasks"].values():
            self.assertIs(card["metric_preregistered"], True)
            self.assertIs(card["conditions_confirmed"], True)
        for name in cli.STAGES:
            self.assertEqual(self.report[name]["status"], "passed", self.report[name]["blockers"])
        audit, review = self.report["overlap"], self.report["evidence"]
        plan = self.data["evidence_input"]
        snapshot = review["snapshot"]
        self.assertEqual(audit["manifest_sha256"], digest(audit["manifest"]))
        self.assertEqual(snapshot["manifest_sha256"], audit["manifest_sha256"])
        self.assertEqual(snapshot["binding_sha256"], self.pending["evidence"]["binding_sha256"])
        self.assertEqual(snapshot["review_sha256"], digest(plan))
        self.assertEqual(snapshot["sha256"], digest({k: v for k, v in snapshot.items() if k != "sha256"}))
        self.assertEqual(snapshot["automatic"], plan["automatic"])
        self.assertEqual(len(snapshot["reviewed_ids"]), 140)
        self.assertEqual(review["metrics"]["precision"]["denominator"], 100)
        self.assertEqual(review["sample_counts"]["blind_without_hits"], 20)
        self.assertEqual(review["cost"]["gpu_cost"], 10)
        cost = self.report["decision"]["cost"]
        for key in ("verified", "kind", "task_review_hours", "separate_review_hours", "shared_review_hours"):
            self.assertEqual(cost[key], review["cost"][key])
        self.assertEqual(cost["saved_review_hours"], 2)
        self.assertFalse(cost["blockers"])

    def test_manual_and_automatic_arms_reach_paired_statistics(self):
        predictions, decision = self.report["predictions"], self.report["decision"]
        self.assertEqual(predictions["protocol"]["manifest_sha256"], self.report["overlap"]["manifest_sha256"])
        self.assertEqual(predictions["protocol"]["fixed_folds_sha256"], digest(self.data["fixed_folds"]))
        self.assertEqual(predictions["protocol"]["raw_encoder"], "frozen_vectors")
        self.assertEqual(predictions["protocol"]["manual"], "reviewed")
        self.assertFalse(decision["expand_shared_kb"])
        self.assertEqual(self.code, 0)
        for task, sign in (("A", 1), ("B", -1)):
            arms = {"X", "R", "K", "P", "S", "S_random", "counts", "K_auto"}
            pairs = ["K-X", "K-R", "K-P", "S_random-S", "K_auto-K", "K_auto-X", "K_auto-R"]
            pred = predictions["tasks"][task]
            self.assertEqual(pred["automatic"], "evaluated")
            self.assertTrue(pred["controls"]["removal_valid"])
            self.assertTrue(pred["controls"]["permutation_valid"])
            self.assertEqual(len(pred["oof"]), 50)
            for row in pred["oof"]:
                self.assertEqual(set(row["scores"]), arms)
                self.assertEqual(self.data["fixed_folds"][row["group"]], row["fold"])
                self.assertEqual(row["evidence_ids"], self.report["overlap"]["links"][task][row["id"]])
            stats = decision["tasks"][task]
            self.assertEqual(stats["n_units"], 50)
            self.assertEqual(stats["valid_draws"], 2000)
            self.assertEqual(set(stats["scores"]), arms)
            for pair in pairs:
                left, right = pair.split("-")
                diff = stats["comparisons"][pair]
                self.assertAlmostEqual(diff["gain"], sign * (stats["scores"][left] - stats["scores"][right]))
                self.assertLessEqual(*diff["ci95"])

    def test_inconclusive_same_fold_mask_comparison_holds_the_decision(self):
        data, _, _ = review_fixture(with_mask=True)
        code, report = invoke(data)
        self.assertEqual(code, 1)
        self.assertEqual(report["predictions"]["status"], "passed")
        for row in report["predictions"]["tasks"]["A"]["oof"]:
            self.assertIn("mask", row["scores"])
            self.assertEqual(row["fold"], data["fixed_folds"][row["group"]])
        decision = report["decision"]
        self.assertEqual(decision["action"], "hold")
        self.assertIn("A:mask_gain_not_established", decision["blockers"])
        comparisons = decision["tasks"]["A"]["comparisons"]
        for name in ("K-mask", "K_auto-mask"):
            self.assertLessEqual(*comparisons[name]["ci95"])

    def test_source_edit_invalidates_reviews_and_interchanged_snapshot(self):
        data = deepcopy(self.data)
        data["papers"][0]["version"] = "v2"
        code, report = invoke(data)
        self.assert_blocked(code, report)
        self.assertEqual(report["overlap"]["status"], "passed")
        self.assertNotEqual(report["evidence"]["binding_sha256"], self.report["evidence"]["binding_sha256"])
        self.assertIsNone(report["evidence"]["snapshot"])
        self.assert_old_snapshot_blocked(data, report)

    def assert_old_snapshot_blocked(self, data, report):
        # Inject the previous approval at the internal boundary. The CLI itself
        # always rebuilds this stage, so passing it via stdin cannot test a swap.
        swapped = data | {"targets": report["targets"], "overlap": report["overlap"],
                          "evidence": self.report["evidence"]}
        swapped["predictions"] = cli.predictions.run(swapped)
        self.assertFalse(swapped["predictions"]["tasks"])
        self.assertEqual(swapped["predictions"]["status"], "blocked")
        self.assertEqual(cli.decision.run(swapped)["action"], "hold")

    def test_changed_automatic_output_requires_new_review_even_with_same_manifest(self):
        data = deepcopy(self.data)
        data["evidence_input"]["automatic"]["e0"]["direction"] = 0
        code, report = invoke(data)
        self.assert_blocked(code, report)
        self.assertEqual(report["overlap"]["manifest_sha256"], self.report["overlap"]["manifest_sha256"])
        self.assertNotEqual(report["evidence"]["binding_sha256"], self.report["evidence"]["binding_sha256"])
        self.assertIsNone(report["evidence"]["snapshot"])
        self.assert_old_snapshot_blocked(data, report)

    def test_partial_extraction_and_example_cost_do_not_become_verified(self):
        data = deepcopy(self.data)
        plan = data["evidence_input"]
        del plan["automatic"]["e10"]  # A only
        plan["cost"]["kind"] = "example"
        reviews = plan.pop("reviews")
        _, pending = invoke(data)
        for review in reviews:
            review["binding_sha256"] = pending["evidence"]["binding_sha256"]
        plan["reviews"] = reviews
        _, report = invoke(data)
        self.assertTrue(report["evidence"]["passed"])
        self.assertFalse(report["evidence"]["cost"]["verified"])
        self.assertTrue(report["decision"]["cost"]["blockers"])
        for task, evaluated in (("A", False), ("B", True)):
            result = report["predictions"]["tasks"][task]
            self.assertEqual(result["automatic"], "evaluated" if evaluated else "not_evaluated")
            self.assertEqual("K_auto-K" in report["decision"]["tasks"][task]["comparisons"], evaluated)
            original = self.report["predictions"]["tasks"][task]["oof"]
            self.assertEqual(len(result["oof"]), len(original))
            for row, previous in zip(result["oof"], original):
                self.assertEqual("K_auto" in row["scores"], evaluated)
                self.assertEqual(row["scores"]["K"], previous["scores"]["K"])
