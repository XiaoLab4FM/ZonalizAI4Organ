"""Only synthetic fixtures; no external set is scored."""

import hashlib
import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from paper2kb import evidence, overlap, predictions
from tests.test_evidence import mock_audit


def demo():
    path = Path(__file__).resolve().parents[1] / "examples" / "smoke.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["overlap"] = overlap.run(data)
    return data


def frozen_vectors(data):
    papers = {p["id"]: p["text"] for p in data["papers"]}
    passages = {}
    for i, c in enumerate(data["claims"]):
        text = papers[c["paper_id"]][c["start"]:c["end"]]
        passages[c["id"]] = {"text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                             "vector": [i, 1.0]}
    return {"name": "synthetic", "version": "v1", "frozen": True,
            "training_cutoff": "2023-01-01", "passages": passages}


def reviewed_fixture():
    """Synthetic two-reviewer contract test, never a real approval."""
    data = mock_audit()
    plan = data["evidence_input"]
    for card in data["tasks"].values():
        card.update(metric="AP", baseline="l2_logistic")
    # Each shared claim has one co-occurring private counterpart per task.
    edges = {edge["sample_id"]: edge for edge in plan["link_sample"]}
    for row in data["samples"]:
        i = row["features"]["x"]
        shared = 3 * (i % 2)
        private = shared + (1 if row["task"] == "A" else 2)
        row.update(label=(i // 2) % 2, group=f"unit{i}", concepts=[f"x{shared}", f"x{private}"])
        edges[row["id"]]["claim_id"] = f"e{shared}"
        data["claims"][private]["direction"] = 1
    data["overlap"] = overlap.run(data)
    digest = evidence.run(data)["binding_sha256"]
    for reviewer in plan["reviews"]:
        reviewer["binding_sha256"] = digest
    data["evidence"] = evidence.run(data)
    assert data["evidence"]["passed"], data["evidence"]["blockers"]
    data["encoder"] = frozen_vectors(data)
    return data


class PredictionsTests(unittest.TestCase):
    def test_common_inputs_folds_and_matched_removal(self):
        data = demo()
        original = deepcopy(data)
        report = predictions.run(data)
        self.assertEqual(report["status"], "synthetic", report["blockers"])
        self.assertEqual(report["protocol"]["raw_encoder"], "hashed_text_proxy")
        self.assertEqual(data, original)
        data["samples"].reverse()
        self.assertEqual(predictions.run(data), report)
        by_group = {}
        for task, other in (("A", "e2"), ("B", "e3")):
            result = report["tasks"][task]
            self.assertEqual(result["automatic"], "not_evaluated")
            controls = result["controls"]
            self.assertTrue(controls["permutation_valid"])
            self.assertTrue(controls["removal_valid"])
            for fold in controls["folds"]:
                self.assertEqual(fold["shared_removed"], ["e1"])
                self.assertEqual(fold["random_removed"], [other])
                freq = fold["train_frequency"]
                self.assertEqual(freq["e1"], freq[other])
                self.assertEqual(fold["permutation"], {"e1": other, other: "e1"})
            links = data["overlap"]["links"][task]
            self.assertCountEqual((row["id"] for row in result["oof"]), links)
            for row in result["oof"]:
                self.assertEqual(by_group.setdefault(row["group"], row["fold"]), row["fold"])
                self.assertEqual(row["evidence_ids"], links[row["id"]])
                scores = row["scores"]
                self.assertEqual(set(scores), {"X", "R", "K", "P", "S", "S_random", "counts"})
                self.assertTrue(all(0 <= p <= 1 for p in scores.values()))
                if not row["evidence_ids"]:
                    self.assertEqual(scores["K"], scores["X"])
                    self.assertEqual(scores["R"], scores["X"])

    def test_impossible_removal_and_permutation_not_validated(self):
        data = demo()
        for row in data["samples"]:
            row["concepts"] = ["F"] if row["concepts"] else []
        data["overlap"] = overlap.run(data)
        result = predictions.run(data)["tasks"]["A"]
        self.assertFalse(result["controls"]["removal_valid"])
        self.assertFalse(result["controls"]["permutation_valid"])
        for fold in result["controls"]["folds"]:
            self.assertEqual(fold["random_removed"], [])
        for row in result["oof"]:
            self.assertEqual(row["scores"]["K"], row["scores"]["S_random"])
        claims = {c["id"]: c for c in data["claims"]}
        different_frequency = predictions._controls({"e1": 2, "e2": 1}, {"e1"}, claims, 0)
        self.assertFalse(different_frequency["random_removed"])
        self.assertFalse(different_frequency["permutation"])
        claims["e2"]["context"] = "other"
        self.assertFalse(predictions._controls({"e1": 1, "e2": 1}, {"e1"}, claims, 0)["permutation"])

    def test_validation_outcomes_and_held_out_samples_do_not_train(self):
        data = demo()
        data["tasks"]["A"]["metric"] = "mAe"
        repeated = dict(data["samples"][0], id="repeated", label=12)
        data["samples"].append(repeated)
        data["overlap"] = overlap.run(data)
        first = predictions.run(data)["tasks"]["A"]
        self.assertEqual(first["head"], "ridge")
        data["samples"].append({"group": "independent", "split": "test"})
        self.assertEqual(predictions.run(data)["tasks"]["A"], first)
        repeated["label"] = -195.25
        second = predictions.run(data)["tasks"]["A"]
        paired = [(a, b) for a, b in zip(first["oof"], second["oof"]) if a["group"] == "g1"]
        self.assertEqual(len(paired), 2)
        self.assertEqual(len({a["fold"] for a, _ in paired}), 1)
        for a, b in paired:
            self.assertEqual(a["scores"], b["scores"])
        repeated["features"] = {"x": 10000.0}
        third = predictions.run(data)["tasks"]["A"]
        original = next(r for r in first["oof"] if r["id"] == "a1")
        unchanged = next(r for r in third["oof"] if r["id"] == "a1")
        self.assertEqual(original, unchanged)
        data["samples"][-1]["group"] = "g1"
        self.assertEqual(predictions.run(data)["status"], "blocked")

    def test_training_links_define_controls(self):
        data = demo()
        # e1 is shared globally, but B has only one linked group. A cannot
        # use that fact when the same group is held out of both training sets.
        data["overlap"]["links"]["B"]["b3"] = []
        result = predictions.run(data)["tasks"]["A"]
        held_out = next(r["fold"] for r in result["oof"] if r["id"] == "a1")
        audit = next(f for f in result["controls"]["folds"] if f["fold"] == held_out)
        self.assertEqual(audit["shared_removed"], [])
        self.assertFalse(result["controls"]["removal_valid"])

    def test_reject_unsafe_fields_and_degenerate_training(self):
        data = demo()
        data["samples"][0]["features"]["label"] = 0
        self.assertEqual(predictions.run(data)["status"], "blocked")
        data = demo()
        for row in data["samples"]:
            row["label"] = 0
        self.assertEqual(predictions.run(data)["status"], "blocked")

    def test_same_top_five_and_separate_automatic(self):
        data = demo()
        for index in range(4, 8):
            data["claims"].append(dict(data["claims"][0], id=f"e{index}"))
        data["overlap"]["links"]["A"]["a1"] = ["e5", "e4", "e2", "e6", "e1", "e7"]
        data["evidence"] = {"snapshot": {"automatic": {
            c["id"]: {"direction": 0, "object": "extracted"} for c in data["claims"]
        }}}
        result = predictions.run(data)["tasks"]["A"]
        row = next(r for r in result["oof"] if r["id"] == "a1")
        self.assertEqual(row["evidence_ids"], ["e5", "e4", "e2", "e6", "e1"])
        self.assertEqual(result["automatic"], "evaluated")
        self.assertIn("K_auto", row["scores"])
        data["claims"][-1]["direction"] = 99  # beyond top five, must never be consumed
        self.assertEqual(predictions.run(data)["tasks"]["A"], result)
        del data["evidence"]["snapshot"]["automatic"]["e2"]
        partial = predictions.run(data)["tasks"]
        self.assertEqual(partial["B"]["automatic"], "evaluated")
        manual = partial["A"]
        self.assertEqual(manual["automatic"], "not_evaluated")
        for a, b in zip(result["oof"], manual["oof"]):
            self.assertEqual({k: v for k, v in a["scores"].items() if k != "K_auto"}, b["scores"])

    def test_frozen_vectors_require_provenance_and_dimension_cap(self):
        data = demo()
        data["encoder"] = frozen_vectors(data)
        self.assertEqual(predictions.run(data)["protocol"]["raw_encoder"], "frozen_vectors")
        for key, value in (("vector", [0] * 33), ("vector", [float("nan"), 0]),
                           ("vector", [1]), ("text_sha256", "stale")):
            case = deepcopy(data)
            case["encoder"]["passages"]["e1"][key] = value
            self.assertEqual(predictions.run(case)["status"], "blocked")
        data["samples"][0]["date"] = data["encoder"]["training_cutoff"]
        self.assertEqual(predictions.run(data)["status"], "blocked")

    def test_reviewed_snapshot_matches_current_binding(self):
        data = reviewed_fixture()
        result = predictions.run(json.loads(json.dumps(data)))
        self.assertEqual(result["status"], "passed", result["blockers"])
        for task in ("A", "B"):
            self.assertEqual(len(result["tasks"][task]["oof"]), 50)

    def test_same_manifest_stale_or_modified_review_returns_no_oof(self):
        original = reviewed_fixture()
        for edit in ("binding", "contents", "rehashed_contents", "protocol", "reviews"):
            with self.subTest(edit=edit), patch.object(predictions, "_predict") as fit:
                data = deepcopy(original)
                snapshot = data["evidence"]["snapshot"]
                if edit == "binding":
                    snapshot["binding_sha256"] = evidence._hash("another binding")
                elif edit == "protocol":
                    data["evidence_input"]["extractor_version"] = "changed"
                elif edit == "reviews":
                    data["evidence_input"]["reviews"][0]["reviewer"] = "different mock reviewer"
                else:
                    snapshot["automatic"] = {"e0": {"direction": 1, "object": "altered"}}
                if edit in ("binding", "rehashed_contents"):
                    del snapshot["sha256"]
                    snapshot["sha256"] = evidence._hash(snapshot)
                self.assertEqual(snapshot["manifest_sha256"], overlap.run(data)["manifest_sha256"])
                result = predictions.run(data)
                self.assertEqual(result["status"], "blocked")
                self.assertFalse(result["tasks"])
                fit.assert_not_called()

    def test_real_gate_failure_never_reaches_model(self):
        data = reviewed_fixture()
        for path, value in (
            (("targets", "valid"), False), (("overlap", "status"), "blocked"),
            (("evidence", "binding_sha256"), None), (("evidence", "snapshot", "sha256"), None),
            (("evidence", "passed"), False), (("evidence", "snapshot", "reviewed_ids"), ["e1"]),
            (("evidence", "snapshot", "manifest_sha256"), "stale"),
            (("overlap", "manifest", "synthetic"), True),
            (("tasks", "A", "baseline"), "unknown"), (("encoder",), None),
            (("synthetic",), True),
        ):
            with self.subTest(path=path), patch.object(predictions, "_predict") as fit:
                case = deepcopy(data)
                target = case
                for field in path[:-1]:
                    target = target[field]
                target[path[-1]] = value
                self.assertEqual(predictions.run(case)["status"], "blocked")
                fit.assert_not_called()
