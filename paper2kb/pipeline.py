"""Offline paper directory → grounded KB → constrained rules → grouped image controls."""

import argparse
import csv
import http.client
import json
import sys
from collections import Counter
from pathlib import Path

from . import demo, demo_report, image_inputs, ingest, pixels, prepare
from .__main__ import _unique_object
from .extractors import KINDS, LocalChat, Offline, build_kb
from .formalize import compile_rules, review_template
from .manifests import ManifestError


def run(directory, out, *, extractor=None, seed=42, reviews=None, mounts=None,
        allow_candidate_eval=False, template=None):
    """Run all stages on the same evidence; never fall back to the demo catalog."""
    if out.exists():
        raise FileExistsError("报告目录已存在")
    papers = ingest.read_papers(directory)
    kb = build_kb(papers, extractor or Offline())
    scales = {task: mount["scale_id"] for task, mount in (mounts or {}).items()}
    bundle = compile_rules(kb, reviews, scales=scales)
    if template and template.exists():
        raise FileExistsError("复核模板已存在")
    report, images = demo.experiment(seed=seed, catalog=bundle, mounts=mounts,
                                     allow_candidate_eval=allow_candidate_eval, controlled=True)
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
    if template:
        template.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with template.open("x", encoding="utf-8") as stream:
            json.dump(review_template(bundle), stream, indent=2)
    return report


def _mounts(args):
    specs = {}
    for task, prefix in (("A", "ipsc"), ("B", "msc")):
        manifest, root, scale = (getattr(args, f"{prefix}_{key}") for key in ("manifest", "images", "scale_id"))
        if manifest or root or scale is not None:
            if not (manifest and root and args.allow_local):
                raise ValueError(f"须配对提供 --allow-local、--{prefix}-manifest 和 --{prefix}-images")
            if scale is not None and (not scale.strip() or scale != scale.strip() or
                                      scale in pixels.SCALE_IDS.values() or not prepare._group(scale)):
                raise ValueError("请声明经核实的本地 scale_id，不要使用未知值或合成尺度。")
            specs[task] = manifest, root, scale
    if not specs and (args.allow_local or args.allow_candidate_eval):
        raise ValueError("本地开关必须与明确的挂载参数配合使用。")
    if args.allow_candidate_eval and args.reviews:
        raise ValueError("候选探索与正式复核不能同时启用。")
    if (args.allow_candidate_eval or args.reviews) and not all(scale for _, _, scale in specs.values()):
        raise ValueError("挂载规则评估须为每项任务声明 scale_id。")
    mounts, seen = {}, set()
    for task, (manifest, root, scale) in specs.items():
        if args.out.resolve().is_relative_to(root.resolve()):
            raise ValueError("报告须放在影像根目录之外。")
        rows, synthetic = image_inputs.mount(task, manifest, root, seen=seen)
        mounts[task] = {"rows": rows, "scale_id": scale, "synthetic": synthetic}
    return mounts


def main(argv=None):
    parser = argparse.ArgumentParser(description="从论文生成受限规则并评估影像；默认只使用合成图像。",
                                     allow_abbrev=False)
    parser.add_argument("--papers", type=Path, default=Path("papers"), help="平铺的 JATS XML、MD、TXT 目录")
    parser.add_argument("--out", type=Path, default=Path("outputs/pipeline"), help="新的输出目录，拒绝覆盖")
    parser.add_argument("--seed", type=int, default=42, help="合成图像种子，不影响知识抽取")
    parser.add_argument("--extractor", choices=("offline", "local-chat"), default="offline")
    parser.add_argument("--base-url", help="仅限本机 OpenAI 兼容服务，如 http://127.0.0.1:8000/v1")
    parser.add_argument("--model", help="本机已加载的模型名")
    parser.add_argument("--reviews", type=Path, help="可选：绑定本次规则包的两条独立审核记录")
    parser.add_argument("--write-review-template", type=Path, help="新建绑定当前规则包的待审 JSON")
    parser.add_argument("--allow-local", action="store_true", help="确认有权读取指定影像和清单")
    parser.add_argument("--allow-candidate-eval", action="store_true", help="显式启用未双审探索对照")
    for prefix in ("ipsc", "msc"):
        parser.add_argument(f"--{prefix}-manifest", type=Path, help="CSV 或 paper2kb.images.v1 JSON")
        parser.add_argument(f"--{prefix}-images", type=Path, help="图像相对路径根目录")
        parser.add_argument(f"--{prefix}-scale-id", help="确认等比像素、固定强度映射和一致采集尺度的协议编号")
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
        mounts = _mounts(args)
        report = run(args.papers, args.out, extractor=extractor, seed=args.seed, reviews=reviews,
                     mounts=mounts, allow_candidate_eval=args.allow_candidate_eval,
                     template=args.write_review_template)
    except FileExistsError:
        parser.error("输出目录或复核模板已存在，请指定新路径。")
    except (image_inputs.InputError, ManifestError) as exc:
        parser.error(str(exc))
    except (OSError, ValueError, csv.Error, http.client.HTTPException) as exc:
        if args.allow_local and (isinstance(exc, (OSError, csv.Error, UnicodeError)) or
                                 isinstance(exc, json.JSONDecodeError)):
            parser.error("请检查目录权限、图像文件及清单格式。")
        parser.error(str(exc))
    print(demo_report.summary(report))
    print("证据与规则：", "kb.json、fm_rules.json" if mounts else f"{args.out}/kb.json、{args.out}/fm_rules.json")
    print("报告：", "指定目录中的 report.html" if mounts else args.out / "report.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
