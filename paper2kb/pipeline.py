"""Offline paper directory → grounded KB → constrained rule package → synthetic OOF."""

import argparse
import http.client
import json
import sys
from collections import Counter
from pathlib import Path

from . import demo, demo_report, ingest
from .__main__ import _unique_object
from .extractors import KINDS, LocalChat, Offline, build_kb
from .formalize import compile_rules


def run(directory, out, *, extractor=None, seed=42, reviews=None):
    """Run all stages on the same evidence; never fall back to the demo catalog."""
    if out.exists():
        raise FileExistsError("报告目录已存在")
    papers = ingest.read_papers(directory)
    kb = build_kb(papers, extractor or Offline())
    bundle = compile_rules(kb, reviews)
    report, images = demo.experiment(seed=seed, catalog=bundle)
    counts = Counter(claim["kind"] for claim in kb["claims"])
    # Show counterevidence alongside positive toy scores, without treating it
    # as a formula or assigning the paper's result to a local endpoint.
    by_id = {p["id"]: p for p in papers}
    cautions = []
    for claim in kb["claims"]:
        if claim["kind"] == "empirical_claim" and claim["signal"] in (
                "no_improvement_or_nonsignificance", "decrease_or_negative_association"):
            paper = by_id[claim["paper_id"]]
            cautions.append({**claim, "license": paper["license"], "authors": paper["authors"],
                             "title": paper["title"]})
    report["upstream"] = {
        "extractor": kb["extractor"], "kb_sha256": kb["kb_sha256"],
        "papers": len(papers), "families": len({p["family"] for p in papers}),
        "claims": {kind: counts[kind] for kind in KINDS},
        "operators": len(bundle["operators"]), "task_bindings": sum(map(len, bundle["rules"].values())),
        "review_status": bundle["review_status"],
        "cautions": cautions,
    }
    for name in ("ingest.py", "extractors.py", "formalize.py", "pipeline.py"):
        report["config"]["code_sha256"][name] = ingest.sha256(Path(__file__).with_name(name).read_bytes())
    out.mkdir(mode=0o700, parents=True)
    for name, artifact in (("kb.json", kb), ("fm_rules.json", bundle)):
        with (out / name).open("x", encoding="utf-8") as stream:
            json.dump(artifact, stream, ensure_ascii=False, indent=2, allow_nan=False)
    demo_report.write(report, images, out)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="从论文目录生成有原文依据的候选规则，再跑合成影像对照。",
                                     allow_abbrev=False)
    parser.add_argument("--papers", type=Path, default=Path("papers"), help="平铺的 JATS XML、MD、TXT 目录")
    parser.add_argument("--out", type=Path, default=Path("outputs/pipeline"), help="新的输出目录，拒绝覆盖")
    parser.add_argument("--seed", type=int, default=42, help="合成图像种子，不影响知识抽取")
    parser.add_argument("--extractor", choices=("offline", "local-chat"), default="offline")
    parser.add_argument("--base-url", help="仅限本机 OpenAI 兼容服务，如 http://127.0.0.1:8000/v1")
    parser.add_argument("--model", help="本机已加载的模型名")
    parser.add_argument("--reviews", type=Path, help="可选：绑定本次规则包的两条独立审核记录")
    args = parser.parse_args(argv)
    try:
        if args.extractor == "local-chat":
            if not args.base_url or not args.model:
                parser.error("local-chat 需要 --base-url 和 --model")
            extractor = LocalChat(args.base_url, args.model)
        else:
            if args.base_url or args.model:
                parser.error("指定模型需显式启用 --extractor local-chat")
            extractor = Offline()
        reviews = None
        if args.reviews:
            reviews = json.loads(args.reviews.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
            if not isinstance(reviews, list):
                parser.error("审核输入须为 JSON 数组")
        report = run(args.papers, args.out, extractor=extractor, seed=args.seed, reviews=reviews)
    except FileExistsError:
        parser.error("输出目录已存在，请以 --out 指定新目录。")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        parser.error(str(exc))
    print(demo_report.summary(report))
    print("证据与规则：", args.out / "kb.json", args.out / "fm_rules.json")
    print("报告：", args.out / "report.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
