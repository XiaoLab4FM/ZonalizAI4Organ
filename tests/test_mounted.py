"""No study data: temporary generated pixels, mock review records and toy labels only."""

import base64
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from random import Random
from unittest.mock import patch

from paper2kb import ablations, demo, demo_report, image_inputs, pipeline, pixels, synthetic


ROOT = Path(__file__).resolve().parents[1]


class MountedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.images = self.root / "private-images"
        self.manifest = self.root / "private-input.json"
        self.data = synthetic.demo(42)
        image_inputs.export_example(self.data, self.images)
        self.fixture = json.loads((self.images / "manifest.json").read_text())
        # Test the real-mode gates, not just the replay metadata.
        self.fixture["synthetic"] = False
        self.manifest.write_text(json.dumps(self.fixture))
        self.args_a = ["--ipsc-manifest", str(self.manifest), "--ipsc-images", str(self.images)]
        self.args_b = ["--msc-manifest", str(self.manifest), "--msc-images", str(self.images)]
        self.scale_a = ["--ipsc-scale-id", "test-scale-a"]
        self.scale_b = ["--msc-scale-id", "test-scale-b"]

    def run_cli(self, name, args, *, fail=False, allow=True):
        out = self.root / name
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            command = ["--papers", str(ROOT / "papers"), "--out", str(out), *args]
            if allow:
                command.append("--allow-local")
            if fail:
                with self.assertRaises(SystemExit) as exc:
                    pipeline.main(command)
                self.assertEqual(exc.exception.code, 2)
                self.assertFalse(out.exists())
            else:
                self.assertEqual(pipeline.main(command), 0)
        self.console = stream.getvalue()
        self.assertNotIn("private-", self.console)
        if fail:
            return
        self.page = (out / "report.html").read_text()
        self.assertNotIn("data:image", self.page)
        for path in out.iterdir():
            text = path.read_text()
            for token in ("private-", "spot-0-0", "batch-0", "a0_d0.pgm", str(self.root)):
                self.assertNotIn(token, text)
        return json.loads((out / "report.json").read_text())

    def test_default_gate_exploration_template_and_review_binding(self):
        args = self.args_a + self.args_b + self.scale_a + self.scale_b
        template = self.root / "review.json"
        base = self.run_cli("base", args + ["--write-review-template", str(template)])
        self.assertEqual(base["evaluation_mode"], "baseline_only")
        for result in base["tasks"].values():
            self.assertNotIn("with_rules", result["metrics"])
            self.assertTrue(all(x["usage"] == "audit_only" for x in result["measurements"].values()))
        self.assertIn("slope_lr", base["tasks"]["A"]["metrics"])
        votes = json.loads(template.read_text())
        self.assertEqual([r["status"] for r in votes], ["pending", "pending"])
        self.assertTrue(all(r["binding_sha256"] == base["catalog"]["binding_sha256"] for r in votes))
        review = ["--reviews", str(template)]
        self.run_cli("pending", args + review, fail=True)
        explore = self.run_cli("pilot", args + ["--allow-candidate-eval"])
        self.assertIn("exploratory_unreviewed", self.console)
        self.assertIn("exploratory_unreviewed", self.page)
        self.assertEqual(explore["evaluation_mode"], "exploratory_unreviewed")
        self.assertEqual(explore["catalog"]["review_status"], "candidate")
        self.assertFalse(explore["synthetic"])
        for i, vote in enumerate(votes):
            vote.update(status="approved", reviewer=f"test-{i}", human=True, independent=True, decision="approve")
        template.write_text(json.dumps(votes))
        approved = self.run_cli("approved", args + review)
        self.assertEqual(approved["evaluation_mode"], "approved")
        for task in ("A", "B"):
            self.assertEqual(approved["tasks"][task]["metrics"], explore["tasks"][task]["metrics"])
            self.assertIn("with_rules", approved["tasks"][task]["metrics"])
        self.run_cli("stale", args[:-1] + ["other-scale"] + review, fail=True)
        self.run_cli("mixed", args + review + ["--allow-candidate-eval"], fail=True)

    def test_paths_channels_and_late_columns_fail_before_pixel_read(self):
        with patch.object(pixels, "read_image") as decode:
            self.run_cli("consent", self.args_a, allow=False, fail=True)
            self.run_cli("missing-scale", self.args_b + ["--allow-candidate-eval"], fail=True)
            for task, changes in (
                ("A", [{"D4": []}, {"D10_beat": 1}, {"label_from_path": 1}] +
                 [{"brightfield": [name, None, None, None]} for name in
                  ("D4.pgm", "day-10/file.pgm", "positive/f.pgm", "D0_beat1.pgm", "D0_CH3.pgm")]),
                ("B", [{"CH3": "forbidden"}, {"Ki-67_mask": True}, {"snr3_crop": "derived"},
                       {"Actin": "sample_ch03_crop.pgm"}, {"DAPI": "Ki-67/path.pgm"},
                       {"DAPI": "ACTIN_3.pgm"}, {"Actin": "../file.pgm"}]),
            ):
                for change in changes:
                    with self.subTest(change=change):
                        rows = self.fixture[task]
                        payload = {**self.fixture, task: [rows[0] | change, *rows[1:]]}
                        self.manifest.write_text(json.dumps(payload))
                        self.run_cli("invalid", self.args_a + self.args_b, fail=True)
            decode.assert_not_called()

    def test_png_multiday_csv_and_preflight(self):
        path = self.root / "wells.csv"
        self.args_a[1] = str(path)
        records = []
        for row in self.fixture["A"]:
            for day, name in enumerate(row["brightfield"]):
                if name:
                    records.append([row["id"], row["lineage"], row["fold"], row["label"], day, name])
        plane = [[12, 54], [100, 250]]
        (self.images / "extra.png").write_bytes(base64.b64decode(demo_report._thumbnail(plane)))
        records.append(records[0][:-1] + ["extra.png"])

        def write():
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["id", "lineage", "fold", "label", "day", "brightfield"])
                writer.writerows(records)

        write()
        report = self.run_cli("png", self.args_a + self.scale_a + ["--allow-candidate-eval"])
        self.assertEqual(set(report["tasks"]), {"A"})
        task = report["tasks"]["A"]
        self.assertEqual(task["measurements"]["brightfield"]["images"], len(records))
        self.assertEqual(len(task["oof"]), 30)
        self.assertEqual(task["protocol"]["threshold"], .5)
        self.assertEqual([v["n"] for v in task["metrics"]["slope_lr"]["folds"].values()], [8, 6, 11, 5])
        self.assertEqual(task["metrics"]["slope_lr"]["complete_days"]["overall"]["n"],
                         sum(r["complete_days"] for r in task["oof"]))
        records[-1][-2] = 4
        write()
        self.run_cli("late", self.args_a, fail=True)

    def test_csv_held_out_batches_and_unknown_group_denominator(self):
        path = self.root / "msc.csv"
        self.args_b[1] = str(path)
        rows = []
        for row in self.fixture["B"]:
            rows.append([row["id"], row["spot"], row["batch"], row["donor"], row["DAPI"], row["Actin"],
                         10, 3, .3])
        (self.images / rows[0][4]).write_bytes(b"P2\n28 28\n255\n" + b"0 " * (28*28))

        def write(extra=False):
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["field_key", "physical_spot_id", "batch", "donor", "CH1_path", "CH2_path",
                                 "nucleus_count", "positive_nuclei", "fraction_detectable_snr3"] +
                                (["CH3_path"] if extra else []))
                writer.writerows([row + (["forbidden"] if extra else []) for row in rows])

        write(extra=True)
        self.run_cli("ch3-csv", self.args_b, fail=True)
        write()
        args = self.args_b + self.scale_b + ["--allow-candidate-eval"]
        result = self.run_cli("msc", args)["tasks"]["B"]
        self.assertEqual(result["protocol"]["fold_count"], 8)
        self.assertEqual(len(result["group_mae_percentage_points"]), 8)
        self.assertEqual(result["measurements"]["DAPI"]["coverage"]["computable"], 31)
        self.assertEqual(len(result["oof"]), 32)
        self.assertEqual(result["oof"][0]["y"], 30)
        rows[-1][2] = "unknown"
        write()
        restricted = self.run_cli("partial", args)["tasks"]["B"]
        self.assertEqual(restricted["grouping"]["cross_batch"], "restricted_known_only")
        self.assertEqual(len(restricted["oof"]), 31)
        self.assertEqual(restricted["measurements"]["DAPI"]["coverage"]["total"], 32)
        for row in rows[4:]:
            row[2] = ""
        write()
        result = self.run_cli("unknown", self.args_b + self.args_a)
        self.assertIn("受限分组评估", self.page)
        self.assertEqual(result["tasks"]["B"]["grouping"]["cross_batch"], "not_estimable")
        self.assertEqual(result["tasks"]["B"]["oof"], [])
        self.assertEqual(len(result["tasks"]["A"]["oof"]), 30)
        self.assertIn("覆盖率不可估", self.page)

    def test_single_plane_png_and_ppm(self):
        pg = self.root / "frame.ppm"
        for raw in (b"P3\n2 1\n255\n3 3 3 1 1 1", b"P6\n2 1\n255\n\x03\x03\x03\x01\x01\x01"):
            pg.write_bytes(raw)
            self.assertEqual(pixels.read_image(pg), [[3, 1]])
        pg.write_bytes(b"P3\n1 1\n255\n0 1 0")
        with self.assertRaises(ValueError):
            pixels.read_image(pg)
        png = pg.with_suffix(".png")
        raw = base64.b64decode(demo_report._thumbnail([[33, 65], [250, 0]]))
        png.write_bytes(raw[:-1] + b"\x00")
        with self.assertRaises(ValueError):
            pixels.read_image(png)

    def test_optional_tiff_scale_and_fixed_mapping(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("optional Pillow not installed")
        row = self.fixture["B"][0]
        frame = self.images / "nuclear.tiff"
        Image.new("I;16", (28, 28), 32768).save(frame)
        Image.new("L", (28, 28), 30).save(self.images / "other.tif")
        row.update(DAPI=frame.name, Actin="other.tif")
        self.manifest.write_text(json.dumps(self.fixture))
        self.run_cli("no-scale", self.args_b, fail=True)
        self.assertEqual(pixels.read_image(frame, scale_id="fixed")[0][0], 128)
        report = self.run_cli("tiff", self.args_b + self.scale_b + ["--allow-candidate-eval"])
        self.assertEqual(len(report["tasks"]["B"]["oof"]), 32)
        self.assertEqual(report["tasks"]["B"]["measurements"]["DAPI"]["coverage"]["computable"], 31)
        self.assertIn("(value+128)//257", report["catalog"]["intensity_mapping"])
        # The same intensity maps identically even when the other pixels change.
        level = Image.new("I;16", (3, 1))
        level.putpixel((1, 0), 32768)
        level.putpixel((2, 0), 65535)
        level.save(frame)
        self.assertEqual(pixels.read_image(frame, scale_id="fixed"), [[0, 128, 255]])


class ControlTests(unittest.TestCase):
    def test_actual_days_and_unchanged_visibility(self):
        days = [[1, 5], None, [7, 3], None]
        self.assertEqual(ablations.slopes(days), {"0": 3, "1": -1})
        self.assertEqual(ablations.slopes([None, [7], None, None]), {"0": None})
        self.assertEqual(ablations.slopes(days, Random(1)), {"0": -3, "1": 1})
        self.assertEqual(days, [[1, 5], None, [7, 3], None])

    def test_permutation_preserves_availability_and_never_crosses_split(self):
        values = {i: {"x": i, "y": i if i % 2 else None} for i in range(12)}
        train, valid = ([{"id": i} for i in indices] for indices in (range(8), range(8, 12)))
        controls = ablations.Controls(74, {"x"}, "synthetic")
        shuffled, changes = controls.shuffle(1, train, valid, values)
        self.assertTrue(all(changes.values()))
        self.assertEqual(controls.shuffle(1, train, valid, values)[0], shuffled)
        for i, row in shuffled.items():
            self.assertEqual(row["y"] is None, values[i]["y"] is None)
            self.assertEqual(i < 8, row["x"] < 8)
        self.assertEqual(sorted(r["x"] for r in shuffled.values()), list(range(12)))

    def test_all_controls_and_paired_group_uncertainty(self):
        report, _ = demo.experiment(controlled=True)
        for task, data in report["tasks"].items():
            self.assertIn("without_shared", data["metrics"])
            for cols in data["protocol"]["controls"]["extra_columns"].values():
                self.assertEqual(cols["with_rules"], cols["generic_matched"])
                self.assertEqual(cols["with_rules"], cols["permuted_rules"])
                if task == "B":
                    self.assertEqual(cols["without_shared"], ["DAPI"])
                    self.assertEqual(cols["without_exclusive"], ["Actin"])
                else:
                    self.assertEqual(cols["without_shared"], [])
                    self.assertEqual(cols["slope_lr"], cols["day_shuffle_lr"])
            pairs = data["robustness"]["comparisons"]
            self.assertEqual(pairs["shared_specificity"]["status"], "ok" if task == "B" else "not_estimable")
            primary = pairs["rules_vs_baseline"]
            self.assertAlmostEqual(primary["gain"], data["comparison"]["gain"])
            self.assertEqual(len(primary["leave_one_group_out"]), data["groups"])
            self.assertEqual(primary["min_gain"], min(primary["leave_one_group_out"].values()))
            self.assertGreater(primary["valid_draws"], 0)
            self.assertLessEqual(*primary["ci95"])
