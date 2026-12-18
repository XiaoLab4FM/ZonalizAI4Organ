"""Audit development links locally, without outcomes or held-out features.

Real inputs extend examples/smoke.json with:

* search: {"query": str, "searched_at": ISO timestamp with UTC offset};
  each paper needs screening_reason and date (public date of this version).
  Include a pmid or doi string alongside each local paper id.
* excluded_families: [family], label_sources: [paper_id], answer_edges:
  [[concept, object]], aliases: {alias: canonical}, vocabulary_date: ISO date.
  Declare empty lists/maps explicitly. Optional graph_date uses the same cutoff.
* Each task declares link_fields: {"concepts": ["x"], "context": ["x"]},
  the available raw fields from which each retrieval input was derived.
  This is an upstream provenance declaration, not a check of the derivation.
* Predeclare tasks.<task>.evidence_scope with exact, normalized context
  (imaging protocol), object (population), endpoint and window (input and
  outcome timing) IDs. These are protocol metadata, never sample outcomes.
  Claims must carry the same four IDs; a row's context must also match.
* Optional paper.derivative_of is a same-family parent paper id. paper.retracted and
  claim.is_answer exclude that paper or that edge (in either direction).

Exact matches tie-break by claim id. Links cover all dev rows; audit estimates
and the shared set use one row per group, up to 50 groups per task. No fitting.
shared_ids records potential review reuse. Only variable_shared_ids can distinguish
samples in both tasks; variation alone is not evidence of predictive value.
Disjoint scopes rule out shared endpoint claims by definition, not by experiment.
"""

import hashlib
import json
from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime


TASKS = ("A", "B")
AUDIT_SIZE = 50
TOP_K = 5
SCOPE_FIELDS = {"context", "object", "endpoint", "window"}


def _digest(value):
    """Hash a JSON value reproducibly, including after saving and reloading it."""
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _day(value):
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _text(value):
    missing = {"", "?", "unknown", "n/a", "tbd", "null", "未知", "待确认"}
    return isinstance(value, str) and value.strip().casefold() not in missing


def _strings(values):
    return isinstance(values, list) and all(_text(x) for x in values)


def _index(rows, name):
    indexed = {}
    for row in rows:
        key = row.get("id")
        if not _text(key) or key in indexed:
            raise ValueError(f"invalid or duplicate {name} id")
        indexed[key] = row
    return dict(sorted(indexed.items()))


def _policy(data, demo):
    cutoff = _day(data.get("cutoff"))
    if not cutoff:
        raise ValueError("missing or invalid cutoff")
    targets = data.get("targets", {})
    if not demo and (targets.get("status") != "passed" or targets.get("valid") is not True
                     or targets.get("blockers") or targets.get("synthetic")):
        raise ValueError("real audit requires validated targets")

    policy = {"cutoff": data["cutoff"], "link_fields": {}}
    for field in ("excluded_families", "label_sources", "answer_edges", "aliases"):
        if not demo and field not in data:
            raise ValueError(f"missing {field}")
        policy[field] = data.get(field, {} if field == "aliases" else [])
    if not all(_strings(policy[k]) for k in ("excluded_families", "label_sources")):
        raise ValueError("invalid exclusion list")
    aliases = policy["aliases"]
    if not isinstance(aliases, dict) or not all(_text(k) and _text(v) for k, v in aliases.items()):
        raise ValueError("invalid aliases")
    edges = policy["answer_edges"]
    if not isinstance(edges, list) or not all(_strings(e) and len(e) == 2 for e in edges):
        raise ValueError("invalid answer_edges")
    for field in ("vocabulary_date", "graph_date"):
        if field in data or (field == "vocabulary_date" and not demo):
            day = _day(data.get(field))
            if not day or day >= cutoff:
                raise ValueError(f"missing or late {field}")
            policy[field] = data[field]
    if not demo:
        search = data.get("search", {})
        if not _text(search.get("query")) or not _text(search.get("searched_at")):
            raise ValueError("missing search provenance")
        try:
            timestamp = datetime.fromisoformat(search["searched_at"])
        except ValueError:
            raise ValueError("invalid search timestamp") from None
        if timestamp.tzinfo is None:
            raise ValueError("search timestamp requires a UTC offset")
        policy["search"] = {k: search[k] for k in ("query", "searched_at")}
    cards = data["tasks"]
    scoped = (not demo or any("evidence_scope" in cards[t] for t in TASKS)
              or any("endpoint" in c or "window" in c for c in data["claims"]))
    policy["evidence_scope"] = {}
    for task in TASKS:
        card = cards[task]
        if scoped:
            scope = card.get("evidence_scope")
            if (not isinstance(scope, dict) or set(scope) != SCOPE_FIELDS
                    or not all(_text(value) for value in scope.values())):
                raise ValueError(f"{task}: missing or invalid evidence_scope")
            policy["evidence_scope"][task] = scope
        fields = card.get("link_fields", {})
        if set(fields) != {"concepts", "context"}:
            raise ValueError(f"{task}: invalid link_fields")
        allowed = set(card["available_fields"]) - set(card["forbidden_fields"]) - {"label"}
        for key, names in fields.items():
            if not names or not _strings(names) or not set(names) <= allowed:
                raise ValueError(f"{task}: missing or forbidden link_fields.{key}")
        policy["link_fields"][task] = fields
    return policy


def _development(samples):
    dev, held_out = [], set()
    for row in samples:
        if not _text(row.get("group")) or not _text(row.get("split")):
            raise ValueError("missing split or group")
        if row["split"] == "dev":
            if row["task"] not in TASKS or not _day(row.get("date")):
                raise ValueError("invalid development task or prediction date")
            dev.append(row)
        else:
            held_out.add(row["group"])
    if any(row["group"] in held_out for row in dev):
        raise ValueError("group crosses development and held-out splits")
    return _index(dev, "development sample")


def _screen(papers, claims, policy, demo):
    """Screen before deduplication and ranking, including raw-passage leakage."""
    excluded = {"papers": {}, "claims": {}}
    blocked_families = set(policy["excluded_families"])
    for pid in policy["label_sources"]:
        if pid in papers:
            blocked_families.add(papers[pid].get("family"))
    if len(papers) > 100:
        raise ValueError("more than 100 papers")
    cutoff = _day(policy["cutoff"])
    for pid, p in papers.items():
        reason = None
        if not all(_text(p.get(k)) for k in ("family", "version", "license", "text")):
            reason = "missing_source_metadata"
        elif not demo and (not _text(p.get("screening_reason"))
                           or p["license"].strip().casefold() == "synthetic"
                           or not (_text(p.get("pmid")) or _text(p.get("doi")))):
            reason = "unverified_source"
        elif p["family"] in blocked_families:
            reason = "excluded_family"
        elif p.get("retracted"):
            reason = "retracted"
        elif not _day(p.get("date")) or _day(p["date"]) >= cutoff:
            reason = "missing_or_late_version"
        if reason:
            excluded["papers"][pid] = reason

    def canonical(value):
        seen = set()
        while value in policy["aliases"]:
            if value in seen:
                raise ValueError("cyclic aliases")
            seen.add(value)
            value = policy["aliases"][value]
        return value

    def edge(a, b):
        return frozenset((canonical(a), canonical(b)))

    for alias in policy["aliases"]:
        canonical(alias)  # Reject cycles even in unused parts of a frozen dictionary.
    answers = {edge(*pair) for pair in policy["answer_edges"]}
    spans = defaultdict(set)
    unsafe = defaultdict(list)
    for c in claims.values():
        pid, start, end = c["paper_id"], c.get("start"), c.get("end")
        if pid not in papers:
            raise ValueError("unknown claim paper")
        text = papers[pid].get("text") or ""
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(text) or not text[start:end].strip()):
            excluded["papers"].setdefault(pid, "unlocatable_claim")
        else:
            spans[pid].add((start, end))
            if len(spans[pid]) > 12:
                raise ValueError("more than 12 candidate passages per paper")
        if c.get("is_answer"):
            answers.add(edge(c.get("concept"), c.get("object")))

    for pid, p in papers.items():
        seen = {pid}
        while "derivative_of" in p:
            parent = p["derivative_of"]
            if parent not in papers or parent in seen or parent in excluded["papers"]:
                excluded["papers"].setdefault(pid, "excluded_or_unknown_parent")
                break
            if p.get("family") != papers[parent].get("family"):
                excluded["papers"].setdefault(pid, "inconsistent_derivative_family")
            seen.add(parent)
            p = papers[parent]
    for c in claims.values():
        if edge(c.get("concept"), c.get("object")) in answers:
            unsafe[c["paper_id"]].append((c.get("start"), c.get("end")))

    candidates = {}
    scopes = policy["evidence_scope"]
    for eid, c in claims.items():
        pid = c["paper_id"]
        if pid in excluded["papers"]:
            reason = excluded["papers"][pid]
        elif any(c["start"] < hi and c["end"] > lo for lo, hi in unsafe[pid]):
            reason = "answer_passage"
        elif not all(_text(c.get(k)) for k in ("concept", "object", "context")) or (
            type(c.get("direction")) is not int or c["direction"] not in (-1, 0, 1)
        ):
            reason = "incomplete_claim"
        else:
            # Do not let a shared vocabulary term broaden a registered imaging
            # protocol. Eligibility comes before deduplication and top-k ranking.
            tasks = [task for task, scope in scopes.items()
                     if all(c.get(k) == v for k, v in scope.items())] if scopes else TASKS
            if not tasks:
                excluded["claims"][eid] = "outside_task_scope"
                continue
            concept = canonical(c["concept"])
            obj = c["object"] if scopes else canonical(c["object"])
            qualifiers = {k: c[k] for k in ("relation", "endpoint", "comparator", "window",
                                             "effect_type", "unit", "measurement") if k in c}
            identity = _digest([concept, obj, c["direction"], c["context"],
                                papers[pid]["family"], qualifiers])
            candidates[eid] = (concept, c["context"], identity, tasks)
            continue
        excluded["claims"][eid] = reason
    return candidates, excluded, canonical


def _summarize(links):
    """Every linked ID is already the unique representative of its identity."""
    coverage = {}
    used = {}
    universal = set()
    for task, rows in links.items():
        signatures = [frozenset(hits) for hits in rows.values()]
        covered = sum(bool(s) for s in signatures)
        used[task] = set().union(*signatures)
        if signatures:
            universal.update(frozenset.intersection(*signatures))
        coverage[task] = {
            "covered": covered,
            "total": len(rows),
            "rate": covered / len(rows) if rows else None,
            "constant": bool(covered) and len(set(signatures)) == 1,
            "hit_count_constant": len({len(s) for s in signatures}) == 1,
            "unique_claims": len(used[task]),
        }
    shared = used["A"] & used["B"]
    return coverage, sorted(shared), sorted(shared - universal), len(used["A"] | used["B"])


def _link(dev, candidates, canonical, policy):
    links = {task: {} for task in TASKS}
    groups = {task: {} for task in TASKS}
    representatives = {}
    by_input = defaultdict(list)
    for eid, (concept, context, identity, tasks) in candidates.items():
        if identity not in representatives:
            representatives[identity] = eid
            for task in tasks:
                by_input[task, concept, context].append(eid)

    for sid, row in dev.items():
        task = row["task"]
        if _day(row["date"]) < _day(policy["cutoff"]):
            raise ValueError("development prediction predates the knowledge cutoff")
        groups[task].setdefault(row["group"], sid)
        links[task][sid] = []
        fields = policy["link_fields"][task]
        if any(row["features"].get(key) in (None, "") for keys in fields.values() for key in keys):
            continue
        if not _text(row.get("context")) or not _strings(row.get("concepts")):
            continue
        hits = {eid for concept in row["concepts"]
                for eid in by_input[task, canonical(concept), row["context"]]}
        links[task][sid] = sorted(hits)[:TOP_K]

    # Fixed group hash avoids taking an input-order or label-selected prefix.
    audit = {}
    for task, units in groups.items():
        ids = [units[g] for g in sorted(units, key=_digest)[:AUDIT_SIZE]]
        audit[task] = {sid: links[task][sid] for sid in ids}
    return links, audit, representatives


def _audit(data):
    demo = data.get("mode") == "demo" and data.get("synthetic") is True
    if not demo and not (data.get("mode") == "real" and data.get("synthetic") is False):
        raise ValueError("inconsistent mode and synthetic flag")
    policy = _policy(data, demo)
    dev = _development(data["samples"])
    papers = _index(data["papers"], "paper")
    claims = _index(data["claims"], "claim")
    candidates, excluded, canonical = _screen(papers, claims, policy, demo)
    links, audit, representatives = _link(dev, candidates, canonical, policy)
    coverage, shared, variable_shared, unique = _summarize(audit)
    blockers = []
    for task, counts in coverage.items():
        if counts["total"] < AUDIT_SIZE:
            blockers.append(f"{task}: fewer than {AUDIT_SIZE} independent development units")
        if not counts["covered"]:
            blockers.append(f"{task}: no applicable evidence")
        if counts["constant"]:
            blockers.append(f"{task}: constant evidence")
    scopes = policy["evidence_scope"]
    differences = sorted(k for k in SCOPE_FIELDS if scopes and scopes["A"][k] != scopes["B"][k])
    if differences:
        blockers.append("disjoint claim scopes by definition")
    elif not shared:
        blockers.append("no shared evidence")
    elif not variable_shared:
        blockers.append("no shared evidence varies in both tasks")
    status = "synthetic" if demo else ("blocked" if blockers else "passed")

    sources = {}
    for pid, paper in papers.items():
        sources[pid] = {k: paper[k] for k in (
            "pmid", "doi", "family", "version", "date", "license", "screening_reason",
            "derivative_of", "retracted"
        ) if k in paper}
        sources[pid]["text_sha256"] = hashlib.sha256((paper.get("text") or "").encode()).hexdigest()
    provenance = {}
    for eid, claim in claims.items():
        item = {"paper_id": claim["paper_id"], "start": claim.get("start"),
                "end": claim.get("end"), "claim_sha256": _digest(claim)}
        if eid in candidates:
            identity = candidates[eid][2]
            item.update(identity_sha256=identity, representative=representatives[identity])
        provenance[eid] = item
    manifest = {
        "schema": "paper2kb.overlap.v2", "synthetic": demo, "frozen": status == "passed",
        "policy": policy, "top_k": TOP_K, "audit_size": AUDIT_SIZE,
        "papers": sources, "claims": provenance, "exclusions": excluded,
        "dev_inputs_sha256": _digest({
            sid: [row["task"], row["group"], row["date"], row.get("concepts"), row.get("context"),
                  {key: row["features"].get(key)
                   for keys in policy["link_fields"][row["task"]].values() for key in keys}]
            for sid, row in dev.items()
        }),
        "audit_ids": {task: list(rows) for task, rows in audit.items()},
        "links": links, "coverage": coverage, "shared_ids": shared,
        "variable_shared_ids": variable_shared, "scope_differences": differences, "blockers": blockers,
    }
    return {"status": status, "synthetic": demo, "blockers": blockers, "links": links, "coverage": coverage,
            "shared_ids": shared, "variable_shared_ids": variable_shared, "unique_claims": unique,
            "duplicate_reviews_saved": len(shared), "scope_differences": differences,
            "manifest": deepcopy(manifest), "manifest_sha256": _digest(manifest)}


def run(data: dict) -> dict:
    """Return a JSON-ready snapshot. Invalid policies never produce usable links."""
    try:
        return _audit(data)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "invalid overlap input"
        return {"status": "blocked", "blockers": [reason], "links": {"A": {}, "B": {}},
                "shared_ids": [], "variable_shared_ids": [], "coverage": {},
                "manifest": None, "manifest_sha256": None}
