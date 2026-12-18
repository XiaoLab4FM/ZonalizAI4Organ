"""Offline grouped image experiment, separate from the evidence admission pipeline."""

import argparse
import hashlib
import sys
from collections import Counter
from pathlib import Path
from statistics import fmean

from . import demo_report, imaging, pixels, rules, synthetic
from .catalog import load_catalog
from .image_inputs import InputError, check, export_example, load_manifest, local_rows


BASELINES = {"A": "mask_image_lr", "B": "dapi_actin_ridge"}
METRICS = {"A": "balanced_accuracy", "B": "mae_percentage_points"}


def _measure(task, rows, catalog, *, generated, selection):
    """Only pass visible pixels to the extractor. Carry labels separately to the OOF fit."""
    definitions = {rule["feature"]: rule for rule in catalog["rules"][task].values()}
    channels = ("brightfield",) if task == "A" else ("DAPI", "Actin")
    audit = {c: {"rule": definitions.get(c, {}).get("id"), "claim": definitions.get(c, {}).get("claim_id"),
                 "images": 0, "measured": 0, "usable_rows": 0, "rejections": Counter()} for c in channels}
    samples, candidates, groups, folds = [], {}, {}, {}
    digest = hashlib.sha256()

    def plane(channel, image, day=None):
        spec = definitions.get(channel)
        counts = audit[channel]
        counts["images"] += 1
        result = pixels.extract(task, channel, image, day=day)
        digest.update(f"{channel}:{day}:{len(image)}:{len(image[0])}:".encode())
        for line in image:
            digest.update(bytes(line))
        item = result["measurement"]
        if item is not None:
            counts["measured"] += 1
        # A manifest cannot establish physical scale or authorize unreviewed rules,
        # even if somebody sets synthetic=true in that file.
        if not generated or spec is None:
            return result["vector"], None
        candidate = rules.evaluate({**spec, "scale_id": pixels.SCALE_IDS[task]},
                                   {"id": sample_id, "task": task, "scope": rules.SCOPES[task],
                                    "features": {channel: item}})
        if candidate["status"] != "computed":
            counts["rejections"][candidate["reason"]] += 1
        return result["vector"], candidate["value"]

    group_key = "lineage" if task == "A" else "batch"
    for index, row in enumerate(rows, 1):
        # Ordinals refer to manifest order. Neither identifiers nor filenames leave the adapter.
        sample_id = f"{task}{index:04}"
        group = groups.setdefault(row[group_key], f"g{len(groups) + 1:03}")
        check(folds.setdefault(group, row["fold"]) == row["fold"], "分组跨折。")
        sample = {"id": sample_id, group_key: group, "fold": row["fold"], "label": row["label"]}
        values = {}
        if task == "A":
            vectors, contrasts = [], []
            for day, images in enumerate(row["brightfield"]):
                if images is None:
                    vectors.append(None)
                    continue
                # A generated day has one image; the local adapter normalizes days to lists.
                pairs = [plane("brightfield", image, day) for image in ([images] if generated else images)]
                vectors.append([fmean(column) for column in zip(*(vector for vector, _ in pairs))])
                valid = [value for _, value in pairs if value is not None]
                if valid:
                    contrasts.append(fmean(valid))
            sample.update(daily_vectors=vectors, mask=[int(v is not None) for v in vectors])
            values["brightfield"] = fmean(contrasts) if contrasts else None
        else:
            sample["spot"] = row["spot"]  # checked for fold isolation, never exported
            for channel in ("DAPI", "Actin"):
                sample[channel.lower()], values[channel] = plane(channel, row[channel])
        candidates[sample_id] = {}
        for channel, value in values.items():
            if value is not None:
                audit[channel]["usable_rows"] += 1
            if generated and channel in definitions and (selection == "all" or channel != "DAPI"):
                candidates[sample_id][channel] = value
        samples.append(sample)
    for counts in audit.values():
        if not generated or not counts["rule"]:
            counts.update(usable_rows=None, rejections=None)
    return samples, folds, candidates, audit, digest.hexdigest()


def _compare(task, metrics):
    metric = METRICS[task]
    baseline = metrics[BASELINES[task]]
    if "with_rules" not in metrics:
        return None
    added = metrics["with_rules"]

    def gain(before, after):
        if before[metric] is None or after[metric] is None:
            return None
        return (after[metric] - before[metric]) * (1 if task == "A" else -1)

    return {"metric": metric, "baseline": BASELINES[task],
            "gain": gain(baseline["overall"], added["overall"]),
            "fold_gain": {i: gain(score, added["folds"][i]) for i, score in baseline["folds"].items()}}


def _task(task, rows, catalog, generated, simulated, selection):
    samples, folds, candidates, audit, digest = _measure(
        task, rows, catalog, generated=generated, selection=selection)
    data = {"task": task, "synthetic": simulated, "fixed_folds": folds, "samples": samples}
    if task == "A":
        data["encoder"] = {"name": "gray-mean-std", "version": "v1", "frozen": True}
    else:
        data["group_by"] = "batch"
    bound = candidates if generated and any(candidates.values()) else None
    result = imaging.run(data, explore=True, demo_rules=bound)
    check(result["status"] != "blocked",
          "无法完成折外评估，请核对既定四折和训练折类别。" if task == "A" else "批次划分无效，无法验收。")
    result.update(images_sha256=digest, n=len(samples), groups=len(folds), measurements=audit,
                  comparison=_compare(task, result["metrics"]))
    # Record what reached the fit, not just the requested flag. Missing columns
    # can be excluded in some training folds even for a selected operator.
    fitted = result["protocol"].get("rule_train_means", {})
    included = {}
    for channel, detail in audit.items():
        used = [i for i, means in fitted.items() if channel in means]
        if not generated:
            usage = "audit_only"
        elif not detail["rule"]:
            usage = "no_definition"
        elif channel not in candidates[samples[0]["id"]]:
            usage = "not_selected"
        elif not used:
            usage = "unavailable"
        else:
            usage = "included"
            included[channel] = detail["rule"]
        detail.update(usage=usage, included_folds=used)
    result["protocol"]["included_rules"] = included
    if generated:
        for record in result["oof"]:
            record["candidate_values"] = candidates[record["id"]]
    return result


def experiment(*, seed=42, selection="all", manifest=None, export=None, catalog=None):
    generated = manifest is None
    if catalog is None:
        catalog = load_catalog()
    elif not generated:
        raise ValueError("文献编译规则只供内存合成对照")
    if generated:
        inputs = synthetic.demo(seed)
        if export:
            export_example(inputs, export)
    else:
        inputs = load_manifest(manifest)
    simulated = generated or inputs["synthetic"]
    report = {
        "schema": "paper2kb.demo.v1", "mode": "generated" if generated else "local",
        "synthetic": simulated, "decision": {"action": "hold", "knowledge_evidence": "insufficient"},
        "config": {"seed": seed if generated else None, "rules": selection if generated else "disabled",
                   "catalog_sha256": catalog["catalog_sha256"], "catalog_version": catalog["catalog_version"],
                   "scale_ids": pixels.SCALE_IDS if generated else None,
                   "vector": ["mean_u8", "std_u8"], "aggregation_A": "image_mean_then_visible_day_mean",
                   "rules_reviewed": catalog["review_status"] == "approved", "external_validation": False,
                   "python": sys.version.split()[0],
                   "code_sha256": {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                                   for name in ("demo.py", "pixels.py", "synthetic.py", "image_inputs.py",
                                                "imaging.py", "predictions.py", "rules.py", "catalog.py")}},
        "catalog": catalog,
        "tasks": {},
    }
    for task in ("A", "B"):
        if task not in inputs:
            continue
        rows = inputs[task] if generated else local_rows(task, inputs[task], manifest.parent, synthetic=simulated)
        try:
            report["tasks"][task] = _task(task, rows, catalog, generated, simulated, selection)
        except (InputError, OSError, ValueError, RuntimeError, SyntaxError) as exc:
            if generated:
                raise
            reason = str(exc) if isinstance(exc, InputError) else "无法读取图像，请核对路径、灰度格式及 Pillow。"
            report["tasks"][task] = {"status": "blocked", "blockers": [reason]}
    return report, inputs if generated else None


def _destination(directory):
    if directory is not None:
        directory.mkdir(mode=0o700, parents=True)
        return directory
    number = 1
    while True:
        path = Path("outputs") / ("demo" if number == 1 else f"demo-{number}")
        try:
            path.mkdir(mode=0o700, parents=True)
            return path
        except FileExistsError:
            number += 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线 CPU 影像对照；默认只生成合成数据。", allow_abbrev=False)
    parser.add_argument("--seed", type=int, help="合成随机种子，默认 42")
    parser.add_argument("--rules", choices=("all", "texture"), help="合成对照：全部候选或仅纹理")
    parser.add_argument("--out", type=Path, help="新的报告目录，不覆盖已有目录")
    parser.add_argument("--export-example", type=Path, help="把合成输入另存为 PGM 和清单，须用新目录")
    parser.add_argument("--manifest", type=Path, help="本地开发集清单，须配合 --allow-local 和 --out")
    parser.add_argument("--allow-local", action="store_true", help="确认已获准读取清单及对应影像")
    args = parser.parse_args(argv)
    if bool(args.manifest) != args.allow_local or (args.manifest and
            (not args.out or args.export_example or args.seed is not None or args.rules)):
        parser.error("本地模式只接受 --manifest、--allow-local 和 --out，三者缺一不可。")
    try:
        if args.manifest:
            check(not args.out.resolve().is_relative_to(args.manifest.resolve().parent),
                  "报告目录必须在清单目录之外。")
        if args.out:
            check(not args.out.exists(), "请指定全新的报告目录，不覆盖已有文件。")
        report, images = experiment(seed=42 if args.seed is None else args.seed,
                                    selection=args.rules or "all", manifest=args.manifest,
                                    export=args.export_example)
        destination = _destination(args.out)
        demo_report.write(report, images, destination)
    except InputError as error:
        print(error, file=sys.stderr)
        return 2
    except FileExistsError:
        print("输出或示例目录已存在，请指定新目录。", file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError):
        print("无法读写。请核对清单格式、目录权限和可用空间。", file=sys.stderr)
        return 2
    print(demo_report.summary(report))
    print("报告：", "指定目录内的 report.html" if args.manifest else destination / "report.html")
    return int(any(task["status"] == "blocked" for task in report["tasks"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
