# 从论文目录到双任务评测：证据在哪一步变成可验算的规则？

> 面向接手流水线、修改算子和核对报告的开发者。第 1 节看四段式统一入口与产物，第 2 节查上游偏移校验与形式化门禁，第 3 节区分内存合成与本地影像清单，第 4 节核对两项任务的折外计算，第 5 节说明两个独立核查入口，第 6 节列修改与测试位置。文中算例来自仓库合成数据或标明的假设值，不含真实影像预测增益。

![四段式系统架构：papers 目录经 ingest、extractors、formalize 与 rules 生成 kb.json 和 fm_rules.json，再进入双任务评测并写入 outputs/pipeline/](architecture.svg)

[打开原尺寸架构图](architecture.svg) · [运行说明](../README.md) · [任务定义](../examples/targets.draft.json)

## 1. 四段式主路径与统一产物目录

**主入口将文献读取、证据抽取、规则编译和合成评测串成单次不可覆盖的运行，不回退到静态示例目录。** 在仓库根目录执行以下命令，程序从 `papers/` 读取开放获取文献，完成四段处理后将全部产物写入全新的 `outputs/pipeline/` 目录（目录已存在时直接报错退出）：

```bash
python3 -B -m paper2kb.pipeline --papers papers --out outputs/pipeline
```

[pipeline.py](../paper2kb/pipeline.py) 支持三类显式运行参数：

- **切换本机模型抽取**：传入 `--extractor local-chat --base-url http://127.0.0.1:8000/v1 --model <模型名>`。未指定时默认使用 `--extractor offline` 离线规则抽取；未开启 `local-chat` 时传入 `--base-url` 或 `--model` 会直接报错。
- **提交双人独立复核记录**：传入 `--reviews <复核文件>`，文件须为包含两条独立人工批准记录的 JSON 数组，用于将规则包状态从 `candidate` 更新为 `approved`。
- **固定合成随机种子**：传入 `--seed <整数>`（默认 `42`），仅控制下游内存合成图像，不影响上游文献读取与知识提取。

| 阶段 | 模块 | 输入 | 核心职责与约束 | 输出产物 |
|---|---|---|---|---|
| 1 · 文献读取 | [paper2kb.ingest](../paper2kb/ingest.py) | `papers/*.md`、`*.xml`、`*.txt` | 校验 `title`、`license` 与文献标识符，解析章节与段落范围，拒绝重复文献与符号链接 | 内存文献列表（含 `text` 与段落区间） |
| 2 · 知识提取 | [paper2kb.extractors](../paper2kb/extractors.py) | 段落文本与章节名 | 离线规则或本机回环 LLM 抽取直接引文，按原文子串与字符偏移强校验，区分测量定义、实验结论与动机 | `outputs/pipeline/kb.json` |
| 3 · 形式化编译 | [paper2kb.formalize](../paper2kb/formalize.py)、[paper2kb.rules](../paper2kb/rules.py) | 本次知识库、可选 `--reviews` | 将有计算依据的测量定义映射为受限算子，分离原文定位与本地假设，核对复核记录绑定的内容摘要 | `outputs/pipeline/fm_rules.json` |
| 4 · 双任务评测 | [paper2kb.demo](../paper2kb/demo.py)、[paper2kb.pixels](../paper2kb/pixels.py)、[paper2kb.imaging](../paper2kb/imaging.py) | 本次规则包、内存合成图像与标签 | A（`iPSC-CM`）与 B（`MSC`）各自按组留出评估。某项任务无匹配规则时，只计算该任务的基线 | `outputs/pipeline/report.html`、`report.json`、`oof.csv` |

单次运行在 `outputs/pipeline/` 下生成五份文件：`kb.json` 保存带字符偏移的原文证据库，`fm_rules.json` 保存受限算子与任务绑定，`report.html` 供离线查阅，`report.json` 记录上游统计（`upstream`）、配置哈希与各折指标，`oof.csv` 逐样本记录折外预测（OOF）。即使全流程跑通，`report.json` 中的 `decision.action` 仍保持 `hold`，合成实验只验收软件行为，不代表真实影像有效。

## 2. 上游三段怎样把原文变成受限算子？

### 2.1 `paper2kb.ingest`：确定性文本与段落坐标

`read_papers` 按文件名排序读取 `papers/` 下的 `.md`、`.txt` 和 JATS `.xml` 普通文件，跳过隐藏文件与 `README`。每篇文献必须提供 `title`、`license` 以及 `doi`、`pmcid`、`pmid` 至少一项；可选同名 `.json` 旁路文件补充元数据，但标识符与正文冲突时立即报错。若两篇文件的 `pmcid`、`pmid`、`doi` 或正文摘要重复，程序拒绝继续。

对于 `.md` 与 `.txt`（`coordinate_space` 为 `utf8_source_text`），`kb.papers[].text` 保留原始 UTF-8 文本并记录每个段落起止下标；对于 JATS `.xml`（`coordinate_space` 为 `jats_rendered_text`），程序按摘要与正文章节拼接段落并禁用自定义 XML 实体。两类输入都在 `paragraphs` 中保存基于 0 的半开区间 `[start, end)`。

### 2.2 `paper2kb.extractors`：双后端共享子串与偏移强校验

`Offline`（默认）按句子切分并识别显微成像、核形态、纹理与分组相关表述；`LocalChat` 仅允许连接 `127.0.0.1`、`localhost` 或 `::1` 上的 `/v1/chat/completions` 接口，固定 `temperature=0`、禁用重定向，并在提示词中将论文段落声明为纯数据而非指令。

**无论使用哪个抽取后端，候选条目都必须通过同一个 `_ground` 校验。** 抽取器返回的段落内偏移会被换算为整篇 `kb.papers[].text` 上的 Unicode `[start, end)` 精确偏移，并逐字比对 `paper["text"][start:end] == quote`；任一字符不符、越界或字段缺失都会抛出 `ValueError`，拒绝生成规则包。校验通过后写入 `kb.json`（`schema` 为 `paper2kb.kb.v1`）：

- `measurement_definition`：测量定义候选，可能只有方法名称。第 2.3 节的编译器另行判断是否有计算依据。
- `empirical_claim`：文献报告的观察结果或统计结论（含阴性结论，如 `no_improvement_or_nonsignificance`，会进入 `report.json` 的 `upstream.cautions` 提示反例，绝不当作特征公式）。
- `motivation`：研究背景、假设或选题动机。

### 2.3 `paper2kb.formalize` 与 `paper2kb.rules`：白名单编译与复核门禁

`compile_rules` 先复核 `kb_sha256`、每篇文献的 `text_sha256` 以及每条引文的切片一致性，再过滤 `kb.claims`：

1. 非 `measurement_definition` 条目全部记入 `skipped`（原因为 `not_a_definition`），实验结论与动机不会变成算子。
2. 含否定、倒数或相关性措辞的句子不予采纳；仅提及方法名而无显式计算定义（`named_method_only`）且无同概念公式支撑时，记入 `skipped`（`method_without_formula`）。
3. 只有命中受限算子白名单的定义才会写入 `fm_rules.json`（`catalog_version` 为 `paper2fm.rules.v1`），生成 `rules[task][operator_id]`、`operators`、`references` 与 `formulas`，不执行任何来自论文文本的动态表达式。

`operators[operator_id]` 将原文出处 `claim_ids` 与本地工程假设 `local_assumptions` 显式拆开，并在计算时由 [rules.evaluate](../paper2kb/rules.py) 核对任务、`scope`、单位与 `scale_id`：

| 受限算子 ID | 绑定任务与通道 | 本地假设与拒用条件 | 合成验算示例 |
|---|---|---|---|
| `msc.nucleus_width_length.v1` | B：`DAPI` | 仅用 DAPI 独立掩膜的非边界有效核，同尺度等比像素，单位 `px`，无有效核或 `宽 > 长` 时拒用 | 逐核取宽长比再按视野平均：`(4/8 + 3/4) / 2 = 0.625`，无量纲 |
| `texture.glcm_contrast.v1` | A：`brightfield`；B：`Actin` | 8 位灰度量化为 16 级，合并间距 1 像素的水平和垂直有效邻接对频数，缺方向或无有效对时拒用 | 按频数加权平均灰度差平方：A 为 `(3×4 + 1×1) / 4 = 3.25`，B 为 `(1×0 + 3×4) / 4 = 3`，单位 `level^2` |

`fm_rules.json` 对规则包内容与实现文件哈希计算 `binding_sha256`。未传 `--reviews` 时，`review_status` 为 `candidate`（`candidate_only: true`）；传入两条不同审核人的独立人工批准记录（`human: true`、`independent: true`、`decision: "approve"` 且 `binding_sha256` 完全一致）时，`review_status` 变为 `approved`。**即便状态为 `approved`，`eligible_for_prediction` 仍为 `false`**，表示仅确认规则包与原文核对无误，不代表已完成真实影像尺度校准或外部验证。

## 3. 内存合成与本地影像文件走哪条分支？

`paper2kb.pipeline` 不接收 `--manifest`。架构图中的本地清单虚线是独立的 [paper2kb.demo](../paper2kb/demo.py) 入口：不带 `--manifest` 时使用固定的示例目录 [feature_rules.json](../examples/feature_rules.json) 生成内存合成对照（首次输出到 `outputs/demo/`）；带 `--manifest` 时进入本地文件基线评估。**文献编译生成的规则包只供内存合成对照；读取本地文件时，即使清单写明 `synthetic: true`，`config.rules` 仍固定为 `disabled`。**

本地文件模式需分两步执行，且私有清单、折表、原图与报告只留在获准环境，不提交到仓库：

1. 若尚无 `paper2kb.images.v1` 清单，用 [paper2kb.prepare](../paper2kb/prepare.py) 将原始索引转为私有 JSON。该命令只核对索引与文件元数据，不解码像素；`--allow-local` 与指向新文件路径的 `--out` 必填，且输出清单的父目录须包含全部图像。
2. 指定清单之外的新报告目录，运行 `python3 -B -m paper2kb.demo --manifest "$MANIFEST" --allow-local --out "$REPORT_DIR"`。本地模式不接受 `--seed`、`--rules` 或 `--export-example`。

| 任务 | `prepare` 索引输入 | 清单单行结构 |
|---|---|---|
| A：一孔 | `--xlsx` 配 `--track-folds`，按「逐图索引」S 列定位 D0–D3 明场图 | `id`、`lineage`、`fold`、`label`、`brightfield`（四日槽位，至少一天有图） |
| B：一视野 | `--msc` 配 `--msc-root`，按 `CH1_path`、`CH2_path` 定位图像，可选 `--batch-folds` | `id`、`spot`、`batch`、`donor`、`fold`、`fraction_detectable_snr3`、`DAPI`、`Actin` |

[image_inputs.local_rows](../paper2kb/image_inputs.py) 核对分组不跨折，折号从 `0` 起连续且至少两折。B 缺少供者、批次、折号或独立批次不足时，`demo` 将 B 标为 `blocked` 并以退出码 `1` 结束，合格的 A 仍正常写出结果。[pixels.read_image](../paper2kb/pixels.py) 用标准库读取 8 位 PGM，JPEG、TIFF、PNG 需安装 Pillow 且只接受单帧 8 位灰度 `L`。文件模式不提供物理尺度校准，`usable_rows` 与 `rejections` 记为 `null`，表示未评估规则适用性，不能解读为覆盖率等于零。

## 4. 双任务折外评测怎样隔离泄漏？

[demo._measure](../paper2kb/demo.py) 将可见像素的特征提取与标签分离，[imaging.run](../paper2kb/imaging.py) 保证同一任务内所有对照组共用同一批样本与固定折划分。特征标准化与缺失均值填补均只在训练折拟合；两项任务各自训练、各自评估，不合并样本或模型。

### 4.1 任务 A（`iPSC-CM`）：D0–D3 明场与缺图掩码早筛

观测截止到 D3 结束，预测目标是 D10 起是否曾记录到跳动（至少一次有效阳性记 `1`，有有效记录且全零记 `0`，全空记未知）。默认合成集按 12 个谱系固定分四折（各留出 2、3、4、3 个谱系，对应 8、6、11、5 孔），同谱系与同孔图像绝不跨折。

多图聚合先在同孔同日内对各图特征求均值，再对有图的日期等权平均。例如某特征在 D0 有 `2`、`4` 两张图，D1 有 `9` 一张图，D2 与 D3 缺图，则孔级特征为 `((2 + 4) / 2 + 9) / 2 = 6`，四日掩码为 `[1, 1, 0, 0]`。实验依次比较训练折阳性率 `train_prevalence`、四日掩码 `mask_lr`、仅 D3 掩码 `d3_lr`、纯灰度 `image_lr`、掩码加灰度 `mask_image_lr`，以及合成模式下追加明场纹理对比度的 `with_rules`；分类阈值固定为 `0.5`，报告 ROC-AUC、平衡准确率、灵敏度、特异度与 Brier，合成增益定义为 `with_rules` 减去 `mask_image_lr` 的平衡准确率。

### 4.2 任务 B（`MSC`）：DAPI + Actin 整批留出估计

仅用可见通道 `DAPI` 与 `Actin` 估计同期可检出 Ki-67 阳性比例 `fraction_detectable_snr3`。Ki-67（CH3）只用于计算参考标签，严禁进入输入、分割掩膜、筛样、归一化或调参。同一批次、供者或 `spot` 的视野必须留在同一折。

读入标签时将比例乘以 `100` 换算为百分数；若实测比例为 `0.28`（即 `28`）、模型预测 `31`，单视野绝对误差为 `|31 − 28| = 3` 个百分点，按视野等权平均得到 MAE。实验依次比较训练折中位数 `train_median`、`dapi_ridge`、`actin_ridge`、双通道基线 `dapi_actin_ridge`，以及合成模式下追加核宽长比与 Actin 纹理对比度的 `with_rules`；合成增益定义为双通道基线 MAE 减去 `with_rules` 的 MAE。

## 5. 两个独立核查入口分别回答什么问题？

以下两条路径独立运行，不会自动向 `paper2kb.pipeline` 或 `paper2kb.demo` 注入样本或审批状态：

- **原始清单复算（[paper2kb.manifests](../paper2kb/manifests.py)）**：不打开任何图像。A 的 `summarize_a` 核对工作簿与 Track 映射并运行不看像素的缺图基线；B 的 `check_msc` 核对 `positive_nuclei / nucleus_count` 与 `fraction_detectable_snr3` 的算术一致性、正分母及批次统计。
- **通用文本主张流程（`python3 -B -m paper2kb examples/smoke.json`）**：由 [__main__.py](../paper2kb/__main__.py) 依次调用 [targets](../paper2kb/targets.py)、[overlap](../paper2kb/overlap.py)、[evidence](../paper2kb/evidence.py)、[predictions](../paper2kb/predictions.py) 与 [decision](../paper2kb/decision.py) 五个阶段，用于检验通用文本证据准入协议与门禁逻辑；其中的结构化对照不调用影像算子 `rules.evaluate`。

## 6. 修改位置与验收清单

在仓库根目录依次运行单元测试与四段式主入口，确认全部测试通过且产物齐全：

```bash
python3 -B -m unittest discover -s tests
python3 -B -m paper2kb.pipeline --papers papers --out outputs/pipeline-check
```

| 修改模块 | 对应测试与核对重点 |
|---|---|
| [ingest.py](../paper2kb/ingest.py)、[extractors.py](../paper2kb/extractors.py)、[formalize.py](../paper2kb/formalize.py)、[pipeline.py](../paper2kb/pipeline.py) | [test_paper_pipeline.py](../tests/test_paper_pipeline.py)；核对 `kb.json` 的 `Unicode [start, end)` 子串切片一致性、阴性结论不转算子、`fm_rules.json` 的 `review_status` 门禁及拒绝覆盖已有目录 |
| [prepare.py](../paper2kb/prepare.py)、[image_inputs.py](../paper2kb/image_inputs.py) | [test_prepare.py](../tests/test_prepare.py)；核对 A 仅引用 D0–D3、B 不引入 CH3，批次不足时返回 `blocked` 而非伪造折号 |
| [pixels.py](../paper2kb/pixels.py)、[catalog.py](../paper2kb/catalog.py)、[rules.py](../paper2kb/rules.py) | [test_pixels.py](../tests/test_pixels.py)、[test_catalog.py](../tests/test_catalog.py)、[test_rules.py](../tests/test_rules.py)；核对第 2.3 节算例、单位与拒用原因 |
| [imaging.py](../paper2kb/imaging.py)、[demo.py](../paper2kb/demo.py)、[demo_report.py](../paper2kb/demo_report.py) | [test_imaging.py](../tests/test_imaging.py)、[test_demo.py](../tests/test_demo.py)；默认合成 A 为 30 孔 12 谱系，B 为 32 视野 8 批次，`oof.csv` 共 `30 × 6 + 32 × 5 = 340` 行预测记录 |
| [evidence.py](../paper2kb/evidence.py) 及通用五阶段模块 | [test_evidence.py](../tests/test_evidence.py)、[test_pipeline.py](../tests/test_pipeline.py)；合成输入、过期摘要或缺少裁决时不得签发合格快照 |
| [架构图源文件](architecture.svg) | 浏览器打开 SVG 并缩放到 860px 正文宽度，核对四段模块名、正交连线与 `outputs/pipeline/` 五项产物清晰无遮挡 |
