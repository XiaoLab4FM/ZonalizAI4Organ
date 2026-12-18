"""Synthetic regression cases only; no real audit snapshot is created."""

import hashlib
import json
import unittest
from copy import deepcopy
from pathlib import Path

from paper2kb.overlap import run


IMAGING_SCOPES = {
    "A": {"object": "iPSC-CM", "context": "brightfield", "window": "D0-3_to_D10+",
          "endpoint": "ever_beat"},
    "B": {"object": "MSC", "context": "DAPI+Actin", "window": "concurrent",
          "endpoint": "Ki67_fraction"},
}


class OverlapTests(unittest.TestCase):
    def setUp(self):
        fixture = Path(__file__).resolve().parents[1] / "examples" / "smoke.json"
        self.data = json.loads(fixture.read_text(encoding="utf-8"))
        self.samples = self.data["samples"]
        self.papers = self.data["papers"]
        self.claims = self.data["claims"]

    def add_source(self, key, **changes):
        paper = dict(self.papers[0], id="paper-" + key, family="family-" + key)
        paper.update(changes)
        self.papers.append(paper)
        claim = dict(self.claims[0], id=key, paper_id=paper["id"])
        self.claims.append(claim)
        return claim

    def test_smoke(self):
        result = run(self.data)
        self.assertEqual(result["status"], "synthetic")
        self.assertFalse(result["manifest"]["frozen"])
        self.assertEqual(result["links"]["A"]["a1"], ["e1", "e2"])
        self.assertEqual(result["links"]["B"]["b1"], ["e1", "e3"])
        self.assertEqual(result["shared_ids"], ["e1"])
        self.assertEqual(result["unique_claims"], 3)
        self.assertEqual(result["duplicate_reviews_saved"], 1)
        for counts in result["coverage"].values():
            self.assertEqual((counts["covered"], counts["total"], counts["rate"]), (2, 4, 0.5))

    def test_neither_outcomes_nor_held_out_features_affect_audit(self):
        baseline = run(self.data)
        for row in self.samples:
            row.pop("label")
        self.samples.append({"group": "reserved", "split": "test", "concepts": ["H"]})
        self.assertEqual(run(self.data), baseline)
        self.samples[-1].update(task="B", group="g1")
        result = run(self.data)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["links"]["A"])

    def test_missing_conditions_and_forbidden_raw_fields(self):
        self.samples[0].pop("context")
        self.samples[2]["features"]["x"] = None
        result = run(self.data)
        self.assertEqual(result["coverage"]["A"]["covered"], 0)
        self.assertFalse(result["shared_ids"])
        self.data["tasks"]["A"]["link_fields"]["context"] = ["label"]
        self.assertEqual(run(self.data)["status"], "blocked")

    def test_whole_family_derivatives_label_sources_and_time(self):
        self.data.update(excluded_families=["f1"], label_sources=["p2"])
        self.add_source("duplicate", family="f1")
        self.add_source("review", derivative_of="paper-duplicate")
        self.add_source("derived", family="family-review", derivative_of="paper-review")
        self.add_source("orphan", derivative_of="absent")
        self.add_source("label-copy", family="f2")
        self.add_source("future", date=self.data["cutoff"])
        self.add_source("invalid", date="not a date")
        self.add_source("retracted", retracted=True)
        result = run(self.data)
        self.assertEqual(result["links"]["A"]["a1"], [])
        self.assertEqual(result["links"]["B"]["b1"], ["e3"])
        excluded = result["manifest"]["exclusions"]["claims"]
        self.assertEqual(excluded["derived"], "excluded_or_unknown_parent")
        self.assertEqual(excluded["orphan"], "excluded_or_unknown_parent")
        self.assertEqual(excluded["future"], "missing_or_late_version")
        self.assertEqual(excluded["label-copy"], "excluded_family")
        self.assertFalse(result["shared_ids"])

    def test_aliases_reverse_edges_and_overlapping_raw_passages(self):
        self.data.update(aliases={"old": "alias", "alias": "F"}, answer_edges=[["Y", "old"]])
        self.claims.append(dict(self.claims[0], id="overlap", concept="G", start=1))
        self.add_source("alias-match")["concept"] = "alias"
        result = run(self.data)
        self.assertEqual(result["links"]["A"]["a1"], ["e2"])
        self.assertEqual(result["manifest"]["exclusions"]["claims"], {
            "e1": "answer_passage", "overlap": "answer_passage", "alias-match": "answer_passage",
        })
        self.data["answer_edges"] = []
        self.claims[0]["is_answer"] = True
        self.assertEqual(run(self.data)["links"], result["links"])

    def test_leakage_checks_precede_top_five(self):
        for i in range(8):
            self.add_source(f"c{i}", retracted=i < 3)
        result = run(self.data)
        hits = ["c3", "c4", "c5", "c6", "c7"]
        self.assertEqual(result["links"]["A"]["a1"], hits)
        self.assertEqual(result["shared_ids"], hits)

    def test_duplicate_citations_count_once_but_distinct_claims_survive(self):
        self.add_source("review", family="f1")
        self.add_source("opposite", family="f1")["direction"] = -1
        self.add_source("other-family")
        self.add_source("different-context", family="f1")["context"] = "Z"
        result = run(self.data)
        self.assertEqual(result["shared_ids"], ["e1", "opposite", "other-family"])
        self.assertEqual(result["manifest"]["claims"]["review"]["representative"], "e1")
        self.assertNotIn("review", result["links"]["B"]["b1"])
        for row in self.samples:
            if row["task"] == "B":
                row["context"] = "Z"
        result = run(self.data)
        self.assertEqual(result["links"]["B"]["b1"], ["different-context"])
        self.assertIn("no shared evidence", result["blockers"])

    def test_constant_evidence_is_not_informative_coverage(self):
        for row in self.samples:
            row["concepts"] = ["F"]
        result = run(self.data)
        for task in ("A", "B"):
            self.assertTrue(result["coverage"][task]["constant"])
            self.assertEqual(result["coverage"][task]["rate"], 1.0)
            self.assertIn(f"{task}: constant evidence", result["blockers"])
        self.assertFalse(result["manifest"]["frozen"])
        self.assertEqual(result["variable_shared_ids"], [])

    def test_density_cannot_bridge_incompatible_imaging_protocols(self):
        # Same concept and study family, with two hypothetical protocol-specific
        # claims. Exercise each mismatch separately as well as the full example.
        a, b = IMAGING_SCOPES.values()
        for field in (*a, "all"):
            with self.subTest(difference=field):
                scopes = {"A": a, "B": b if field == "all" else {**a, field: b[field]}}
                for i, (task, scope) in enumerate(scopes.items()):
                    self.data["tasks"][task]["evidence_scope"] = scope
                    self.papers[i]["family"] = "one-study"
                    self.claims[i].update(scope, concept="密度", direction=1)
                for row in self.samples:
                    row["context"] = scopes[row["task"]]["context"]
                    row["concepts"] = ["密度"] if row["id"].endswith(("1", "3")) else []
                result = run(self.data)
                self.assertEqual(result["links"]["A"]["a1"], ["e1"])
                self.assertEqual(result["links"]["B"]["b1"], ["e2"])
                self.assertEqual(result["shared_ids"], [])
                self.assertEqual(result["duplicate_reviews_saved"], 0)
                self.assertIn("disjoint claim scopes by definition", result["blockers"])
                self.assertEqual(result["scope_differences"], sorted(a) if field == "all" else [field])

    def test_imaging_scope_requires_known_conditions_before_ranking(self):
        for task, scope in IMAGING_SCOPES.items():
            self.data["tasks"][task]["evidence_scope"] = scope
        self.claims[0].update(IMAGING_SCOPES["A"])
        self.samples[0]["context"] = "brightfield"
        for i in range(5):
            self.add_source(f"earlier{i}").pop("window")
        result = run(self.data)
        self.assertEqual(result["links"]["A"]["a1"], ["e1"])
        self.assertEqual(result["links"]["A"]["a3"], [])  # wrong acquisition protocol
        self.assertEqual(result["manifest"]["exclusions"]["claims"]["earlier0"],
                         "outside_task_scope")
        del self.data["tasks"]["B"]["evidence_scope"]
        self.assertEqual(run(self.data)["status"], "blocked")

    def test_private_variation_cannot_rescue_constant_shared_hits(self):
        for row in self.samples:
            if row["task"] == "A" and not row["concepts"]:
                row["concepts"] = ["F"]
        result = run(self.data)
        self.assertFalse(result["coverage"]["A"]["constant"])  # private G varies
        self.assertEqual(result["shared_ids"], ["e1"])  # reusable for review
        self.assertEqual(result["variable_shared_ids"], [])  # constant for A
        self.assertIn("no shared evidence varies in both tasks", result["blockers"])

    def test_fixed_hit_count_is_not_evidence_of_a_fixed_claim(self):
        for row in self.samples:
            row["concepts"] = ["F"] if row["concepts"] else ["G"]
        result = run(self.data)
        self.assertTrue(result["coverage"]["A"]["hit_count_constant"])
        self.assertFalse(result["coverage"]["A"]["constant"])
        self.assertEqual(result["variable_shared_ids"], ["e1", "e2"])

    def test_independent_audit_sample_and_all_development_links(self):
        for task in ("A", "B"):
            for i in range(100):
                self.samples.append(dict(self.samples[i % 2], task=task, id=f"{task}-{i}",
                                         group=f"u{i // 2}"))
        result = run(self.data)
        self.assertEqual(result["status"], "synthetic")
        self.assertFalse(result["manifest"]["frozen"])
        for task in ("A", "B"):
            self.assertEqual(len(result["links"][task]), 104)
            self.assertEqual(result["coverage"][task]["total"], 50)
            audited = result["manifest"]["audit_ids"][task]
            groups = {row["group"] for row in self.samples if row["id"] in audited}
            self.assertEqual(len(groups), 50)

    def test_reproducible_hash_and_text_provenance(self):
        result = run(self.data)
        manifest = result["manifest"]
        serialized = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(result["manifest_sha256"], hashlib.sha256(serialized.encode()).hexdigest())
        text = self.papers[0]["text"]
        self.assertNotIn(text, serialized)
        self.assertEqual(manifest["papers"]["p1"]["text_sha256"], hashlib.sha256(text.encode()).hexdigest())
        for rows in (self.samples, self.claims, self.papers):
            rows.reverse()
        self.assertEqual(run(self.data), result)
        self.papers[-1]["text"] += " amendment"
        self.assertNotEqual(run(self.data)["manifest_sha256"], result["manifest_sha256"])

    def test_manifest_is_detached_and_binds_link_inputs(self):
        self.data["aliases"] = {"synonym": "G"}
        result = run(self.data)
        self.samples[0]["features"]["x"] += 1
        self.assertNotEqual(result["manifest_sha256"], run(self.data)["manifest_sha256"])
        self.data["aliases"].clear()
        result["links"]["A"]["a1"].clear()
        self.assertEqual(result["manifest"]["policy"]["aliases"], {"synonym": "G"})
        self.assertEqual(result["manifest"]["links"]["A"]["a1"], ["e1", "e2"])

    def test_invalid_configuration_fails_closed(self):
        for change in (
            {"aliases": {"F": "F"}}, {"graph_date": self.data["cutoff"]},
            {"vocabulary_date": "2030-01-01"}, {"answer_edges": ["F"]},
            {"claims": self.claims * 2}, {"mode": "real"},
            {"mode": "real", "synthetic": False},
        ):
            with self.subTest(keys=list(change)):
                result = run({**self.data, **change})
                self.assertEqual(result["status"], "blocked")
                self.assertIsNone(result["manifest_sha256"])
        self.samples[0]["date"] = "2023-01-01"
        self.assertEqual(run(self.data)["status"], "blocked")

    def test_demo_cannot_be_relabeled_as_valid_real_data(self):
        data = deepcopy(self.data)
        data.update(mode="real", synthetic=False, targets={"status": "passed", "valid": True},
                    excluded_families=[], label_sources=[], answer_edges=[], aliases={},
                    vocabulary_date="2023-01-01")
        self.assertIn("missing search provenance", run(data)["blockers"])
        data["search"] = {"query": "mock", "searched_at": "2024-02-01T12:00:00+08:00"}
        self.assertIn("A: missing or invalid evidence_scope", run(data)["blockers"])
        for task, scope in IMAGING_SCOPES.items():
            data["tasks"][task]["evidence_scope"] = scope
        result = run(data)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["manifest"]["frozen"])
        self.assertFalse(result["shared_ids"])

    def test_pilot_limits_are_not_silent_truncations(self):
        for i in range(13):
            self.claims.append(dict(self.claims[0], id=f"span{i}", start=i + 1))
        self.assertIn("more than 12 candidate passages per paper", run(self.data)["blockers"])
        for i in range(100):
            self.add_source(f"extra-{i}")
        self.assertIn("more than 100 papers", run(self.data)["blockers"])
