"""Open text and toy records only. No model weights or network access required."""

import csv
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from paper2kb import pipeline
from paper2kb.extractors import KINDS, LocalChat, Offline, build_kb
from paper2kb.formalize import compile_rules
from paper2kb.ingest import read_papers, sha256


ROOT = Path(__file__).resolve().parents[1]
PAPERS = ROOT / "papers"
HOLDOUT = ROOT / "tests/fixtures/holdout"
TEXTURE = "texture.glcm_contrast.v1"
RATIO = "msc.nucleus_width_length.v1"


def knowledge(path):
    return build_kb(read_papers(path), Offline())


class PaperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.papers = self.root / "papers"
        self.papers.mkdir()

    def put(self, body):
        text = ('---\r\ntitle: "Test: method"\r\npmid: 9000\r\nlicense: "test"\r\n'
                'source_url: local\r\npublished: 2020\r\nauthors: ["A", "B"]\r\n---\r\n'
                '## Methods\r\n\r\n' + body)
        (self.papers / "anonymous.txt").write_bytes(text.encode())
        return text

    def assert_grounded(self, kb, directory):
        papers = {p["id"]: p for p in kb["papers"]}
        self.assertTrue(kb["claims"])
        for claim in kb["claims"]:
            paper = papers[claim["paper_id"]]
            raw = (directory / paper["file"]).read_bytes()
            self.assertEqual(sha256(raw), paper["file_sha256"])
            self.assertEqual(raw.decode()[claim["start"]:claim["end"]], claim["quote"])
            self.assertEqual(claim["text_sha256"], paper["text_sha256"])
            self.assertLessEqual(claim["paragraph_start"], claim["start"])
            self.assertLessEqual(claim["end"], claim["paragraph_end"])

    def test_real_text_to_rules_to_paired_predictions(self):
        out = self.root / "first"
        with patch("paper2kb.demo.load_catalog", side_effect=AssertionError("static catalog used")):
            report = pipeline.run(PAPERS, out)
        kb = json.loads((out / "kb.json").read_text(encoding="utf-8"))
        bundle = json.loads((out / "fm_rules.json").read_text(encoding="utf-8"))
        self.assert_grounded(kb, PAPERS)
        self.assertEqual(bundle, compile_rules(kb))
        self.assertEqual(report["catalog"], bundle)
        self.assertEqual(report["upstream"]["kb_sha256"], kb["kb_sha256"])
        self.assertEqual(set(c["kind"] for c in kb["claims"]), set(KINDS))
        self.assertEqual(bundle["review_status"], "candidate")
        self.assertFalse(bundle["eligible_for_prediction"])
        self.assertTrue(report["synthetic"])
        self.assertEqual(report["decision"]["action"], "hold")
        for task, expected in (("A", {TEXTURE}), ("B", {TEXTURE, RATIO})):
            data = report["tasks"][task]
            self.assertEqual(set(data["protocol"]["included_rules"].values()), expected)
            self.assertIn("with_rules", data["metrics"])
        refs = bundle["references"]
        source = refs[bundle["rules"]["A"][TEXTURE]["claim_id"]]
        self.assertEqual(source["basis"], "explicit_squared_difference")
        self.assertIn("squared intensity differences", source["quote"])
        self.assertEqual((source["start"], source["end"]), (4078, 4220))
        self.assertTrue(any(r["basis"] == "named_method_only" for r in refs.values()))
        self.assertIn(source["quote"], (out / "report.html").read_text(encoding="utf-8"))
        with (out / "oof.csv").open(encoding="utf-8") as stream:
            self.assertEqual(len(list(csv.DictReader(stream))), 30 * 11 + 32 * 9)
        with self.assertRaises(FileExistsError):
            pipeline.run(PAPERS, out)

    def test_negative_evidence_and_target_definition_are_not_features(self):
        kb = knowledge(PAPERS)
        bundle = compile_rules(kb)
        for fragment, concept, signal in (
            ("did not improve pooled", "texture_features", "no_improvement_or_nonsignificance"),
            ("decreased with this holdout", "evaluation_split", "decrease_or_negative_association"),
            ("significant correlation between nucleus shape and cell proliferation",
             "nuclear_shape", "no_improvement_or_nonsignificance"),
            ("negative correlation with cell proliferation", "nuclear_area", "decrease_or_negative_association"),
            ("positively correlated with proliferation", "texture_features", "increase_or_positive_association"),
            ("on DAPI labeled cells", "ki67_fraction", "unspecified"),
            ("448-D vector", "local_descriptors", "unspecified"),
        ):
            with self.subTest(fragment=fragment):
                hits = [c for c in kb["claims"] if fragment in c["quote"]]
                self.assertTrue(hits)
                self.assertEqual((hits[0]["concept"], hits[0]["signal"]), (concept, signal))
                self.assertNotIn(hits[0]["id"], bundle["references"])

    def test_unseen_paper_is_grounded_but_cell_length_over_width_is_not_a_nuclear_ratio(self):
        kb = knowledge(HOLDOUT)
        self.assert_grounded(kb, HOLDOUT)
        self.assertFalse({p["id"] for p in kb["papers"]} & {p["id"] for p in read_papers(PAPERS)})
        self.assertIn("length to width ratio", kb["papers"][0]["text"])
        self.assertFalse(compile_rules(kb)["operators"])

    def test_removing_the_formula_removes_the_comparison_not_the_baseline(self):
        for paper in read_papers(PAPERS):
            if "squared intensity differences" not in paper["text"]:
                (self.papers / paper["file"]).write_bytes((PAPERS / paper["file"]).read_bytes())
        report = pipeline.run(self.papers, self.root / "partial")
        self.assertEqual(set(report["catalog"]["operators"]), {RATIO})
        self.assertIsNone(report["tasks"]["A"]["comparison"])
        self.assertIn("mask_image_lr", report["tasks"]["A"]["metrics"])
        self.assertNotIn("with_rules", report["tasks"]["A"]["metrics"])
        self.assertEqual(report["tasks"]["B"]["protocol"]["included_rules"], {"DAPI": RATIO})
        self.assertIn("method_without_formula", [s["reason"] for s in report["catalog"]["skipped"]])

    def test_offsets_are_not_reconstructed_from_normalized_text(self):
        quote = "Nuclear width\u00a0to\r\nlength ratio was measured."
        text = self.put("数据。\r\n" + quote + "\r\n\r\n" + quote)
        kb = knowledge(self.papers)
        self.assert_grounded(kb, self.papers)
        self.assertEqual([c["start"] for c in kb["claims"]], [text.index(quote), text.rindex(quote)])
        self.assertEqual(kb["papers"][0]["source"], "local")
        self.assertEqual(kb["papers"][0]["version"], "2020")
        self.assertIn(RATIO, compile_rules(kb)["rules"]["B"])

    def test_jats_and_sidecar_preserve_section_and_inline_text(self):
        (self.papers / "paper.xml").write_text(
            '<article xmlns="urn:jats"><front><article-meta><article-id pub-id-type="pmc">5678</article-id>'
            '<title-group><article-title>Example</article-title></title-group></article-meta></front>'
            '<body><sec><title>Methods</title><p>GLCM <italic>contrast</italic> is the sum of '
            'squared differences weighted by frequency.</p></sec></body></article>', encoding="utf-8")
        (self.papers / "paper.json").write_text('{"license":"test","family":"sample"}')
        kb = knowledge(self.papers)
        paper, claim = kb["papers"][0], kb["claims"][0]
        self.assertEqual((paper["family"], paper["pmcid"]), ("sample", "PMC5678"))
        self.assertEqual(claim["section"], "Methods")
        self.assertEqual(paper["text"][claim["start"]:claim["end"]], claim["quote"])
        self.assertIn(TEXTURE, compile_rules(kb)["rules"]["A"])

    def test_same_identifiers_different_body_and_reverse_ratios(self):
        for sentence in ("Cell length to width ratio was measured.", "Nuclear length/width was measured.",
                         "Nuclei and cell width to length ratio were recorded.",
                         "Nuclear width to length ratio was not computed.",
                         "Nuclear width to length ratio correlated with texture.",
                         "GLCM contrast may be useful."):
            self.put(sentence)
            self.assertFalse(compile_rules(knowledge(self.papers))["operators"], sentence)
        self.put("The nuclear width/length ratio was calculated.")
        self.assertIn(RATIO, compile_rules(knowledge(self.papers))["rules"]["B"])

    def test_reviews_bind_sources_and_operators_not_a_supplied_status(self):
        self.put("Nuclear width to length ratio was measured.")
        kb = knowledge(self.papers)
        bundle = compile_rules(kb)
        votes = [{"reviewer": name, "independent": True, "human": True, "decision": "approve",
                  "binding_sha256": bundle["binding_sha256"]} for name in ("test-a", "test-b")]
        approved = compile_rules(kb, votes)
        self.assertEqual(approved["review_status"], "approved")
        self.assertFalse(approved["eligible_for_prediction"])
        for invalid in (votes[:1], votes[:1] * 2, [votes[0], votes[1] | {"decision": "reject"}]):
            with self.assertRaises(ValueError):
                compile_rules(kb, invalid)
        changed = deepcopy(kb)
        changed["claims"][0]["quote"] = "invented"
        with self.assertRaises(ValueError):
            compile_rules(changed)
        self.put("Nuclear width to length ratio was measured again.")
        with self.assertRaises(ValueError):
            compile_rules(knowledge(self.papers), votes)

    def test_local_chat_matches_exact_quote_and_offsets_or_fails_closed(self):
        quote = "Nuclear width to length ratio was measured."
        self.put(quote)
        papers = read_papers(self.papers)
        backend = LocalChat("http://127.0.0.1:8000/v1", "test")
        item = {"quote": quote, "start": 0, "end": len(quote), "kind": "measurement_definition",
                "concept": "nucleus_width_length"}
        with patch("paper2kb.extractors.http.client.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200

            def reply(claim):
                response.read.return_value = json.dumps({"choices": [{"message": {
                    "content": json.dumps({"claims": [claim]})}}]}).encode()

            reply(item)
            self.assertIn(RATIO, compile_rules(build_kb(papers, backend))["rules"]["B"])
            args = connection.return_value.request.call_args.args
            self.assertEqual(args[:2], ("POST", "/v1/chat/completions"))
            self.assertEqual(json.loads(args[2])["model"], "test")
            for change in ({"start": True}, {"end": len(quote) - 1}, {"quote": "invented"},
                           {"op": "run"}, {"kind": "approved"}):
                reply(item | change)
                with self.assertRaises(ValueError):
                    build_kb(papers, backend)
            response.status = 302
            with self.assertRaises(ValueError):
                build_kb(papers, backend)
        with self.assertRaises(ValueError):
            LocalChat("https://example.org/v1", "test")
