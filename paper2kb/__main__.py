"""Run the local workflow. Only freshly computed stage reports are trusted."""

import argparse
import json
import sys
from pathlib import Path

from . import decision, evidence, overlap, predictions, targets


STAGES = ("targets", "overlap", "evidence", "predictions", "decision")


def run(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("输入须为 JSON 对象")
    data = {key: value for key, value in data.items() if key not in STAGES}
    data["targets"] = targets.run(data)
    data["overlap"] = overlap.run(data)
    data["evidence"] = evidence.run(data)
    # The prediction module checks the review, manifest binding and reviewed
    # IDs before fitting. Still collect its diagnostics if an earlier gate fails.
    data["predictions"] = predictions.run(data)
    data["decision"] = decision.run(data)
    return {stage: data[stage] for stage in STAGES}


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("输入包含重复的 JSON 键")
    return result


def _invalid_number(value):
    raise ValueError(f"JSON 不支持数值 {value}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m paper2kb", description="离线核对两项预测任务与共享证据")
    parser.add_argument("input", help="UTF-8 JSON 文件路径，或用 - 从标准输入读取")
    parser.add_argument("--check-targets", action="store_true", help="只检查任务卡、FM 和样本")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
        data = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_number)
        reports = {"targets": targets.run(data)} if args.check_targets else run(data)
        print(json.dumps(reports, ensure_ascii=False, allow_nan=False, indent=2))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return int(data["mode"] == "real" and any(r["status"] != "passed" for r in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
