"""Offline **candidate** measurements only. No image access or prediction hook.

evaluate(rule, row, data=None) requires:

* rule: id, claim_id (local citation key), task, scope (the four normalized
  evidence_scope IDs), unit and op. Optional source is a citation/locator.
  For <, <=, ==, >=, > supply feature and an explicit numeric threshold.
  For ratio supply numerator and denominator field names, no threshold;
  both operands must have the declared unit. The result is not a percentage.
  For the two fixed imaging operators see examples/feature_rules.json.
  Nucleus dimensions are paired in one record at a single isotropic scale.
  Texture bins are [axis, level_i, level_j, valid_pair_count].
* row: id, task, scope, features: {field: {value, unit, source}}. source is
  a de-identified measurement provenance ID. Supply only pre-approved fields.
* Optional data["tasks"] additionally enforces the task's registered fields
  and scope. Source IDs are declarations; this cannot verify their derivation.

Results are research candidates, never approved features or outcomes. A source
reference is not a review, and the caller cannot opt into formal use with a flag.
"""

from __future__ import annotations

import math
import operator
import re
import unicodedata
from copy import deepcopy

from .overlap import SCOPE_FIELDS, TASKS, _digest


COMPARISONS = {"<": operator.lt, "<=": operator.le, "==": operator.eq,
               ">=": operator.ge, ">": operator.gt}
IMAGING = {
    "msc.nucleus_width_length.v1": "nucleus_width_length",
    "texture.glcm_contrast.v1": "glcm_contrast",
}
SCOPES = {
    "A": {"context": "brightfield", "object": "iPSC-CM", "endpoint": "ever_beat",
          "window": "D0-3_to_D10+"},
    "B": {"context": "DAPI+Actin", "object": "MSC", "endpoint": "Ki67_fraction",
          "window": "concurrent"},
}


def _text(value):
    return (isinstance(value, str) and value == value.strip()
            and value.casefold() not in {"", "?", "null", "unknown", "n/a", "未知", "待确认"})


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _forbidden(value, task):
    # Guard known label/late-input names even if a caller renames the field
    # but retains its origin. An allowlist must still be enforced upstream.
    text = unicodedata.normalize("NFKC", value).casefold()
    key = "".join(c for c in text if c.isalnum())
    if any(term in key for term in ("snr", "signaltonoise", "ch3", "channel3", "ki67",
                                    "positivenuclei", "nucleuscount", "fractiondetectable",
                                    "label", "beat", "信噪比", "标签", "跳动", "曾跳")):
        return True
    return task == "A" and bool(re.search(r"(?:day|d)(?:[4-9]|\d{2,})(?!\d)", text))


def _nuclei(item):
    if (item["channel"] != "DAPI" or item["mask_source"] != "DAPI_only"
            or item["isotropic_pixels"] is not True or item["unit"] != "px"):
        raise ValueError("invalid_mask_or_scale")
    ids, ratios = set(), []
    for nucleus in item["value"]:
        if (set(nucleus) != {"id", "width", "length", "valid", "boundary"}
                or not _text(nucleus["id"]) or nucleus["id"] in ids
                or nucleus["valid"] is not True or nucleus["boundary"] is not False):
            raise ValueError("invalid_or_boundary_nucleus")
        ids.add(nucleus["id"])
        width, length = nucleus["width"], nucleus["length"]
        if not (_number(width) and _number(length) and 0 < width <= length):
            raise ValueError("invalid_nuclear_dimensions")
        ratios.append(width / length)
    # Field-level aggregation is a project choice, not a literature effect.
    return math.fsum(ratios) / len(ratios), "1"


def _contrast(item):
    if (item["unit"] != "pairs" or item["levels"] != 16
            or type(item["distance_px"]) is not int or item["distance_px"] != 1
            or item["valid_pairs_only"] is not True
            or item["mask_source"] not in ("none", item["channel"] + "_only")):
        raise ValueError("invalid_pair_protocol")
    axes = set()
    total = weight = 0
    for axis, i, j, count in item["value"]:
        if (axis not in ("h", "v") or any(type(x) is not int for x in (i, j, count))
                or not (0 <= i < 16 and 0 <= j < 16 and count > 0)):
            raise ValueError("invalid_pair_bin")
        axes.add(axis)
        total += (i - j) ** 2 * count
        weight += count
    if len(axes) != 2:
        raise ValueError("missing_pair_axis")
    return total / weight, "level^2"


def _imaging(rule, item):
    task = rule["task"]
    if (rule["scope"] != SCOPES[task] or item["channel"] != rule["feature"]
            or not _text(rule.get("source"))
            or not _text(rule["scale_id"]) or rule["scale_id"] != item["scale_id"]
            or not isinstance(item["value"], list) or not item["value"]):
        raise ValueError("invalid_imaging_provenance")
    if task == "A":
        if (item["channel"] != "brightfield" or type(item["day"]) is not int
                or item["day"] not in range(4)):
            raise ValueError("outside_input_window_or_channel")
    elif item["channel"] not in ("DAPI", "Actin"):
        raise ValueError("forbidden_channel")
    fields = {"channel", "mask_source", "scale_id", "source", "unit", "value"}
    if task == "A":
        fields.add("day")
    if rule["op"] == "nucleus_width_length":
        if set(item) != fields | {"isotropic_pixels"}:
            raise ValueError("invalid_nucleus_metadata")
        return _nuclei(item)
    if set(item) != fields | {"levels", "distance_px", "valid_pairs_only"}:
        raise ValueError("invalid_texture_metadata")
    return _contrast(item)


def _compute(rule, row, data, trace):
    task, scope, op = rule["task"], rule["scope"], rule["op"]
    if task not in TASKS or row["task"] != task or row.get("split", "dev") != "dev":
        raise ValueError("outside_task")
    if (not isinstance(scope, dict) or set(scope) != SCOPE_FIELDS
            or not all(_text(v) for v in scope.values()) or row["scope"] != scope):
        raise ValueError("scope_mismatch")
    if not all(_text(v) for v in (rule["id"], rule["claim_id"], rule["unit"], row["id"])):
        raise ValueError("missing_provenance")
    if "source" in rule and not _text(rule["source"]):
        raise ValueError("missing_provenance")
    if rule["id"] in IMAGING:
        if op != IMAGING[rule["id"]]:
            raise ValueError("operator_mismatch")
        keys = ("feature", "scale_id")
    elif op == "ratio":
        keys = ("numerator", "denominator")
    elif op in COMPARISONS:
        keys = ("feature", "threshold")
        if not _number(rule.get("threshold")):
            raise ValueError("invalid_threshold")
    else:
        raise ValueError("unsupported_operator")
    if rule.keys() - {"id", "claim_id", "source", "task", "scope", "unit", "op", *keys}:
        raise ValueError("unexpected_rule_field")
    trace["rule"] = deepcopy(rule)
    trace["sample_id"] = row["id"]
    allowed = None
    if data is not None:
        card = data["tasks"][task]
        if card["evidence_scope"] != scope:
            raise ValueError("scope_mismatch")
        allowed = set(card["available_fields"]) - set(card["forbidden_fields"])

    def read(key):
        name = rule[key]
        if not _text(name) or _forbidden(name, task) or (allowed is not None and name not in allowed):
            raise ValueError("forbidden_input")
        item = row["features"].get(name)
        if not isinstance(item, dict) or not _text(item.get("source")):
            raise ValueError("missing_measurement_or_source")
        if _forbidden(item["source"], task):
            raise ValueError("forbidden_source")
        if item.get("unit") != rule["unit"]:
            raise ValueError("unit_mismatch")
        if rule["id"] in IMAGING:
            value, unit = _imaging(rule, item)
            trace["inputs"][name] = deepcopy(item)
            return value, unit
        if set(item) != {"value", "unit", "source"} or not _number(item.get("value")):
            raise ValueError("invalid_measurement")
        trace["inputs"][name] = {k: item[k] for k in ("value", "unit", "source")}
        return item["value"]

    if rule["id"] in IMAGING:
        value, unit = read("feature")
        return "computed", value, unit
    if op == "ratio":
        numerator, denominator = read("numerator"), read("denominator")
        if denominator <= 0:
            raise ValueError("invalid_denominator")
        value = numerator / denominator
        if not _number(value):
            raise ValueError("nonfinite_result")
        return "computed", value, "1"
    value = COMPARISONS[op](read("feature"), rule["threshold"])
    return "satisfied" if value else "unsatisfied", value, "boolean"


def evaluate(rule: dict, row: dict, *, data: dict | None = None) -> dict:
    """Return an auditable value or unknown, never impute or execute expressions."""
    result = {"status": "unknown", "value": None, "unit": None, "reason": None,
              "trace": {"inputs": {}}, "candidate_only": True, "eligible_for_prediction": False}
    try:
        status, value, unit = _compute(rule, row, data, result["trace"])
        result.update(status=status, value=value, unit=unit)
    except ValueError as exc:
        result["reason"] = str(exc)
    except (KeyError, TypeError, AttributeError, ArithmeticError):
        result["reason"] = "invalid_or_missing_input"
    return result


def candidate_digest(catalog: dict) -> str:
    """Canonical UTF-8 JSON SHA-256, excluding synthetic measurements and outputs."""
    content = {k: catalog[k] for k in ("catalog_version", "review_status", "scope_note", "references")}
    content["rules"] = [{"rule": item["rule"], "motivation": item.get("motivation")}
                        for item in catalog["examples"]]
    return _digest(content)


def audit_candidates(catalog: dict, data: dict) -> dict:
    """Compare measurement requirements with declared development field names only.

    A channel name or image-presence flag is not a measured quantity. A
    declaration is not proof that measurements exist for individual samples.
    """
    digest = candidate_digest(catalog)
    if catalog["catalog_sha256"] != digest or catalog["review_status"] != "unreviewed":
        raise ValueError("changed or invalid candidate catalog")
    inventory = {}
    for task in TASKS:
        card = data["tasks"][task]
        if card["evidence_scope"] != SCOPES[task]:
            raise ValueError("unexpected task scope")
        inventory[task] = sorted(set(card["available_fields"]) - set(card["forbidden_fields"]))
    rows = []
    operators = {task: set() for task in TASKS}
    for item in catalog["examples"]:
        rule = item["rule"]
        task, operator_id = rule["task"], rule["id"]
        ref = catalog["references"][rule["claim_id"]]
        if (ref["role"] != "measurement" or rule["scope"] != SCOPES[task]
                or IMAGING[operator_id] != rule["op"]):
            raise ValueError("inapplicable measurement reference")
        required = ("DAPI.paired_nucleus_dimensions_px" if rule["op"] == "nucleus_width_length"
                    else rule["feature"] + ".glcm16_hv_1px_pairs")
        rows.append({"task": task, "operator": operator_id, "reference": rule["claim_id"],
                     "required": required, "reason": ref["screening"][task],
                     "status": "declared_only" if required in inventory[task] else "missing_measurement"})
        operators[task].add(operator_id)
    return {
        "catalog_version": catalog["catalog_version"], "catalog_sha256": digest,
        "audit_input_sha256": _digest([digest, SCOPES, inventory]),
        "measurements": rows, "shared_operators": sorted(operators["A"] & operators["B"]),
        "scope_differences": sorted(k for k in SCOPE_FIELDS if SCOPES["A"][k] != SCOPES["B"][k]),
        "endpoint_claim_overlap": "disjoint_by_definition",
        "candidate_only": True, "frozen": False, "eligible_for_prediction": False,
    }
