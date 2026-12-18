"""Opt-in, local-only conversion to paper2kb.images.v1. Never decode images."""

import argparse
import csv
import json
import math
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET
import zlib
from collections import defaultdict
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import manifests as m
from .manifests import ManifestError, _check


class _Paths:
    """Rebase inputs relative to the private output, checking metadata only."""

    def __init__(self, root):
        self.root = root.resolve(strict=True)
        self.seen = set()

    def image(self, base, name):
        _check(name and name == name.strip() and not re.search(r"[\\:\x00-\x1f]", name)
               and not Path(name).is_absolute() and ".." not in Path(name).parts,
               "图像路径须为本地相对路径，不含上级目录")
        path = (base / name).resolve(strict=True)
        _check(path.is_relative_to(self.root), "图像超出输出清单所在目录")
        relative = path.relative_to(self.root).as_posix()
        _check(not re.search(r"[\\:\x00-\x1f]", relative) and relative == relative.strip(),
               "解析后的图像路径不合法")
        info = path.stat()
        identity = info.st_dev, info.st_ino
        _check(stat.S_ISREG(info.st_mode) and identity not in self.seen,
               "图像不是普通文件或被重复引用")
        self.seen.add(identity)
        return relative


def _wells(xlsx, track_folds, paths):
    folds = m._read_folds(track_folds)
    with ZipFile(xlsx) as book:
        sheets = m._sheet_paths(book)
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = [m._text(s) for s in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        headers = m.INDEX_HEADERS | {"S": r"^图像路径[（(]相对本表[）)]$"}
        index = list(m._rows(book, sheets[m.INDEX], strings, m.INDEX, headers))
        overview = m._rows(book, sheets[m.OVERVIEW], strings, m.OVERVIEW, m.OVERVIEW_HEADERS)
        data, _ = m._join(overview, index, folds)

    # Later rows inform the label via _join, never path lookup or selection.
    by_day = defaultdict(list)
    for row in index:
        day = m._integer(row["F"], "候选分化天数")
        _check(day >= 0, "候选分化天数不得为负")
        if day <= 3:
            order = m._number(row["D"], "拍摄时间"), m._integer(row["C"], "序内图号")
            by_day[row["B"], day].append((order, paths.image(xlsx.parent, row["S"])))

    wells = []
    for sample in data["samples"]:
        days = []
        for day in range(4):
            files = [name for _, name in sorted(by_day[sample["id"], day])]
            days.append(files[0] if len(files) == 1 else files or None)
        lineage = sample["lineage"]
        wells.append({"id": sample["id"], "lineage": lineage, "fold": data["fixed_folds"][lineage],
                      "label": sample["label"], "brightfield": days})
    return wells


def _group(text):
    value = (text or "").strip()
    return None if value.casefold() in {"", "na", "n/a", "nan", "null", "unknown", "未知", "?"} else value


def _batch_folds(path):
    if path is None:
        return {}
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    try:
        folds = json.loads(raw.removeprefix("\ufeff"), object_pairs_hook=m._unique_keys)
    except ValueError:
        raise ManifestError("批次折表不是有效的无重复键 JSON") from None
    _check(isinstance(folds, dict) and folds and all(
        _group(batch) == batch and type(fold) is int and fold >= 0
        for batch, fold in folds.items()
    ), "批次折表须为已知批次到非负整数折号的映射")
    return folds


def _fields(msc, base, batch_folds, paths, *, strict=False):
    folds = _batch_folds(batch_folds)
    required = ("field_key", "physical_spot_id", "fraction_detectable_snr3",
                "positive_nuclei", "nucleus_count", "CH1_path", "CH2_path")
    fields, seen = [], set()
    with msc.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        columns = reader.fieldnames or []
        if strict:
            _check(len(set(columns)) == len(columns)
                   and set(columns) <= set(required) | {"batch", "donor", "fold"},
                   "MSC CSV 含非白名单列，禁止 CH3、Ki-67 或其衍生输入")
        _check(all(columns.count(k) == 1 for k in required)
               and all(columns.count(k) <= 1 for k in ("batch", "donor")),
               "MSC 缺少必需列或列名重复")
        for row in reader:
            _check(None not in row and all(row[k] and row[k].strip() for k in required),
                   "MSC 缺少必填值或行列数不符")
            key, spot = row["field_key"].strip(), _group(row["physical_spot_id"])
            _check(key not in seen and spot, "MSC 视野编号重复或缺少 spot")
            seen.add(key)
            positive = m._integer(row["positive_nuclei"].strip(), "MSC 阳性核数")
            count = m._integer(row["nucleus_count"].strip(), "MSC 总核数")
            fraction = m._number(row["fraction_detectable_snr3"], "MSC 阳性比例")
            _check(count > 0 and 0 <= positive <= count and 0 <= fraction <= 1
                   and math.isclose(fraction, positive / count, abs_tol=1e-6),
                   "MSC 核计数或阳性比例不符")
            batch = _group(row.get("batch"))
            fold = folds.get(batch)
            if strict and row.get("fold"):
                fold = m._integer(row["fold"], "fold")
            fields.append({
                "id": key, "spot": spot, "batch": batch, "donor": _group(row.get("donor")),
                "fold": fold, "fraction_detectable_snr3": fraction,
                "DAPI": row["CH1_path"] if strict else paths.image(base, row["CH1_path"]),
                "Actin": row["CH2_path"] if strict else paths.image(base, row["CH2_path"]),
            })
    _check(fields, "MSC 清单为空")
    _check(set(folds) <= {r["batch"] for r in fields}, "折表含清单以外的批次")
    return fields


def read_csv(task, path, root):
    """Read only allowlisted development columns. Never derive folds from outcomes."""
    if task == "B":
        # Path validation is shared with JSON after column validation. Preserve the
        # original spelling too, so a symlink cannot hide a forbidden channel name.
        return _fields(path, root, None, None, strict=True)
    wells = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        common = {"id", "lineage", "fold", "label"}
        columns = reader.fieldnames or []
        wide = set(columns) == common | {"D0", "D1", "D2", "D3"}
        _check(len(columns) == len(set(columns)) and (wide or set(columns) == common | {"day", "brightfield"}),
               "A CSV 须按孔填写 D0–D3 或按图填写 day、brightfield，禁止晚期或额外字段")
        for row in reader:
            _check(None not in row and None not in row.values(), "A CSV 行列数不符")
            values = {"id": row["id"], "lineage": row["lineage"],
                      "fold": m._integer(row["fold"], "fold"), "label": m._bit(row["label"], "label")}
            if wide:
                _check(row["id"] not in wells, "A 重复孔")
                wells[row["id"]] = dict(values, brightfield=[row[f"D{i}"] or None for i in range(4)])
            else:
                day = m._integer(row["day"], "day")
                _check(day in range(4) and row["brightfield"], "A 只接受 D0–D3 明场")
                well = wells.setdefault(row["id"], dict(values, brightfield=[None] * 4))
                _check(all(well[k] == v for k, v in values.items()), "同一孔的谱系、折或标签不一致")
                days = well["brightfield"]
                if days[day] is None:
                    days[day] = []
                days[day].append(row["brightfield"])
    return list(wells.values())


def _field_summary(fields):
    missing = sum(any(row[k] is None for k in ("batch", "donor", "fold")) for row in fields)
    summary = {"status": "prepared", "observations": len(fields), "missing_group_or_fold": missing}
    indices = {row["fold"] for row in fields}
    groups = {}
    for row in fields:
        for key in ("spot", "batch", "donor"):
            groups.setdefault((key, row[key]), set()).add(row["fold"])
    if (missing or len(indices) < 2 or indices != set(range(len(indices)))
            or any(len(values) != 1 for values in groups.values())):
        summary["status"] = "not_estimable"
    return summary


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("请显式传入 --allow-local 和 --out，并核对 A 或 B 的输入参数；详见 --help")


def main(argv=None):
    parser = _Parser(prog="python3 -m paper2kb.prepare", allow_abbrev=False,
                     description="只读取本地清单和文件元数据，生成含私有路径与标签的实验清单。")
    parser.add_argument("--allow-local", action="store_true", required=True, help="确认获准处理本机清单")
    parser.add_argument("--out", type=Path, required=True, help="新建私有 JSON，父目录须包含所有图像")
    parser.add_argument("--xlsx", type=Path, help="A 双表工作簿，S 列相对工作簿目录")
    parser.add_argument("--track-folds", help="A 的 Track 到折号 JSON，- 表示标准输入")
    parser.add_argument("--msc", type=Path, help="B 的 UTF-8 CSV")
    parser.add_argument("--msc-root", type=Path, help="B 的 CH1_path 和 CH2_path 相对目录")
    parser.add_argument("--batch-folds", help="可选的 B 批次到折号 JSON，- 表示标准输入")
    args = parser.parse_args(argv)
    if (not (args.xlsx or args.msc) or bool(args.xlsx) != bool(args.track_folds)
            or bool(args.msc) != bool(args.msc_root) or (args.batch_folds and not args.msc)
            or args.track_folds == args.batch_folds == "-"):
        parser.error("")

    try:
        paths = _Paths(args.out.parent)
        payload = {"schema": "paper2kb.images.v1", "synthetic": False}
        summary = {"status": "prepared"}
        if args.xlsx:
            payload["A"] = _wells(args.xlsx, args.track_folds, paths)
            summary["A"] = {"wells": len(payload["A"])}
        if args.msc:
            payload["B"] = _fields(args.msc, args.msc_root, args.batch_folds, paths)
            summary["B"] = _field_summary(payload["B"])
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as target:
            target.write(raw)
        print(json.dumps(summary))
        return 0
    except ManifestError as error:
        message = str(error)
    except FileExistsError:
        message = "输出文件已存在，拒绝覆盖"
    except (OSError, ValueError, LookupError, ET.ParseError, BadZipFile, EOFError, zlib.error,
            RuntimeError, csv.Error):
        message = "请检查清单、折表、图像路径与输出权限"
    print(json.dumps({"status": "blocked", "blockers": [message]}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
