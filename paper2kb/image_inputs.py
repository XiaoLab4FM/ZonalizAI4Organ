"""Opt-in, local-only development images. No discovery, URLs or inferred folds."""

import json
import re
from pathlib import Path

from . import pixels
from .__main__ import _unique_object


SCHEMA = "paper2kb.images.v1"
COMMON = {"id", "fold"}
FIELDS = {
    "A": COMMON | {"lineage", "label", "brightfield"},
    "B": COMMON | {"spot", "batch", "donor", "fraction_detectable_snr3", "DAPI", "Actin"},
}


class InputError(ValueError):
    """Only constant, non-identifying messages may cross the CLI boundary."""


def check(valid, message):
    if not valid:
        raise InputError(message)


def load_manifest(path):
    payload = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    check(isinstance(payload, dict) and payload.get("schema") == SCHEMA
          and type(payload.get("synthetic")) is bool
          and set(payload) <= {"schema", "synthetic", "A", "B"}
          and set(payload) & {"A", "B"}, "清单须声明 paper2kb.images.v1、synthetic 和至少一项任务。")
    return payload


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def local_rows(task, rows, root, *, synthetic=False):
    """Validate the entire task before opening its first image; stream one row at a time."""
    check(isinstance(rows, list) and rows, "任务必须包含非空行列表。")
    ids, folds, files = set(), {}, set()
    root = root.resolve(strict=True)
    for row in rows:
        check(isinstance(row, dict) and set(row) == FIELDS[task], "任务缺少必填列或含未授权字段。")
        check(_text(row["id"]) and row["id"] not in ids, "样本编号缺失或重复。")
        ids.add(row["id"])
        groups = ("lineage",) if task == "A" else ("spot", "batch", "donor")
        unknown = {"?", "null", "unknown", "na", "nan", "n/a", "未知"}
        check(all(_text(row[k]) and row[k].casefold() not in unknown for k in groups)
              and type(row["fold"]) is int and row["fold"] >= 0,
              "谱系或折号缺失。" if task == "A" else "批次、供者、spot 或折号缺失，无法验收。")
        for key in groups:
            check(folds.setdefault((key, row[key]), row["fold"]) == row["fold"], "同一独立组跨折。")
        if task == "A":
            days = row["brightfield"]
            check(type(row["label"]) is int and row["label"] in (0, 1), "A 标签须为整数 0 或 1。")
            check(isinstance(days, list) and len(days) == 4 and any(days), "须有四个日位且至少一天有图。")
        else:
            fraction = row["fraction_detectable_snr3"]
            check(type(fraction) in (int, float) and 0 <= fraction <= 1, "B 标签须为 0 至 1 的比例。")
    indices = set(folds.values())
    check(len(indices) >= 2 and indices == set(range(len(indices))), "至少需要两个从 0 起连续编号的独立折。")

    def read(name):
        check(_text(name) and not re.search(r"[\\:\x00-\x1f]", name) and not Path(name).is_absolute()
              and ".." not in Path(name).parts, "图像须使用清单目录下的相对路径。")
        path = (root / name).resolve(strict=True)
        check(path.is_relative_to(root) and path.is_file(), "图像不在清单目录内或不是普通文件。")
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        check(identity not in files, "同一张图不能重复用于不同记录或通道。")
        files.add(identity)
        return pixels.read_image(path, synthetic=synthetic)

    for row in rows:
        if task == "A":
            days = []
            for item in row["brightfield"]:
                if item is None:
                    days.append(None)
                else:
                    names = item if isinstance(item, list) else [item]
                    check(names, "缺图日须填 null，不能填空列表。")
                    days.append([read(name) for name in names])
            yield dict(row, brightfield=days)
        else:
            dapi, actin = read(row["DAPI"]), read(row["Actin"])
            check((len(dapi), len(dapi[0])) == (len(actin), len(actin[0])), "同一视野的通道尺寸不一致。")
            yield dict(row, DAPI=dapi, Actin=actin, label=100 * row["fraction_detectable_snr3"])


def export_example(data, directory):
    """Materialize the generated fixture in the same portable format as local input."""
    directory.mkdir(mode=0o700, parents=True)
    manifest = {"schema": SCHEMA, "synthetic": True, "A": [], "B": []}

    def save(name, image):
        with (directory / name).open("xb") as stream:
            stream.write(f"P5\n{len(image[0])} {len(image)}\n255\n".encode("ascii"))
            stream.writelines(bytes(row) for row in image)
        return name

    for i, row in enumerate(data["A"]):
        paths = [None if image is None else save(f"a{i}_d{day}.pgm", image)
                 for day, image in enumerate(row["brightfield"])]
        manifest["A"].append({k: row[k] for k in ("id", "lineage", "fold", "label")} |
                             {"brightfield": paths})
    for i, row in enumerate(data["B"]):
        manifest["B"].append({
            "id": row["id"], "spot": row["spot"], "batch": row["batch"], "fold": row["fold"],
            "donor": row.get("donor", f"synthetic-{row['batch']}"),
            "fraction_detectable_snr3": row["label"] / 100,
            "DAPI": save(f"b{i}_dapi.pgm", row["DAPI"]), "Actin": save(f"b{i}_actin.pgm", row["Actin"]),
        })
    with (directory / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, indent=2, allow_nan=False)
