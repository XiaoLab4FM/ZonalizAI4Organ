"""Public numeric regressions and in-memory, synthetic contract tests only.

The mock reviewers exercise the real-mode code path in unit tests. They are
not people, approvals, or data for a run. No test snapshot is persisted.
"""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from paper2kb import evidence, extraction, overlap


FIXTURE = Path(__file__).parent / "fixtures" / "evidence" / "pubmed.json"


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(fixture["patterns_sha256"], extraction.rules_digest())
        self.docs = fixture["documents"]
        self.by_pmid = {doc["pmid"]: doc for doc in self.docs}

    def test_original_and_unseen_abstracts(self):
        result = extraction.replay(self.docs)
        self.assertEqual(result["development"]["reference"], 14)
        self.assertEqual(result["development"]["rules"]["single"]["matched"], 4)
        self.assertEqual(result["development"]["rules"]["frozen"]["matched"], 14)
        self.assertEqual(result["challenge"]["reference"], 14)
        self.assertEqual(result["challenge"]["rules"]["frozen"]["matched"], 2)
        self.assertEqual(result["challenge"]["rules"]["broad"], {"matched": 14, "candidates": 15})
        new = result["independent"]
        self.assertEqual((new["documents"], new["reference"]), (4, 10))
        self.assertEqual(new["rules"]["frozen"], {"matched": 5, "candidates": 5})
        self.assertEqual(new["rules"]["broad"], {"matched": 8, "candidates": 8})

    def test_respect_trial_hr_not_pooled_rr(self):
        text = extraction.restore_fragments(self.by_pmid["31355878"]["fragments"])
        self.assertEqual([hit["estimate"] for hit in extraction.extract(text)], [0.73])
        self.assertEqual([hit["estimate"] for hit in extraction.extract(text, "broad")],
                         [0.73, 0.78])

    def test_sprint_cannot_cross_splits(self):
        sprint = [d for d in self.docs if "NCT01206062" in d["trials"]]
        self.assertEqual((len(sprint), sum(len(d["reference"]) for d in sprint)), (4, 10))
        sprint[-1]["split"] = "independent"
        with self.assertRaisesRegex(ValueError, "trial crosses"):
            extraction.replay(self.docs)

    def test_estimate_and_source_location_must_both_match(self):
        doc = self.by_pmid["34491661"]
        doc["reference"][0][0] += 1
        result = extraction.replay([doc])
        self.assertEqual(result["challenge"]["rules"]["frozen"], {"matched": 0, "candidates": 1})
        self.assertEqual(extraction.trial_ids("NCT 00059306, NCT00059306"), ["NCT00059306"])


def mock_audit():
    """Generate an isolated test double for the upstream contract, not real input."""
    plan = {"extractor_version": "test-only", "vocabulary_version": "test-only",
            "numeric_rule": "none", "passages": [], "link_sample": []}
    data = {
        "mode": "real", "synthetic": False, "targets": {"status": "passed", "valid": True},
        "tasks": {}, "samples": [], "papers": [], "claims": [], "evidence_input": plan,
        "cutoff": "2024-01-01", "vocabulary_date": "2023-01-01", "excluded_families": [],
        "label_sources": [], "answer_edges": [], "aliases": {},
        "search": {"query": "test only", "searched_at": "2023-12-01T12:00:00+08:00"},
    }
    votes = {}
    scope = {"context": "C", "object": "Y", "endpoint": "demo", "window": "fixed"}
    line = "X in C (hazard ratio, 0.80; 95% CI, 0.62 to 0.99)."
    for i in range(160):
        pid, key = f"p{i//10}", f"r{i}"
        if i % 10 == 0:
            data["papers"].append({
                "id": pid, "family": f"f{i//10}", "doi": f"test/{pid}",
                "text": line * 10 + pid, "version": "v1", "license": "fixture-only",
                "date": "2020-01-01", "screening_reason": "test only",
            })
        start = len(line) * (i % 10)
        span = {"paper_id": pid, "start": start, "end": start + len(line)}
        plan["passages"].append(dict(span, id=key, split="dev" if i < 40 else "blind"))
        votes[key] = {"supported": [], "missed": []}
        if i < 140:
            data["claims"].append(dict(span, id=f"e{i}", concept=f"x{i}", direction=-1, **scope))
            votes[key]["supported"].append(f"e{i}")
    for task in ("A", "B"):
        data["tasks"][task] = {"available_fields": ["x"], "forbidden_fields": ["label"],
                               "evidence_scope": scope.copy(),
                               "link_fields": {"context": ["x"], "concepts": ["x"]}}
        for i in range(50):
            sid = task + str(i)
            data["samples"].append({
                "id": sid, "task": task, "group": sid, "date": "2024-01-02",
                "split": "dev", "features": {"x": i}, "concepts": [f"x{i}"], "context": "C",
            })
            plan["link_sample"].append({"id": sid, "task": task, "sample_id": sid, "claim_id": f"e{i}"})
    data["overlap"] = overlap.run(data)
    assert data["overlap"]["status"] == "passed", data["overlap"]["blockers"]
    digest = evidence.run(data)["binding_sha256"]
    assert digest, evidence.run(data)["blockers"]
    plan["reviews"] = [
        {"reviewer": who, "human": True, "independent": True, "binding_sha256": digest,
         "passages": deepcopy(votes), "links": {row["id"]: True for row in plan["link_sample"]}}
        for who in ("mock-a", "mock-b")
    ]
    return data


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.data = mock_audit()
        self.plan = self.data["evidence_input"]
        self.reviews = self.plan["reviews"]

    def blocked(self, expected=None):
        result = evidence.run(self.data)
        self.assertFalse(result["passed"])
        self.assertIsNone(result["snapshot"])
        if expected:
            self.assertIn(expected, " ".join(result["blockers"]))
        return result

    def rebind_mock(self):
        self.data["overlap"] = overlap.run(self.data)
        digest = evidence.run(self.data)["binding_sha256"]
        for review in self.reviews:
            review["binding_sha256"] = digest

    def test_independent_review_and_reproducible_snapshot(self):
        result = evidence.run(self.data)
        self.assertTrue(result["passed"], result["blockers"])
        self.assertEqual(result, evidence.run(json.loads(json.dumps(self.data))))
        self.assertEqual(result["coverage"]["A"]["denominator"], 50)
        self.assertEqual(result["metrics"]["precision"]["denominator"], 100)
        self.assertEqual(result["sample_counts"]["blind_without_hits"], 20)
        self.assertEqual(len(result["snapshot"]["reviewed_ids"]), 140)
        self.assertEqual(result["snapshot"]["manifest_sha256"], self.data["overlap"]["manifest_sha256"])
        self.assertFalse(result["cost"]["verified"])
        self.assertNotIn("automatic", result["snapshot"])

    def test_no_live_pass_for_demo_or_unvalidated_tasks(self):
        self.data.update(mode="demo", synthetic=True)
        self.blocked("non-synthetic")
        self.data.update(mode="real", synthetic=False, targets={"valid": False})
        self.blocked("targets")
        self.assertIsNone(evidence.run({})["snapshot"])

    def test_automatic_outputs_must_be_bound_to_actual_links(self):
        self.plan["automatic"] = {"e0": {"direction": 1, "object": "Z"}}
        self.blocked("binding")
        self.rebind_mock()
        result = evidence.run(self.data)
        self.assertEqual(result["snapshot"]["automatic"], self.plan["automatic"])
        self.plan["automatic"]["e0"]["direction"] = 0
        self.assertEqual(result["snapshot"]["automatic"]["e0"]["direction"], 1)
        self.blocked("binding")
        self.plan["automatic"]["no-source"] = {"direction": 1, "object": "Z"}
        self.blocked("automatic")

    def test_same_text_is_not_an_independent_source(self):
        self.data["papers"][4]["text"] = self.data["papers"][0]["text"]
        self.data["overlap"] = overlap.run(self.data)
        self.blocked("identical source")

    def test_reviews_must_be_complete_independent_and_human(self):
        for edit in ({"reviewer": " Mock-A "}, {"human": False}, {"independent": False},
                     {"binding_sha256": ""}, {"passages": {}}, {"links": {}}):
            self.plan["reviews"] = [self.reviews[0], {**self.reviews[1], **edit}]
            self.blocked()
        self.plan.pop("reviews")
        self.assertTrue(self.blocked("two human")["binding_sha256"])

    def test_only_third_human_can_resolve_dispute(self):
        self.reviews[0]["links"]["A0"] = False
        self.reviews[1]["passages"]["r150"]["missed"] = ["omission"]
        self.assertEqual(len(self.blocked("adjudication")["disagreements"]), 2)
        referee = self.plan["adjudication"] = {
            "reviewer": "mock-b", "human": True, "reason": "test-only",
            "binding_sha256": self.reviews[0]["binding_sha256"], "links": {"A0": True},
            "passages": {"r150": {"supported": [], "missed": ["omission"]}},
        }
        self.blocked("distinct")
        referee["reviewer"] = "mock-c"
        result = evidence.run(self.data)
        self.assertTrue(result["passed"])
        self.assertEqual(result["metrics"]["recall"]["denominator"], 101)
        referee["links"]["A1"] = True
        self.blocked("unexpected")

    def test_precision_recall_and_link_accuracy_use_different_denominators(self):
        for review in self.reviews:
            for i in range(50, 60):
                review["passages"][f"r{i}"]["supported"] = []
            for i in range(5):
                review["links"][f"B{i}"] = False
            review["passages"]["r150"]["missed"] = [str(j) for j in range(30)]
        report = evidence.run(self.data)
        self.assertTrue(report["passed"], report["blockers"])
        metrics = report["metrics"]
        self.assertEqual(metrics["precision"]["rate"], 90/100)
        self.assertEqual(metrics["recall"]["rate"], 90/120)
        self.assertEqual(metrics["link_accuracy_B"]["rate"], 45/50)
        self.assertEqual(metrics["link_accuracy_A"]["rate"], 1)
        self.assertNotIn("e50", report["snapshot"]["reviewed_ids"])
        for review in self.reviews:
            review["links"]["B5"] = False
            review["passages"]["r60"]["supported"] = []
            review["passages"]["r151"]["missed"] = [str(j) for j in range(15)]
        failures = " ".join(self.blocked()["blockers"])
        for key in ("precision", "recall", "link_accuracy_B"):
            self.assertIn(key, failures)

    def test_rejected_linked_claim_stays_quarantined_even_with_high_precision(self):
        for review in self.reviews:
            review["passages"]["r40"]["supported"] = []
        report = self.blocked("unapproved")
        self.assertEqual(report["quarantined_ids"], ["e40"])
        self.assertEqual(report["metrics"]["precision"]["rate"], 0.99)

    def test_no_numeric_denominator_and_numeric_offsets(self):
        self.data["claims"][40]["effect_type"] = "HR"
        self.data["overlap"] = overlap.run(self.data)
        self.blocked("numeric review")
        self.plan["numeric_rule"] = "frozen"
        self.rebind_mock()
        for review in self.reviews:
            for verdict in review["passages"].values():
                verdict["numeric"] = []
        metric = self.blocked("numeric_recall")["metrics"]["numeric_recall"]
        self.assertIsNone(metric["rate"])
        for review in self.reviews:
            review["passages"]["r40"]["numeric"] = [[22, 48, 0.8, 0.62, 0.99]]
        metric = self.blocked("numeric_recall")["metrics"]["numeric_recall"]
        self.assertEqual((metric["rate"], metric["denominator"]), (1, 1))
        for review in self.reviews:
            for i in range(40, 140):
                row = self.plan["passages"][i]
                review["passages"][f"r{i}"]["numeric"] = [
                    [row["start"] + 22, row["end"] - 2, 0.8, 0.62, 0.99]
                ]
        report = evidence.run(self.data)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["metrics"]["numeric_recall"]["numerator"], 100)

    def test_old_binding_rejected_after_manifest_or_protocol_changes(self):
        self.data["papers"][0]["text"] += " edited"
        self.blocked("manifest")
        self.data["overlap"] = overlap.run(self.data)
        self.blocked("binding")
        self.rebind_mock()
        self.data["claims"][2]["direction"] = 1
        self.data["overlap"] = overlap.run(self.data)
        self.blocked("binding")
        self.rebind_mock()
        self.plan["extractor_version"] = "v2"
        self.blocked("binding")

    def test_sample_sizes_grouping_and_negative_controls(self):
        clone = deepcopy(self.plan["passages"][0])
        self.plan["passages"].append(dict(clone, id="duplicate"))
        self.blocked("overlapping")
        self.plan["passages"].pop()
        self.plan["link_sample"].append(dict(self.plan["link_sample"][0], id="duplicate"))
        self.blocked("repeated")
        self.plan["link_sample"].pop()
        self.plan["link_sample"].pop()
        self.blocked("insufficient link")
        self.plan["passages"].pop()
        self.blocked("insufficient blind")
        self.data["papers"][4]["family"] = "f0"
        self.data["overlap"] = overlap.run(self.data)
        self.blocked("family crosses")

    def test_sps3_interval_version_conflict(self):
        # Same study and endpoint, discrepant published/author-manuscript intervals.
        self.data["papers"][5]["family"] = "f6"
        self.data["claims"][50].update(measurement=[0.37, 0.15, 0.95])
        self.data["claims"][60].update(concept="x50", measurement=[0.37, 0.14, 0.89])
        self.data["overlap"] = overlap.run(self.data)
        self.blocked("conflicting measurement")

    def test_cost_is_not_imputed_from_example_or_missing_hours(self):
        cost = self.plan["cost"] = {
            "kind": "example", "separate_review_hours": 9, "shared_review_hours": 7,
            "task_review_hours": {"A": 3, "B": 4}, "gpu_hours": 2, "price_per_gpu_hour": 5,
        }
        self.assertFalse(evidence.run(self.data)["cost"]["verified"])
        cost["kind"] = "measured"
        result = evidence.run(self.data)["cost"]
        self.assertTrue(result["verified"])
        self.assertEqual(result["gpu_cost"], 10)
        cost["task_review_hours"].pop("B")
        self.assertNotIn("shared_review_hours", evidence.run(self.data)["cost"])
