# 从论文目录到双任务评测：证据在哪一步变成可验算的规则？

> 面向接手流水线、修改算子和核对报告的开发者。第 1 节看四段式统一入口与产物，第 2 节查上游偏移校验与形式化门禁，第 3 节区分内存合成与本地影像清单，第 4 节核对两项任务的折外计算，第 5 节说明两个独立核查入口，第 6 节列修改与测试位置。文中算例来自仓库合成数据或标明的假设值，不含真实影像预测增益。

![四段式系统架构：papers 目录经 ingest、extractors、formalize 与 rules 生成 kb.json 和 fm_rules.json，再进入双任务评测并写入 outputs/pipeline/](architecture.svg)

[打开原尺寸架构图](architecture.svg) · [运行说明](../README.md) · [任务定义](../examples/targets.draft.json)

## 1. 四段式主路径与统一产物目录

**主入口将文献读取、证据抽取、规则编译和合成评测串成单次不可覆盖的运行，不回退到静态示例目录。** 在仓库根目录执行以下命令，程序从 `papers/` 读取开放获取文献，完成四段处理后将全部产物写入全新的 `outputs/pipeline/` 目录（目录已存在时直接报错退出）：

```bash
python3 -B -m paper2kb.pipeline --papers papers --out outputs/pipeline
```

[pipeline.py](../paper2kb/pipeline.py) 默认不访问影像目录。第 3 节说明如何挂载授权数据。其他参数包括：

- **切换本机模型抽取**：传入 `--extractor local-chat --base-url http://127.0.0.1:8000/v1 --model <模型名>`。未指定时默认使用 `--extractor offline` 离线规则抽取；未开启 `local-chat` 时传入 `--base-url` 或 `--model` 会直接报错。
- **提交双人独立复核记录**：传入 `--reviews <复核文件>`，文件须为包含两条独立人工批准记录的 JSON 数组，用于将规则包状态从 `candidate` 更新为 `approved`。
- **固定随机种子**：传入 `--seed <整数>`（默认 `42`），控制图像合成、日序和规则值置乱及组级重采样，不影响知识提取或折号。

| 阶段 | 模块 | 输入 | 核心职责与约束 | 输出产物 |
|---|---|---|---|---|
| 1 · 文献读取 | [paper2kb.ingest](../paper2kb/ingest.py) | `papers/*.md`、`*.xml`、`*.txt` | 校验 `title`、`license` 与文献标识符，解析章节与段落范围，拒绝重复文献与符号链接 | 内存文献列表（含 `text` 与段落区间） |
| 2 · 知识提取 | [paper2kb.extractors](../paper2kb/extractors.py) | 段落文本与章节名 | 离线规则或本机回环 LLM 抽取直接引文，按原文子串与字符偏移强校验，区分测量定义、实验结论与动机 | `outputs/pipeline/kb.json` |
| 3 · 形式化编译 | [paper2kb.formalize](../paper2kb/formalize.py)、[paper2kb.rules](../paper2kb/rules.py) | 本次知识库、可选 `--reviews` | 将有计算依据的测量定义映射为受限算子，分离原文定位与本地假设，核对复核记录绑定的内容摘要 | `outputs/pipeline/fm_rules.json` |
| 4 · 双任务评测 | [demo](../paper2kb/demo.py)、[pixels](../paper2kb/pixels.py)、[imaging](../paper2kb/imaging.py)、[ablations](../paper2kb/ablations.py) | 本次规则包、内存合成图像或显式挂载的清单和图像 | A 和 B 分开留组评估。规则不可用时保留基线；跨批条件不足时只核对覆盖 | `outputs/pipeline/report.html`、`report.json`、`oof.csv` |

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

`fm_rules.json` 的 `binding_sha256` 绑定知识库、规则、实现文件及挂载任务的尺度协议摘要。`--write-review-template` 生成两条 `pending` 记录；不同审核人须独立核实并填写 `reviewer`、`status: "approved"`、`human: true`、`independent: true`、`decision: "approve"`。来源、实现或尺度变化后须重新核对。两票一致时 `review_status` 为 `approved`，允许在声明尺度的开发集进行规则对照；`eligible_for_prediction` 仍为 `false`，不代表临床使用许可或外部验证。

## 3. 内存合成与本地影像文件走哪条分支？

无挂载参数时，`pipeline` 使用合成影像。获准后，显式传入 `--allow-local`，配对提供 A 的 `--ipsc-manifest`、`--ipsc-images` 或 B 的 `--msc-manifest`、`--msc-images`。只指定一项就只跑一项。两项可复用同一个 JSON 的不同任务。支持直接输入 CSV，字段见 [README](../README.md)。旧 `paper2kb.demo` 独立运行时仍用固定示例目录，带 `--manifest` 时只跑文件基线。

| `evaluation_mode` | 触发条件 | 文件规则是否入模 |
|---|---|---|
| `baseline_only` | 挂载后默认 | 否。A 仍运行时序对照；有尺度时核对测量覆盖 |
| `exploratory_unreviewed` | 每项有尺度，显式 `--allow-candidate-eval` | 是。终端和两类报告均注明未双审，不允许与 `--reviews` 混用 |
| `approved` | 每项有尺度且两条 `--reviews` 记录通过 | 是。仍只在开发集评估 |

`--ipsc-scale-id`、`--msc-scale-id` 是调用者对同任务空间尺度一致、像素等比且强度映射固定的声明，不用合成尺度补缺。清单自称合成不能绕过门禁。私有清单、折表、图像和所有报告都留在获准环境内。

| 任务 | `prepare` 索引输入 | 清单单行结构 |
|---|---|---|
| A：一孔 | `--xlsx` 配 `--track-folds`，按「逐图索引」S 列定位 D0–D3 明场图 | `id`、`lineage`、`fold`、`label`、`brightfield`（四日槽位，至少一天有图） |
| B：一视野 | `--msc` 配 `--msc-root`，按 `CH1_path`、`CH2_path` 定位图像，可选 `--batch-folds` | `id`、`spot`、`batch`、`donor`、`fold`、`fraction_detectable_snr3`、`DAPI`、`Actin` |

[prepare](../paper2kb/prepare.py) 负责 CSV 原始列和标签复算。[image_inputs](../paper2kb/image_inputs.py) 在解码前核对整批字段、相对路径、解析后的路径、文件重复与分组。A 只接收四个日位的明场图，B 只接收 DAPI 和 Actin。检测到晚期日位、标签暗示、禁用通道或额外输入列时拒绝本次运行。无法仅凭路径验证实际通道身份。

[pixels.read_image](../paper2kb/pixels.py) 用标准库读取 8 位 PGM、灰度复制的 PPM 和非交错 PNG。Pillow 可选读取 8 位灰度 JPEG、8 位或无符号 16 位单帧灰度 TIFF。16 位必须有尺度，固定按 `(value + 128) // 257` 映射，不对每张图单独拉伸。缺少尺度时 8 位输入只能算基线，覆盖率不可估。`measurements` 下的 `coverage` 记录 `computable`、`total` 和 `fraction`；已知尺度下分割失败的视野保留在分母，缺失值不当零。

## 4. 双任务折外评测怎样隔离泄漏？

[demo._measure](../paper2kb/demo.py) 将可见像素的特征提取与标签分离，[imaging.run](../paper2kb/imaging.py) 保证同一任务内所有对照组共用同一批样本与固定折划分。特征标准化与缺失均值填补均只在训练折拟合；两项任务各自训练、各自评估，不合并样本或模型。

### 4.1 任务 A（`iPSC-CM`）：D0–D3 明场与缺图掩码早筛

观测截止到 D3 结束，预测目标是 D10 起是否曾记录到跳动（至少一次有效阳性记 `1`，有有效记录且全零记 `0`，全空记未知）。默认合成集按 12 个谱系固定分四折（各留出 2、3、4、3 个谱系，对应 8、6、11、5 孔），同谱系与同孔图像绝不跨折。

多图聚合先在同孔同日内对各图特征求均值，再对有图的日期等权平均。例如 D0 有 `2`、`4` 两个值，D2 只有 `9`，则孔级均值为 `((2 + 4) / 2 + 9) / 2 = 6`，掩码为 `[1, 0, 1, 0]`，斜率为 `(9 - 3) / 2 = 3`。保留训练折阳性率、四日掩码、仅 D3、纯灰度、灰度加掩码等基线。`with_rules` 在灰度加掩码上增加纹理对比度。分类阈值固定为 `0.5`，报告 ROC-AUC、平衡准确率、灵敏度、特异度与 Brier。总体、逐折和四日齐全子集沿用同一批折外预测，不重训；单类折的 ROC-AUC 与平衡准确率不可估。

### 4.2 任务 B（`MSC`）：DAPI + Actin 整批留出估计

仅用可见通道 `DAPI` 与 `Actin` 估计同期可检出 Ki-67 阳性比例 `fraction_detectable_snr3`。Ki-67（CH3）只用于计算参考标签，严禁进入输入、分割掩膜、筛样、归一化或调参。同一批次、供者或 `spot` 的视野必须留在同一折。

比例乘以 `100` 换算为百分数；若参考比例为 `0.28`、预测为 `31`，单视野误差为 `|31 − 28| = 3` 个百分点。按视野等权算 MAE，并逐批报告。比较训练折中位数、两种单通道和双通道基线。`with_rules` 在双通道基线上追加核宽长比与 Actin 纹理对比度。

挂载时，若所有折号都为空，按有完整供者信息的已知批次逐批留出；否则保留给定划分。只用分组完整的视野训练和评分。若有排除，`grouping.cross_batch` 为 `restricted_known_only`；不足两折时为 `not_estimable`，不出跨批分数，不影响独立运行的 A。未知批次不会得到独立批次号。

### 4.3 四类对照与组级稳健性

所有对照固定折、训练参数和零调参预算。A 保持 L2 逻辑回归、B 保持岭回归。详见 [ablations.py](../paper2kb/ablations.py)。

| 对照 | 实现与解释 |
|---|---|
| `slope_lr`、`day_shuffle_lr` | A 对可见日期做最小二乘斜率，少于两日记缺失。孔内只打乱向量与可见日的对应，掩码不变 |
| `generic_matched` | 每个候选通道换成一个预先固定的灰度绝对梯度均值。沿用同样的可计算掩码及训练折填补策略 |
| `permuted_rules` | 每折训练侧与评估侧分别在缺失模式相同的样本间置换整行规则值，不跨侧、不交换列。任一侧无法有效错配时不解释增量 |
| `without_shared`、`without_exclusive` | 删除共享纹理列，再对比删除同样多的专属列。A 无专属列，不能估算共享特异性；B 可与删除核宽长比比较 |

`protocol.controls.extra_columns` 可按折检查额外特征维度。训练折整列缺失时对照也省略该列。`robustness.comparisons` 以平衡准确率增加或 MAE 减少为正，按谱系或批次配对重采样 1,000 次，记录有效次数和 95% 分位区间；逐组剔除后报告最小可估改善量。两者都只重算固定折外预测，不能反映重新训练的全部不确定性。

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
| [prepare.py](../paper2kb/prepare.py)、[image_inputs.py](../paper2kb/image_inputs.py) | [test_prepare.py](../tests/test_prepare.py)、[test_mounted.py](../tests/test_mounted.py)；核对 D0–D3、CH3 拒绝、尺度及批次不足的限制标记 |
| [pixels.py](../paper2kb/pixels.py)、[catalog.py](../paper2kb/catalog.py)、[rules.py](../paper2kb/rules.py) | [test_pixels.py](../tests/test_pixels.py)、[test_catalog.py](../tests/test_catalog.py)、[test_rules.py](../tests/test_rules.py)；核对第 2.3 节算例、单位与拒用原因 |
| [imaging.py](../paper2kb/imaging.py)、[demo.py](../paper2kb/demo.py)、[demo_report.py](../paper2kb/demo_report.py) | [test_imaging.py](../tests/test_imaging.py)、[test_demo.py](../tests/test_demo.py)；默认 `pipeline` 的 `oof.csv` 共 `30 × 11 + 32 × 9 = 618` 条预测，旧 `demo` 保持 340 条 |
| [evidence.py](../paper2kb/evidence.py) 及通用五阶段模块 | [test_evidence.py](../tests/test_evidence.py)、[test_pipeline.py](../tests/test_pipeline.py)；合成输入、过期摘要或缺少裁决时不得签发合格快照 |
| [架构图源文件](architecture.svg) | 浏览器打开 SVG 并缩放到 860px 正文宽度，核对四段模块名、正交连线与 `outputs/pipeline/` 五项产物清晰无遮挡 |
