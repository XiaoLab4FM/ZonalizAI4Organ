"""Synthetic-only integration checks, including the opt-in file reader."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from paper2kb import demo, imaging, prepare, synthetic
from paper2kb.image_inputs import InputError, export_example, local_rows
from tests.test_manifests import synthetic_tables, workbook


class DemoTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.example = self.root / "private-files"
        self.manifest = self.example / "manifest.json"
        self.local = ["--manifest", str(self.manifest), "--allow-local"]

    def cli(self, *args, out="report", code=0):
        directory = self.root / out
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            rc = demo.main([*args, "--out", str(directory)])
        self.assertEqual(rc, code, output.getvalue())
        if "--manifest" in args:
            self.assertNotIn("private-", output.getvalue())
            self.assertNotIn(str(self.root), output.getvalue())
        if code == 2:
            return None
        self.assertEqual({p.name for p in directory.iterdir()}, {"report.html", "report.json", "oof.csv"})
        return json.loads((directory / "report.json").read_text(encoding="utf-8"))

    def fixture(self):
        export_example(synthetic.demo(), self.example)
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def test_reproducible_report_and_paired_metrics(self):
        first = self.cli()
        self.cli("--seed", "42", out="again")
        for path in (self.root / "report").iterdir():
            self.assertEqual(path.read_bytes(), (self.root / "again" / path.name).read_bytes())
        self.assertTrue(first["synthetic"])
        self.assertEqual(first["decision"]["action"], "hold")
        page = (self.root / "report/report.html").read_text(encoding="utf-8")
        self.assertIn("合成演示", page)
        self.assertIn("data:image/png;base64,", page)
        for formula in first["catalog"]["formulas"].values():
            self.assertIn(formula, page)
        with (self.root / "report/oof.csv").open(encoding="utf-8", newline="") as stream:
            records = list(csv.DictReader(stream))
        self.assertEqual(len(records), 30 * 6 + 32 * 5)
        for task, data in first["tasks"].items():
            series = data["oof"]
            groups = {}
            self.assertEqual(len({row["id"] for row in series}), data["n"])
            for row in series:
                self.assertEqual(set(row["scores"]), data["metrics"].keys())
                self.assertEqual(groups.setdefault(row["group"], row["fold"]), row["fold"])
            self.assertEqual(len(groups), data["groups"])
            self.assertEqual(len(data["comparison"]["fold_gain"]), 4)
            self.assertEqual(len(data["protocol"]["rule_train_means"]), 4)
            if task == "A":
                def score(key):
                    return imaging._binary([(r["y"], r["scores"][key]) for r in series])["balanced_accuracy"]
                gain = score("with_rules") - score("mask_image_lr")
            else:
                def mae(key):
                    return sum(abs(r["y"] - r["scores"][key]) for r in series) / len(series)
                gain = mae("dapi_actin_ridge") - mae("with_rules")
            self.assertAlmostEqual(data["comparison"]["gain"], gain)

    def test_rule_selection_changes_only_the_candidate_arm(self):
        full, _ = demo.experiment()
        other = self.cli("--rules", "texture")
        self.assertEqual(full["tasks"]["A"], other["tasks"]["A"])
        first, second = (x["tasks"]["B"] for x in (full, other))
        self.assertEqual(first["images_sha256"], second["images_sha256"])
        for arm in first["metrics"]:
            if arm != "with_rules":
                self.assertEqual(first["metrics"][arm], second["metrics"][arm])
        self.assertNotEqual(first["metrics"]["with_rules"], second["metrics"]["with_rules"])
        self.assertTrue(all(set(r["candidate_values"]) == {"Actin"} for r in second["oof"]))
        self.assertEqual(second["protocol"]["included_rules"], {"Actin": "texture.glcm_contrast.v1"})
        self.assertEqual(second["measurements"]["DAPI"]["usage"], "not_selected")
        self.assertEqual(second["measurements"]["DAPI"]["included_folds"], [])
        self.assertEqual(second["measurements"]["Actin"]["included_folds"], ["0", "1", "2", "3"])
        for text in (demo.demo_report.summary(other), (self.root / "report/report.html").read_text()):
            self.assertIn("基线 + Actin 纹理", text)
            self.assertIn("核宽长比：可计算 32/32 行，未选择，不入模", text)
            self.assertNotIn("基线 + 核宽长比", text)

    def test_held_out_labels_do_not_change_own_scores(self):
        first, rows = demo.experiment()
        for task in rows:
            for row in rows[task]:
                if row["fold"] == 0:
                    row["label"] = (1 if task == "A" else 100) - row["label"]
        with patch.object(synthetic, "demo", return_value=rows):
            second, _ = demo.experiment()
        for task in rows:
            def scores(report):
                return [r["scores"] for r in report["tasks"][task]["oof"] if r["fold"] == 0]
            self.assertEqual(scores(first), scores(second))

    def test_missing_rule_does_not_drop_samples_or_fit_to_validation(self):
        rows = synthetic.demo()["B"]
        for row in rows:
            if row["fold"] != 0:
                row["DAPI"] = [[0] * 28 for _ in range(28)]
        result = demo._task("B", rows, demo.load_catalog(), True, True, "all")
        self.assertEqual(len(result["oof"]), len(rows))
        self.assertEqual(result["measurements"]["DAPI"]["usable_rows"], 8)
        self.assertNotIn("DAPI", result["protocol"]["rule_train_means"]["0"])
        self.assertIn("DAPI", result["protocol"]["rule_train_means"]["1"])
        self.assertEqual(result["measurements"]["DAPI"]["included_folds"], ["1", "2", "3"])
        rejected = imaging.run({"task": "B", "synthetic": False}, explore=True, demo_rules={})
        self.assertEqual(rejected["status"], "blocked")
        self.assertIn("restricted to synthetic", rejected["blockers"][0])

    def test_export_then_replay_never_promotes_a_manifest(self):
        first = self.cli("--export-example", str(self.example))
        replay = self.cli(*self.local, out="replay")
        self.assertEqual(replay["mode"], "local")
        for task, data in replay["tasks"].items():
            self.assertEqual(data["images_sha256"], first["tasks"][task]["images_sha256"])
            self.assertNotIn("with_rules", data["metrics"])
            self.assertEqual(data["protocol"]["included_rules"], {})
            self.assertTrue(all(v["usage"] == "audit_only" for v in data["measurements"].values()))
            for arm, metric in data["metrics"].items():
                key = demo.METRICS[task]
                self.assertAlmostEqual(metric["overall"][key], first["tasks"][task]["metrics"][arm]["overall"][key])
        self.assertNotIn("<img", (self.root / "replay/report.html").read_text(encoding="utf-8"))
        self.assertIn("仅核对，不入模", demo.demo_report.summary(replay))
        self.cli(*self.local, out="replay", code=2)
        self.cli("--export-example", str(self.example), out="new", code=2)
        self.assertFalse((self.root / "new").exists())

    def test_no_file_access_without_consent_and_strict_json(self):
        for args in (self.local[:-1], self.local + ["--rules", "all"]):
            with patch.object(demo, "load_manifest") as load, redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                demo.main([*args, "--out", str(self.root / "report")])
            load.assert_not_called()
        self.example.mkdir()
        self.manifest.write_text('{"synthetic":true,"synthetic":false}', encoding="utf-8")
        self.cli(*self.local, code=2)
        self.assertFalse((self.root / "report").exists())

    def test_reject_extra_channels_duplicate_paths_and_group_leakage(self):
        data = self.fixture()
        rows = data["B"]
        (self.example / "link.pgm").symlink_to(self.root / "outside.pgm")
        (self.root / "outside.pgm").write_bytes(b"P5\n1 1\n255\n#")
        for change in ({"CH3": "private-target"}, {"DAPI": "link.pgm"}, {"DAPI": "../outside.pgm"},
                       {"DAPI": rows[0]["Actin"]}, {"fraction_detectable_snr3": 80},
                       {"donor": rows[-1]["donor"]}, {"batch": None}, {"fold": 10},
                       {"spot": rows[-1]["spot"]}):
            with self.subTest(change=change), self.assertRaises(InputError):
                list(local_rows("B", [rows[0] | change, *rows[1:]], self.example))

    def test_prepare_to_demo_on_synthetic_workbook_and_csv(self):
        self.example.mkdir()
        overview, index, tracks = synthetic_tables()
        index[0]["S"] = "图像路径（相对本表）"
        for i, row in enumerate(index[1:]):
            if row["F"] <= 3:
                row["S"] = f"private-frame{i}.pgm"
                (self.example / row["S"]).write_bytes(b"P5\n2 2\n255\n" + bytes([i % 256] * 4))
        book = self.example / "private-table.xlsx"
        workbook(book, overview, index)
        msc = self.example / "private-fields.csv"
        with msc.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("field_key", "physical_spot_id", "batch", "donor", "fraction_detectable_snr3",
                             "positive_nuclei", "nucleus_count", "CH1_path", "CH2_path"))
            for i in range(4):
                names = [f"private-{channel}-{i}.pgm" for channel in ("dapi", "actin")]
                for name in names:
                    (self.example / name).write_bytes(b"P2\n2 2\n255\n0 45 80 220\n")
                writer.writerow((f"private-field{i}", f"private-spot{i}", f"private-b{i}", f"private-d{i}",
                                 0.25, 1, 4, *names))
        batches = self.example / "private-batches.json"
        batches.write_text(json.dumps({f"private-b{i}": i % 2 for i in range(4)}), encoding="utf-8")
        with patch("sys.stdin", io.StringIO(json.dumps(tracks))), redirect_stdout(io.StringIO()):
            rc = prepare.main(["--allow-local", "--xlsx", str(book), "--track-folds", "-",
                               "--msc", str(msc), "--msc-root", str(self.example), "--batch-folds",
                               str(batches), "--out", str(self.manifest)])
        self.assertEqual(rc, 0)
        report = self.cli(*self.local)
        self.assertFalse(report["synthetic"])
        self.assertEqual(report["tasks"]["B"]["oof"][0]["y"], 25)
        self.assertEqual(report["tasks"]["A"]["n"], 30)
        for task in report["tasks"].values():
            self.assertNotIn("with_rules", task["metrics"])
            for audit in task["measurements"].values():
                self.assertEqual(audit["measured"], 0)
                self.assertIsNone(audit["usable_rows"])
        for path in (self.root / "report").iterdir():
            text = path.read_text(encoding="utf-8")
            for forbidden in ("private-", str(self.root), "data:image"):
                self.assertNotIn(forbidden, text)
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        data["B"][0]["batch"] = None
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        partial = self.cli(*self.local, out="partial", code=1)
        self.assertEqual(partial["tasks"]["B"]["status"], "blocked")
        self.assertEqual(partial["tasks"]["A"], report["tasks"]["A"])
        del data["B"]
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.cli(*self.local, out="a-only")["tasks"], {"A": report["tasks"]["A"]})
