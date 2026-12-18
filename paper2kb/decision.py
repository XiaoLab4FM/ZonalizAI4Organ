"""Paired, task-specific comparisons. Positive differences always mean improvement."""

import hashlib
import json
from collections import defaultdict
from itertools import groupby
from math import fsum, isfinite
from random import Random
from statistics import quantiles


DRAWS = 2000
# Do not trust percentile bounds if undefined AP draws could fill a whole tail.
MIN_VALID_DRAWS = DRAWS - DRAWS // 40
SEED = 1729
TASKS = ("A", "B")
PAIRS = (
    ("K", "X"), ("K", "R"), ("K", "P"), ("K", "counts"),
    ("R", "X"), ("P", "X"), ("counts", "X"),
    ("K", "S"), ("K", "S_random"), ("S_random", "S"),
)


def _number(x):
    return type(x) in (int, float) and isfinite(x)


def _ap(pairs):
    """Non-interpolated AP; tied scores enter the precision denominator together."""
    ranked = sorted(pairs, reverse=True)
    count = hits = 0
    area = 0.0
    for _, tied in groupby(ranked, key=lambda pair: pair[0]):
        previous = hits
        for _, label in tied:
            count += 1
            hits += label
        area += (hits - previous) * (hits / count)
    return area / hits if 0 < hits < count else None


def _scores(metric, rows, arms):
    if metric == "AP":
        return {arm: _ap((pred[arm], y) for _, y, pred in rows) for arm in arms}
    if metric == "MAE":
        return {
            arm: fsum(abs(pred[arm] - y) for _, y, pred in rows) / len(rows)
            for arm in arms
        }
    raise ValueError("unsupported metric")


def _bootstrap(metric, rows, pairs):
    """Resample whole independent units; all arms share each draw and all its rows."""
    groups = defaultdict(list)
    for row in rows:
        groups[row[0]].append(row)
    units = [groups[key] for key in sorted(groups)]
    arms = sorted({arm for pair in pairs for arm in pair})
    scores = _scores(metric, rows, arms)
    result = {"n_rows": len(rows), "n_units": len(units), "scores": scores,
              "valid_draws": 0, "comparisons": {}}
    if metric == "AP":
        result.update(
            positive_units=sum(any(y for _, y, _ in unit) for unit in units),
            prevalence=sum(y for _, y, _ in rows) / len(rows),
            calibration={
                arm: {
                    "mean_prediction": fsum(p[arm] for _, _, p in rows) / len(rows),
                    "brier": fsum((p[arm] - y) ** 2 for _, y, p in rows) / len(rows),
                }
                for arm in arms
            },
        )
        if None in scores.values():
            return result

    sign = 1 if metric == "AP" else -1
    rng = Random(SEED)
    draws = {pair: [] for pair in pairs}
    for _ in range(DRAWS):
        sample = [row for _ in units for row in rng.choice(units)]
        values = _scores(metric, sample, arms)
        # An AP replicate with only one class cannot measure discrimination.
        if None in values.values():
            continue
        result["valid_draws"] += 1
        for (a, b), values_ab in draws.items():
            values_ab.append(sign * (values[a] - values[b]))
    for (a, b), values in draws.items():
        if len(values) >= 2:
            cuts = quantiles(values, n=40, method="inclusive")
            result["comparisons"][f"{a}-{b}"] = {
                "gain": sign * (scores[a] - scores[b]), "ci95": [cuts[0], cuts[-1]]
            }
    return result


def _fold_map(data, dev, protocol):
    """Verify the fixed split, or reconstruct the documented grouped default."""
    groups = sorted({s["group"] for s in dev})
    if "fixed_folds" not in data:
        if (any("fold" in s for s in dev) or protocol.get("split") != "grouped_dev_oof"
                or "fixed_folds_sha256" in protocol):
            return None
        return {group: i % min(5, len(groups)) for i, group in enumerate(groups)}
    fixed = data["fixed_folds"]
    if (not isinstance(fixed, dict) or fixed.keys() != set(groups)
            or not all(type(f) is int for f in fixed.values())
            or set(fixed.values()) != set(range(len(set(fixed.values()))))):
        return None
    encoded = json.dumps(fixed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if (protocol.get("split") != "fixed_grouped_dev_oof"
            or protocol.get("fixed_folds_sha256") != hashlib.sha256(encoded.encode()).hexdigest()):
        return None
    return fixed


def _check_pairing(samples, oof, group_folds):
    """Bind every OOF score vector to the same development row and group split."""
    source = {sample["id"]: sample for sample in samples}
    if (not source or len(source) != len(samples) or len(oof) != len(source)
            or {row["id"] for row in oof} != source.keys()):
        return "development_rows_mismatch"
    if group_folds is None:
        return "unverified_fold_protocol"
    folds = set()
    for row in oof:
        sample = source[row["id"]]
        group, fold = row["group"], row.get("fold")
        if (sample["group"] != group or sample["label"] != row["y"]
                or sample["subgroups"] != row["subgroups"]):
            return "development_row_mismatch"
        if (type(fold) is not int or group_folds[group] != fold
                or sample.get("fold", fold) != fold):
            return "missing_or_changed_fold"
        folds.add(fold)
    if len(folds) < 2:
        return "insufficient_folds"
    return None


def _rows(oof, metric, pairs):
    arms = {arm for pair in pairs for arm in pair}
    rows, subgroups = [], defaultdict(list)
    for record in oof:
        group, y, scores = record["group"], record["y"], record["scores"]
        if not group or not record["id"]:
            raise ValueError("missing group or prediction id")
        if not _number(y) or not all(_number(scores[arm]) for arm in arms):
            raise ValueError("invalid label or prediction")
        if metric == "AP" and (y not in (0, 1) or any(not 0 <= scores[a] <= 1 for a in arms)):
            raise ValueError("expected binary labels and probabilities")
        row = (group, y, scores)
        rows.append(row)
        if not isinstance(record["subgroups"], list):
            raise ValueError("missing subgroup labels")
        for label in set(record["subgroups"]):
            if not isinstance(label, str) or not label:
                raise ValueError("invalid subgroup label")
            subgroups[label].append(row)
    return rows, subgroups


def _subgroup_harm(metric, groups, arm):
    """Largest observed loss against either strong baseline."""
    harms = {}
    for label, rows in groups.items():
        scores = _scores(metric, rows, (arm, "X", "R"))
        if None in scores.values() or len({row[0] for row in rows}) < 2:
            harms[label] = None
        elif metric == "AP":
            harms[label] = max(0, max(scores["X"], scores["R"]) - scores[arm])
        else:
            harms[label] = max(0, scores[arm] - min(scores["X"], scores["R"]))
    return harms


def _thresholds_valid(card, metric):
    return (
        all(_number(card.get(k)) and card[k] > 0 for k in ("delta", "max_ci_width"))
        and _number(card.get("max_subgroup_harm")) and card["max_subgroup_harm"] >= 0
        and type(card.get("min_units")) is int and card["min_units"] >= 2
        and (metric != "AP" or (type(card.get("min_events")) is int and card["min_events"] > 0))
    )


def _mask_check(card, samples, metric):
    """Check only explicitly registered binary masks, not incidental missing fields."""
    fields = card["mask_fields"]
    if (not isinstance(fields, list) or not fields or not all(isinstance(f, str) and f for f in fields)
            or len(set(fields)) != len(fields) or not set(fields) <= set(card["available_fields"])):
        return "invalid_mask_fields"
    strata = defaultdict(set)
    for sample in samples:
        mask = tuple(sample["features"].get(f) for f in fields)
        if any(bit not in (0, 1) for bit in mask):
            return "invalid_mask_values"
        strata[mask].add(sample["label"])
    if metric == "AP" and any(len(labels) == 1 for labels in strata.values()):
        return "single_class_mask_stratum"
    return None


def _classify(report, card):
    comparisons = report["comparisons"]
    baselines = [comparisons["K-X"], comparisons["K-R"]]
    delta, width = card["delta"], card["max_ci_width"]

    def wide(diff):
        low, high = diff["ci95"]
        return high - low > width

    def benefits(diff):
        return diff["gain"] >= delta and diff["ci95"][0] > 0

    if any(h > card["max_subgroup_harm"] for h in report["subgroup_harm"].values()):
        return "stop", "subgroup_harm"
    if "K-mask" in comparisons:
        mask = comparisons["K-mask"]
        if wide(mask) or not benefits(mask):
            return "insufficient", "mask_gain_not_established"
    if any(wide(diff) for diff in baselines):
        return "insufficient", "wide_interval"
    if any(diff["ci95"][1] < delta for diff in baselines):
        retrieval = comparisons["R-X"]
        if baselines[1]["ci95"][1] < delta and not wide(retrieval) and benefits(retrieval):
            return "prefer_retrieval", "manual_not_better_than_retrieval"
        return "stop", "manual_below_delta"
    if not all(benefits(diff) for diff in baselines):
        return "insufficient", "benefit_not_established"
    if wide(comparisons["K-P"]):
        return "insufficient", "wide_permutation_interval"
    if comparisons["K-P"]["gain"] <= 0:
        return "prefer_retrieval", "permutation_reproduces_gain"
    if "K_auto-X" in comparisons:
        if any(h > card["max_subgroup_harm"] for h in report["automatic_subgroup_harm"].values()):
            return "repair_extraction", "automatic_subgroup_harm"
        auto = [comparisons["K_auto-X"], comparisons["K_auto-R"]]
        if "K_auto-mask" in comparisons:
            auto.append(comparisons["K_auto-mask"])
        if any(wide(diff) for diff in auto):
            return "insufficient", "wide_automatic_interval"
        if not all(benefits(diff) for diff in auto):
            return "repair_extraction", "manual_only"
    # Loss after shared removal minus loss after matched random removal:
    # (K - S) - (K - S_random) = S_random - S, in benefit-oriented units.
    removal = [comparisons["K-S"], comparisons["S_random-S"]]
    if any(wide(diff) for diff in removal):
        return "insufficient", "wide_removal_interval"
    if not all(diff["gain"] > 0 for diff in removal):
        return "task_only", "no_specific_shared_loss"
    return "benefit", "shared_loss_exceeds_random"


def _task(card, predictions, samples, group_folds):
    metric = str(card.get("metric", "")).upper()
    report = {"metric": metric, "status": "hold", "blockers": []}
    blockers = report["blockers"]
    if card.get("metric_preregistered") is not True:
        blockers.append("primary_metric_not_preregistered")
    if card.get("conditions_confirmed") is not True:
        blockers.append("unconfirmed_conditions")
    if metric not in ("AP", "MAE") or metric != str(predictions.get("metric")).upper():
        blockers.append("missing_or_inconsistent_metric")
        return report
    if metric == "MAE":
        report["metric_unit"] = card.get("target_unit", "original_target_units")
    oof = predictions.get("oof")
    if not isinstance(oof, list) or not oof:
        blockers.append("missing_predictions")
        return report
    pairs = PAIRS
    try:
        mismatch = _check_pairing(samples, oof, group_folds)
        if mismatch:
            blockers.append(mismatch)
            return report
        automatic = any("K_auto" in item["scores"] for item in oof)
        if "mask_fields" in card:
            mask_problem = _mask_check(card, samples, metric)
            if mask_problem:
                blockers.append(mask_problem)
            # A single OOF row carries one fold for every arm. Do not import
            # standalone baseline scores computed with a different splitter.
            if any("mask" not in row["scores"] for row in oof):
                blockers.append("same_fold_mask_control_required")
            else:
                pairs += (("K", "mask"),)
                if automatic:
                    pairs += (("K_auto", "mask"),)
        report["n_folds"] = len({row["fold"] for row in oof})
        if automatic:
            pairs += (("K_auto", "K"), ("K_auto", "X"), ("K_auto", "R"))
        rows, groups = _rows(oof, metric, pairs)
        report.update(_bootstrap(metric, rows, pairs))
        report["subgroup_harm"] = _subgroup_harm(metric, groups, "K")
        if automatic:
            report["automatic_subgroup_harm"] = _subgroup_harm(metric, groups, "K_auto")
    except (KeyError, ValueError, TypeError, OverflowError):
        blockers.append("invalid_or_unpaired_predictions")
        return report

    if not _thresholds_valid(card, metric):
        blockers.append("missing_or_invalid_thresholds")
    else:
        if report["n_units"] < card["min_units"]:
            blockers.append("too_few_units")
        if metric == "AP" and report["positive_units"] < card["min_events"]:
            blockers.append("too_few_events")
    if report["n_units"] != card.get("n_units"):
        blockers.append("incomplete_unit_coverage")
    if report["valid_draws"] < MIN_VALID_DRAWS:
        blockers.append("too_many_undefined_draws")
    if not groups or None in report["subgroup_harm"].values():
        blockers.append("subgroup_harm_unknown")
    controls = predictions.get("controls") or {}
    if controls.get("permutation_valid") is not True:
        blockers.append("invalid_permutation")
    if controls.get("removal_valid") is not True:
        blockers.append("unmatched_removal")
    if predictions.get("blockers"):
        blockers.append("predictions_blocked")
    return report


def _cost(cost, cards):
    """Shared total includes adaptation; task hours are the per-update charges."""
    separate, shared = cost.get("separate_review_hours"), cost.get("shared_review_hours")
    hours = cost.get("task_review_hours")
    limits = {name: (cards.get(name) or {}).get("max_review_hours") for name in TASKS}
    if (not isinstance(hours, dict) or cost.get("verified") is not True
            or cost.get("kind") != "measured"
            or not all(_number(t) and t > 0 for t in (separate, shared))
            or not all(_number(hours.get(k)) and hours[k] > 0
                       and _number(limits[k]) and limits[k] > 0 for k in TASKS)):
        return {"blockers": ["missing_or_invalid_review_hours"]}
    blockers = [f"{k}:over_review_budget" for k in TASKS if hours[k] > limits[k]]
    if separate <= shared:
        blockers.append("no_review_savings")
    return {
        "verified": True, "kind": "measured",
        "separate_review_hours": separate, "shared_review_hours": shared,
        "task_review_hours": {k: hours[k] for k in TASKS},
        "saved_review_hours": separate - shared, "blockers": blockers,
    }


def _action(tasks, overlap, evidence, cost, blockers):
    states = {report["status"] for report in tasks.values()}
    if blockers:
        return "hold"
    if states == {"stop"}:
        return "stop"
    if not states.intersection({"task_only", "benefit"}):
        return "keep_retrieval"
    if states != {"benefit"}:
        return "keep_single_task"
    if not overlap.get("shared_ids"):
        blockers.append("missing_shared_claims")
    if not evidence.get("snapshot"):
        blockers.append("missing_frozen_snapshot")
    blockers.extend(cost["blockers"])
    return "hold" if blockers else "independent_validation"


def run(data: dict) -> dict:
    """Assess development predictions only. Never authorize expansion or spending."""
    cards = data.get("tasks") or {}
    targets = data.get("targets") or {}
    overlap = data.get("overlap") or {}
    evidence = data.get("evidence") or {}
    predictions = data.get("predictions") or {}
    stages = {"targets": targets, "overlap": overlap, "evidence": evidence,
              "predictions": predictions}
    synthetic = (
        data.get("mode") == "demo" or data.get("synthetic") is True
        or any(s.get("synthetic") is True or s.get("status") == "synthetic"
               for s in stages.values())
    )
    blockers = []
    if synthetic:
        blockers.append("synthetic_data")
    elif data.get("mode") != "real" or data.get("synthetic") is not False:
        blockers.append("real_input_not_confirmed")
    for name, stage in stages.items():
        passed = stage.get("status") == "passed"
        if name == "evidence":
            passed = stage.get("passed") is True and stage.get("status", "passed") == "passed"
        if name == "targets":
            passed = passed and stage.get("valid") is True
        if name == "predictions":
            passed = passed and stage.get("synthetic") is False
        if not passed or stage.get("blockers"):
            blockers.append(f"{name}_not_passed")

    by_task = predictions.get("tasks") or {}
    dev = [s for s in data.get("samples") or []
           if s.get("split") == "dev" and s.get("task") in TASKS and s.get("group")]
    group_folds = _fold_map(data, dev, predictions.get("protocol") or {})
    tasks = {}
    for name in TASKS:
        samples = [s for s in dev if s["task"] == name]
        tasks[name] = _task(cards.get(name) or {}, by_task.get(name) or {}, samples, group_folds)
    if not blockers:
        for name, report in tasks.items():
            if report["blockers"]:
                report["status"] = "insufficient"
                blockers.extend(f"{name}:{reason}" for reason in report["blockers"])
    if not blockers:
        for name, report in tasks.items():
            report["status"], report["reason"] = _classify(report, cards[name])
            if report["status"] in ("insufficient", "repair_extraction"):
                blockers.append(f"{name}:{report['reason']}")
    cost = _cost(evidence.get("cost") or {}, cards)
    action = _action(tasks, overlap, evidence, cost, blockers)
    return {
        "status": "synthetic" if synthetic else ("blocked" if blockers else "passed"),
        "synthetic": synthetic, "action": action, "blockers": blockers,
        "knowledge_evidence": "insufficient" if action == "hold" else "development_only",
        "tasks": tasks, "cost": cost, "validation": "development_oof_only",
        "bootstrap": {"unit": "group", "paired": True, "seed": SEED,
                      "draws": DRAWS, "min_valid_draws": MIN_VALID_DRAWS,
                      "interval": "percentile_95"},
        "expand_shared_kb": False, "joint_training": False, "hardware_upgrade": False,
        "prerequisites": {
            "expand_shared_kb": "Confirm both tasks and review savings on a frozen independent source.",
            "joint_training": "Not applicable to formal models. For foundation models only, "
                              "require independent replication and an equal-label transfer test "
                              "against task-only adaptation and K, with no harm and gain or savings.",
            "hardware_upgrade": "Profile 50 passages on one GPU first; no upgrade for a review bottleneck. "
                                "Add a card only for insufficient throughput at acceptable parallel cost. "
                                "Rent more VRAM only after smaller batches and contexts still fail "
                                "and the larger model reduces rework on the same blinded set.",
        },
    }
