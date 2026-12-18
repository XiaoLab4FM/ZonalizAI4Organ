"""Opt-in, local-only development images. No discovery, URLs or inferred folds."""

import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from . import imaging, pixels, prepare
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


def _guard_name(name, task, channel, day):
    text = unicodedata.normalize("NFKC", name).casefold()
    compact = "".join(c for c in text if c.isalnum())
    forbidden = ("ki67", "channel3", "snr", "positivenuclei", "nucleuscount",
                 "fractiondetectable", "beat", "label", "target", "跳动", "标签", "阳性", "阴性")
    check(not any(term in compact for term in forbidden)
          and not re.search(r"(?<!bat)ch(?:annel)?[-_ ]*0*3(?!\d)|ki[-_ ]*0*67|positive|negative|"
                            r"(?<![a-z])(?:pos|neg|class|outcome|y[01])(?![a-z])", text),
          "路径包含禁用通道、跳动或标签信息。")
    if task == "A":
        days = re.findall(r"(?:day|(?<![a-z])d)[_\- ]*([0-9]+)", text)
        days.extend(re.findall(r"[a-z]D[_\- ]*([0-9]+)", name))
        check(all(int(d) == day and int(d) < 4 for d in days)
              and not re.search(r"dapi|actin|fluorescen|(?<!bat)ch[_-]?[12]|荧光", text),
              "A 路径含晚期影像、错误日位或非明场通道。")
    else:
        wrong = (r"actin|(?<!bat)ch(?:annel)?[_\- ]*0*2(?!\d)" if channel == "DAPI"
                 else r"dapi|(?<!bat)ch(?:annel)?[_\- ]*0*1(?!\d)")
        check(not re.search(wrong, text), "B 通道标识与输入列不一致。")


def resolve_rows(task, rows, root, *, mounted=False, seen=None):
    """Validate all metadata, including resolved paths, before decoding any pixels."""
    check(isinstance(rows, list) and rows, "任务必须包含非空行列表。")
    ids, folds, files = set(), {}, seen if seen is not None else set()
    root = root.resolve(strict=True)
    restricted = mounted and task == "B"
    for row in rows:
        check(isinstance(row, dict) and set(row) == FIELDS[task], "任务缺少必填列或含未授权字段。")
        check(_text(row["id"]) and row["id"] not in ids, "样本编号缺失或重复。")
        ids.add(row["id"])
        if restricted:
            for key in ("batch", "donor"):
                check(row[key] is None or isinstance(row[key], str), "分组须为文本或 null。")
                row[key] = prepare._group(row[key])
            check(row["fold"] is None or (type(row["fold"]) is int and row["fold"] >= 0),
                  "B 折号须为非负整数或 null。")
            check(_text(row["spot"]) and prepare._group(row["spot"]), "缺失 spot。")
    if restricted:
        known = sorted({r["batch"] for r in rows if r["batch"] and r["donor"]})
        if all(r["fold"] is None for r in rows):
            assignment = {batch: i for i, batch in enumerate(known)}
            for row in rows:
                row["fold"] = assignment.get(row["batch"])
    for row in rows:
        groups = ("lineage",) if task == "A" else ("spot", "batch", "donor")
        unknown = {"?", "null", "unknown", "na", "nan", "n/a", "未知"}
        check(restricted or (all(_text(row[k]) and row[k].casefold() not in unknown for k in groups)
              and type(row["fold"]) is int and row["fold"] >= 0),
              "谱系或折号缺失。" if task == "A" else "批次、供者、spot 或折号缺失，无法验收。")
        for key in groups:
            if restricted and None in (row["batch"], row["donor"], row["fold"]):
                continue
            check(folds.setdefault((key, row[key]), row["fold"]) == row["fold"], "同一独立组跨折。")
        if task == "A":
            days = row["brightfield"]
            check(type(row["label"]) is int and row["label"] in (0, 1), "A 标签须为整数 0 或 1。")
            check(isinstance(days, list) and len(days) == 4 and any(days), "须有四个日位且至少一天有图。")
        else:
            fraction = row["fraction_detectable_snr3"]
            check(type(fraction) in (int, float) and 0 <= fraction <= 1, "B 标签须为 0 至 1 的比例。")
    indices = set(folds.values())
    if restricted and len(indices) > 1:
        # Missing metadata can remove an entire supplied fold. Preserve all
        # assignments; remap the surviving fold numbers, never the groups.
        dense = {fold: i for i, fold in enumerate(sorted(indices))}
        for row in rows:
            row["fold"] = dense.get(row["fold"])
    if not restricted:
        check(len(indices) >= 2 and indices == set(range(len(indices))), "至少需要两个从 0 起连续编号的独立折。")
    if mounted and task == "A":
        check(Counter(folds.values()) == dict(enumerate(imaging.LINEAGES_PER_FOLD))
              and Counter(r["fold"] for r in rows) == dict(enumerate(imaging.WELLS_PER_FOLD)),
              "A 必须沿用既定谱系四折和孔数。")

    def resolve(name, channel, day=None):
        check(_text(name) and not re.search(r"[\\:\x00-\x1f]", name) and not Path(name).is_absolute()
              and ".." not in Path(name).parts, "图像须使用清单目录下的相对路径。")
        _guard_name(name, task, channel, day)
        path = (root / name).resolve(strict=True)
        check(path.is_relative_to(root) and path.is_file(), "图像不在清单目录内或不是普通文件。")
        _guard_name(path.relative_to(root).as_posix(), task, channel, day)
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        check(identity not in files, "同一张图不能重复用于不同记录或通道。")
        files.add(identity)
        return path

    resolved = []
    for row in rows:
        if task == "A":
            days = []
            for item in row["brightfield"]:
                if item is None:
                    days.append(None)
                else:
                    names = item if isinstance(item, list) else [item]
                    check(names, "缺图日须填 null，不能填空列表。")
                    days.append([resolve(name, "brightfield", len(days)) for name in names])
            resolved.append(dict(row, brightfield=days))
        else:
            resolved.append(dict(row, DAPI=resolve(row["DAPI"], "DAPI"), Actin=resolve(row["Actin"], "Actin")))
    return resolved


def decode_rows(task, rows, *, synthetic=False, scale_id=None):
    def read(path):
        return pixels.read_image(path, synthetic=synthetic, scale_id=scale_id,
                                 isotropic_pixels=scale_id is not None)

    for row in rows:
        if task == "A":
            yield dict(row, brightfield=[None if day is None else [read(p) for p in day]
                                         for day in row["brightfield"]])
        else:
            dapi, actin = read(row["DAPI"]), read(row["Actin"])
            check((len(dapi), len(dapi[0])) == (len(actin), len(actin[0])), "同一视野的通道尺寸不一致。")
            yield dict(row, DAPI=dapi, Actin=actin, label=100 * row["fraction_detectable_snr3"])


def local_rows(task, rows, root, *, synthetic=False):
    yield from decode_rows(task, resolve_rows(task, rows, root), synthetic=synthetic)


def mount(task, manifest, root, *, seen):
    if manifest.suffix.lower() == ".csv":
        rows = prepare.read_csv(task, manifest, root)
        synthetic = False
    else:
        payload = load_manifest(manifest)
        check(task in payload, "清单缺少对应任务。")
        rows, synthetic = payload[task], payload["synthetic"]
    return resolve_rows(task, rows, root, mounted=True, seen=seen), synthetic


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
