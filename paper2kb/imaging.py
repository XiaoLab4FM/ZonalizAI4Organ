"""One-task, development-only imaging baselines on already extracted features.

``run`` takes task (A or B), synthetic (bool), fixed_folds (group -> zero-based
fold), and samples. A: one id/lineage/label/mask per well, in D0..D3 order.
Optional daily_vectors must be present for every visible day and null otherwise;
declare encoder {name, version, frozen: true}. B: one id/spot/batch/label/dapi/
actin per observation, group_by spot or batch, concurrent Ki-67 positive percent.
The caller supplies the preregistered map. No fold search or refit on test data.
"""

import math
from collections import Counter
from itertools import groupby
from operator import mul
from statistics import median

from . import evidence
from .predictions import L2, STEPS, _fixed_folds, _numeric, _predict, _require, _sigmoid


WELLS_PER_FOLD = (8, 6, 11, 5)
LINEAGES_PER_FOLD = (2, 3, 4, 3)
CLASSIFICATION_METRICS = ("roc_auc", "balanced_accuracy", "sensitivity", "specificity", "brier")
NEWTON_STEPS = 100
GRADIENT_TOLERANCE = 1e-10


def _text(value):
    return isinstance(value, str) and value and value == value.strip()


def _vector(value, key, widths):
    _require(isinstance(value, list) and value and all(map(_numeric, value))
             and widths.setdefault(key, len(value)) == len(value),
             f"missing, non-finite or inconsistent {key} vector")
    return value


def _well(row, widths, with_images):
    mask = row["mask"]
    _require(isinstance(mask, list) and len(mask) == 4
             and all(type(x) is int and x in (0, 1) for x in mask), "expected D0–3 binary mask")
    _require(_numeric(row["label"]) and row["label"] in (0, 1), "expected binary well label")
    features = {f"mask:{i}": v for i, v in enumerate(mask)}
    arms = {"train_prevalence": {}, "mask_lr": features, "d3_lr": {"mask:3": mask[3]}}
    if with_images:
        days = row.get("daily_vectors")
        _require(isinstance(days, list) and len(days) == 4 and any(mask)
                 and all(bool(bit) == (vector is not None) for bit, vector in zip(mask, days)),
                 "daily_vectors must match D0–3 visibility exactly, with at least one day")
        visible = [_vector(v, "daily", widths) for v in days if v is not None]
        image = {f"image:{j}": math.fsum(col) / len(visible)
                 for j, col in enumerate(zip(*visible))}
        arms.update(image_lr=image, mask_image_lr=features | image)
    return arms


def _spot(row, widths):
    _require(_text(row["spot"]) and _text(row["batch"]), "missing spot or batch")
    _require(_numeric(row["label"]) and 0 <= row["label"] <= 100, "expected percent in [0, 100]")
    return {"dapi_actin_ridge": {
        f"{channel}:{i}": x for channel in ("dapi", "actin")
        for i, x in enumerate(_vector(row[channel], channel, widths))
    }}


def _dot(a, b):
    return math.fsum(map(mul, a, b))


def _solve(rows):
    """Solve an augmented linear system with partial pivoting, in place."""
    n = len(rows)
    for i in range(n):
        pivot = max(range(i, n), key=lambda j: abs(rows[j][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        _require(rows[i][i] != 0, "singular Newton system")
        for j in range(i + 1, n):
            scale = rows[j][i] / rows[i][i]
            for k in range(i + 1, n + 1):
                rows[j][k] -= scale * rows[i][k]
    solution = [0.0] * n
    for i in reversed(range(n)):
        row = rows[i]
        solution[i] = (row[-1] - _dot(row[i+1:n], solution[i+1:])) / row[i]
    return solution


def _logistic(train, labels, valid):
    """Newton on summed log loss + ||w||²/2; the intercept is unpenalized."""
    n = len(train)
    scales = {}
    for key in sorted(train[0]):
        values = [r[key] for r in train]
        mean = math.fsum(values) / n
        scale = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / n)
        scales[key] = mean, scale or 1.0

    def transform(row):
        return [(row[k] - mean) / scale for k, (mean, scale) in scales.items()]

    x = [transform(r) for r in train]
    columns = list(zip(*x))
    gram = [[_dot(a, b) for b in x] for a in x]
    w, bias = [0.0] * len(columns), 0.0
    for step in range(NEWTON_STEPS + 1):
        raw = [_dot(row, w) for row in x]
        probs = [_sigmoid(v + bias) for v in raw]
        errors = [p - y for p, y in zip(probs, labels)]
        gradient = [math.fsum(errors)] + [v + _dot(col, errors) for v, col in zip(w, columns)]
        if max(map(abs, gradient)) < GRADIENT_TOLERANCE:
            return [_sigmoid(_dot(transform(row), w) + bias) for row in valid]
        _require(step < NEWTON_STEPS, "Newton did not converge")
        # Eliminate the coefficient block to solve at most 26 equations,
        # even for wide frozen vectors. With D = diag(p*(1-p)):
        # (I+DXX')q - D1 Δb = errors - DXw; sum(q)=0; w_new = -X'q.
        system = []
        for i, p in enumerate(probs):
            d = p * (1 - p)
            row = [d * v for v in gram[i]]
            row[i] += 1
            system.append(row + [-d, errors[i] - d * raw[i]])
        system.append([1.0] * n + [0.0, 0.0])
        *q, change = _solve(system)
        w = [-_dot(col, q) for col in columns]
        bias += change


def _binary(pairs):
    """Half credit for tied positive/negative pairs. No threshold selection."""
    n = len(pairs)
    pos = sum(y for y, _ in pairs)
    neg = n - pos
    sensitivity = sum(y == 1 and p >= 0.5 for y, p in pairs) / pos if pos else None
    specificity = sum(y == 0 and p < 0.5 for y, p in pairs) / neg if neg else None
    result = {
        "n": n, "positive": pos, "negative": neg,
        "distinct_scores": len({p for _, p in pairs}),
        "brier": math.fsum((y - p) ** 2 for y, p in pairs) / n if n else None,
        "roc_auc": None, "balanced_accuracy": None, "sensitivity": sensitivity,
        "specificity": specificity,
    }
    if not pos or not neg:
        return dict(result, status="not_estimable", reason="single_class" if n else "empty")
    below = wins = 0
    for _, tied in groupby(sorted((p, y) for y, p in pairs), key=lambda pair: pair[0]):
        labels = [y for _, y in tied]
        positives = sum(labels)
        negatives = len(labels) - positives
        wins += positives * (below + negatives / 2)
        below += negatives
    return dict(result, status="ok", roc_auc=wins / (pos * neg),
                balanced_accuracy=(sensitivity + specificity) / 2)


def _summarize(records, arm, binary):
    def score(rows):
        pairs = [(r["y"], r["scores"][arm]) for r in rows]
        if binary:
            return _binary(pairs)
        return {"n": len(pairs), "mae_percentage_points":
                math.fsum(abs(y - p) for y, p in pairs) / len(pairs)}

    folds = sorted({r["fold"] for r in records})

    def summary(rows):
        return {"overall": score(rows), "folds": {
            str(i): score([r for r in rows if r["fold"] == i]) for i in folds
        }}

    metrics = summary(records)
    if binary:
        # Subset the very same OOF predictions; do not retrain on complete wells.
        metrics["complete_days"] = summary([r for r in records if r["complete_days"]])
        if arm in ("mask_lr", "d3_lr", "train_prevalence"):
            metrics["complete_days"]["interpretation"] = (
                "Scores are constant within each fold on complete wells. Pooled ROC-AUC "
                "reflects between-fold offsets, not discrimination within a fold."
            )
    return metrics


def _add_candidates(train, valid, candidates, x_train, x_valid):
    """Fit missing-value handling on this training fold, never on the full cohort."""
    centers = {}
    for name in sorted(candidates[train[0]["id"]]):
        values = [candidates[r["id"]][name] for r in train]
        observed = [v for v in values if v is not None]
        if observed:
            centers[name] = math.fsum(observed) / len(observed)

    def augment(rows, vectors):
        for row, vector in zip(rows, vectors):
            extra = candidates[row["id"]]
            yield vector | {f"rule:{k}": mean if extra[k] is None else extra[k]
                            for k, mean in centers.items()}

    return list(augment(train, x_train)), list(augment(valid, x_valid)), centers


def _evaluate(data, *, explore=False, demo_rules=None, controls=None):
    _require(data["task"] in ("A", "B") and type(data["synthetic"]) is bool,
             "expected one imaging task and explicit synthetic flag")
    _require(not set(data).intersection({"overlap", "evidence", "predictions", "claims", "tasks"}),
             "imaging baselines cannot substitute for a fixed-fold X/R/K/P/S comparison")
    binary = data["task"] == "A"
    allowed = controls is not None and controls.mode in ("approved", "exploratory_unreviewed")
    _require(demo_rules is None or (explore and (data["synthetic"] is True or allowed)),
             "unreviewed rules are restricted to synthetic comparisons without explicit exploration")
    key = "lineage" if binary else data["group_by"]
    _require(key in (("lineage",) if binary else ("spot", "batch")), "unsupported grouping")
    samples = data["samples"]
    _require(isinstance(samples, list) and samples and all(
        _text(r["id"]) and _text(r[key]) and r.get("split", "dev") == "dev" for r in samples
    ), "require local development observations with id and group")
    rows = sorted(samples, key=lambda r: r["id"])
    _require(len({r["id"] for r in rows}) == len(rows), "duplicate observation id")
    folds = _fixed_folds(data, {r[key] for r in rows})
    protocol = {
        "group_by": key, "fixed_folds_sha256": evidence._hash(folds),
        "fold_count": len(set(folds.values())),
        "knowledge_comparison": "unsupported: standalone baselines only, no X/R/K/P/S",
    }
    with_images = binary and any("daily_vectors" in r for r in rows)
    if binary:
        counts = Counter(folds[r["lineage"]] for r in rows)
        _require(Counter(folds.values()) == dict(enumerate(LINEAGES_PER_FOLD))
                 and counts == dict(enumerate(WELLS_PER_FOLD)),
                 "require fixed fold counts of 2/3/4/3 lineages and 8/6/11/5 wells")
        protocol.update(primary_metric=None, report_metrics=list(CLASSIFICATION_METRICS),
                        wells_per_fold=list(WELLS_PER_FOLD), lineages=len(folds),
                        lineages_per_fold=list(LINEAGES_PER_FOLD),
                        solver="Newton", max_steps=NEWTON_STEPS, gradient_inf_tol=GRADIENT_TOLERANCE,
                        objective="sum(logloss) + 0.5 * ||w||^2", C=1, penalize_intercept=False,
                        initialization="zeros", standardization="train_only", ddof=0,
                        constant_scale=1, seed=42, randomized=False, weighted=False, tuning_trials=0,
                        threshold=0.5, days=[0, 1, 2, 3], post_hoc=["d3_lr"],
                        imagery="visible_day_mean" if with_images else "not_evaluated")
        if with_images:
            encoder = data["encoder"]
            _require(encoder["frozen"] is True and _text(encoder["name"]) and _text(encoder["version"]),
                     "require provenance for frozen image vectors")
            protocol["encoder"] = {k: encoder[k] for k in ("name", "version", "frozen")}
    else:
        protocol.update(report_metrics=["mae_percentage_points"], endpoint="concurrent_ki67_positive_percent",
                        l2=L2, steps=STEPS)

    widths, features, spot_folds = {}, {}, {}
    for row in rows:
        fold = folds[row[key]]
        _require(row.get("fold", fold) == fold, "row disagrees with fixed_folds")
        if binary:
            features[row["id"]] = _well(row, widths, with_images)
        else:
            features[row["id"]] = _spot(row, widths)
            _require(spot_folds.setdefault(row["spot"], fold) == fold, "spot crosses folds")
            if explore:
                arms = features[row["id"]]
                both = arms["dapi_actin_ridge"]
                arms.update(train_median={}, **{
                    channel + "_ridge": {k: v for k, v in both.items() if k.startswith(channel + ":")}
                    for channel in ("dapi", "actin")
                })
    arms = tuple(features[rows[0]["id"]])
    if explore:
        protocol.update(standardization="train_only", vector_widths=widths, tuning_trials=0,
                        candidate_arm=demo_rules is not None)
    baseline = "mask_image_lr" if binary else "dapi_actin_ridge"
    extra = {}
    if demo_rules is not None:
        _require(baseline in arms and set(demo_rules) == set(features),
                 "expected paired image and candidate rows")
        names = set(demo_rules[rows[0]["id"]])
        _require(names and all(set(cols) == names and all(v is None or _numeric(v)
                 for v in cols.values()) for cols in demo_rules.values()), "invalid candidate matrix")
        protocol.update(candidate_baseline=baseline, rule_train_means={},
                        missing_rules="train_mean; omit if no training measurement")
        extra["with_rules"] = demo_rules
    if controls is not None:
        extra.update(controls.matrices(rows, binary, demo_rules))
        protocol["controls"] = {
            "seed": controls.seed, "mode": controls.mode, "extra_columns": {}, "shuffled_rows": {},
            "generic": "mean_absolute_gradient", "permutation": "by_availability_train_valid_separate",
            "missing": "train_mean; omit column without training values",
        }
        if binary:
            protocol["controls"]["slope_missing"] = sum(sum(r["mask"]) < 2 for r in rows)
    arms += tuple(extra)
    oof = []
    for fold in sorted(set(folds.values())):
        train = [r for r in rows if folds[r[key]] != fold]
        valid = [r for r in rows if folds[r[key]] == fold]
        labels = [r["label"] for r in train]
        _require(not binary or len(set(labels)) == 2,
                 f"fold {fold} not estimable: single-class training set")
        outputs = {}
        columns = {}
        for arm in arms:
            if arm in ("train_prevalence", "train_median"):
                value = sum(labels) / len(labels) if binary else median(labels)
                outputs[arm] = [value] * len(valid)
                continue
            base = baseline if arm in extra else arm
            x_train = [features[r["id"]][base] for r in train]
            x_valid = [features[r["id"]][base] for r in valid]
            if arm in extra:
                matrix = extra[arm]
                if arm == "permuted_rules":
                    matrix, changes = controls.shuffle(fold, train, valid, matrix)
                    protocol["controls"]["shuffled_rows"][str(fold)] = changes
                x_train, x_valid, centers = _add_candidates(train, valid, matrix, x_train, x_valid)
                columns[arm] = sorted(centers)
                if arm == "with_rules":
                    protocol["rule_train_means"][str(fold)] = centers
            outputs[arm] = (_logistic(x_train, labels, x_valid) if binary else
                            _predict(x_train, labels, x_valid, "mae"))
            _require(all(map(_numeric, outputs[arm])), "non-finite prediction")
        if controls is not None:
            protocol["controls"]["extra_columns"][str(fold)] = columns
        for j, row in enumerate(valid):
            record = {"id": row["id"], "group": row[key], "fold": fold, "y": row["label"],
                      "scores": {a: outputs[a][j] for a in arms}}
            if binary:
                record["complete_days"] = all(row["mask"])
            oof.append(record)
    report = {"protocol": protocol, "oof": oof,
              "metrics": {arm: _summarize(oof, arm, binary) for arm in arms}}
    if binary:
        # This post-hoc rule uses no model and is not an unbiased OOF baseline.
        report["descriptive"] = {"d3_mask": {
            "post_hoc": True,
            "rule": "1 - mask[3]",
            "fitted": False,
            "metrics": _binary([(r["label"], 1 - r["mask"][3]) for r in rows]),
            "counts": {
                str(bit): {str(y): sum(r["mask"][3] == bit and r["label"] == y for r in rows)
                           for y in (0, 1)} for bit in (0, 1)
            },
        }}
    return report


def run(data: dict, *, explore=False, demo_rules=None, controls=None) -> dict:
    """Return one paired OOF table, or an explicit refusal without partial scores."""
    result = {"status": "blocked", "task": data.get("task"), "synthetic": data.get("synthetic"),
              "blockers": [], "oof": [], "metrics": {}}
    try:
        result.update(_evaluate(data, explore=explore, demo_rules=demo_rules, controls=controls))
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as error:
        result["blockers"].append(f"invalid imaging protocol: {error}")
        return result
    result["status"] = "synthetic" if data["synthetic"] else ("exploratory" if explore else "passed")
    return result
