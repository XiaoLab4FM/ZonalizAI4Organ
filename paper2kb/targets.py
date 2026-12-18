"""Validate both preregistrations and development data before any comparisons."""

import sys
from datetime import date


_TEXT_FIELDS = (
    "name", "unit", "prediction_time", "target", "intended_use", "label_source",
    "label_rule", "missing_policy", "generalization", "group_rule", "baseline",
)
_UNKNOWN = {"?", "？", "tbd", "todo", "null", "none", "unknown", "n/a", "待填", "待确认", "未知"}
_RESERVED = {"label", "id", "group", "task", "split", "subgroups"}


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip().casefold() not in _UNKNOWN


def _names(values, *, allow_empty=False):
    return (isinstance(values, list) and (allow_empty or bool(values))
            and all(_text(v) and v == v.strip() for v in values)
            and len(set(values)) == len(values))


def _number(value):
    return type(value) in (int, float) and abs(value) <= sys.float_info.max


def _features(values, fields):
    return (isinstance(values, dict) and values.keys() <= fields
            and all(_number(v) or _text(v) or isinstance(v, bool) for v in values.values()))


def _day(value, path):
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        except ValueError:
            pass
    raise ValueError(f"{path}：请填写有效日期 YYYY-MM-DD")


def _card(card, path, real):
    if not isinstance(card, dict):
        raise ValueError(f"{path}：缺少任务卡")
    missing = [key for key in _TEXT_FIELDS if not _text(card.get(key))]
    if missing:
        raise ValueError(f"{path}：请填写 {', '.join(missing)}")
    if real and card["name"].strip().startswith("合成任务"):
        raise ValueError(f"{path}.name：不能将演示卡用作真实任务")
    if real:
        for key in ("metric_preregistered", "conditions_confirmed"):
            if card.get(key) is not True:
                raise ValueError(f"{path}.{key}：尚未完成主指标预注册或适用条件确认")
        scope = card.get("evidence_scope")
        if (not isinstance(scope, dict) or set(scope) != {"context", "object", "endpoint", "window"}
                or not all(_text(value) for value in scope.values())):
            raise ValueError(f"{path}.evidence_scope：须声明场景、适用对象、终点和时间窗")
    if card.get("group_key") != "group":
        raise ValueError(f"{path}.group_key：请把跨任务的独立单位编号映射到 group")
    for key in ("available_fields", "forbidden_fields"):
        if not _names(card.get(key)):
            raise ValueError(f"{path}.{key}：请列出不重复的字段名")
    allowed = set(card["available_fields"])
    forbidden = set(card["forbidden_fields"])
    if "mask_fields" in card:
        masks = card["mask_fields"]
        if not _names(masks) or not set(masks) <= allowed:
            raise ValueError(f"{path}.mask_fields：须为可见的掩码字段名列表")
    if allowed & (forbidden | _RESERVED) or forbidden & {"concepts", "context"}:
        raise ValueError(f"{path}.available_fields：包含禁用字段或连接字段被禁用")
    if not card.get("example") or not _features(card["example"], allowed):
        raise ValueError(f"{path}.example：请提供仅含预测时可用字段的脱敏样例")
    links = card.get("link_fields")
    if not isinstance(links, dict) or set(links) != {"concepts", "context"}:
        raise ValueError(f"{path}.link_fields：须分别声明 concepts 和 context 的来源")
    for key in ("concepts", "context"):
        if not _names(links[key]) or not set(links[key]) <= allowed:
            raise ValueError(f"{path}.link_fields.{key}：请列出推导所用的可用字段")

    metric = card.get("metric")
    if metric not in ("AP", "MAE"):
        raise ValueError(f"{path}.metric：目前只支持 AP、MAE")
    minimums = {"n_units": 1, "n_external": 0, "horizon_days": 1, "min_units": 2}
    if metric == "AP":
        minimums.update(n_positive=0, min_events=1)
    elif card.get("n_positive") is not None or card.get("min_events") is not None:
        raise ValueError(f"{path}：MAE 不使用 n_positive 和 min_events，请填 null")
    for key, bound in minimums.items():
        if type(card.get(key)) is not int or card[key] < bound:
            raise ValueError(f"{path}.{key}：请填写不小于 {bound} 的整数")
    for key in ("delta", "max_ci_width", "max_review_hours", "max_subgroup_harm"):
        value = card.get(key)
        if not _number(value) or value < 0 or (key != "max_subgroup_harm" and value == 0):
            raise ValueError(f"{path}.{key}：阈值缺失或无效")
    if metric == "AP" and (card["delta"] > 1 or card["max_subgroup_harm"] > 1
                           or card["max_ci_width"] > 2):
        raise ValueError(f"{path}：AP 增益和损害上限为 1，差值区间宽度上限为 2")


def _samples(rows, tasks, cutoff, labels_as_of):
    if not isinstance(rows, list) or not rows:
        raise ValueError("samples：请提供两项任务的开发样本")
    ids, splits = set(), {}
    units = {task: set() for task in tasks}
    positives = {task: set() for task in tasks}
    for i, row in enumerate(rows):
        path = f"samples[{i}]"
        if not isinstance(row, dict) or not all(
            _text(row.get(k)) and row[k] == row[k].strip() for k in ("id", "task", "group", "split")
        ):
            raise ValueError(f"{path}：缺少 id、task、group 或 split")
        task, group, split = row["task"], row["group"], row["split"]
        if task not in tasks or row["id"] in ids or split not in ("dev", "test", "external"):
            raise ValueError(f"{path}：任务或划分无效，或 id 重复")
        ids.add(row["id"])
        if splits.setdefault(group, split) != split:
            raise ValueError(f"{path}.group：同一组不能跨划分，即使属于不同任务")
        if split != "dev":
            continue  # Do not inspect held-out labels or features.
        card = tasks[task]
        day = _day(row.get("date"), f"{path}.date")
        if day < cutoff or (labels_as_of - day).days < card["horizon_days"]:
            raise ValueError(f"{path}.date：预测早于 cutoff 或标签窗口尚未结束")
        if not _features(row.get("features"), set(card["available_fields"])):
            raise ValueError(f"{path}.features：输入未声明或值无效")
        if any(row["features"].get(key) not in (0, 1) for key in card.get("mask_fields", [])):
            raise ValueError(f"{path}.features：请为 mask_fields 中的每个字段提供 0 或 1")
        if not _names(row.get("concepts"), allow_empty=True) or not _text(row.get("context")):
            raise ValueError(f"{path}：请填写 concepts 和 context")
        if not _names(row.get("subgroups"), allow_empty=True):
            raise ValueError(f"{path}.subgroups：请提供亚组名称列表")
        y = row.get("label")
        if not _number(y) or (card["metric"] == "AP" and y not in (0, 1)):
            raise ValueError(f"{path}.label：标签与主指标不符")
        units[task].add(group)
        if y == 1:
            positives[task].add(group)

    for task, card in tasks.items():
        if len(units[task]) != card["n_units"]:
            raise ValueError(f"tasks.{task}.n_units：与开发集独立单位数不符")
        if card["metric"] == "AP" and len(positives[task]) != card["n_positive"]:
            raise ValueError(f"tasks.{task}.n_positive：与开发集阳性单位数不符")


def run(data: dict) -> dict:
    """Validate inputs, not scientific sufficiency or evidence quality."""
    if isinstance(data, dict) and data.get("mode") == "draft":
        raise ValueError("mode：任务草案仅供核对，不能作为通用流程的运行输入")
    if not isinstance(data, dict) or data.get("mode") not in ("demo", "real"):
        raise ValueError("mode：请明确选择 demo 或 real")
    demo = data["mode"] == "demo"
    if data.get("synthetic") is not demo:
        raise ValueError("synthetic：demo 只能用 true，real 只能用 false")
    fm = data.get("fm")
    if not isinstance(fm, dict) or not _text(fm.get("kind")) or not _text(fm.get("definition")):
        raise ValueError("fm：请确认 FM 的类别 kind 和具体定义 definition")
    if (fm["kind"].strip().casefold() == "demo") != demo:
        raise ValueError("fm.kind：演示与真实定义不能混用")
    tasks = data.get("tasks")
    if not isinstance(tasks, dict) or set(tasks) != {"A", "B"}:
        raise ValueError("tasks：须分别提供 A 和 B 两张任务卡")
    for task, card in tasks.items():
        _card(card, f"tasks.{task}", not demo)
    if tasks["A"]["name"].strip() == tasks["B"]["name"].strip():
        raise ValueError("tasks：请分别命名两项任务，不能重复使用同一张卡")
    cutoff = _day(data.get("cutoff"), "cutoff")
    labels_as_of = _day(data.get("labels_as_of"), "labels_as_of")
    _samples(data.get("samples"), tasks, cutoff, labels_as_of)
    return {"status": "synthetic" if demo else "passed", "valid": True,
            "mode": data["mode"], "synthetic": demo, "blockers": []}
