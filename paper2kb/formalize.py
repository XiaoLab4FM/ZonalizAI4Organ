"""Compile evidence into fixed, non-executable operator templates for simulation."""

from pathlib import Path

from . import rules
from .catalog import FORMULAS
from .extractors import definitions
from .ingest import sha256
from .overlap import _digest


# Source definitions do not specify our channels, grouping, scale or endpoints.
ADAPTATIONS = {
    "nucleus_width_length": {
        "id": "msc.nucleus_width_length.v1", "channels": {"B": "DAPI"}, "input_unit": "px",
        "output_unit": "1", "aggregation": "同一有效非边界核先取宽长比，再按视野平均。",
        "scale": "只用 DAPI 亮区近似核；同尺度、等比像素。无有效核时拒用。",
    },
    "glcm_contrast": {
        "id": "texture.glcm_contrast.v1", "channels": {"A": "brightfield", "B": "Actin"},
        "input_unit": "pairs", "output_unit": "level^2",
        "aggregation": "水平与垂直邻接对按频数加权；A 按可见日平均，B 按视野取值。",
        "scale": "8 位灰度分 16 级，间距 1 像素。各通道尺度独立；缺方向或无有效邻接对时拒用。",
    },
}


def _review(bundle, reviews):
    """Two independent declarations attest the exact package, not real-world efficacy."""
    if reviews is None:
        return "candidate"
    if (not isinstance(reviews, list) or len(reviews) != 2
            or not any(bundle["rules"].values())):
        raise ValueError("审核须针对非空规则包提供两条独立记录")
    people = set()
    for vote in reviews:
        if (not isinstance(vote, dict) or not rules._text(vote.get("reviewer"))
                or vote.get("human") is not True or vote.get("independent") is not True
                or vote.get("status", "approved") != "approved"
                or vote.get("decision") != "approve"
                or vote.get("binding_sha256") != bundle["binding_sha256"]):
            raise ValueError("审核不完整、未一致同意或绑定已过期")
        people.add(vote["reviewer"].casefold())
    if len(people) != 2:
        raise ValueError("审核人不得重复")
    return "approved"


def review_template(bundle):
    return [{"status": "pending", "reviewer": "", "human": False, "independent": False,
             "decision": None, "binding_sha256": bundle["binding_sha256"]} for _ in range(2)]


def _reference(paper, claim):
    if paper["doi"]:
        url = f"https://doi.org/{paper['doi']}"
    elif paper["pmcid"]:
        url = f"https://pmc.ncbi.nlm.nih.gov/articles/{paper['pmcid']}/"
    else:
        url = f"https://pubmed.ncbi.nlm.nih.gov/{paper['pmid']}/"
    return {**claim, "file_sha256": paper["file_sha256"], "license": paper["license"],
            "authors": paper["authors"], "license_url": paper["license_url"], "changes": paper["changes"],
            "family": paper["family"], "version": paper["version"], "url": url,
            "locator": f"{paper['title']} · {claim['section']} [{claim['start']}, {claim['end']})"}


def compile_rules(kb, reviews=None, *, scales=None):
    """No lookup by paper, sample or task ID can create an unsupported rule."""
    body = {k: v for k, v in kb.items() if k != "kb_sha256"}
    if kb.get("schema") != "paper2kb.kb.v1" or _digest(body) != kb.get("kb_sha256"):
        raise ValueError("知识库版本或内容摘要不符")
    papers = {paper["id"]: paper for paper in kb["papers"]}
    if any(sha256(p["text"].encode()) != p["text_sha256"] for p in papers.values()):
        raise ValueError("原文内容摘要不符")
    references, sources, skipped = {}, {}, []
    for claim in kb["claims"]:
        paper = papers[claim["paper_id"]]
        start, end = claim["start"], claim["end"]
        if (claim["text_sha256"] != paper["text_sha256"]
                or not 0 <= start < end <= len(paper["text"]) or paper["text"][start:end] != claim["quote"]):
            raise ValueError("原文引用或范围无效")
        concept = claim["concept"]
        prefix = paper["text"][claim["paragraph_start"]:start]
        basis = definitions(claim["quote"], claim["section"], prefix).get(concept)
        if claim["kind"] != "measurement_definition":
            skipped.append({"claim_id": claim["id"], "reason": "not_a_definition"})
        elif concept not in ADAPTATIONS or not basis:
            skipped.append({"claim_id": claim["id"], "reason": "unsupported_or_unverified_definition"})
        else:
            references[claim["id"]] = {**_reference(paper, claim), "basis": basis}
            sources.setdefault(concept, []).append(claim["id"])

    operators, templates, formulas = {}, {"A": {}, "B": {}}, {}
    for concept, ids in sources.items():
        ids.sort(key=lambda cid: references[cid]["basis"] == "named_method_only")
        if references[ids[0]]["basis"] == "named_method_only":
            skipped.extend({"claim_id": cid, "reason": "method_without_formula"} for cid in ids)
            continue
        local = ADAPTATIONS[concept]
        name = local["id"]
        formulas[name] = FORMULAS[name]
        operators[name] = {"claim_ids": ids, "local_assumptions": local}
        for task, channel in local["channels"].items():
            templates[task][name] = {
                "id": name, "claim_id": ids[0], "source": references[ids[0]]["locator"],
                "op": rules.IMAGING[name], "feature": channel, "unit": local["input_unit"],
                "task": task, "scope": rules.SCOPES[task],
            }
    bundle = {
        "catalog_version": "paper2fm.rules.v1", "kb_sha256": kb["kb_sha256"],
        "operators": operators, "rules": templates, "references": references, "formulas": formulas,
        "skipped": skipped, "eligible_for_prediction": False,
        "implementation_sha256": {name: sha256(Path(__file__).with_name(name).read_bytes())
                                  for name in ("formalize.py", "rules.py", "pixels.py", "demo.py",
                                               "imaging.py", "image_inputs.py", "ablations.py", "prepare.py")},
    }
    if scales:
        bundle["mounted_scales"] = {task: sha256(scale.encode()) if scale else None
                                    for task, scale in scales.items()}
        bundle["intensity_mapping"] = "uint8 unchanged; uint16 fixed (value+128)//257"
    bundle["binding_sha256"] = _digest(bundle)
    status = _review(bundle, reviews)
    bundle.update(review_status=status, candidate_only=status != "approved",
                  reviews_sha256=_digest(reviews) if reviews else None)
    return {**bundle, "catalog_sha256": _digest(bundle)}
