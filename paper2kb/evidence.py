"""Evidence admission (plan §2). No reviewer is simulated by this module.

``run(data)`` takes the pipeline's papers, claims, targets, overlap and
``evidence_input``. Submit the following sampling plan without reviews first:

    {"extractor_version":"v1", "vocabulary_version":"v1", "numeric_rule":"none",
     "passages":[{"id":"p","paper_id":"p1","start":0,"end":19,"split":"blind"}],
     "link_sample":[{"id":"l","task":"A","sample_id":"a1","claim_id":"e1"}]}

Each reviewed paper needs pmid or doi in addition to the overlap contract.
Spans use Python [start, end) indices in paper.text. Reviews cover every
sampled passage (40 dev, 120 blind minimum; disjoint families), including
negatives, and at least 50 independent linked units per task. Add two entries
to evidence_input.reviews, each with this shape:

    {"reviewer":"local-pseudonym","human":true,"independent":true,
     "binding_sha256":"<from the first run>",
     "passages":{"p":{"supported":["e1"],"missed":[]}},
     "links":{"l":true}}

supported means the ENTIRE assertion (including source, comparator, endpoint,
direction, qualifiers and units) was verified. missed lists distinct omitted
assertions as strings. If numeric_rule is 'frozen' or 'broad', add 'numeric'
to every passage verdict: an array of [start,end,estimate,low,high] for trial
HRs with 95% intervals, [] when absent. Use 'none' for non-HR tasks. Each
scored blind denominator must be at least 10 (one observation is at most
10 percentage points; this guard is not a statistical power calculation).
Disagreements require evidence_input.adjudication by a distinct third human:
same binding and schema, with reason instead of independent, disputed keys only.

Optional automatic: {claim_id: {"direction":1, "object":"..."}} contains
original extractor outputs for comparison only. Never infer these from labels.
Optional evidence_input.cost: kind='measured', separate_review_hours,
shared_review_hours (including adaptation), task_review_hours={A:..., B:...},
gpu_hours, price_per_gpu_hour. No example values are used as measurements.
Identities, independence and cost records are local attestations, not proof
of identity. The hashes detect stale inputs, not deliberate forgery.
"""

import hashlib
import json
import math
from collections import Counter, defaultdict

from . import extraction, overlap


TASKS = ("A", "B")
LIMITS = {"dev": 40, "blind": 120, "links": 50, "min_denominator": 10, "precision": 0.9,
          "recall": 0.7, "link_accuracy": 0.9}


def _hash(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _cost(values, real):
    result = {"verified": False, "kind": "unavailable"}
    if not real or not isinstance(values, dict) or values.get("kind") != "measured":
        return result
    result["kind"] = "measured"
    gpu, price = values.get("gpu_hours"), values.get("price_per_gpu_hour")
    if _number(gpu) and _number(price) and _number(gpu * price):
        result.update(gpu_hours=gpu, price_per_gpu_hour=price, gpu_cost=gpu * price)
    separate = values.get("separate_review_hours")
    shared = values.get("shared_review_hours")
    hours = values.get("task_review_hours")
    if isinstance(hours, dict) and all(_number(h) and h > 0 for h in
                                      (separate, shared, hours.get("A"), hours.get("B"))):
        result.update(verified=True, separate_review_hours=separate,
                      shared_review_hours=shared, task_review_hours={k: hours[k] for k in TASKS})
    return result


def _rate(n, total):
    """Descriptive Wilson intervals; observations from one paper may correlate."""
    result = {"numerator": n, "denominator": total, "rate": None, "wilson95": None}
    if total:
        p, z = n / total, 1.96
        center = p + z*z / (2*total)
        radius = z * math.sqrt((p*(1-p) + z*z / (4*total)) / total)
        factor = 1 + z*z / total
        result.update(rate=p, wilson95=[max(0, (center-radius)/factor),
                                        min(1, (center+radius)/factor)])
    return result


def _index(rows, name):
    _require(isinstance(rows, list), f"missing {name}")
    items = {row["id"]: row for row in rows}
    _require(len(items) == len(rows) and all(_text(k) for k in items), f"invalid {name} ids")
    return items


def _prepare(data, plan, report):
    """Bind review to the current material, not a caller-supplied pass flag."""
    current = overlap.run(data)
    _require(current["status"] == "passed" and current == data["overlap"],
             "stale or invalid overlap manifest")
    report["coverage"] = {
        task: _rate(counts["covered"], counts["total"])
        for task, counts in current["coverage"].items()
    }
    papers = _index(data["papers"], "papers")
    claims = _index(data["claims"], "claims")
    samples = _index([s for s in data["samples"] if s["split"] == "dev"], "samples")
    _require(all(_text(plan.get(k)) for k in ("extractor_version", "vocabulary_version")),
             "missing extractor or vocabulary version")
    rule = plan["numeric_rule"]
    _require(rule in {"none", "frozen", "broad"}, "invalid numeric_rule")
    passages = _index(plan["passages"], "passages")
    links = _index(plan["link_sample"], "link_sample")
    excluded = current["manifest"]["exclusions"]
    by_paper = defaultdict(list)
    families = {}
    source_families = {}
    text_splits = {}
    candidates = {key: set() for key in passages}
    splits = Counter()
    for key, row in passages.items():
        pid, part = row["paper_id"], row["split"]
        p = papers[pid]
        _require(pid not in excluded["papers"] and (_text(p.get("pmid")) or _text(p.get("doi"))),
                 "excluded paper or missing PMID/DOI")
        _require(part in ("dev", "blind"), "invalid passage split")
        _require(families.setdefault(p["family"], part) == part, "study family crosses splits")
        digest = current["manifest"]["papers"][pid]["text_sha256"]
        _require(text_splits.setdefault(digest, part) == part, "identical source crosses splits")
        for field in ("pmid", "doi"):
            if _text(p.get(field)):
                source = (field, p[field].strip().casefold())
                _require(source_families.setdefault(source, p["family"]) == p["family"],
                         "same source assigned different study families")
        lo, hi = row["start"], row["end"]
        _require(type(lo) is int and type(hi) is int and 0 <= lo < hi <= len(p["text"])
                 and p["text"][lo:hi].strip(), "invalid passage span")
        _require(all(hi <= start or lo >= end for start, end, _ in by_paper[pid]),
                 "duplicate or overlapping review passage")
        by_paper[pid].append((lo, hi, key))
        _require(len(by_paper[pid]) <= 12, "more than 12 passages per paper")
        splits[part] += 1
    measurements = {}
    for eid, claim in claims.items():
        for lo, hi, key in by_paper.get(claim["paper_id"], []):
            if claim["start"] < hi and claim["end"] > lo:
                _require(lo <= claim["start"] and claim["end"] <= hi, "partial claim span")
                _require(eid not in excluded["claims"], "excluded claim in review")
                _require(not claim.get("unresolved_conflict"), "unresolved source conflict")
                if str(claim.get("effect_type")).strip().casefold() in ("hr", "hazard ratio"):
                    _require(rule != "none", "HR claims require numeric review")
                if claim.get("measurement") is not None:
                    # Same experiment/endpoint/window, conflicting versions:
                    # require explicit resolution outside the frozen candidate set.
                    identity = _hash([papers[claim["paper_id"]]["family"]] + [
                        claim.get(k) for k in ("concept", "relation", "object", "endpoint",
                                               "comparator", "context", "window", "effect_type", "unit")
                    ])
                    measure = _hash(claim["measurement"])
                    _require(measurements.setdefault(identity, measure) == measure,
                             "conflicting measurement versions")
                candidates[key].add(eid)
    linked = {eid for rows in current["links"].values() for ids in rows.values() for eid in ids}
    _require(linked <= set().union(*candidates.values()), "linked claim outside review")
    for eid, row in plan.get("automatic", {}).items():
        _require(eid in linked and _text(row.get("object")) and
                 type(row.get("direction")) is int and row["direction"] in (-1, 0, 1),
                 "invalid automatic comparison")
    units = {k: set() for k in TASKS}
    for edge in links.values():
        task, sid, eid = edge["task"], edge["sample_id"], edge["claim_id"]
        _require(eid in current["links"][task][sid], "link outside manifest")
        group = samples[sid]["group"]
        _require(group not in units[task], "repeated independent link unit")
        units[task].add(group)
    report["sample_counts"] = {
        "dev": splits["dev"], "blind": splits["blind"],
        "blind_without_hits": sum(p["split"] == "blind" and not candidates[k]
                                  for k, p in passages.items()),
        "link_units": {k: len(v) for k, v in units.items()},
    }
    for split in ("dev", "blind"):
        _require(splits[split] >= LIMITS[split], f"insufficient {split} passages")
    _require(report["sample_counts"]["blind_without_hits"], "no blind non-hit passages")
    _require(all(len(s) >= LIMITS["links"] for s in units.values()), "insufficient link units")
    report["binding_sha256"] = _hash({
        "manifest_sha256": current["manifest_sha256"], "papers": papers, "claims": claims,
        "tasks": data["tasks"], "fm": data.get("fm"),
        "limits": LIMITS, "patterns": extraction.rules_digest(),
        "sampling": {k: v for k, v in plan.items() if k not in ("reviews", "adjudication", "cost")},
    })
    return passages, candidates, links, linked, papers


def _strings(values):
    _require(isinstance(values, list) and all(_text(v) for v in values)
             and len(set(values)) == len(values), "invalid or repeated review item")
    return sorted(values)


def _verdict(item, row, candidate_ids, rule):
    supported = _strings(item["supported"])
    _require(set(supported) <= candidate_ids, "unsupported claim reference")
    numeric = []
    if rule != "none":
        _require(isinstance(item["numeric"], list), "missing numeric annotations")
        for start, end, estimate, low, high in item["numeric"]:
            _require(type(start) is int and type(end) is int
                     and row["start"] <= start < end <= row["end"]
                     and all(_number(v) for v in (low, estimate, high))
                     and 0 < low <= estimate <= high, "invalid numeric annotation")
            numeric.append((start, end, estimate, low, high))
        _require(len({n[:2] for n in numeric}) == len(numeric), "duplicate numeric span")
    else:
        _require(not item.get("numeric"), "numeric annotations require a numeric rule")
    return supported, _strings(item["missed"]), sorted(numeric)


def _resolve(plan, passages, candidates, links, report):
    reviews = plan.get("reviews")
    _require(isinstance(reviews, list) and len(reviews) == 2, "two human reviews required")
    reviewers = set()

    def checked(record, required, referee=False):
        who = record["reviewer"]
        _require(_text(who) and who.strip().casefold() not in reviewers
                 and record["human"] is True, "distinct human reviewers required")
        reviewers.add(who.strip().casefold())
        _require(record.get("binding_sha256") == report["binding_sha256"], "stale review binding")
        if referee:
            _require(_text(record.get("reason")), "adjudication reason required")
        else:
            _require(record.get("independent") is True, "independent review required")
        votes = {}
        for kind in ("passages", "links"):
            for key, value in record[kind].items():
                _require((kind, key) in required, "unexpected review key")
                if kind == "passages":
                    value = _verdict(value, passages[key], candidates[key], plan["numeric_rule"])
                else:
                    _require(type(value) is bool, "link verdict must be boolean")
                votes[kind, key] = value
        _require(votes.keys() == required, "incomplete review (including negatives)")
        return votes

    required = {("passages", k) for k in passages} | {("links", k) for k in links}
    first, second = (checked(r, required) for r in reviews)
    disagreements = {k for k in required if first[k] != second[k]}
    report["disagreements"] = [list(k) for k in sorted(disagreements)]
    if disagreements:
        _require(plan.get("adjudication"), "independent adjudication required")
        first.update(checked(plan["adjudication"], disagreements, referee=True))
    else:
        _require(not plan.get("adjudication"), "no disputes to adjudicate")
    return first


def _score(plan, report, votes, passages, candidates, links, linked, papers):
    approved = set()
    tp = predicted = missed = found = annotated = 0
    rule = plan["numeric_rule"]
    for key, row in passages.items():
        supported, omissions, numeric = votes["passages", key]
        approved.update(supported)
        if row["split"] != "blind":
            continue
        tp += len(supported)
        predicted += len(candidates[key])
        missed += len(omissions)
        if rule != "none":
            start = row["start"]
            text = papers[row["paper_id"]]["text"][start:row["end"]]
            hits = {(h["start"]+start, h["end"]+start, h["estimate"], h["low"], h["high"])
                    for h in extraction.extract(text, rule)}
            found += len(hits.intersection(numeric))
            annotated += len(numeric)
    metrics = report["metrics"]
    metrics.update(precision=_rate(tp, predicted), recall=_rate(tp, tp+missed))
    checks = {"precision": LIMITS["precision"], "recall": LIMITS["recall"]}
    if rule != "none":
        metrics["numeric_recall"] = _rate(found, annotated)
        checks["numeric_recall"] = LIMITS["recall"]
    for task in TASKS:
        values = [votes["links", k] for k, row in links.items() if row["task"] == task]
        key = f"link_accuracy_{task}"
        metrics[key] = _rate(sum(values), len(values))
        checks[key] = LIMITS["link_accuracy"]
    for key, threshold in checks.items():
        if (metrics[key]["denominator"] < LIMITS["min_denominator"]
                or metrics[key]["rate"] < threshold):
            report["blockers"].append(f"insufficient {key}")
    report["quarantined_ids"] = sorted(set().union(*candidates.values()) - approved)
    if linked - approved:
        report["blockers"].append("unapproved linked claims: remove and re-freeze")
    if not report["blockers"]:
        snapshot = {
            "manifest_sha256": report["manifest_sha256"], "binding_sha256": report["binding_sha256"],
            "reviewed_ids": sorted(approved), "review_sha256": _hash(plan),
            "metrics": metrics,
        }
        if plan.get("automatic"):
            snapshot["automatic"] = {
                eid: {"direction": c["direction"], "object": c["object"]}
                for eid, c in plan["automatic"].items()
            }
        report.update(status="passed", passed=True, snapshot={**snapshot, "sha256": _hash(snapshot)})


def run(data: dict) -> dict:
    """Fail closed: a pending, synthetic, malformed or stale audit has no snapshot."""
    real = data.get("mode") == "real" and data.get("synthetic") is False
    report = {
        "status": "blocked", "passed": False, "blockers": [], "snapshot": None,
        "limits": dict(LIMITS),
        "metrics": {}, "cost": {"verified": False, "kind": "unavailable"},
        "binding_sha256": None, "manifest_sha256": None,
    }
    try:
        plan = data.get("evidence_input", {})
        report["cost"] = _cost(plan.get("cost"), real)
        targets = data.get("targets", {})
        _require(real, "real non-synthetic data required")
        _require(targets.get("status") == "passed" and targets.get("valid") is True
                 and not targets.get("blockers"), "validated targets required")
        _require(data.get("overlap", {}).get("status") == "passed", "passed overlap required")
        report["manifest_sha256"] = data["overlap"]["manifest_sha256"]
        _require(plan, "evidence_input and human reviews required")
        prepared = _prepare(data, plan, report)
        passages, candidates, links, _, _ = prepared
        votes = _resolve(plan, passages, candidates, links, report)
        _score(plan, report, votes, *prepared)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        report["blockers"].append(str(exc) if isinstance(exc, ValueError)
                                  else "missing or malformed evidence input")
    return report
