"""Matched feature controls and group-level uncertainty on fixed OOF records."""

import math
from collections import defaultdict
from random import Random
from statistics import fmean


def gradient(image):
    """Fixed, unquantized mean absolute gradient; independent of rule definitions."""
    count = 2 * len(image) * len(image[0]) - len(image) - len(image[0])
    if not count:
        return 0.0
    across = sum(abs(a - b) for row in image for a, b in zip(row, row[1:]))
    down = sum(abs(a - b) for first, second in zip(image, image[1:]) for a, b in zip(first, second))
    return (across + down) / count


def slopes(days, rng=None):
    """Least-squares slopes on actual visible day numbers, not compacted positions."""
    visible = [i for i, x in enumerate(days) if x is not None]
    vectors = [days[i] for i in visible]
    if rng is not None:
        rng.shuffle(vectors)
    mid = fmean(visible)
    denom = sum((i - mid) ** 2 for i in visible)
    return {str(j): sum((i - mid) * v for i, v in zip(visible, column)) / denom if denom else None
            for j, column in enumerate(zip(*vectors))}


def permute(rows, candidates, rng):
    """Reassign complete vectors within one side of a fold and identical availability masks."""
    strata = defaultdict(list)
    for row in rows:
        key = row["id"]
        mask = tuple(sorted(k for k, v in candidates[key].items() if v is not None))
        strata[mask].append(key)
    result = {}
    for keys in strata.values():
        order = keys.copy()
        rng.shuffle(order)
        if len(order) > 1 and not any(candidates[k] != candidates[j] for k, j in zip(keys, order)):
            order = order[1:] + order[:1]
        result.update((key, candidates[donor]) for key, donor in zip(keys, order))
    return result


class Controls:
    def __init__(self, seed, shared, mode):
        self.seed = seed
        self.shared = shared
        self.mode = mode

    def matrices(self, rows, binary, candidates):
        matrices = {}
        if binary:
            matrices["slope_lr"] = {r["id"]: slopes(r["daily_vectors"]) for r in rows}
            matrices["day_shuffle_lr"] = {
                r["id"]: slopes(r["daily_vectors"], Random(f"{self.seed}/day/{r['id']}")) for r in rows}
        if not candidates:
            return matrices
        names = set(candidates[rows[0]["id"]])
        shared = names & self.shared
        exclusive = names - shared
        matrices["generic_matched"] = {
            r["id"]: {k: None if v is None else r["generic"][k] for k, v in candidates[r["id"]].items()}
            for r in rows}
        matrices["permuted_rules"] = candidates  # Permuted per fold, never globally.
        if shared:
            def drop(keys):
                return {i: {k: v for k, v in cols.items() if k not in keys}
                        for i, cols in candidates.items()}

            matrices["without_shared"] = drop(shared)
            if len(exclusive) >= len(shared):
                matrices["without_exclusive"] = drop(set(sorted(exclusive)[:len(shared)]))
        return matrices

    def shuffle(self, fold, train, valid, candidates):
        shuffled, changed = {}, {}
        for side, rows in (("train", train), ("valid", valid)):
            subset = permute(rows, candidates, Random(f"{self.seed}/rules/{fold}/{side}"))
            changed[side] = sum(candidates[k] != v for k, v in subset.items())
            shuffled.update(subset)
        return shuffled, changed


def _gain(records, left, right, binary):
    """Positive = higher balanced accuracy or lower MAE on the same examples."""
    if binary:
        changes = [[], []]
        for r in records:
            y, scores = int(r["y"]), r["scores"]
            changes[y].append(((scores[left] >= 0.5) == y) - ((scores[right] >= 0.5) == y))
        return (fmean(changes[0]) + fmean(changes[1])) / 2 if all(changes) else None
    return fmean(abs(r["scores"][right] - r["y"]) - abs(r["scores"][left] - r["y"]) for r in records)


def paired(records, left, right, binary, seed, draws=1000):
    """Resample groups jointly, without re-fitting. Drop non-estimable draws, never impute."""
    by_group = defaultdict(list)
    for record in records:
        by_group[record["group"]].append(record)
    groups = sorted(by_group)

    def score(sample):
        return _gain([row for g in sample for row in by_group[g]], left, right, binary)

    omitted = {g: score([key for key in groups if key != g]) for g in groups}
    valid = [v for v in omitted.values() if v is not None]
    rng = Random(seed)
    values = [score(rng.choices(groups, k=len(groups))) for _ in range(draws)]
    values = sorted(x for x in values if x is not None)
    n = len(values)
    return {"left": left, "right": right, "gain": score(groups), "leave_one_group_out": omitted,
            "min_gain": min(valid) if valid else None, "valid_draws": n, "draws": draws,
            "ci95": [values[math.floor((n-1)*.025)], values[math.ceil((n-1)*.975)]] if n >= 40 else None}


def audit(result, seed):
    binary = result["task"] == "A"
    rows = result["oof"]
    metrics = result["metrics"]
    comparisons = {}
    targets = [("rules_vs_baseline", "with_rules", "mask_image_lr" if binary else "dapi_actin_ridge"),
               ("rules_vs_generic", "with_rules", "generic_matched"),
               ("rules_vs_permuted", "with_rules", "permuted_rules"),
               ("shared_loss", "with_rules", "without_shared"),
               ("shared_specificity", "without_exclusive", "without_shared")]
    if binary:
        targets.extend([("image_vs_mask", "mask_image_lr", "mask_lr"),
                        ("slope_vs_mean", "slope_lr", "mask_image_lr"),
                        ("order_effect", "slope_lr", "day_shuffle_lr")])
    for key, left, right in targets:
        if left not in metrics or right not in metrics:
            comparisons[key] = {"status": "not_estimable", "reason": "missing_matched_arm"}
            continue
        controls = result["protocol"]["controls"]
        if key == "rules_vs_permuted" and any(not all(counts.values())
                                              for counts in controls["shuffled_rows"].values()):
            comparisons[key] = {"status": "not_estimable", "reason": "no_permutable_rows_in_fold"}
            continue
        if key == "shared_specificity" and any(len(cols[left]) != len(cols[right]) or not cols[left]
                                               for cols in controls["extra_columns"].values()):
            comparisons[key] = {"status": "not_estimable", "reason": "unmatched_removal"}
            continue
        if left in ("slope_lr", "with_rules") and any(not cols[left]
                                                      for cols in controls["extra_columns"].values()):
            comparisons[key] = {"status": "not_estimable", "reason": "empty_training_feature"}
            continue
        comparison = paired(rows, left, right, binary, seed)
        comparison["status"] = "ok" if comparison["gain"] is not None else "not_estimable"
        comparisons[key] = comparison
    result["robustness"] = {"method": "paired_group_bootstrap_fixed_oof", "refit": False, "seed": seed,
                            "unit": result["protocol"]["group_by"], "comparisons": comparisons}
    if not binary:
        result["group_mae_percentage_points"] = {
            group: {arm: fmean(abs(r["scores"][arm] - r["y"]) for r in rows if r["group"] == group)
                    for arm in metrics} for group in sorted({r["group"] for r in rows})}
