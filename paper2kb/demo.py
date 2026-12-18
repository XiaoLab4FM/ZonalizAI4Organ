"""Offline grouped image experiment, separate from the evidence admission pipeline."""

import argparse
import hashlib
import sys
from collections import Counter
from pathlib import Path
from statistics import fmean

from . import ablations, demo_report, imaging, pixels, rules, synthetic
from .catalog import load_catalog
from .image_inputs import InputError, check, decode_rows, export_example, load_manifest, local_rows


BASELINES = {"A": "mask_image_lr", "B": "dapi_actin_ridge"}
METRICS = {"A": "balanced_accuracy", "B": "mae_percentage_points"}


def _measure(task, rows, catalog, *, generated, selection, scale_id=None, fit_rules=False):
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
        generic = ablations.gradient(image) if fit_rules else None
        if not scale_id or spec is None:
            return result["vector"], None, generic
        candidate = rules.evaluate({**spec, "scale_id": scale_id},
                                   {"id": sample_id, "task": task, "scope": rules.SCOPES[task],
                                    "features": {channel: item}})
        if candidate["status"] != "computed":
            counts["rejections"][candidate["reason"]] += 1
        return result["vector"], candidate["value"], generic

    group_key = "lineage" if task == "A" else "batch"
    for index, row in enumerate(rows, 1):
        # Ordinals refer to manifest order. Neither identifiers nor filenames leave the adapter.
        sample_id = f"{task}{index:04}"
        group = None
        if row[group_key] is not None and row["fold"] is not None and row.get("donor", True) is not None:
            group = groups.setdefault(row[group_key], f"g{len(groups) + 1:03}")
            check(folds.setdefault(group, row["fold"]) == row["fold"], "分组跨折。")
        sample = {"id": sample_id, group_key: group, "fold": row["fold"], "label": row["label"]}
        sample["generic"] = {}
        values = {}
        if task == "A":
            vectors, contrasts, gradients = [], [], []
            for day, images in enumerate(row["brightfield"]):
                if images is None:
                    vectors.append(None)
                    continue
                # A generated day has one image; the local adapter normalizes days to lists.
                pairs = [plane("brightfield", image, day) for image in ([images] if generated else images)]
                vectors.append([fmean(column) for column in zip(*(v for v, _, _ in pairs))])
                valid = [value for _, value, _ in pairs if value is not None]
                if fit_rules:
                    gradients.append(fmean(g for _, _, g in pairs))
                if valid:
                    contrasts.append(fmean(valid))
            sample.update(daily_vectors=vectors, mask=[int(v is not None) for v in vectors])
            if gradients:
                sample["generic"]["brightfield"] = fmean(gradients)
            values["brightfield"] = fmean(contrasts) if contrasts else None
        else:
            sample["spot"] = row["spot"]  # checked for fold isolation, never exported
            for channel in ("DAPI", "Actin"):
                sample[channel.lower()], values[channel], sample["generic"][channel] = plane(channel, row[channel])
        candidates[sample_id] = {}
        for channel, value in values.items():
            if value is not None:
                audit[channel]["usable_rows"] += 1
            if fit_rules and channel in definitions and (selection == "all" or channel != "DAPI"):
                candidates[sample_id][channel] = value
        samples.append(sample)
    for counts in audit.values():
        if not scale_id or not counts["rule"]:
            counts.update(usable_rows=None, rejections=None)
        n = counts["usable_rows"]
        counts["coverage"] = {"computable": n, "total": len(samples),
                              "fraction": n / len(samples) if n is not None else None,
                              "reason": ("no_definition" if not counts["rule"] else
                                         "missing_scale" if not scale_id else None)}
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


def _task(task, rows, catalog, generated, simulated, selection, *, controls=None, scale_id=None):
    if generated:
        scale_id = pixels.SCALE_IDS[task]
    fit_rules = generated or (bool(scale_id) and controls is not None and
                              controls.mode in ("approved", "exploratory_unreviewed"))
    samples, folds, candidates, audit, digest = _measure(
        task, rows, catalog, generated=generated, selection=selection, scale_id=scale_id, fit_rules=fit_rules)
    grouping = None
    if task == "B" and controls is not None:
        eligible = [s for s in samples if s["batch"] is not None]
        grouping = {"total": len(samples), "eligible": len(eligible), "known_groups": len(folds),
                    "excluded_unknown": len(samples) - len(eligible), "cross_batch": "estimable"}
        if len(set(folds.values())) < 2:
            grouping.update(cross_batch="not_estimable", eligible=0)
            for detail in audit.values():
                detail.update(usage="audit_only", included_folds=[])
            return {"task": task, "status": "restricted", "grouping": grouping, "measurements": audit,
                    "n": len(samples), "oof": [], "metrics": {}, "comparison": None,
                    "blockers": ["独立批次或有效分组不足，跨批次评估不可估。仅核对测量覆盖。"]}
        samples = eligible
        if grouping["excluded_unknown"]:
            grouping["cross_batch"] = "restricted_known_only"
    data = {"task": task, "synthetic": simulated, "fixed_folds": folds, "samples": samples}
    if task == "A":
        data["encoder"] = {"name": "gray-mean-std", "version": "v1", "frozen": True}
    else:
        data["group_by"] = "batch"
    available = {key for s in samples for key, value in candidates[s["id"]].items() if value is not None}
    bound = {s["id"]: {k: v for k, v in candidates[s["id"]].items() if k in available}
             for s in samples} if available else None
    result = imaging.run(data, explore=True, demo_rules=bound, controls=controls)
    check(result["status"] != "blocked",
          "无法完成折外评估，请核对既定四折和训练折类别。" if task == "A" else "批次划分无效，无法验收。")
    result.update(images_sha256=digest, n=len(samples), groups=len(folds), measurements=audit,
                  comparison=_compare(task, result["metrics"]))
    if grouping:
        result["grouping"] = grouping
    if controls is not None:
        ablations.audit(result, controls.seed)
    # Record what reached the fit, not just the requested flag. Missing columns
    # can be excluded in some training folds even for a selected operator.
    fitted = result["protocol"].get("rule_train_means", {})
    included = {}
    for channel, detail in audit.items():
        used = [i for i, means in fitted.items() if channel in means]
        if not fit_rules:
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


def experiment(*, seed=42, selection="all", manifest=None, export=None, catalog=None,
               mounts=None, allow_candidate_eval=False, controlled=False):
    generated = manifest is None and not mounts
    if catalog is None:
        catalog = load_catalog()
    elif manifest is not None:
        raise ValueError("旧文件入口不接收动态规则包")
    if generated:
        inputs = synthetic.demo(seed)
        if export:
            export_example(inputs, export)
    elif mounts:
        inputs = mounts
    else:
        inputs = load_manifest(manifest)
    simulated = (all(m["synthetic"] for m in mounts.values()) if mounts else generated or inputs["synthetic"])
    mode = ("synthetic" if generated else "approved" if mounts and catalog["review_status"] == "approved"
            else "exploratory_unreviewed" if mounts and allow_candidate_eval else "baseline_only")
    shared_ids = set(catalog["rules"]["A"]) & set(catalog["rules"]["B"])
    report = {
        "schema": "paper2kb.demo.v1", "mode": "generated" if generated else "local",
        "synthetic": simulated, "decision": {"action": "hold", "knowledge_evidence": "insufficient"},
        "evaluation_mode": mode,
        "config": {"seed": seed if generated or controlled else None, "rules": selection if generated else mode if mounts else "disabled",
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
    if controlled:
        report["config"]["code_sha256"]["ablations.py"] = hashlib.sha256(Path(ablations.__file__).read_bytes()).hexdigest()
    if mounts:
        report["config"]["scale_ids"] = catalog["mounted_scales"]
    for task in ("A", "B"):
        if task not in inputs:
            continue
        scale = mounts[task]["scale_id"] if mounts else None
        if mounts:
            rows = decode_rows(task, mounts[task]["rows"], scale_id=scale)
        else:
            rows = inputs[task] if generated else local_rows(task, inputs[task], manifest.parent, synthetic=simulated)
        shared = {spec["feature"] for i, spec in catalog["rules"][task].items() if i in shared_ids}
        controls = ablations.Controls(seed, shared, mode) if controlled else None
        try:
            report["tasks"][task] = _task(task, rows, catalog, generated, simulated, selection,
                                          controls=controls, scale_id=scale)
        except (InputError, OSError, ValueError, RuntimeError, SyntaxError) as exc:
            if mounts:
                raise InputError("挂载数据无法评估，请核对图像格式、通道配对、尺度、分组及标签。") from exc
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
