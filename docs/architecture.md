# 从论文到影像规则：架构与接手顺序

> 面向接手实现和调试的同学。先按 [README](../README.md) 跑离线测试，再看第 2 节的数据接口和第 4 节的验收表。示例数字来自仓库的合成输入；这里没有真实样本的预测成绩。

## 1. 为什么保留三条独立路径？

**缺图记录、像素和论文提供的信息不同。** 每孔每天有无图像的记录可以用于缺图基线，却不能还原纹理。即使一篇论文定义了纹理公式，给每孔附上相同文本也无法在线性模型里区分这些孔。要检验规则有没有用，必须在同一批样本、同一套划分上比较加入测量前后的结果。

采用离线 Python 包。命令行负责读入和输出，阶段间传递内存中的字典；不需要数据库或远端服务。`paper2kb` 保存来源、主张和适用条件。把测量定义写成可计算、可拒用的规则称为 `paper2fm`，现有实现是 `paper2kb.rules`，没有独立的 `paper2fm` 命令。

| 路径 | 已实现 | 未接通或不适用 |
|---|---|---|
| 项目清单 | `paper2kb.manifests` 核对 A 的记录并调用 `imaging.run`；B 只核对比例与分组计数 | 不读原图，不给 B 生成预测，不评估论文增益 |
| 测量规则 | `rules.evaluate` 消费已提取的测量；`audit_candidates` 核对声明 | 不做分割、灰度量化或向量提取，不向预测器写特征 |
| 通用证据比较 | `python3 -m paper2kb` 可用合成数据演示五个阶段，另有真实模式的准入检查 | 不自动检索论文。当前两任务不满足共享主张协议，不能直接套用 |

A 预测 D10 起是否曾跳动，B 估计同期 Ki-67 阳性比例。两者的场景、对象、终点和时间窗不同。[任务草案](../examples/targets.draft.json) 的严格主张交集因此按定义为空。**可以共享算子实现，不能合并标签、训练样本或适用范围。** 先分别建立影像基线，再逐任务检验测量增量。是否节省复核人时单独计量。

## 2. 项目数据在哪一步交接？

### 2.1 A：每孔一行，先排除缺图带来的影响

[清单读取](../paper2kb/manifests.py) 的 `build_a(xlsx, track_folds)` 从「序列总览」「逐图索引」和获准的 Track 四折映射构造以下内存对象。`summarize_a` 走同一解析逻辑，交给 [imaging.run](../paper2kb/imaging.py) 后只返回汇总。

| 字段 | 约束 |
|---|---|
| `task`、`synthetic`、`fixed_folds` | 清单入口为 `A`、`false` 和谱系到折号的映射。Track 映射是解析输入，不是模型特征 |
| `samples[].id`、`lineage` | `id` 每孔唯一。`lineage` 标记谱系，同谱系的孔必须同折，裁块和同日多张图不增加独立样本数 |
| `mask` | D0 至 D3 的四位整数数组，`1` 表示当天有图。逐日核对总览；四天全无图时清单入口拒绝运行 |
| `label` | D10 起有效记录取最大值。至少一条且全零才为阴性；全空则标签未知，停止核对 |

只用掩码时有三个对照：训练折阳性率 `train_prevalence`、四日掩码 `mask_lr` 和事后增加的 D3 单日 `d3_lr`。`descriptive.d3_mask` 是未拟合的事后规则，不是折外预测。若到 D3 结束时还不知道哪些图缺失，掩码只用于诊断偏差。

**向量接口已实现，提取端未实现。** 有影像授权后，调用方先在每孔同一天内平均各图向量。为所有孔提供 `daily_vectors`，按 D0 至 D3 排列，向量等长，缺图日用 `null`，与 `mask` 逐位对应。顶层 `encoder` 须含 `name`、`version` 和 `frozen: true`。`imaging.run` 对可见日等权平均，增加 `image_lr`、`mask_image_lr` 两组。分组、路径、晚期记录和标签都不应出现在向量里。

均值不保留日序。如果要进一步检验时序信息，待实现的对照是按真实日序计算斜率，再在孔内打乱图像与可见日的对应关系，保持缺图模式不变。少于两个有效日时斜率记缺失；填补、降维和标准化只在训练折拟合。

### 2.2 B：清单用比例，评估用百分数

`check_msc(path)` 读取 UTF-8 CSV，核对 `positive_nuclei / nucleus_count` 与 `fraction_detectable_snr3`，并统计 `physical_spot_id`、`batch`。分母必须为正。`pooled_positive_percent` 是所有核合并后的百分数，不能代替每个视野的标签。

独立的 `imaging.run` 接收 `task: "B"`、布尔值 `synthetic`、`group_by`（`spot` 或 `batch`）、`fixed_folds` 和 `samples`。每行需要 `id`、`spot`、`batch`、`dapi` 向量、`actin` 向量和 `label`。即使按 spot 划分，也要求批次非空。**合成例：清单比例 `0.28` 应转换为 `label: 28`。预测 `31` 时误差为 3 个百分点。** `0.28` 也会通过数值范围检查，单位换算必须在接入处测试。

当前仅有 `dapi_actin_ridge` 双通道回归。Ki-67（CH3）及其衍生量不得用于输入、掩膜、裁剪、筛样、归一化或调参。代码检查 spot 不跨折，不能核实向量来源或自动隔离供者。调用方还须将同一已知供者分在同折；要评价跨批次泛化，须整批留出。不能给缺失批次编造编号。

两项任务的 `imaging.run` 都只评估开发集。成功时返回 `protocol`、逐样本折外预测 `oof` 和 `metrics`；协议无效时返回 `blocked`、`blockers` 和空预测。**`oof`、原始映射、规则的 `trace` 和通用流程报告均应留在获准环境。** 清单命令的汇总也不自动获得公开许可。

### 2.3 论文规则：接在测量之后、训练之前

[候选目录](../examples/feature_rules.json) 的 `rule` 通过 `claim_id` 指向 `references`。Kowal 和 Haralick 提供测量定义，Hoffman 和 Yang 仅提供选题动机。版本和研究家族仍待核实；`catalog_sha256` 用于检查目录变化，不证明已通过复核。

[evaluate(rule, row, data=...)](../paper2kb/rules.py) 核对 `task` 和四项 `scope`。`rule` 指定 `id`、`op`、`feature`、`unit`、`scale_id` 和出处；`row.features[feature]` 携带 `value`、`unit`、`source`、通道、尺度和质控信息。传入任务卡还会检查字段白名单。来源声明不能代替对原始处理过程的核对。

| 无阈值候选 | 必要测量 | 合成验算 |
|---|---|---|
| `msc.nucleus_width_length.v1` | B：DAPI 独立掩膜、等比像素、同一有效非边界核的宽长，单位 `px` | 逐核取比再按视野平均：`(4/8 + 3/4) / 2 = 0.625`，无量纲 |
| `texture.glcm_contrast.v1` | A：D0 至 D3 明场；B：Actin。各自固定灰度映射与尺度，提供 16 级、间距 1 像素的水平和垂直有效邻接对频数 | 按频数加权平均灰度差的平方。明场为 `(3×4 + 1×1) / 4 = 3.25`，Actin 为 `(1×0 + 3×4) / 4 = 3`，单位 `level^2` |

成功返回 `computed`、`value`、`unit` 和 `trace`；拒用返回 `unknown`、空值和 `reason`。两者都带 `candidate_only: true`、`eligible_for_prediction: false`。`audit_candidates` 检查的是字段名，`missing_measurement` 不等于覆盖率为零，`declared_only` 也不证明某一行真的有数据。

**待实现的接口：** 在获准环境中，把可见通道的测量整理成上述 `row`，按任务、样本、采集日（仅 A）和规则版本保存候选值或拒用原因。另行绑定测量协议、实现版本、来源与复核记录。双审通过并锁定聚合及缺失处理方案后，再给 `imaging.py` 的 `_well`、`_spot` 增加独立的规则对照组。保留原基线与全部评估单位，按孔或视野报告可用数和拒用原因；不能填零、只筛成功行或修改候选标志绕过审核。

不要直接把 `row.features` 写进通用流程的 `samples[].features`。前者是带来源和单位的测量对象，后者只接受标量。即使只复制 `value`，也会改变所有对照组的共同输入，无法单独估计这条规则带来的增益。

## 3. 通用流程的五个阶段

[入口](../paper2kb/__main__.py) 读入一个 UTF-8 JSON 对象，丢弃外部传入的同名报告，依次调用各模块的 `run(data)`，把新结果写回对应键。正常完成时标准输出只含这五份报告。`--check-targets` 只运行第一步。

| 阶段 | 主要输入 | 输出和停止条件 |
|---|---|---|
| [targets](../paper2kb/targets.py) | `mode`、`synthetic`、`fm`、`tasks`、日期与 `samples` | `status`、`valid`。草案、空模板、分组泄漏或非法字段会在这里报错 |
| [overlap](../paper2kb/overlap.py) | 开发样本的可见概念与场景、`papers`、`claims`、截止日和排除策略 | `links[task][id]` 最多 5 条，另有 `coverage`、`shared_ids`、`manifest_sha256`。真实模式下范围不同、独立单位不足或没有可变共享主张都会阻止比较 |
| [evidence](../paper2kb/evidence.py) | 重新核对的清单、`evidence_input` 抽样计划、双人独立复核和必要的第三人裁决 | 计划有效后给出 `binding_sha256`。只有复核达标才有 `snapshot` 和 `reviewed_ids`；变更来源或自动结果后须重新绑定 |
| [predictions](../paper2kb/predictions.py) | 开发集、连接、复核快照、冻结原文向量和可选的 `fixed_folds` | `tasks[task].oof` 和 `controls`。真实模式下快照过期、未复核命中或无有效匹配对照时阻止比较 |
| [decision](../paper2kb/decision.py) | 同组配对的折外分数、预设门槛、复核成本 | `tasks` 中的差值与区间、`action`、`blockers`。有阻断项就 `hold`；即使建议 `independent_validation` 也只是建议复验 |

真实模式要求正整数 `horizon_days`、AP 或 MAE、每项至少 50 个独立连接单位，以及至少 40 段开发和 120 段盲审材料。当前 B 是同期估计，A 的候选主指标是平衡准确率，且两任务的证据范围不同、独立单位不足。不能伪造时间窗、替换指标或拆图凑数。[数值抽取器](../paper2kb/extraction.py) 只针对文献中风险比及区间的候选片段，不会生成影像测量规则。

**最容易混淆的是 `K`。** [预测代码](../paper2kb/predictions.py) 的 `_structured` 编码主张关系和方向，`K` 并没有调用 `rules.evaluate`。运行合成示例时，两个虚拟任务都命中 `e1`，因此可以演示移除共享主张。`predictions.status` 为 `synthetic`，同时 `evidence.snapshot` 为空、`decision.action` 为 `hold`。这只能证明接口可运行。

## 4. 接手顺序与验收

| 顺序 | 要做的事 | 验收或停止条件 |
|---|---|---|
| 1. 离线复现 | 跑 README 的测试、演示和候选规则算例 | 测试通过，演示停在 `hold`，三个算例与第 2.3 节一致。参照 [清单测试](../tests/test_manifests.py)、[规则测试](../tests/test_rules.py) 和 [流程测试](../tests/test_pipeline.py) |
| 2. 锁定协议 | 确认授权、A 的缺图形成时间与随访一致性、B 的核定量来源、通道配对、供者、批次、采集时间和像素尺度 | 每项先登记唯一主指标、最小有用增益、区间宽度、亚组风险和复核工时上限。未确认时保留草案，只做获准的核对 |
| 3. 先接 A | 获影像授权后接入冻结向量，保留缺图对照。参考 [向量测试](../tests/test_imaging.py) | 每孔恰好留出一次，同谱系不跨折。逐折、总体和四日齐全子集均报告；子集不重训，单类折的 ROC-AUC 和平衡准确率不可估。不能排除缺图影响时暂停扩大模型 |
| 4. 再接 B | 核对比例换算与分组，补训练折中位数和两个单通道基线，与双通道比较 | 每视野等权，误差按百分点报告。通道泄漏、标签来源不明或独立组不足时停在审计，不报告跨批次收益 |
| 5. 验证规则 | 两人独立核对出处、适用和拒用条件，分歧由第三人裁决。按第 2.3 节实现对照 | 固定输入、折、特征数上限和调参预算，比较影像、等量通用特征、读原文选特征、形式规则、置乱和去共享。无匹配对照记不可估 |

用同一孔或视野的配对差值，按独立组重采样并检查逐组剔除后的稳定性。增益、区间和风险须同时达到预设要求，才考虑独立来源复验。只有一个任务受益就只保留该分支。若两种选取方式得到相同特征，只比较复核工时和可复现性，不宣称预测更好。
