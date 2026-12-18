"""Offline development-fold comparisons. No test-set scoring or model selection.

``run`` consumes trusted upstream stage results, not an untrusted CLI payload.
Real mode requires a reviewed snapshot bound to the overlap manifest. Optional
snapshot.automatic maps the same reviewed passage IDs to extracted direction and
object. Missing automatic outputs are never filled with the manual annotations.
"""

import hashlib
import math
import random
import re
from collections import Counter, defaultdict
from datetime import date
from operator import mul

from . import evidence


TOP_K = 5
EXTRA_DIM = 32
L2 = 0.05
STEPS = 200
SEED = 1729
HEADS = {"ap": "l2_logistic", "mae": "ridge"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _numeric(value):
    return type(value) in (float, int) and math.isfinite(value)


def _fixed_folds(data, groups):
    """An explicit protocol is all-or-nothing, never a hint to the splitter."""
    folds = data.get("fixed_folds")
    _require(isinstance(folds, dict) and set(folds) == set(groups),
             "fixed_folds must cover exactly the development groups")
    _require(all(type(fold) is int for fold in folds.values()), "expected integer fold indices")
    indices = set(folds.values())
    _require(len(indices) >= 2 and indices == set(range(len(indices))),
             "expected contiguous zero-based fixed folds")
    return dict(folds)


def _inputs(row, card):
    """Expose the same prediction fields and retrieval inputs to every arm."""
    fields = set(card["available_fields"])
    forbidden = set(card["forbidden_fields"]) | {"label", "id", "group", "split", "subgroups", "task"}
    _require(not forbidden.intersection(fields | {"concepts", "context"}), "forbidden inputs")
    features = row["features"]
    _require(set(features) <= fields, "undeclared feature")
    x = {}
    for name, value in features.items():
        if isinstance(value, str):
            x[f"category:{name!r}:{value!r}"] = 1
        elif isinstance(value, bool) or _numeric(value):
            x[f"value:{name}"] = float(value)
        else:
            raise ValueError("unsupported feature value")
    for name in fields - features.keys():
        x[f"missing:{name}"] = 1
    # A derived retrieval key is unavailable when its source fields are missing.
    sources = card.get("link_fields", {})
    if all(name in features for name in sources.get("concepts", [])):
        for concept in row["concepts"]:
            x[f"concept:{concept}"] = 1
    if all(name in features for name in sources.get("context", [])):
        x[f"context:{row['context']}"] = 1
    return x


def _sigmoid(z):
    exp = math.exp(-abs(z))
    return 1 / (1 + exp) if z >= 0 else exp / (1 + exp)


def _predict(train, labels, valid, metric):
    """Fixed L2 logistic/ridge head. Fit vocabulary and scales on this fold only."""
    keys = sorted(set().union(*train))
    # A constant training column cannot contribute. This also handles unseen
    # categories without consulting validation inputs to choose the columns.
    columns = []
    for key in keys:
        values = [row.get(key, 0.0) for row in train]
        mean = sum(values) / len(train)
        scale = math.sqrt(sum((x - mean) ** 2 for x in values) / len(train))
        if scale > 1e-12:
            columns.append((key, mean, scale))

    def transform(row):
        return [1.0] + [(row.get(k, 0.0) - m) / s for k, m, s in columns]

    matrix = [transform(row) for row in train]
    transpose = list(zip(*matrix))
    binary = metric == "ap"
    link = _sigmoid if binary else float
    mean = sum(labels) / len(labels)
    bias = math.log(mean / (1 - mean)) if binary else mean
    weights = [bias] + [0.0] * len(columns)
    # Bound the Hessian by the trace of the standardized Gram matrix.
    rate = 1 / (len(weights) + L2)
    for _ in range(STEPS):
        errors = [link(sum(map(mul, x, weights))) - y for x, y in zip(matrix, labels)]
        for j, column in enumerate(transpose):
            penalty = L2 * weights[j] if j else 0.0
            weights[j] -= rate * (sum(map(mul, column, errors)) / len(labels) + penalty)
    return [link(sum(map(mul, transform(row), weights))) for row in valid]


def _hashed(tokens, width=EXTRA_DIM):
    """Frozen signed hashing proxy, no encoder download or corpus fit."""
    vector = Counter()
    for token in tokens:
        digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
        index = int.from_bytes(digest, "big") % width
        vector[index] += 1 if digest[0] & 1 else -1
    norm = math.sqrt(sum(x * x for x in vector.values())) or 1
    return {f"extra:{i}": value / norm for i, value in vector.items()}


def _vectors(data, ids, claims, synthetic):
    """Bind cached embeddings to exact passages, not to paper IDs alone."""
    encoder = data.get("encoder")
    if encoder is None:
        _require(synthetic, "frozen passage vectors required")
    else:
        trained = date.fromisoformat(encoder["training_cutoff"])
        _require(all(isinstance(encoder[k], str) and encoder[k].strip() for k in ("name", "version"))
                 and encoder["frozen"] is True and trained <= date.fromisoformat(data["cutoff"])
                 and all(trained < date.fromisoformat(r["date"]) for r in data["samples"]
                         if r["split"] == "dev"),
                 "missing or post-cutoff encoder provenance")
    papers = {p["id"]: p for p in data["papers"]}
    vectors = {}
    width = None
    for eid in sorted(ids):
        claim = claims[eid]
        text = papers[claim["paper_id"]]["text"]
        start, end = claim["start"], claim["end"]
        _require(0 <= start < end <= len(text), "invalid passage span")
        passage = text[start:end]
        if encoder is None:
            vectors[eid] = _hashed(re.findall(r"\w+", passage.casefold()))
        else:
            cache = encoder["passages"][eid]
            _require(cache["text_sha256"] == hashlib.sha256(passage.encode()).hexdigest(),
                     "passage hash mismatch")
            values = cache["vector"]
            _require(isinstance(values, list) and 0 < len(values) <= EXTRA_DIM
                     and all(map(_numeric, values)) and width in (None, len(values)),
                     "invalid passage vector or feature budget")
            width = len(values)
            vectors[eid] = {f"extra:{i}": v for i, v in enumerate(values)}
    return vectors


def _pool(ids, vectors):
    vector = Counter()
    for eid in ids:
        vector.update(vectors[eid])
    return {name: value / len(ids) for name, value in vector.items()}


def _structured(ids, claims, donors=None):
    directions = Counter()
    relations = []
    for eid in ids:
        source = claims[eid]
        target = claims[donors.get(eid, eid)] if donors else source
        direction = target["direction"]
        _require(type(direction) is int and direction in (-1, 0, 1), "unknown direction")
        directions[direction] += 1
        relations.append(repr((source["concept"], source["context"], target["object"], direction)))
    return {
        **_hashed(relations, EXTRA_DIM - 5),
        "positive": directions[1], "negative": directions[-1], "neutral": directions[0],
        "conflict": int(bool(directions[1] and directions[-1])), "covered": int(bool(ids)),
    }


def _controls(frequencies, shared, claims, fold):
    """Fit both controls to training links only. Do not backfill removed hits."""
    rng = random.Random(SEED + fold)
    strata = defaultdict(list)
    alternatives = defaultdict(list)
    for eid in sorted(frequencies):
        count = frequencies[eid]
        strata[claims[eid]["context"], count].append(eid)
        if eid not in shared:
            alternatives[count].append(eid)

    def relation(eid):
        return claims[eid]["direction"], claims[eid]["object"]

    donors = {}
    for members in strata.values():
        # Rotate a randomized list grouped by semantics, so a possible change
        # is never missed merely because the RNG drew the identity permutation.
        rng.shuffle(members)
        members.sort(key=relation)
        offset = max(Counter(map(relation, members)).values())
        for eid, other in zip(members, members[offset:] + members[:offset]):
            if relation(eid) != relation(other):
                donors[eid] = other

    matched = []
    for count, amount in sorted(Counter(frequencies[eid] for eid in shared).items()):
        if len(alternatives[count]) < amount:
            matched = []
            break
        matched.extend(rng.sample(alternatives[count], amount))
    return {
        "fold": fold, "train_frequency": dict(frequencies), "permutation": donors,
        "shared_removed": sorted(shared), "random_removed": sorted(matched),
    }


def _arms(x, hits, claims, vectors, controls, automatic):
    extras = {
        "X": {}, "counts": {"hits": len(hits)}, "R": _pool(hits, vectors),
        "K": _structured(hits, claims),
        "P": _structured(hits, claims, controls["permutation"]),
        "S": _structured([i for i in hits if i not in controls["shared_removed"]], claims),
        "S_random": _structured([i for i in hits if i not in controls["random_removed"]], claims),
    }
    if automatic:
        extras["K_auto"] = _structured(hits, automatic)
    return {arm: x | extra for arm, extra in extras.items()}


def _task(card, rows, folds, frequencies, shared_ids, hits, claims, vectors, extracted):
    metric = card["metric"].lower()
    _require(metric in HEADS, "only AP and MAE are supported")
    x = {r["id"]: _inputs(r, card) for r in rows}
    _require(all(_numeric(r["label"]) and (metric != "ap" or r["label"] in (0, 1))
                 for r in rows), "invalid training outcomes")
    fields = card.get("mask_fields", [])
    _require(isinstance(fields, list) and len(set(fields)) == len(fields)
             and set(fields) <= set(card["available_fields"]), "invalid mask_fields")
    masks = {r["id"]: {k: r["features"][k] for k in fields} for r in rows} if fields else {}
    _require(all(v in (0, 1) for mask in masks.values() for v in mask.values()),
             "mask_fields must be observed binary features")
    used = {eid for i in x for eid in hits[i]}
    automatic = {}
    if used and used <= extracted.keys():
        for eid in sorted(used):
            c = extracted[eid]
            _require(isinstance(c["object"], str) and c["object"].strip(), "missing automatic object")
            automatic[eid] = dict(claims[eid], direction=c["direction"], object=c["object"])
    oof, audits = [], []
    for fold, counts in sorted(frequencies.items()):
        valid = [r for r in rows if folds[r["group"]] == fold]
        if not valid:
            continue
        train = [r for r in rows if folds[r["group"]] != fold]
        labels = [r["label"] for r in train]
        _require(train and (metric != "ap" or len(set(labels)) == 2),
                 "insufficient groups or single-class AP training fold")
        # An ID seen only in the held-out groups cannot define the shared set.
        common = shared_ids.intersection(*counts.values())
        audit = _controls(counts[rows[0]["task"]], common, claims, fold)
        audits.append(audit)
        inputs = {i: _arms(base, hits[i], claims, vectors, audit, automatic)
                  for i, base in x.items()}
        # Fit the declared mask alone on this exact fold. Never import an
        # imaging result or substitute X where a row has no evidence.
        for i, mask in masks.items():
            inputs[i]["mask"] = mask
        scores = {r["id"]: {} for r in valid}
        for arm in inputs[train[0]["id"]]:
            values = _predict([inputs[r["id"]][arm] for r in train], labels,
                              [inputs[r["id"]][arm] for r in valid], metric)
            for row, value in zip(valid, values):
                i = row["id"]
                _require(_numeric(value), "nonfinite prediction")
                # Uncovered samples are retained, with the original X prediction.
                if arm not in ("X", "counts", "mask") and not inputs[i][arm].get("covered", hits[i]):
                    value = scores[i]["X"]
                scores[i][arm] = value
        for row in valid:
            i = row["id"]
            oof.append({"id": i, "group": row["group"], "fold": fold, "y": row["label"],
                        "subgroups": row.get("subgroups", []), "evidence_ids": hits[i],
                        "scores": scores[i]})
    controls = {
        "permutation_valid": all(a["permutation"] for a in audits),
        "removal_valid": all(a["random_removed"] for a in audits),
        "folds": audits,
    }
    blockers = []
    if not controls["permutation_valid"]:
        blockers.append("no matched semantic permutation in one or more folds")
    if not controls["removal_valid"]:
        blockers.append("no frequency-matched nonshared removal in one or more folds")
    return {
        "metric": metric, "head": HEADS[metric], "oof": oof, "controls": controls,
        "automatic": "evaluated" if automatic else "not_evaluated",
        "blockers": blockers,
    }


def _prepare(data, synthetic):
    overlap = data["overlap"]
    review = data.get("evidence") or {}
    snapshot = review.get("snapshot") or {}
    if not synthetic:
        _require(data.get("mode") == "real" and data.get("synthetic") is False,
                 "require explicit real or synthetic demo mode")
        targets = data.get("targets", {})
        _require(targets.get("status") == "passed" and targets.get("valid") is True
                 and not targets.get("blockers"), "validated targets required")
        _require(overlap.get("status") == "passed" and not overlap.get("blockers"),
                 "passed overlap required")
        _require(review.get("status") == "passed" and review.get("passed") is True
                 and not review.get("blockers"), "passed review required")
        manifest = overlap["manifest"]
        _require(not any(s.get("synthetic") for s in (targets, overlap, manifest, review))
                 and manifest["frozen"] is True and manifest["links"] == overlap["links"]
                 and manifest["shared_ids"] == overlap["shared_ids"] and overlap.get("manifest_sha256")
                 and snapshot.get("manifest_sha256") == overlap["manifest_sha256"],
                 "review snapshot not bound to overlap")
        payload = {k: v for k, v in snapshot.items() if k != "sha256"}
        _require(snapshot.get("sha256") == evidence._hash(payload), "altered review snapshot")
        # The manifest does not cover reviewer decisions, task definitions, or
        # extraction settings. Revalidate these even if the report is self-consistent.
        current = evidence.run(data)
        _require(current["passed"] and current["binding_sha256"]
                 == review.get("binding_sha256") == snapshot.get("binding_sha256")
                 and current["snapshot"]["sha256"] == snapshot["sha256"],
                 "stale review binding or snapshot")
        for card in data["tasks"].values():
            metric = card["metric"].lower()
            _require(metric in HEADS and card.get("baseline") == HEADS[metric],
                     "missing or unsupported declared baseline")
    else:
        _require(overlap.get("status") != "blocked", "blocked overlap")

    rows = [r for r in data["samples"] if r["split"] == "dev"]
    held_out = {r["group"] for r in data["samples"] if r["split"] != "dev"}
    groups = sorted({r["group"] for r in rows})
    _require(len(groups) >= 2 and all(groups) and not held_out.intersection(groups),
             "insufficient or leaking groups")
    _require({r["task"] for r in rows} == {"A", "B"} and len({r["id"] for r in rows}) == len(rows),
             "missing task or duplicate development sample")
    _require(not any("fixed_folds" in card for card in data["tasks"].values()),
             "fixed_folds must be a single top-level group map")
    if "fixed_folds" in data:
        folds = _fixed_folds(data, groups)
        _require(all(r.get("fold", folds[r["group"]]) == folds[r["group"]] for r in rows),
                 "row fold disagrees with fixed_folds")
    else:
        _require(not any("fold" in r for r in rows), "explicit folds require fixed_folds")
        folds = {group: j % min(5, len(groups)) for j, group in enumerate(groups)}
    hits = {}
    for row in rows:
        ids = overlap["links"][row["task"]][row["id"]]
        _require(isinstance(ids, list) and len(set(ids)) == len(ids), "invalid ranked links")
        hits[row["id"]] = ids[:TOP_K]
    used = set().union(*hits.values())
    _require(synthetic or (used and isinstance(snapshot["reviewed_ids"], list)
                           and used <= set(snapshot["reviewed_ids"])), "unreviewed passage")
    claims = {c["id"]: c for c in data["claims"]}
    vectors = _vectors(data, used, claims, synthetic)
    extracted = snapshot.get("automatic") or {}
    frequencies = {
        fold: {task: Counter(i for row in rows if row["task"] == task
                             and folds[row["group"]] != fold for i in hits[row["id"]])
               for task in ("A", "B")}
        for fold in set(folds.values())
    }
    return {
        task: _task(data["tasks"][task], sorted((r for r in rows if r["task"] == task),
                                               key=lambda r: r["id"]),
                    folds, frequencies, set(overlap["shared_ids"]), hits, claims, vectors, extracted)
        for task in ("A", "B")
    }


def run(data: dict) -> dict:
    """Return paired development OOF rows only; never read held-out outcomes."""
    synthetic = data.get("mode") == "demo" and data.get("synthetic") is True
    result = {"status": "blocked", "synthetic": synthetic, "blockers": [], "tasks": {}}
    try:
        tasks = _prepare(data, synthetic)
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError) as error:
        result["blockers"].append(f"invalid comparison: {error}")
        return result
    result["tasks"] = tasks
    result["protocol"] = {
        "split": "grouped_dev_oof", "top_k": TOP_K, "extra_dim_cap": EXTRA_DIM,
        "steps": STEPS, "l2": L2, "tuning_trials": 0, "seed": SEED,
        "raw_encoder": "hashed_text_proxy" if not data.get("encoder") else "frozen_vectors",
        "manual": "synthetic_proxy" if synthetic else "reviewed",
        "baseline": "fixed learner, not independently verified as strongest",
        "unmatched_removal": "S_random unchanged; invalid control",
        "manifest_sha256": data["overlap"].get("manifest_sha256"),
    }
    if "fixed_folds" in data:
        result["protocol"].update(split="fixed_grouped_dev_oof",
                                  fixed_folds_sha256=evidence._hash(data["fixed_folds"]))
    if data.get("encoder"):
        result["protocol"]["encoder"] = {
            k: data["encoder"][k] for k in ("name", "version", "training_cutoff")
        }
    if synthetic:
        result["status"] = "synthetic"
    elif any(t["blockers"] for t in tasks.values()):
        result["blockers"].append("invalid permutation or unmatched removal")
        for task in tasks.values():
            task["oof"] = []
    else:
        result["status"] = "passed"
    return result
