# 双任务影像实验：论文规则在哪一步进入模型？

> 面向接手实验、修改代码和核对报告的同学。第 1 节看主路径，第 2 节接本地文件，第 3、4 节核对预测和测量，第 5 节区分独立入口，第 6 节查修改点。算例来自仓库合成数据或标明的假设值，不含真实影像成绩。

## 1. 先看输入，再读结果

**只有程序在内存中生成图像时，才比较加入候选规则前后的预测结果。** [实验入口](../paper2kb/demo.py) 按是否提供 `--manifest` 选择路径。读取文件时，即使清单声明 `synthetic: true`，也只评估基线、核对测量情况。当前没有通过真人双审的影像规则，真实预测增益和医学收益均未证实。

![双任务架构：合成图像可做规则对照；本地文件只跑基线。A 按谱系分孔，B 整批留出。原始清单和通用文献审核单独运行。](architecture.svg)

[打开原尺寸架构图](architecture.svg) · [运行说明](../README.md) · [任务定义](../examples/targets.draft.json)

在仓库根目录运行 `python3 -B -m paper2kb.demo`。[synthetic.demo](../paper2kb/synthetic.py) 默认用种子 `42` 生成灰度图和模拟标签。图案和标签受同一组模拟变量影响，分数差异只能说明程序在这种构造下的表现。两个任务不合并样本、标签或模型。

首次运行在 `outputs/demo/` 下生成报告；目录已存在时依次使用 `demo-2/`、`demo-3/`。先离线打开 `report.html`，再用 `report.json` 核对来源版本、分组、拒用情况和指标。**判断能否比较规则，看 `mode`，不能只看 `synthetic`。** 内存合成为 `generated`，文件输入为 `local`，后者的 `config.rules` 为 `disabled`。

`oof.csv` 保存折外预测（OOF）。评估某个样本时，模型训练不使用该样本所在组的数据。运行成功不改变 `hold / insufficient` 的结论。

## 2. 有本地文件时，谁读索引，谁读原图？

**清单授权不包含影像授权。** 仅获准核对清单时用第 5 节的 `paper2kb.manifests`。下列两步都需要相应授权。私有清单、折表、图像与报告只留在获准环境，不提交到仓库。

1. 已有 `paper2kb.images.v1` 清单时跳过转换。否则用 [paper2kb.prepare](../paper2kb/prepare.py) 将 XLSX 或 CSV 转为私有 JSON。它核对索引和文件元数据，不解码原图。`--allow-local` 和 `--out` 必填，后者指向**尚不存在的文件**，其父目录须包含全部图像。输入参数见 `python3 -B -m paper2kb.prepare --help`。
2. 确认 `MANIFEST` 指向该 JSON，`REPORT_DIR` 指向清单目录之外的**新目录**。运行 `python3 -B -m paper2kb.demo --manifest "$MANIFEST" --allow-local --out "$REPORT_DIR"`。命令不会根据文件标记启用规则对照，也不接受 `--rules`。

| 任务 | `prepare` 的索引输入 | 交给 `demo` 的一行 |
|---|---|---|
| A：一孔 | `--xlsx` 与 `--track-folds` 配对。按「逐图索引」S 列相对工作簿定位 D0–D3 的图像 | `id`、`lineage`、`fold`、`label`、`brightfield`。四个日位分别为路径、同日路径列表或 `null`，至少一天有图 |
| B：一视野 | `--msc` 配 `--msc-root`，按 `CH1_path`、`CH2_path` 定位图像。`--batch-folds` 可选，缺折号不能评分 | `id`、`spot`、`batch`、`donor`、`fold`、`fraction_detectable_snr3`、`DAPI`、`Actin` |

[image_inputs.local_rows](../paper2kb/image_inputs.py) 按任务核对字段和分组，再从清单目录下读取相对路径。折号从 `0` 开始且连续，至少两折；同组不得跨折。B 缺供者、批次、折号或独立批次不足时，不能用视野号代替分组。此时 `demo` 将 B 标为 `blocked`，写出报告并返回退出码 `1`。**合格的 A 仍有结果。**

[pixels.read_image](../paper2kb/pixels.py) 用标准库读取 8 位 PGM（P2 或 P5，最大值 `255`）。JPEG、TIFF、PNG 需要 Pillow，只接受单帧 8 位灰度 `L`，不自动选通道、降位或缩放。`pixels.extract` 从每张图计算灰度均值与总体标准差，不读取标签。

真实文件入口不提供物理尺度校准。`measurement` 为 `None` 时仍有基线向量，不能借用合成尺度。`report.json` 中的 `measurements` 逐通道记录图像数 `images` 和产生测量的图像数 `measured`。文件模式不调用 `rules.evaluate`，`usable_rows` 和 `rejections` 为 `null`，表示未评估规则适用性，不能读作覆盖率为零。

## 3. 怎样保证对照只相差候选规则？

[demo._measure](../paper2kb/demo.py) 分开传递基线向量、候选值和标签。[imaging.run](../paper2kb/imaging.py) 让同一任务内的各组沿用同一批样本和固定折。标准化只在训练折拟合。仅在内存合成实验中，`with_rules` 才在指定基线上增加候选值；缺失时用该训练折的均值填补，训练折整列缺失就省略该列。测量记录仍保留缺失状态。

### 3.1 A：缺图本身也可能有预测力

预测截止到 D3 结束，目标是 D10 起是否曾记录到跳动。有一次有效阳性就记阳性，有有效记录且全零才记阴性，全空是未知。晚期图像、标签、路径和分组编号不能作特征。四折分别留出 2、3、4、3 个谱系，对应 8、6、11、5 孔。同孔的图像不增加独立样本数。

先在同一孔同一天内平均各图向量，再对有图的日子等权平均。例如某一维在 D0 有 `2`、`4` 两个值，D1 只有 `9`，其余两天缺图，则该维是 `((2 + 4) / 2 + 9) / 2 = 6`，不是三张图直接平均的 `5`。四日掩码为 `[1, 1, 0, 0]`，`1` 表示有图。

| 看什么 | 对照与指标 |
|---|---|
| 不看像素 | 训练折阳性率 `train_prevalence`、四日掩码 `mask_lr`、仅 D3 掩码 `d3_lr`。`descriptive.d3_mask` 是事后规则，不是折外预测 |
| 看像素 | `image_lr` 只用灰度统计量，`mask_image_lr` 再加四日掩码。合成组在后者上增加明场纹理对比度 |
| 读成绩 | 分类阈值为 `0.5`。报告 ROC-AUC、平衡准确率、灵敏度、特异度和 Brier。合成增益取增强组平衡准确率减去 `mask_image_lr` 的平衡准确率 |

若 D3 结束时还不知道哪些图会缺失，掩码只用于诊断偏差。`complete_days` 从同一批折外预测中筛出四天齐全的孔，不重训。单类验证折的 ROC-AUC 和平衡准确率不可估，不能填零。

### 3.2 B：视野等权，整批留出

只用 DAPI 和 Actin 估计同期 Ki-67 阳性比例，不预测未来产量。Ki-67（CH3）及其衍生量不得用于输入、掩膜、裁剪、筛样、归一化或调参。文件入口要求同一批次、供者或 spot 的视野同折，不能把核或裁块当独立重复。

比较训练折中位数 `train_median`、单通道 `dapi_ridge` 和 `actin_ridge`、双通道 `dapi_actin_ridge`。默认合成组在双通道上增加核宽长比和 Actin 纹理对比度。`--rules texture` 只保留纹理候选，不改变双通道基线。

清单中的 `fraction_detectable_snr3` 是比例，读入时乘以 `100` 转为百分数。假设比例为 `0.28`，预测为 `31`，则绝对误差是 `|31 − 28| = 3` 个百分点。逐视野等权平均得到 MAE。合成增益取双通道基线的 MAE 减去增强组的 MAE，方向与 A 的减法相反。

## 4. 如何从候选值追溯到文献？

`paper2kb` 记录来源、主张和适用范围。`paper2fm` 指将测量定义写成可计算、能拒用的形式化模型（FM），没有同名命令。[catalog.load_catalog](../paper2kb/catalog.py) 读取人工整理的[候选目录](../examples/feature_rules.json)，不检索论文或自动解析 PDF。模板不携带示例行、预期答案或示例尺度。`catalog_version` 和 `catalog_sha256` 标识目录版本与内容，不代表已经通过审核。

按规则的 `claim_id` 查 `references` 中的 `locator` 和本地改动 `adaptation`。Kowal 和 Haralick 是测量定义的出处，Hoffman 和 Yang 仅提供选题动机。两任务可以复用纹理公式，但不能据此认定终点相同。DAPI 亮区只是核形状的演示近似，尚未验证分割质量。

[evaluate(rule, row, data=...)](../paper2kb/rules.py) 核对 `task` 和四项 `scope`。`rule` 指定 `id`、`op`、`feature`、`unit`、`scale_id` 和出处；`row.features[feature]` 携带 `value`、`unit`、`source`、通道、尺度和质控信息。传入任务卡还会检查字段白名单。来源声明不能代替对原始处理过程的核对。

| 无阈值候选 | 必要测量 | 合成验算 |
|---|---|---|
| `msc.nucleus_width_length.v1` | B：DAPI 独立掩膜、等比像素、同一有效非边界核的宽长，单位 `px` | 逐核取比再按视野平均：`(4/8 + 3/4) / 2 = 0.625`，无量纲 |
| `texture.glcm_contrast.v1` | A：D0 至 D3 明场；B：Actin。各自固定灰度映射与尺度，提供 16 级、间距 1 像素的水平和垂直有效邻接对频数 | 按频数加权平均灰度差的平方。明场为 `(3×4 + 1×1) / 4 = 3.25`，Actin 为 `(1×0 + 3×4) / 4 = 3`，单位 `level^2` |

成功返回 `computed`、`value`、`unit` 和 `trace`；拒用返回 `unknown`、空值和 `reason`。两者都带 `candidate_only: true`、`eligible_for_prediction: false`。`audit_candidates` 检查的是字段名，`missing_measurement` 不等于覆盖率为零，`declared_only` 也不证明某一行真的有数据。

以默认合成报告为例，`tasks.A.measurements.brightfield.claim` 指向 `haralick-contrast`。在 `catalog.references` 内查同名记录可见文献出处和本地改动；在 `tasks.A.oof` 的 `candidate_values` 里查逐孔聚合值。`trace` 是单次算子的返回字段，报告不会逐图保存全部原始测量。

不要直接把 `row.features` 写进通用流程的 `samples[].features`。前者是带来源和单位的测量对象，后者只接受标量。即使只复制 `value`，也会改变所有对照组的共同输入，无法单独估计这条规则带来的增益。

## 5. 两个独立入口分别回答什么问题？

### 5.1 原始记录能否复算？

[paper2kb.manifests](../paper2kb/manifests.py) 不生成影像清单，也不打开图像。A 的 `summarize_a` 从「序列总览」「逐图索引」和 Track 映射核对掩码与标签，再调用 `imaging.run` 计算不看像素的基线。B 的 `check_msc` 核对 `positive_nuclei / nucleus_count` 与 `fraction_detectable_snr3`，要求分母为正，并统计 spot 和批次。合并所有核的 `pooled_positive_percent` 不能代替每个视野的标签。

### 5.2 文献主张能否用于通用证据比较？

`python3 -B -m paper2kb examples/smoke.json` 演示通用流程。它与影像实验使用不同的输入协议，生成的审核快照不会自动批准第 4 节的候选规则。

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

## 6. 在哪里改，怎样验收？

从仓库根目录执行 `python3 -B -m unittest discover -s tests`。再跑第 1 节的默认命令。合成算例只验收软件行为，不设「增强组必须获胜」的通过条件。

| 修改点 | 验收位置与预期 |
|---|---|
| [索引转换](../paper2kb/prepare.py) 与[文件输入](../paper2kb/image_inputs.py) | [转换测试](../tests/test_prepare.py)；A 只引用 D0–D3，B 不引入 CH3。分组不足时查 `tasks.B.blockers`，不补造批次 |
| [图像提取](../paper2kb/pixels.py)、[目录](../paper2kb/catalog.py) 与[算子](../paper2kb/rules.py) | [像素测试](../tests/test_pixels.py)、[目录测试](../tests/test_catalog.py)、[规则测试](../tests/test_rules.py)；核对第 4 节的算例、出处、单位和拒用条件 |
| [折外评估](../paper2kb/imaging.py) 与[对照选择](../paper2kb/demo.py) | [分组测试](../tests/test_imaging.py)；默认合成 A 为 30 孔、12 个谱系，B 为 32 个视野、8 个批次。每个样本在每个对照组恰好留出一次 |
| [报告写入](../paper2kb/demo_report.py) | [演示集成测试](../tests/test_demo.py)；核对 HTML 与 JSON 的同组指标。CSV 按任务、样本和对照组展开，默认合成有 `30 × 6 + 32 × 5 = 340` 条预测，不含表头。文件模式没有 `with_rules`，成功任务的 `comparison` 为 `null` |
| [通用审核](../paper2kb/evidence.py) | [审核测试](../tests/test_evidence.py) 和[流程测试](../tests/test_pipeline.py)；合成记录、过期绑定或缺少必要裁决时不得生成合格快照 |
| [架构图源文件](architecture.svg) | 修改对应 `id` 的分组。浏览器直接打开 SVG，再按正文宽度缩小，核对中文、连线和两条输入路径；无需联网或渲染插件 |

**尚未验收的是实际收益。** 真实对照前须核实授权、时间边界、分组、标签来源和成像尺度，两人独立复核测量出处、适用和拒用条件，有分歧时交第三人裁决。还需预先锁定主指标、最小有用增益、风险和成本上限，再按独立组比较同一批样本上的配对结果，最后用独立来源复验。修改清单标志或目录哈希不能代替这些工作。
