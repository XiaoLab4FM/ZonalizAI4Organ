"""Offline numeric candidates, not verified medical claims (plan §2.1).

Offsets are Python Unicode code points in the original abstract, [start, end).
No network access, endpoint inference or automatic promotion to reviewed claims.
"""

import hashlib
import json
import re
from collections import Counter


PATTERNS = {
    "single": re.compile(r"hazard ratio, (\d+\.\d+); 95% CI, (\d+\.\d+) to (\d+\.\d+)"),
    "frozen": re.compile(
        r"(?:hazard ratio(?: with intensive (?:therapy|treatment)| \[HR\])?|\bHR), "
        r"(\d+\.\d+);? 95% (?:confidence interval(?: \[CI\])?|CI), "
        r"(\d+\.\d+)(?: to |-|, )(\d+\.\d+)", re.I
    ),
    # Post hoc diagnostic: deliberately does NOT distinguish HR from RR.
    "broad": re.compile(
        r"(?<![\d.])(\d+\.\d+)(?:[;,]? 95% (?:confidence interval(?: \[CI\])?|CI),? "
        r"| \(95% CI, |, )(\d+\.\d+)(?: to |-|, )(\d+\.\d+)", re.I
    ),
}


def extract(text, rule="frozen"):
    """Return candidates only. Span starts at the estimate, not its prefix."""
    if rule == "broad":
        text = text.replace("·", ".")  # same length, so offsets are preserved
    hits = []
    for m in PATTERNS[rule].finditer(text):
        estimate, low, high = map(float, m.groups())
        if rule == "broad" and not low <= estimate <= high:
            continue
        hits.append({"start": m.start(1), "end": m.end(3), "estimate": estimate,
                     "low": low, "high": high})
    return hits


def trial_ids(text):
    return sorted({"NCT" + number for number in re.findall(r"\bNCT\s*(\d{8})\b", text)})


def restore_fragments(fragments):
    """Preserve exact offsets and prevent new matches across redacted words."""
    parts = []
    pos = 0
    for start, text in fragments:
        if start < pos:
            raise ValueError("overlapping source fragments")
        parts.extend(["#" * (start - pos), text])
        pos = start + len(text)
    return "".join(parts)


def replay(documents):
    """Score by exact location AND values, counting every unmatched hit.

    Each document supplies `text` or masked `fragments`, `pmid`, `split`, and
    `reference` rows [start, end, estimate, low, high, endpoint] for trial HRs.
    Reference rows are not used by extract(). Repeated values at distinct
    positions stay separate. `broad` was tuned on the original challenge.
    """
    groups = {}
    seen = set()
    study_splits = {}
    for doc in documents:
        if doc["pmid"] in seen:
            raise ValueError("duplicate PMID")
        seen.add(doc["pmid"])
        text = doc["text"] if "text" in doc else restore_fragments(doc["fragments"])
        trials = trial_ids(text)
        if "trials" in doc and trials != doc["trials"]:
            raise ValueError("source trial ID mismatch")
        for trial in trials:
            if study_splits.setdefault(trial, doc["split"]) != doc["split"]:
                raise ValueError("trial crosses replay splits")
        expected = Counter(tuple(row[:5]) for row in doc["reference"])
        group = groups.setdefault(doc["split"], {
            "documents": 0, "reference": 0,
            "rules": {r: {"matched": 0, "candidates": 0} for r in PATTERNS},
        })
        group["documents"] += 1
        group["reference"] += sum(expected.values())
        for rule, stats in group["rules"].items():
            hits = extract(text, rule)
            observed = Counter((h["start"], h["end"], h["estimate"], h["low"], h["high"])
                               for h in hits)
            stats["matched"] += sum((observed & expected).values())
            stats["candidates"] += sum(observed.values())
    return groups


def rules_digest():
    payload = {name: [p.pattern, p.flags] for name, p in PATTERNS.items()}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Offline trial HR/95% CI candidate replay")
    parser.add_argument("fixture", type=Path, help="tests/fixtures/evidence/pubmed.json")
    fixture = json.loads(parser.parse_args().fixture.read_text(encoding="utf-8"))
    if rules_digest() != fixture["patterns_sha256"]:
        parser.error("patterns changed since the reference exercise")
    print(json.dumps({"target": fixture["target"], "results": replay(fixture["documents"])},
                     indent=2, ensure_ascii=False))
