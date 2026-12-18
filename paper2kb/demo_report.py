"""Deterministic offline report; only in-memory generated fixtures get thumbnails."""

import base64
import csv
import json
import struct
import zlib
from html import escape


NAMES = {
    "train_prevalence": "训练折阳性率", "mask_lr": "四日有图记录", "d3_lr": "仅 D3 有无图",
    "image_lr": "仅灰度特征", "mask_image_lr": "灰度 + 有图记录",
    "train_median": "训练折中位数", "dapi_ridge": "仅 DAPI", "actin_ridge": "仅 Actin",
    "dapi_actin_ridge": "DAPI + Actin",
}
RULE_NAMES = {"brightfield": "明场纹理", "Actin": "Actin 纹理", "DAPI": "核宽长比"}
METRICS = {"A": ("balanced_accuracy", "平衡准确率", "越高越好"),
           "B": ("mae_percentage_points", "MAE（百分点）", "越低越好")}


def fmt(value, signed=False):
    return "不可估" if value is None else format(value, "+.4f" if signed else ".4f")


def _mode(report):
    if report["mode"] == "generated":
        return f"合成演示 · 种子 {report['config']['seed']}"
    return "合成文件回放" if report["synthetic"] else "本地开发集 · 仅探索"


def _arm(result, name):
    if name != "with_rules":
        return NAMES[name]
    added = "、".join(RULE_NAMES[channel] for channel in result["protocol"]["included_rules"])
    return f"基线 + {added}" if added else "无可用候选值"


def _measurement_notes(result):
    for channel, detail in result["measurements"].items():
        usage = detail["usage"]
        label = RULE_NAMES[channel]
        if usage == "audit_only":
            yield f"{label}：仅核对，不入模。未评估规则适用性。"
            continue
        if usage == "no_definition":
            yield f"{label}：本次文献没有编译出对应规则，未入模。"
            continue
        state = {"not_selected": "未选择，不入模", "unavailable": "训练折无测量，不入模",
                 "included": f"已入模 {len(detail['included_folds'])}/{result['protocol']['fold_count']} 折"}
        yield f"{label}：可计算 {detail['usable_rows']}/{result['n']} 行，{state[usage]}。"


def summary(report):
    lines = [_mode(report) + " | hold · 非独立验证"]
    if "upstream" in report:
        lines.append(_pipeline_summary(report["upstream"]))
    for task, result in report["tasks"].items():
        if result["status"] == "blocked":
            lines.append(task + " blocked: " + result["blockers"][0])
            continue
        metric, title, direction = METRICS[task]
        lines.append(f"{task} | n={result['n']} · {result['groups']} 组 · {title}，{direction}")
        for arm, scores in result["metrics"].items():
            lines.append(f"  {arm:<20} {fmt(scores['overall'][metric])}  {_arm(result, arm)}")
        if result["comparison"]:
            lines.append(f"  加规则改善量 {fmt(result['comparison']['gain'], True)}（正值为改善）")
        elif report["mode"] == "local":
            lines.append("  文件输入不启用未复核规则对照。")
        else:
            lines.append("  当前任务无可用规则，仅运行基线。")
        lines.extend(f"  {line}" for line in _measurement_notes(result))
    return "\n".join(lines)


def _thumbnail(image):
    """Encode a generated grayscale matrix as a self-contained PNG without Pillow."""
    def chunk(name, payload):
        return struct.pack(">I", len(payload)) + name + payload + struct.pack(">I", zlib.crc32(name + payload))

    header = struct.pack(">IIBBBBB", len(image[0]), len(image), 8, 0, 0, 0, 0)
    data = b"".join(b"\0" + bytes(line) for line in image)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b"")
    return base64.b64encode(png).decode("ascii")


def _gallery(task, images):
    if task == "A":
        row = next((r for r in images if None in r["brightfield"]), images[0])
        examples = [(f"D{i}", plane) for i, plane in enumerate(row["brightfield"])]
    else:
        examples = [(c, images[0][c]) for c in ("DAPI", "Actin")]
    tiles = []
    for label, plane in examples:
        img = ('<span>缺图</span>' if plane is None else
               f'<img alt="合成 {label}" src="data:image/png;base64,{_thumbnail(plane)}">')
        tiles.append(f"<figure>{img}<figcaption>{label}</figcaption></figure>")
    return '<div class="gallery">' + "".join(tiles) + "</div>"


def _card(task, result, images):
    title = "A　iPSC-CM · D10 起是否曾跳动" if task == "A" else "B　MSC · 同期 Ki-67 阳性比例"
    if result["status"] == "blocked":
        return f'<article><h2>{title}</h2><p>无法验收：{escape(result["blockers"][0])}</p></article>'
    metric, label, direction = METRICS[task]
    comp = result["comparison"]
    lines = [f"<article><h2>{title}</h2>", f'<p>{result["n"]} {"孔" if task == "A" else "视野"} · '
             f'{result["groups"]} {"谱系" if task == "A" else "批次"} · {label}，{direction}</p>']
    if images:
        lines.append(_gallery(task, images))
        count = sum(v["images"] for v in result["measurements"].values())
        lines.append(f"<small>示例取自同一{'孔' if task == 'A' else '视野'} · 共 {count} 张合成图</small>")
    if not comp:
        lines.append("<p>没有匹配的文献规则，仅运行基线。</p>" if images else
                     "<p>文件输入仅比较影像基线。未复核规则不参与预测。</p>")
    else:
        base = comp["baseline"]
        scores = result["metrics"]
        lines.append('<div class="scores">')
        for name in (base, "with_rules"):
            lines.append(f'<div>{_arm(result, name)}<b>{fmt(scores[name]["overall"][metric])}</b></div>')
        lines.append(f'<div>改善量<b>{fmt(comp["gain"], True)}</b></div></div>')
        gains = comp["fold_gain"]
        limit = max([abs(v) for v in gains.values() if v is not None] + [1e-12])
        lines.append('<p>逐折改善量 · 右侧为改善，左侧为退步</p>')
        for i, value in gains.items():
            width = abs(value or 0) * 50 / limit
            side = "right" if (value or 0) < 0 else "left"
            lines.append(f'<div class="fold">折 {i}<div class="track">'
                         f'<i style="{side}:50%;width:{width:.3f}%"></i></div>'
                         f'<strong>{fmt(value, True)}</strong></div>')
    lines.append("</article>")
    return "".join(lines)


def _table(task, result):
    metrics = result["metrics"]
    columns = (["roc_auc", "balanced_accuracy", "sensitivity", "specificity", "brier"]
               if task == "A" else ["mae_percentage_points"])
    headers = (["ROC-AUC", "平衡准确率", "灵敏度", "特异度", "Brier"]
               if task == "A" else ["MAE（百分点）"])

    def table(rows):
        parts = ['<div class="overflow"><table><thead><tr><th>对照</th><th>样本数</th>']
        parts += [f"<th>{h}</th>" for h in headers]
        parts.append("</tr></thead><tbody>")
        for label, score in rows:
            parts.append(f"<tr><td>{label}</td><td>{score['n']}</td>")
            parts += [f"<td>{fmt(score[k])}</td>" for k in columns]
            parts.append("</tr>")
        return "".join(parts) + "</tbody></table></div>"

    out = [f"<section><h2>{task} · 同折对照</h2>",
           table((_arm(result, k), v["overall"]) for k, v in metrics.items()),
           "<details><summary>逐折表现与样本数</summary>",
           table((f"折 {i} · {_arm(result, k)}", s) for k, v in metrics.items() for i, s in v["folds"].items()),
           "</details>"]
    if task == "A":
        out.extend(["<details><summary>四日齐全子集 · 沿用同一批折外预测</summary>",
                    table((_arm(result, k), v["complete_days"]["overall"]) for k, v in metrics.items()),
                    "<p>掩码在齐全子集的同折内相同，合并 ROC-AUC 可能只反映折间差异。</p></details>"])
    out.extend(f"<p>{line}</p>" for line in _measurement_notes(result))
    return "".join(out) + "</section>"


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f1f5f7;color:#122f43;
font:15px/1.55 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1100px;margin:auto;padding:32px 22px}header{display:flex;align-items:center;
justify-content:space-between;gap:8px;flex-wrap:wrap;letter-spacing:.04em;font-weight:700}
mark{padding:6px 12px;background:#ffedca;color:#7d4100;border-radius:5px}
h1{font-size:clamp(23px,3vw,34px);margin:18px 0 4px}h2{font-size:19px;margin:0}
p{margin:6px 0 14px;color:#435b6d}.cards{display:grid;grid-template-columns:1fr 1fr;gap:16px}
article,section{background:white;border-radius:12px;border:1px solid #dbe5e9;padding:22px;min-width:0}
section{margin-top:16px}.gallery,.scores,.fold{display:flex;gap:14px;align-items:center}
figure{margin:0;text-align:center;font-size:12px}img,figure span{border-radius:5px;width:66px;
height:66px;display:block;image-rendering:pixelated}figure span{line-height:66px;background:#e9eff3}
.scores{justify-content:space-between;border-block:1px solid #e3eaee;padding:14px 0;
margin:16px 0;font-size:13px}b{display:block;font-size:clamp(19px,2.2vw,26px)}
.scores div:last-child,a,summary{color:#00685e}.fold{font-size:13px;margin:5px 0}
.track{position:relative;flex:1;height:10px;background:linear-gradient(90deg,#f0f4f6 49.8%,#718893 50%,#f0f4f6 50.2%)}
i{display:block;position:absolute;height:100%;background:#038579}i[style^=right]{background:#c46824}
strong{width:74px;text-align:right}.overflow{overflow-x:auto}table{width:100%;border-collapse:collapse;
text-align:right;white-space:nowrap;font-size:14px;margin:10px 0}td,th{padding:8px;border-bottom:1px solid #e3eaee}
td:first-child,th:first-child{text-align:left}thead{background:#f2f6f8}summary{cursor:pointer;margin:10px 0}
pre,blockquote{white-space:pre-wrap;overflow-wrap:anywhere}h3{font-size:16px;margin-bottom:0}
blockquote{margin:8px 0;padding:12px 16px;border-left:3px solid #91b6ae;background:#f5f9f9}
@media(max-width:780px){.cards{grid-template-columns:1fr}main{padding:16px 10px}
article,section{padding:14px}.gallery,.scores{gap:6px}img,figure span{width:56px;height:56px;line-height:56px}}
"""


def _pipeline_summary(upstream):
    counts = upstream["claims"]
    return (f"论文 {upstream['papers']} 篇 · 测量候选 {counts['measurement_definition']} 条 · "
            f"经验主张 {counts['empirical_claim']} 条 · 研究动机 {counts['motivation']} 条 · "
            f"算子 {upstream['operators']} 个 · 任务绑定 {upstream['task_bindings']} 项 · "
            f"{upstream['review_status']}")


def _provenance(catalog, upstream):
    basis = {"named_method_only": "原文仅指明方法，公式来自本地实现",
             "explicit_squared_difference": "原文包含平方差定义",
             "explicit_ratio": "原文给出宽长比"}
    out = ["<section><h2>原文证据与本地假设</h2>",
           f"<p>复核状态：{catalog['review_status']}。只在合成数据中做对照，不代表研究或临床验证。</p>"]
    if not catalog["operators"]:
        out.append("<p>没有定义符合当前算子协议。报告仅展示基线，未补入预设示例。</p>")
    for name, entry in catalog["operators"].items():
        assumptions = entry["local_assumptions"]
        out.append(f"<h3>{escape(name)}</h3><p>本地计算：{escape(catalog['formulas'][name])}。"
                   f"{escape(assumptions['aggregation'])}{escape(assumptions['scale'])}</p>")
        for index, cid in enumerate(entry["claim_ids"]):
            ref = catalog["references"][cid]
            license_label = escape(ref["license"])
            if ref["license_url"] == "https://creativecommons.org/licenses/by/4.0/":
                license_label = f'<a href="{ref["license_url"]}" rel="noreferrer">{license_label}</a>'
            out.append(f'<details{" open" if not index else ""}><summary>{basis[ref["basis"]]} · '
                       f'{escape(ref["section"])} [{ref["start"]}, {ref["end"]})</summary>'
                       f'<blockquote>{escape(ref["quote"])}</blockquote>'
                       f'<p><a href="{escape(ref["url"])}" rel="noreferrer">{escape(ref["locator"])}</a>'
                       f'<br>{escape(", ".join(ref["authors"]))} · {license_label} · 节选</p></details>')
    if upstream["cautions"]:
        out.append("<h3>需回读的原文：未见改善、下降或负相关</h3>"
                   "<p>这些是措辞线索，不是因果结论，也不意味着对本项目任务无效。下列引文没有编译成规则。</p>")
        for claim in upstream["cautions"]:
            out.append(f'<details><summary>{escape(claim["concept"])} · {escape(claim["paper_id"])} '
                       f'[{claim["start"]}, {claim["end"]})</summary>'
                       f'<blockquote>{escape(claim["quote"])}</blockquote><p>{escape(claim["title"])}<br>'
                       f'{escape(", ".join(claim["authors"]))} · {escape(claim["license"])} · 节选</p></details>')
    return "".join(out) + "</section>"


def _html(report, images):
    catalog, tasks = report["catalog"], report["tasks"]
    title = "候选测量规则改变了多少预测误差？" if images else "开发集影像基线"
    out = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           f'<title>{title} · ZonalizAI4Organ</title><style>{STYLE}</style><main>',
           f'<header>ZonalizAI4Organ　/　影像对照<mark>{_mode(report)} · HOLD</mark></header>',
           f'<h1>{title}</h1>']
    if "upstream" in report:
        out.append(f'<p>{_pipeline_summary(report["upstream"])}</p>')
    if images:
        out.append("<p>图像和标签由 synthetic.demo 生成，共享模拟因素。样本数和折外成绩都来自这次合成运行，不能推断真实收益。</p>")
    else:
        out.append("<p>本地文件输入不展示原图，不代表独立验证。报告含标签与预测结果，请勿公开。</p>")
    out.append('<div class="cards">')
    for task, result in tasks.items():
        out.append(_card(task, result, images[task] if images else None))
    out.append("</div>")
    if images:
        out.append("<p>A 改善量为平衡准确率的增加值，B 为 MAE 的减少值。"
                   "两图各自缩放；总体按全部折外预测计算，不是各折改善量的平均。</p>")
    for task, result in tasks.items():
        if result["status"] != "blocked":
            out.append(_table(task, result))
    if "upstream" in report:
        out.append(_provenance(catalog, report["upstream"]))
        out.append("<section>")
    else:
        out.append("<section><h2>规则来源与复核状态</h2><p>只核对人工整理的文献方法，未自动抽取全文。"
                   "两条候选规则均未经双人复核，不能据此决定是否用于正式预测。</p>")
        for key, rule in catalog["rules"]["B"].items():
            ref = catalog["references"][rule["claim_id"]]
            out.append(f'<h3>{escape(key)}</h3><p>{escape(catalog["formulas"][key])}<br>'
                       f'<a href="{escape(ref["url"])}" rel="noreferrer">{escape(ref["locator"])}</a></p>')
    config = json.dumps(report["config"], indent=2, ensure_ascii=False)
    out.append(f"<details><summary>配置与版本 · {escape(catalog['catalog_version'])}</summary>"
               f"<pre>{escape(config)}</pre></details></section></main></html>")
    return "".join(out)


def write(report, images, destination):
    with (destination / "report.html").open("x", encoding="utf-8") as stream:
        stream.write(_html(report, images))
    with (destination / "report.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    with (destination / "oof.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("mode", "synthetic", "task", "ordinal", "group", "fold", "arm",
                         "target", "prediction", "absolute_error", "misclassified"))
        for task, result in report["tasks"].items():
            for row in result.get("oof", []):
                for arm, score in row["scores"].items():
                    writer.writerow((report["mode"], report["synthetic"], task, row["id"], row["group"],
                                     row["fold"], arm, row["y"], score, abs(row["y"] - score),
                                     int((score >= 0.5) != row["y"]) if task == "A" else ""))
