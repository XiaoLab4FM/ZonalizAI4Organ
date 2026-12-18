"""Read local manifests only. Never follow links or open image files."""

import argparse
import csv
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import imaging


OVERVIEW = "序列总览"
INDEX = "逐图索引"
OVERVIEW_HEADERS = {
    "B": "序列ID", "F": "谱系", "H": r"D10.*跳", "N": "Track", "T": "time_mask",
}
INDEX_HEADERS = {
    "B": "序列ID", "C": "序内图号", "D": "拍摄时间", "F": "分化天数", "G": "跳动",
}


class ManifestError(ValueError):
    """Messages may contain schema information, never source values or paths."""


def _check(condition, message):
    if not condition:
        raise ManifestError(message)


def _sheet_paths(book):
    # Sheet order and worksheet filenames need not correspond.
    workbook = ET.fromstring(book.read("xl/workbook.xml"))
    rels = ET.fromstring(book.read("xl/_rels/workbook.xml.rels"))
    targets = {
        rel.get("Id"): rel.get("Target", "")
        for rel in rels
        if rel.get("TargetMode", "Internal") == "Internal"
        and rel.get("Type", "").endswith("/worksheet")
    }
    paths = {}
    for sheet in workbook.findall("{*}sheets/{*}sheet"):
        name = sheet.get("name")
        if name not in (OVERVIEW, INDEX):
            continue
        rid = next((v for k, v in sheet.items() if k.endswith("}id")), None)
        target = targets.get(rid, "").removeprefix("/xl/")
        _check(name not in paths and re.fullmatch(r"worksheets/[^/\\]+\.xml", target),
               "工作表引用缺失、重复或不受支持")
        paths[name] = "xl/" + target
    _check(len(set(paths.values())) == 2, "须有序列总览和逐图索引两张工作表")
    return paths


def _text(node):
    # Plain and rich-text strings, excluding phonetic annotations.
    return "".join(t.text or "" for t in node.findall("{*}t") + node.findall("{*}r/{*}t")).strip()


def _cell(cell, strings):
    kind = cell.get("t", "n")
    _check(kind in ("n", "s", "str", "inlineStr") and cell.find("{*}f") is None,
           "清单中须使用原始数字或文本，不支持公式或错误值")
    if kind == "inlineStr":
        node = cell.find("{*}is")
        return "" if node is None else _text(node)
    value = cell.findtext("{*}v", "").strip()
    if kind == "s":
        _check(value.isdecimal() and int(value) < len(strings), "工作簿字符串索引无效")
        return strings[int(value)]
    return value


def _rows(book, path, strings, sheet, headers):
    root = ET.fromstring(book.read(path))
    found_header = False
    for row in root.findall("{*}sheetData/{*}row"):
        number = int(row.get("r", "0"))
        if number < 5:
            continue
        values = {}
        for cell in row.findall("{*}c"):
            col = cell.get("r", "").rstrip("0123456789")
            if col in headers:
                _check(col not in values, f"{sheet}含重复单元格")
                values[col] = _cell(cell, strings)
        if number == 5:
            _check(not found_header, f"{sheet}第 5 行重复")
            for col, token in headers.items():
                header = re.sub(r"\s+", "", values.get(col, ""))
                _check(re.search(token, header, re.I), f"{sheet}第 5 行 {col} 列表头不符")
            found_header = True
        elif any(values.values()):
            _check(found_header, f"{sheet}缺少第 5 行表头")
            yield {col: values.get(col, "") for col in headers}
    _check(found_header, f"{sheet}缺少第 5 行表头")


def _unique_keys(pairs):
    mapping = dict(pairs)
    _check(len(mapping) == len(pairs), "Track 映射含重复键")
    return mapping


def _read_folds(path):
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    try:
        mapping = json.loads(raw.removeprefix("\ufeff"), object_pairs_hook=_unique_keys)
    except json.JSONDecodeError:
        raise ManifestError("Track 四折映射不是有效 JSON") from None
    _check(isinstance(mapping, dict) and all(
        re.fullmatch("[0-9]+", key) and type(fold) is int and fold in range(4)
        for key, fold in mapping.items()
    ) and set(mapping.values()) == set(range(4)), "须显式提供 Track 到 0–3 四折的完整映射")
    return mapping


def _integer(value, field):
    _check(re.fullmatch(r"-?[0-9]+(?:\.0+)?", value), f"{field}须为整数")
    return int(value.partition(".")[0])


def _number(value, field):
    try:
        number = float(value)
    except ValueError:
        raise ManifestError(f"{field}缺少有效数值") from None
    _check(math.isfinite(number), f"{field}须为有限数值")
    return number


def _bit(value, field):
    _check(re.fullmatch(r"[01](?:\.0+)?", value), f"{field}须明确为 0 或 1")
    return int(value[0])


def _mask(value):
    try:
        bits = json.loads(value)
    except json.JSONDecodeError:
        raise ManifestError("总览 time_mask 不是有效 JSON") from None
    _check(isinstance(bits, list) and len(bits) == 4
           and all(type(bit) is int and bit in (0, 1) for bit in bits),
           "总览 time_mask 须为 D0–D3 四位 0/1 数组")
    return bits


def _join(overview, index, track_folds):
    # Index rows may be interleaved. An image contributes presence, not weight.
    wells, folds, tracks = {}, {}, set()
    for row in overview:
        key, lineage, track = row["B"], row["F"], row["N"]
        _check(key and lineage and track, "总览缺少序列 ID、谱系或 Track")
        _check(key not in wells, "总览序列 ID 重复")
        _check(track in track_folds, "总览有 Track 未列入映射")
        fold = track_folds[track]
        _check(folds.setdefault(lineage, fold) == fold, "同一谱系跨折")
        tracks.add(track)
        wells[key] = {"lineage": lineage, "expected_mask": _mask(row["T"]),
                      "expected_label": row["H"], "mask": [0] * 4, "labels": []}
    _check(tracks == set(track_folds), "映射含未出现在总览中的 Track")
    lineage_counts = Counter(folds.values())
    well_counts = Counter(folds[well["lineage"]] for well in wells.values())
    _check(lineage_counts == dict(enumerate(imaging.LINEAGES_PER_FOLD)),
           "各折谱系数与既定四折不符")
    _check(well_counts == dict(enumerate(imaging.WELLS_PER_FOLD)), "各折孔数与既定四折不符")

    seen = set()
    image_counts = [0] * 4
    for row in index:
        key = row["B"]
        _check(key in wells, "逐图索引有缺失或未在总览登记的序列 ID")
        image = _integer(row["C"], "序内图号")
        _check((key, image) not in seen, "同一序列内图号重复")
        seen.add((key, image))
        _number(row["D"], "拍摄时间")
        day = _integer(row["F"], "候选分化天数")
        well = wells[key]
        if 0 <= day <= 3:
            well["mask"][day] = 1
            image_counts[day] += 1
        elif day >= 10 and row["G"]:
            well["labels"].append(_bit(row["G"], "D10+ 当日跳动"))

    samples = []
    for key, well in sorted(wells.items()):
        mask = well["mask"]
        _check(any(mask), "有序列在 D0–D3 无图")
        _check(mask == well["expected_mask"], "逐图索引与总览 time_mask 不符")
        _check(well["labels"], "有序列 D10+ 跳动记录全空或缺失，标签未知")
        label = max(well["labels"])
        _check(label == _bit(well["expected_label"], "总览 D10+ 曾跳"),
               "逐图索引与总览 D10+ 曾跳不符")
        samples.append({"id": key, "lineage": well["lineage"], "mask": mask, "label": label})
    data = {"task": "A", "synthetic": False, "fixed_folds": folds, "samples": samples}
    return data, {
        "index_rows": len(seen), "day_image_counts": image_counts,
        "fold_wells": [well_counts[i] for i in range(4)],
        "fold_lineages": [lineage_counts[i] for i in range(4)],
    }


def _read_a(xlsx, track_folds):
    folds = _read_folds(track_folds)
    with ZipFile(xlsx) as book:
        paths = _sheet_paths(book)
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = [_text(s) for s in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        return _join(_rows(book, paths[OVERVIEW], strings, OVERVIEW, OVERVIEW_HEADERS),
                     _rows(book, paths[INDEX], strings, INDEX, INDEX_HEADERS), folds)


def build_a(xlsx, track_folds):
    """Build private, in-memory imaging.run input from an XLSX and a local Track→fold JSON."""
    data, _ = _read_a(xlsx, track_folds)
    return data


def summarize_a(xlsx, track_folds):
    """Keep the observation-level output from imaging.run private."""
    data, audit = _read_a(xlsx, track_folds)
    report = imaging.run(data)
    _check(report["status"] == "passed", "未能运行 A 基线，请检查四折划分及训练折标签类别")
    samples, folds = data["samples"], data["fixed_folds"]
    positive = sum(r["label"] for r in samples)
    return {
        **audit,
        "wells": len(samples), "positive": positive, "negative": len(samples) - positive,
        "lineages": len(folds),
        "complete_days": sum(all(r["mask"]) for r in samples),
        "metrics": report["metrics"], "descriptive": report["descriptive"],
    }


def check_msc(path):
    """Check local labels and group counts; this is not task B prediction."""
    fields = ("fraction_detectable_snr3", "positive_nuclei", "nucleus_count",
              "physical_spot_id", "batch")
    spots, batches = set(), set()
    observations = positives = total = missing_batch = 0
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        _check(reader.fieldnames and all(reader.fieldnames.count(k) == 1 for k in fields),
               "MSC 缺少必需列或列名重复")
        for row in reader:
            _check(None not in row and row["batch"] is not None
                   and all(row[k] and row[k].strip() for k in fields if k != "batch"),
                   "MSC 行列数有误或缺少必填值")
            positive = _integer(row["positive_nuclei"].strip(), "positive_nuclei")
            count = _integer(row["nucleus_count"].strip(), "nucleus_count")
            _check(count > 0 and 0 <= positive <= count, "MSC 核计数或分母不合法")
            fraction = _number(row["fraction_detectable_snr3"], "fraction_detectable_snr3")
            _check(0 <= fraction <= 1 and math.isclose(fraction, positive / count, abs_tol=1e-6),
                   "MSC fraction_detectable_snr3 与核计数比例不符")
            spots.add(row["physical_spot_id"].strip())
            batch = row["batch"].strip()
            if batch:
                batches.add(batch)
            else:
                missing_batch += 1
            observations += 1
            positives += positive
            total += count
    _check(observations, "MSC 清单为空")
    return {"observations": observations, "spots": len(spots), "batches": len(batches),
            "missing_batch": missing_batch, "positive_nuclei": positives, "nucleus_count": total,
            "pooled_positive_percent": 100 * (positives / total)}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally includes unrecognized arguments, potentially local paths.
        super().error("请配对提供 --xlsx 与 --track-folds，或提供 --msc；详见 --help")


def main(argv=None):
    parser = _Parser(prog="python3 -m paper2kb.manifests", allow_abbrev=False,
                     description="只读本机清单，仅输出汇总和核对错误，不读取图片。")
    parser.add_argument("--xlsx", help="iPSC-CM 工作簿（.xlsx）")
    parser.add_argument("--track-folds", help="UTF-8 JSON 文件或 -（标准输入）；"
                        "键为 Track 编号数字文本，值为 0–3 整数")
    parser.add_argument("--msc", help="可选的 MSC 清单（UTF-8 CSV），只核对计数、比例及分组")
    args = parser.parse_args(argv)
    if bool(args.xlsx) != bool(args.track_folds) or not (args.xlsx or args.msc):
        parser.error("")
    try:
        result = {}
        if args.xlsx:
            result["A"] = summarize_a(args.xlsx, args.track_folds)
        if args.msc:
            result["B"] = check_msc(args.msc)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
        return 0
    except ManifestError as error:
        message = str(error)
    except (OSError, ValueError, LookupError, ET.ParseError, BadZipFile, EOFError, zlib.error,
            RuntimeError, csv.Error):
        # I/O and parser diagnostics can contain source text or filenames.
        message = "无法读取本机清单或四折映射，请检查文件、编码及格式"
    print(json.dumps({"status": "blocked", "blockers": [message]}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
