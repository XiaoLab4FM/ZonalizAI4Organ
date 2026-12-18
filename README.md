# ZonalizAI4Organ

项目要检验：在相同影像、分组和计算预算下，论文里的测量规则能否改善预测？FM 指**有出处、可计算的形式化模型**。两项任务分别评估，先做 iPSC-CM，再做 MSC。可共用测量公式，不共用标签或预测器。

**当前结论是证据不足（`hold / insufficient`）。** 已实现清单核对、缺图基线、预提取向量评估和候选规则计算。原图处理、规则接入预测、真人双审和独立验证尚未完成。通用流程的合成演示不代表真实任务受益。暂不扩库、不联合训练、不升级硬件。

## 接手先跑这两条命令

在仓库根目录使用 Python 3.12.3（已测试版本），只需标准库，无需联网、GPU 或私有数据。

```bash
python3 -B -m unittest discover -s tests
python3 -B -m paper2kb examples/smoke.json
```

测试应返回 `OK`。演示应返回 `targets.status: synthetic`、`evidence.passed: false` 和 `decision.action: hold`。这里的 `hold` 是预期行为：合成记录不能通过真人复核。

接着读[架构、阶段接口与验收顺序](docs/architecture.md)，对照[任务卡草案](examples/targets.draft.json)。先用合成数据核对接口；获得相应授权后才能在指定环境核对清单或处理原图。清单授权不包含影像授权。私有输入、映射、测量记录和报告只留在获准环境，不能提交。仓库内的 `local/` 已忽略，但忽略规则不能代替提交前检查。

## 项目任务草案：哪些信息已经明确？

**A：iPSC-CM，只跑清单缺图基线，不读取图像。** 在 D3 结束时，只用清单中 D0–D3 各日有无明场图像的四位掩码。不能把 ID、路径、谱系、条件、标签或未来记录送入预测器。按孔汇总 D10 及以后的有效记录：至少一次跳动为阳性；有有效记录且全为 0 才是阴性；全空为未知。D10 是观察起点，不是终点。

固定四折依次有 2、3、4、3 个谱系，对应 8、6、11、5 孔。谱系只用于分组，不能从折大小反推分配。分类阈值为 0.5，报告 ROC-AUC、平衡准确率、灵敏度、特异度和 Brier 分数。尚未指定唯一主指标；0.5 也不是最小有用增益 `delta`。

**B：MSC，用 DAPI 和 Actin 估计同期 Ki-67 阳性比例，不预测未来产量。** 输入排除 CH3 及其全部衍生量。保持同一 spot 不跨折。供者和批次信息不完整，目前无法验证跨批次泛化，不能用 slide 代替独立批次。建议用平均绝对误差（MAE），以百分点报告；这还不是预注册的主指标。

**能否复用测量规则，仍待验证。** 严格匹配要求成像场景、适用对象、终点和时间窗四项都相同。A 的终点是 D10 起是否曾跳动，B 的终点是同期 Ki-67 阳性比例。因此两张卡的严格主张交集按定义为零，即使不检索文献也能推出。这不是实验发现，也不排除某些测量或质控规则可以复用。后者需要另行定义规则及其适用条件，再逐任务验证。

草案只列协议，不含样本、图像路径或分组映射。`null` 表示尚未确认、不适用或未公开的统计值。两项任务的最小有用增益、可容忍损害、复核人时上限等尚未预注册。**不要把 `draft` 改成 `real` 直接运行。** 通用流程只支持 AP 和 MAE，要求正天数的标签窗口及每项至少 50 个独立单位参与连接复核。它不能代替 A 的清单基线或 B 的同期估计。重复计入图像或视野不能补足独立单位数。

### 下一轮独立验证前如何约定门槛？

以下是**建议和假设算例**，不属于本轮协议，也未写入任务卡的验收字段。先由使用预测结果的人说明两类错误的代价与允许的审核开销，再锁定比较基线、独立分组、唯一主指标、改善下限和亚组损害上限。不要用本批分数反推门槛。

- A：若两类错误同等重要，可选阈值 0.5 下的平衡准确率，改善量为新方案减基线。假设每 100 个阳性孔和 100 个阴性孔合计至少要少错 6 孔才值得采用，则 `delta = 6 / 200 = 0.03`。另定灵敏度或特异度最多可下降多少，防止一种错误掩盖另一种。这个候选指标不能用通用流程的 AP 代替。
- B：可选按视野计算的 MAE，改善量为基线减新方案，单位是百分点。先用独立质控样本核对标注重复性，再看误差缩小多少才会改变复测决策。例如平均绝对误差至少下降 1 个百分点才有用，就预先写 `delta = 1`，不写成相对下降 1%。跨批次验证还需要独立批次。
- 每次更新的复核上限：对每项任务分别取「可用人时」与「预算金额 ÷ 每人时成本」中的较小值。例如可用 5 人时，预算 400 元，每人时 100 元，上限就是 4 人时。两人复核、分歧裁决和任务适配均计时；共享部分按事先约定分摊，只计一次。只有实际总人时低于分别复核的总和，才能说节省了人力。

## 入口一：核对本机清单

在获准环境中将 `XLSX`、`MSC` 设为本机清单路径，`TRACK_FOLDS` 设为本地任务说明对应的映射文件路径。`--track-folds -` 从标准输入读取单个 UTF-8 JSON 对象。键为 Track 编号的数字字符串，保留前导零；值为 0–3 的整数折号。不要根据标签或折大小重新分配。清单、映射原值和输出均不得提交。

```bash
python3 -B -m paper2kb.manifests --xlsx "$XLSX" --track-folds - --msc "$MSC" < "$TRACK_FOLDS"
```

也可用 `--track-folds "$TRACK_FOLDS"` 直接指定 JSON 文件，此时去掉输入重定向。仅核对 A 时省略 `--msc "$MSC"`。程序从工作簿的「序列总览」和「逐图索引」核对掩码和标签，交给 `imaging.run` 做缺图基线，不打开图像文件。

仅核对 B 时运行 `python3 -B -m paper2kb.manifests --msc "$MSC"`。程序按 `positive_nuclei / nucleus_count` 核对 `fraction_detectable_snr3`，并检查分组信息。这些字段仅用于核对标签，不能作为预测输入。复算标签不等于用 DAPI 和 Actin 完成预测。此入口不做文献增益比较。

A 的缺图基线协议：仅在训练折拟合标准化参数（标准差按 `ddof=0` 计算），用带 L2 惩罚的逻辑回归，固定 `C=1`，截距不受惩罚，参数从零开始用 Newton 法求解，不调参。评估折只有一个类别时，ROC-AUC 和平衡准确率不可估，不能记为 0。四日都有图的结果从原折外预测（OOF）中筛选，不在子集上重训。此时同一折内掩码相同，汇总 AUC 不能说明模型能在折内区分这些孔。

## 入口二：用合成数据演示通用流程

开头命令使用的[合成示例](examples/smoke.json) 每项任务只有 4 个独立单位。两项都命中 F，只有 A 命中 G，只有 B 命中 H。每个训练折内，G、H 在对应任务中的命中次数都与 F 相同，因此可以比较移除共享主张和移除同频主张的影响。演示用文本哈希代替冻结编码器，不生成合格的复核快照。

`python3 -B -m paper2kb -` 可从标准输入读取 JSON。[集成测试](tests/test_pipeline.py) 通过这个入口在内存中验证整个流程。测试中的审核记录、费用和向量都是模拟值，不是真人复核或实测结果。

## 入口三：逐条计算候选形式规则

[规则示例](examples/feature_rules.json) 包含合成的 `rule` 和 `row` 配对。以下命令逐条核对适用范围、测量来源和单位，不读取清单或图像：

```bash
python3 -B - <<'PY'
import json
from pathlib import Path
from paper2kb.rules import audit_candidates, evaluate

catalog = json.loads(Path("examples/feature_rules.json").read_text(encoding="utf-8"))
if catalog.get("synthetic") is not True:
    raise SystemExit("仅用于合成规则示例")
for item in catalog["examples"]:
    result = evaluate(item["rule"], item["row"])
    print(json.dumps(result, ensure_ascii=False))
cards = json.loads(Path("examples/targets.draft.json").read_text(encoding="utf-8"))
print(json.dumps(audit_candidates(catalog, cards), ensure_ascii=False))
PY
```

前三行依次输出合成核宽长比均值 `0.625`、明场纹理对比度 `3.25` 和 Actin 纹理对比度 `3`。最后一行是 `audit_candidates` 对草案字段的检查，三项都应为 `missing_measurement`。前者用合成测量验算公式，后者检查任务卡是否声明了所需测量，两者不矛盾。`trace` 记录计算依据，`candidate_only: true` 表示结果不会进入正式预测。无法计算时查看 `reason`，不能把 `unknown` 当成阴性。

## 通用流程参考：只适用于满足共享主张条件的任务对

在获准环境中复制[真实输入模板](examples/real.template.json)，保留 `mode: "real"` 和 `synthetic: false`。`local/` 已加入 Git 忽略列表。**输入和报告都可能含样本编号、标签或查询信息，请勿提交或外传。**

```bash
mkdir -p local
cp -n examples/real.template.json local/input.json
```

先填 `fm.kind`（FM 指什么）和 `fm.definition`（在本项目中要完成什么），再分别填 `tasks.A`、`tasks.B`。不要把演示值当作默认值。字段与限制如下：

| 要回答的问题 | 模板字段 |
|---|---|
| 在什么时点对谁做什么预测？ | `name` 任务名、`unit` 每行代表的对象、`prediction_time` 预测时点、`target` 预测目标、`intended_use` 结果用途。 |
| 当时能看到什么？ | `available_fields` 可见字段名列表、`forbidden_fields` 禁用字段名列表、`example` 一条脱敏输入。`link_fields.concepts` 和 `link_fields.context` 分别列出推导概念、适用场景所用的可见字段。 |
| 哪些证据适用？ | `evidence_scope` 预先登记 `context`（场景或成像方案）、`object`（适用对象）、`endpoint`（终点）、`window`（时间窗）四个规范 ID。真实流程只连接四项都一致的主张。不能为了得到交集而抹平任务差异。 |
| 哪些条件已经确认？ | 只有在预注册唯一主指标、核实适用条件后，才能分别把 `metric_preregistered`、`conditions_confirmed` 设为 `true`。已确认研究问题不等于完成预注册。 |
| 标签怎样产生？ | `horizon_days` 判定窗口（正整数天）、`label_source` 来源、`label_rule` 生成规则、`missing_policy` 标签缺失或随访不足时的处理方式。 |
| 向谁泛化？ | `generalization` 迁移对象、`group_rule` 独立单位的识别和跨任务合并规则。`group_key` 固定为 `group`。`n_units` 是开发集去重组数，`n_external` 是可用外部独立单位数，没有则填 0。 |
| 如何比较？ | `baseline` 当前最强基线、`metric` 唯一主指标。当前预测器仅实现二分类 `AP`（平均精确率，`l2_logistic`）和连续值 `MAE`（平均绝对误差，`ridge`）。若现有最强基线不同，请如实登记，程序会阻止不匹配的真实比较。 |
| 怎样判断数据够不够？ | `min_units` 最少独立单位数（至少 2）、`max_ci_width` 可接受的最大差值区间宽度。AP 另填 `n_positive`（开发集至少有一次阳性的组数）和 `min_events`（最少阳性组数，正整数）；MAE 的这两项填 `null`。 |
| 怎样判断值得继续？ | `delta` 最小有用改善量、`max_subgroup_harm` 亚组可容忍的最大损害、`max_review_hours` 每次更新的复核人时上限。损害可以为 0，其他阈值须为正。增益、损害和区间宽度按主指标的单位填写，AP 用小数。 |

顶层 `cutoff` 是知识截止日，`labels_as_of` 是标签观察截止日。日期用 `YYYY-MM-DD`。`samples` 每行包含全局唯一的 `id`、`task`（A/B）、`group` 和 `split`。同一组即使跨任务也不能跨划分。`test`、`external` 只检查分组信息，不做评分；`dev` 另填：

- `date`：预测日期，不早于 `cutoff`，且 `date + horizon_days` 不晚于 `labels_as_of`。
- `features`：仅含可见字段，值为有限数、布尔值或非空字符串。缺失字段省略。`concepts` 为概念列表，无命中可填 `[]`；`context` 为适用场景。两者都只能从预测时可见的输入推导。
- `label`：按预定规则生成的标签，AP 为 0 或 1，MAE 为有限数。`subgroups` 为该行所属的预设亚组列表。无法评估亚组损害时不作肯定决策。

已有固定划分时，顶层 `fixed_folds` 按开发组 ID 登记从 0 开始的连续整数折号，须覆盖所有开发组且不含留出组。不要分别给 A、B 指定互相矛盾的折号。

若需控制缺图模式，在对应任务卡的 `mask_fields` 列出作为掩码的可见字段名，每行 `features` 都须提供这些字段的 0/1 值。通用流程用同一套折单独评估 `mask` 对照，不拼接其他划分下的基线分数。

```bash
python3 -B -m paper2kb --check-targets local/input.json
```

空模板会在 `fm` 处退出。根据报错逐项补齐。`targets.status: passed` 只表示任务卡和样本通过格式与一致性检查，程序不能证明数据来源、分组或字段可见性声明属实。

## 从文献清单到复核和比较

1. 填 `search.query`、带时区偏移的 `search.searched_at`、`vocabulary_date` 和使用图时的 `graph_date`。词表、图和文献版本须早于 `cutoff`。登记 `excluded_families`（评测研究家族）、`label_sources`（产生标签的文献 ID）、`answer_edges`（答案两端的 ID 对）和 `aliases`（别名到规范 ID 的映射）。
2. 按示例填写 `papers`、`claims`，最多 100 篇、每篇 12 个候选段。真实文献另填 `pmid` 或 `doi`、`screening_reason` 和 `retracted`，衍生文献用 `derivative_of` 指向同一家族的来源。主张记录 `is_answer`，并补全终点、比较对象、时间窗、效应类型、单位和适用条件。`start`、`end` 按 Python 字符位置取 `text[start:end]`，不含右端点。
3. 在 `evidence_input` 登记抽取器、词表版本、数值规则、抽样段落和连接清单。至少 40 段开发、120 段盲审，研究家族不交叉，盲审含未命中段。每项任务至少抽查 50 个独立单位的连接。若还要比较自动版，先在 `automatic` 按主张 ID 登记原始抽取结果 `direction` 和 `object`。留空 `reviews`，执行下方命令取得 `evidence.binding_sha256`。此时复核未完成，程序应返回 `blocked`。
4. 两人独立审核，按[复核输入格式](paper2kb/evidence.py)填写 `reviews` 并绑定上一步的哈希。有分歧时由第三人填写 `adjudication`。在 `cost` 登记实测人时（`kind: "measured"`），共享总人时须计入适配工作。没有合格复核快照时，真实预测不会运行。文献版本、任务卡或自动输出改变后要重新核对绑定。
5. 为原文对照提供本地冻结编码器的 `name`、`version`、`frozen: true` 和 `training_cutoff`（不晚于知识截止日，早于所有开发预测日期）。`encoder.passages` 按主张 ID 存放原文片段的 UTF-8 `text_sha256` 和等长数值 `vector`（最多 32 维）。再次执行：

```bash
python3 -B -m paper2kb local/input.json > local/report.json
```

报告按 `targets → overlap → evidence → predictions → decision` 排列。程序忽略输入中同名的旧报告，每次重新计算。退出码 2 表示输入或命令错误，1 表示真实流程受阻，请检查各阶段的 `blockers`；0 表示所选检查执行完成，不代表存在预测收益。

比较仅使用开发集的分组折外预测。`X` 用可见输入，`R` 加原文向量，`K` 加人工复核的结构化特征，`P` 置乱关系，`S` 移除共享主张，`S_random` 移除同频非共享主张，`counts` 只增加命中数。某项任务用到的主张都有自动结果时，才增加该任务的 `K_auto`。分别查看 A、B 的配对差值和区间。即使达到继续条件，也仍需冻结版本并在独立来源复验。
