"""Synthetic local tables only; no real observation IDs, paths or images."""

import io
import json
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from paper2kb import imaging, manifests


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def workbook(path, overview, index):
    """Exercise both forms of string storage and non-positional sheet lookup."""
    with ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", f"""
          <workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>
            <sheet name="逐图索引" r:id="rId1"/>
            <sheet name="序列总览" r:id="rId4"/>
          </sheets></workbook>""")
        book.writestr("xl/_rels/workbook.xml.rels", f"""
          <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
            <Relationship Id="rId1" Type="{REL}/worksheet" Target="/xl/worksheets/sheet3.xml"/>
            <Relationship Id="rId4" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/>
          </Relationships>""")
        book.writestr("xl/sharedStrings.xml", f"""
          <sst xmlns="{MAIN}"><si><r><t>序列</t></r><r><t>ID</t></r></si></sst>""")
        for n, rows in ((1, overview), (3, index)):
            root = ET.Element("worksheet", xmlns=MAIN)
            table = ET.SubElement(root, "sheetData")
            for i, values in enumerate(rows, 5):
                row = ET.SubElement(table, "row", r=str(i))
                for col, value in values.items():
                    if value is None:
                        continue
                    cell = ET.SubElement(row, "c", r=col + str(i))
                    if value == "序列ID":
                        cell.set("t", "s")
                        ET.SubElement(cell, "v").text = "0"
                    elif isinstance(value, str):
                        cell.set("t", "inlineStr")
                        ET.SubElement(ET.SubElement(cell, "is"), "t").text = value
                    else:
                        ET.SubElement(cell, "v").text = str(value)
            book.writestr(f"xl/worksheets/sheet{n}.xml", ET.tostring(root))


def synthetic_tables():
    overview = [dict(B="序列ID", F="谱系", H="D10+ 曾跳", N="Track编号", T="time_mask",
                     U="旧五折")]
    index = [dict(B="序列ID", C="序内图号", D="拍摄时间", F="候选分化天数", G="当日跳动")]
    mapping = {}
    for fold, n in enumerate(imaging.WELLS_PER_FOLD):
        for i in range(n):
            seq = f"private-well-{fold}-{i:02}"
            lineage = f"private-line-{fold}-{i % imaging.LINEAGES_PER_FOLD[fold]}"
            track = f"00{fold}{i:02}"
            mapping[track] = fold
            mask = [1, i % 2, 1, 1]
            label = i % 2
            overview.append(dict(B=seq, F=lineage, H=label, N=track, T=json.dumps(mask), U=4))
            # D9 is not a label, and D10 alone is not the endpoint. Include
            # two D0 images to distinguish counts from binary visibility.
            days = [(0, None)] + [(day, None) for day, bit in enumerate(mask) if bit]
            days += [(9, 1), (10, 0), (11, None), (13, label)]
            for j, (day, beat) in enumerate(days, 1):
                index.append(dict(B=seq, C=j, D=45000.5 + j, F=day, G=beat,
                                  J="private-image-not-on-disk.tif"))
    return overview, index, mapping


MSC_HEADER = "fraction_detectable_snr3,positive_nuclei,nucleus_count,physical_spot_id,batch\n"


class ManifestTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.xlsx = self.root / "private-table.xlsx"
        self.folds = self.root / "private-map.json"
        self.msc = self.root / "private-table.csv"
        self.overview, self.index, self.mapping = synthetic_tables()
        self.args = ["--xlsx", str(self.xlsx), "--track-folds", str(self.folds)]

    def write_a(self):
        workbook(self.xlsx, self.overview, self.index)
        self.folds.write_text(json.dumps(self.mapping), encoding="utf-8")

    def cli(self, args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            actual = manifests.main(args)
        self.assertEqual(actual, code, stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        for private in ("private-", str(self.root), '"oof"', '"samples"', '"fixed_folds"'):
            self.assertNotIn(private, stdout.getvalue())
        return json.loads(stdout.getvalue())

    def test_input_contract_reordered_index_and_read_only_summary(self):
        self.index[1:] = reversed(self.index[1:])
        self.write_a()
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        data = manifests.build_a(self.xlsx, self.folds)
        self.assertEqual(set(data), {"task", "synthetic", "fixed_folds", "samples"})
        self.assertEqual(data["task"], "A")
        self.assertIs(data["synthetic"], False)
        for row in data["samples"]:
            self.assertEqual(set(row), {"id", "lineage", "mask", "label"})
            fold, i = map(int, row["id"].split("-")[-2:])
            self.assertEqual(data["fixed_folds"][row["lineage"]], fold)
            self.assertEqual(row["mask"], [1, i % 2, 1, 1])
            self.assertEqual(row["label"], i % 2)
        result = self.cli(self.args)["A"]
        self.assertEqual(result["fold_lineages"], [2, 3, 4, 3])
        self.assertEqual(result["fold_wells"], [8, 6, 11, 5])
        self.assertEqual(result["index_rows"], len(self.index) - 1)
        n = len(self.overview) - 1
        self.assertEqual(result["day_image_counts"], [n * 2, result["complete_days"], n, n])
        self.assertEqual(result["metrics"]["mask_lr"]["overall"]["n"], n)
        self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)

    def test_track_mapping_from_stdin_never_needs_a_file(self):
        workbook(self.xlsx, self.overview, self.index)
        args = ["--xlsx", str(self.xlsx), "--track-folds", "-"]
        with patch("sys.stdin", io.StringIO(json.dumps(self.mapping))):
            self.assertEqual(self.cli(args)["A"]["fold_lineages"], [2, 3, 4, 3])
        with patch("sys.stdin", io.StringIO("private-invalid-map")):
            self.assertIn("JSON", self.cli(args, 1)["blockers"][0])
        self.assertEqual(list(self.root.iterdir()), [self.xlsx])

    def test_reject_cross_fold_lineage_and_wrong_group_counts(self):
        self.mapping[self.overview[1]["N"]] = 1
        self.write_a()
        with self.assertRaisesRegex(manifests.ManifestError, "跨折"):
            manifests.build_a(self.xlsx, self.folds)
        self.mapping[self.overview[1]["N"]] = 0
        self.overview[1]["F"] = "private-new-line"
        self.write_a()
        with self.assertRaisesRegex(manifests.ManifestError, "谱系数"):
            manifests.build_a(self.xlsx, self.folds)
        self.overview[1]["F"] = self.overview[-1]["F"]
        self.mapping[self.overview[1]["N"]] = 3
        self.write_a()
        with self.assertRaisesRegex(manifests.ManifestError, "孔数"):
            manifests.build_a(self.xlsx, self.folds)

    def test_reject_original_five_folds_incomplete_or_ambiguous_maps(self):
        self.write_a()
        key = self.overview[1]["N"]
        for mapping in ({**self.mapping, key: 4}, {**self.mapping, key: False},
                        {**self.mapping, "888888": 0},
                        {k: v for k, v in self.mapping.items() if k != key}):
            with self.subTest(mapping_size=len(mapping)):
                self.folds.write_text(json.dumps(mapping), encoding="utf-8")
                self.assertTrue(self.cli(self.args, 1)["blockers"])
        self.folds.write_text('{"0":0,"0":1}', encoding="utf-8")
        self.assertIn("重复", self.cli(self.args, 1)["blockers"][0])

    def test_missing_is_not_negative(self):
        seq = self.overview[1]["B"]
        self.assertEqual(self.overview[1]["H"], 0)
        for row in self.index[1:]:
            if row["B"] == seq and row["F"] >= 10:
                row["G"] = None
        self.write_a()
        self.assertIn("未知", self.cli(self.args, 1)["blockers"][0])
        self.index = [r for r in self.index if r["B"] != seq or r["F"] > 3]
        self.overview[1]["T"] = "[0,0,0,0]"
        self.write_a()
        self.assertIn("无图", self.cli(self.args, 1)["blockers"][0])

    def test_reject_disagreement_bad_headers_and_malformed_rows(self):
        for row, col, bad, reason in (
            (self.overview[0], "F", "private-header", "表头"),
            (self.overview[1], "B", self.overview[2]["B"], "重复"),
            (self.overview[1], "T", "[0,0,1,1]", "不符"),
            (self.overview[1], "T", "[true,0,1,1]", "0/1"),
            (self.overview[1], "H", 1, "曾跳不符"),
            (self.index[1], "B", "private-orphan", "未在总览"),
            (self.index[1], "C", 2, "重复"),
            (self.index[1], "D", None, "拍摄时间"),
            (self.index[1], "F", 0.5, "候选分化天数"),
            (self.index[-1], "G", 2, "明确为"),
        ):
            with self.subTest(reason=reason):
                saved, row[col] = row[col], bad
                self.write_a()
                self.assertIn(reason, self.cli(self.args, 1)["blockers"][0])
                row[col] = saved

    def test_msc_missing_batch_not_a_group_and_no_predictions(self):
        self.msc.write_text(MSC_HEADER + "0.25,1,4,private-spot,private-batch\n"
                            "0,0,2,private-spot,\n1,2,2,private-second, \n", encoding="utf-8-sig")
        summary = self.cli(["--msc", str(self.msc)])
        self.assertEqual(summary, {"B": {"observations": 3, "spots": 2, "batches": 1,
                                         "missing_batch": 2, "positive_nuclei": 3,
                                         "nucleus_count": 8, "pooled_positive_percent": 37.5}})
        self.write_a()
        self.assertEqual(self.cli(self.args + ["--msc", str(self.msc)])["B"], summary["B"])

    def test_msc_rejects_bad_denominators_percent_scale_and_mismatches(self):
        for values in ("0,0,0", "1,2,1", "0.7,1,2", "50,1,2", "NaN,1,2", "private-value,1,2"):
            with self.subTest(values=values):
                self.msc.write_text(MSC_HEADER + values + ",private-spot,\n", encoding="utf-8")
                self.assertEqual(self.cli(["--msc", str(self.msc)], 1)["status"], "blocked")

    def test_cli_redacts_damaged_workbook_errors(self):
        self.write_a()
        for error in (EOFError, zlib.error):
            with self.subTest(error=error), patch.object(ZipFile, "read", side_effect=error("private-path")):
                self.assertEqual(self.cli(self.args, 1), {
                    "status": "blocked", "blockers": ["无法读取本机清单或四折映射，请检查文件、编码及格式"],
                })

    def test_cli_redacts_io_and_argument_errors(self):
        self.assertTrue(self.cli(self.args, 1)["blockers"])
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
            manifests.main(["--unknown", "private-path"])
        self.assertEqual(error.exception.code, 2)
        self.assertNotIn("private-path", stderr.getvalue())
