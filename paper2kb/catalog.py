"""Load the bundled, unreviewed measurement methods, not training examples.

``load_catalog()["rules"][task][operator_id]`` is a template for rules.evaluate.
Bind ``scale_id`` from the acquisition protocol before evaluation. The catalog
digest identifies the curated source records and original rule definitions,
not an approved evidence snapshot or the caller's acquisition settings.
"""

import json
from pathlib import Path

from . import rules
from .__main__ import _unique_object


_CATALOG = Path(__file__).resolve().parents[1] / "examples" / "feature_rules.json"
# Pin the source-to-operator mappings even if a modified file is rehashed.
_V1_SHA256 = "02ad0bd00f6be94f51c4053e98101d8f90969f917974584b29dfea1d1d09a8d2"
FORMULAS = {
    "msc.nucleus_width_length.v1": "视野均值 = meanₖ(核宽ₖ / 核长ₖ)",
    "texture.glcm_contrast.v1": "对比度 = Σᵢⱼ nᵢⱼ(i − j)² / Σᵢⱼ nᵢⱼ（横竖有效邻接对合计）",
}


def load_catalog() -> dict:
    """Return JSON-ready method templates and provenance, or raise ValueError."""
    try:
        source = json.loads(_CATALOG.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        refs = source["references"]
        templates = {task: {} for task in rules.SCOPES}
        for entry in source["examples"]:
            rule = entry["rule"]
            task, name = rule["task"], rule["id"]
            ref = refs[rule["claim_id"]]
            if ref["role"] != "measurement" or not all(
                rules._text(value) for value in (rule["source"], ref["locator"], ref["url"])
            ):
                raise ValueError("measurement citation required")
            if (rule["scope"] != rules.SCOPES[task] or rule["op"] != rules.IMAGING[name]
                    or name in templates[task]):
                raise ValueError("duplicate or incompatible measurement rule")
            # Do not carry a fixture's scale, row, or expected output into a run.
            templates[task][name] = {k: v for k, v in rule.items() if k != "scale_id"}
        digest = rules.candidate_digest(source)
        if (source["catalog_version"] != "feature-rules.v1" or source["review_status"] != "unreviewed"
                or digest != source["catalog_sha256"] or digest != _V1_SHA256):
            raise ValueError("changed or unsupported measurement catalog")
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("missing or malformed measurement catalog") from exc

    return {
        "catalog_version": source["catalog_version"], "catalog_sha256": digest,
        "review_status": source["review_status"], "scope_note": source["scope_note"],
        "references": refs, "rules": templates,
        "formulas": dict(FORMULAS),
        "candidate_only": True, "eligible_for_prediction": False,
    }
