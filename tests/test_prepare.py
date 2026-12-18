"""Only synthetic workbooks, CSV rows and empty image placeholders."""

import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from paper2kb import prepare
from tests.test_manifests import synthetic_tables, workbook


class PrepareTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "private-root"
        self.root.mkdir()
        self.out = self.root / "private.json"
        self.xlsx = self.root / "A" / "private.xlsx"
        self.xlsx.parent.mkdir()
        self.csv = self.root / "private.csv"
        self.base = self.root / "B"
        self.base.mkdir()
        self.common = ["--allow-local", "--out", str(self.out)]
        self.a = ["--xlsx", str(self.xlsx), "--track-folds", "-"]
        self.b = ["--msc", str(self.csv), "--msc-root", str(self.base)]
        self.overview, self.index, self.folds = synthetic_tables()
        self.fields = []
        for i, fraction in enumerate((0, 0.25, 1)):
            self.fields.append({
                "field_key": f"private-field{i}", "physical_spot_id": f"private-spot{i}",
                "batch": f"private-batch{i}", "donor": f"private-donor{i}",
                "fraction_detectable_snr3": fraction, "positive_nuclei": int(fraction * 4),
                "nucleus_count": 4, "CH1_path": f"d{i}.tif", "CH2_path": f"a{i}.tif",
                "CH3_path": "/private-unreachable", "fold": 77, "other": "private-not-feature",
            })
            for channel in ("CH1_path", "CH2_path"):
                (self.base / self.fields[-1][channel]).touch()

    def write_a(self):
        self.index[0]["S"] = "图像路径（相对本表）"
        for i, row in enumerate(self.index[1:], 1):
            if row["F"] <= 3:
                row["S"] = f"private-{i}.tif"
                (self.xlsx.parent / row["S"]).touch()
            else:
                row["S"] = "../private-future-never-resolve"
        workbook(self.xlsx, self.overview, self.index)

    def write_b(self):
        with self.csv.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(self.fields[0]))
            writer.writeheader()
            writer.writerows(self.fields)

    def run_cli(self, args, code=0, stdin=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        inputs = self.folds if stdin is None else stdin
        with patch("sys.stdin", io.StringIO(json.dumps(inputs))), redirect_stdout(stdout), redirect_stderr(stderr):
            result = prepare.main(self.common + args)
        self.assertEqual(result, code, stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        for token in ("private", str(self.root), ".tif", "fraction_detectable_snr3", "brightfield"):
            self.assertNotIn(token, stdout.getvalue())
        return json.loads(stdout.getvalue())

    def payload(self):
        return json.loads(self.out.read_text(encoding="utf-8"))

    def test_consent_required_before_reading_and_no_argument_echo(self):
        stderr = io.StringIO()
        with patch.object(prepare, "_wells") as build, redirect_stderr(stderr), self.assertRaises(SystemExit):
            prepare.main(self.common[1:] + self.a)
        build.assert_not_called()
        self.assertNotIn("private", stderr.getvalue())
        self.assertFalse(self.out.exists())

    def test_a_only_rebase_and_order_by_time_then_image_number(self):
        self.index[1]["D"] = self.index[2]["D"] + 1
        self.index.append(dict(self.index[2], C=99))
        self.write_a()
        self.index[1:] = reversed(self.index[1:])
        workbook(self.xlsx, self.overview, self.index)
        with patch("io.open", wraps=io.open) as opened:
            self.run_cli(self.a)
            self.assertFalse(any(str(call.args[0]).endswith(".tif") for call in opened.call_args_list))
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
        data = self.payload()
        self.assertEqual(set(data), {"schema", "synthetic", "A"})
        self.assertEqual(data["schema"], "paper2kb.images.v1")
        self.assertIs(data["synthetic"], False)
        self.assertEqual(len(data["A"]), len(self.overview) - 1)
        self.assertEqual(data["A"][0], {
            "id": self.overview[1]["B"], "lineage": self.overview[1]["F"], "fold": 0, "label": 0,
            "brightfield": [["A/private-2.tif", f"A/private-{len(self.index)-1}.tif",
                             "A/private-1.tif"], None, "A/private-3.tif", "A/private-4.tif"],
        })
        self.assertEqual(data["A"][1]["label"], 1)
        self.assertNotIn("future", json.dumps(data))

    def test_reject_ambiguous_day_missing_label_or_wrong_fold(self):
        self.write_a()
        for row, column, invalid in (
            (self.index[1], "F", None), (self.index[1], "S", ""),
            (self.index[1], "C", 2), (self.index[0], "S", "未知"),
            (self.overview[1], "T", "[1,1,1,1]"), (self.overview[1], "H", None),
        ):
            with self.subTest(column=column):
                old, row[column] = row[column], invalid
                workbook(self.xlsx, self.overview, self.index)
                self.run_cli(self.a, 1)
                self.assertFalse(self.out.exists())
                row[column] = old
        workbook(self.xlsx, self.overview, self.index)
        self.run_cli(self.a, 1, {**self.folds, self.overview[1]["N"]: 4})
        self.assertFalse(self.out.exists())

    def test_combined_missing_groups_do_not_block_a(self):
        self.write_a()
        self.fields[0]["batch"] = ""
        self.fields[1]["donor"] = "unknown"
        self.write_b()
        summary = self.run_cli(self.a + self.b)
        self.assertEqual(summary["B"]["status"], "not_estimable")
        data = self.payload()
        self.assertTrue(data["A"])
        self.assertIsNone(data["B"][0]["batch"])
        self.assertIsNone(data["B"][1]["donor"])
        self.assertTrue(all(row["fold"] is None for row in data["B"]))

    def test_b_fraction_units_channel_allowlist_and_explicit_batch_folds(self):
        self.write_b()
        folds = {r["batch"]: i % 2 for i, r in enumerate(self.fields)}
        summary = self.run_cli(self.b + ["--batch-folds", "-"], stdin=folds)
        self.assertEqual(summary["B"]["status"], "prepared")
        data = self.payload()
        self.assertNotIn("A", data)
        self.assertEqual([row["fraction_detectable_snr3"] for row in data["B"]], [0, .25, 1])
        self.assertEqual(data["B"][1], {
            "id": "private-field1", "spot": "private-spot1", "batch": "private-batch1",
            "donor": "private-donor1", "fold": 1, "fraction_detectable_snr3": .25,
            "DAPI": "B/d1.tif", "Actin": "B/a1.tif",
        })
        self.assertNotIn("unreachable", json.dumps(data))

    def test_reject_bad_labels_and_batch_mapping(self):
        self.write_b()
        for invalid in ({"private-batch1": False}, {"unknown": 1}, {"private-unlisted": 0}):
            self.run_cli(self.b + ["--batch-folds", "-"], 1, invalid)
        for value in ("NaN", "25", "0.95"):
            self.fields[1]["fraction_detectable_snr3"] = value
            self.write_b()
            self.run_cli(self.b, 1)
        self.assertFalse(self.out.exists())

    def test_b_donor_crossing_batch_folds_is_not_estimable(self):
        self.fields[0]["donor"] = self.fields[1]["donor"]
        self.write_b()
        folds = {r["batch"]: i % 2 for i, r in enumerate(self.fields)}
        summary = self.run_cli(self.b + ["--batch-folds", "-"], stdin=folds)
        self.assertEqual(summary["B"]["status"], "not_estimable")

    def test_reject_same_file_in_both_tasks(self):
        self.write_a()
        os.link(self.xlsx.parent / self.index[1]["S"], self.base / "same.tif")
        self.fields[0]["CH1_path"] = "same.tif"
        self.write_b()
        self.run_cli(self.a + self.b, 1)
        self.assertFalse(self.out.exists())

    def test_reject_escape_and_duplicate_files_without_partial_output(self):
        outside = self.root.parent / "private-outside.tif"
        outside.touch()
        (self.base / "escape.tif").symlink_to(outside)
        os.link(self.base / "d0.tif", self.base / "alias.tif")
        for bad in ("../B/a0.tif", str(self.base / "a0.tif"), r"sub\a0.tif", "escape.tif",
                    "alias.tif", "d0.tif", "missing.tif", ".", "https://invalid"):
            with self.subTest(path=bad):
                self.fields[0]["CH2_path"] = bad
                self.write_b()
                self.run_cli(self.b, 1)
                self.assertFalse(self.out.exists())

    def test_refuse_overwrite(self):
        self.write_b()
        self.out.write_text("private-existing", encoding="utf-8")
        self.run_cli(self.b, 1)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "private-existing")
