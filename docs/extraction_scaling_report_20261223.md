# `paper2kb` 60 篇文献抽取实测与算力资源需求
---

## 一、系统处理流程

每次运行均直接读取原始文献文件（支持 JATS XML 全文与 Markdown 文本），按以下三步生成知识库与规则包：

1. **文献解析与段落定位**：解析论文正文、表格文本与公式，校验开放获取许可证并去重，记录每个自然段落在原文中的精确字符区间。
2. **逐段抽取与原文核验**：支持 **CPU 规则匹配**（当前离线兜底方式）与 **本地大模型逐段抽取**（接口已就绪，需 GPU 运行）两种模式。抽出的每条引文均自动与原文逐字比对，不一致则直接拦截，确保引文真实可溯源。
3. **计算规则编译**：筛选出具有明确数学计算关系的指标定义，转化为统一格式的标准规则文件（`fm_rules.json`），供后续验证与人工复核使用。

```text
[60 篇原始文献 (XML / MD)]
        │
        ▼  1. 解析正文、表格与公式，记录每段原文字符位置
[4,883 个自然段落 (406 万字符)]
        │
        ├──▶ 模式 A：CPU 规则匹配 (当前离线方案，速度快但漏提与误判率高)
        └──▶ 模式 B：本地大模型逐段抽取 (接口已就绪，需 GPU 服务器支撑)
        │
        ▼  2. 原文逐字比对校验，输出结构化知识库 kb.json (549 条记录)
        │
        ▼  3. 筛选具备明确计算关系的定义，输出标准规则包 fm_rules.json
```

---

## 二、60 篇文献实测结果与瓶颈分析

在现有测试节点上对 **60 篇开放获取生物医学文献** 执行全流程测试，核心结果如下：

| 评估维度 | 60 篇文献实测数据 | 结果说明 |
|---|---|---|
| **处理文本规模** | **60 篇**（4,883 段 / 405.9 万字符） | 全流程无报错跑通，168 项单元测试全部通过 |
| **有效抽取条目** | **549 条**（100% 通过原文比对校验） | 含实验结论 `320` 条、研究背景与动机 `206` 条、指标计算定义 `23` 条 |
| **细分概念识别率** | 识别细分概念 `61` 条 / **未细分 `488` 条（88.9%）** | 固定词表覆盖有限，近九成条目仅能归入通用类别（`other`） |
| **计算定义转化率** | 成功转化 `6` 条 / **未转化 `17` 条（流失率 73.9%）** | 自然语言公式表述多样，固定句式模板难以全面覆盖 |

**离线规则局限性的两个实测案例：**
- **表述变化导致公式遗漏提取**：文献 `PMC13850266` 明确给出了阳性细胞比例的计算口径（*“以区域内 Hoechst+ 细胞核总数为分母计算 Calb1+BrdU+ 细胞百分比”*），但因句式未命中固定正则模板而被跳过。
- **湿实验描述误判为计算定义**：文献 `PMC13811729` 描述了常规实验步骤（*“使用试剂盒提取细胞核 Nuclei were extracted using the kit...”*），因同时出现“细胞核”与“提取”关键词，被离线规则误归类为图像测量定义。

要有效解决上述漏提与误判问题，需启用系统已实现的 **本地大模型抽取模式**，借助语义理解准确识别多样化的公式定义并排除实验操作干扰。

---

## 三、算力规模测算与资源需求

系统采用**按自然段落逐段请求本地大模型**的抽取与交叉核验机制。基于本次 60 篇文献的实测均值（篇均约 **81 段**、单篇输入约 **3 万 Tokens**），后续扩库阶段的计算负载测算如下：

| 建设阶段 | 文献规模 | 需处理的自然段落数 | 预计输入数据量 (Tokens) | 双模型交叉核验总请求数 |
|---|---|---|---|---|
| **已完成基线测试** | **60 篇** | 4,883 段 | ~178 万 | ~1 万次 |
| **第一阶段（专题库）** | 2,000 篇 | ~16.3 万段 | ~5,920 万 | ~33 万次 |
| **第二阶段（领域库）** | **10,000 篇** | **~81.4 万段** | **~2.96 亿** | **~163 万次** |
| **第三阶段（全量库）** | **50,000 篇** | **~406.9 万段** | **~14.8 亿** | **~814 万次** |

当前测试节点仅有一颗桌面级 CPU（Intel Core i9-14900K），且存在 NVML 驱动版本失配故障，无法调用 GPU 部署本地大模型推理服务。建议按以下两档配置协调计算资源：

| 资源类别 | 标准配置（推荐，支撑万篇级建库） | 起步配置（满足试点验证需求） | 用途说明 |
|---|---|---|---|
| **GPU 加速卡** | **4～8 张 80GB 显存显卡**（如 A100 / A800 / H100） | **2～4 张 48GB 显存显卡**（如 L40S / RTX 6000 Ada） | 部署高并发 vLLM 本地大模型（32B/70B），执行大规模文献逐段抽取、公式结构化转化与双模型交叉核验 |
| **CPU 与内存** | **≥ 64 核服务器 CPU + 256 GB 内存** | **≥ 32 核 CPU + 128 GB 内存** | 支撑数万篇 XML 文献全文并行解析、原文精确校验与内存索引构建 |
| **高速存储** | **4 TB NVMe SSD** | **2 TB NVMe SSD** | 存放开源大模型权重、开放获取文献全文库及多版本知识库快照 |

---

## 四、附录：60 篇测试文献完整清单

> [!TIP]
> 60 篇文献的解析全文与结构化输出产物保存在本地运行目录 `outputs/run_expanded_60_20261223/`（`kb.json`、`fm_rules.json` 等，按仓库 `.gitignore` 规则不随 Git 提交）。下表末列括号内依次为：`指标定义数 / 实验结论数 / 研究动机数`。

| # | 文件名 | PMCID | 论文标题 | 段落数 | 字符数 | 抽出条目数 (定义/结论/动机) |
|---|---|---|---|---|---|---|
| 1 | `PMC10244346.md` | `PMC10244346` | A live-cell image-based machine learning strategy for reducing variabilit... | 3 | 4,742 | **3** (1/1/1) |
| 2 | `PMC10527875.md` | `PMC10527875` | DSMRI: Domain Shift Analyzer for Multi-Center MRI Datasets | 4 | 5,612 | **3** (2/1/0) |
| 3 | `PMC11321037.md` | `PMC11321037` | Image-based discrimination of the early stages of mesenchymal stem cell d... | 6 | 6,891 | **15** (0/12/3) |
| 4 | `PMC13244237.xml` | `PMC13244237` | Taxonomy of Strongyloides in humans, dogs and cats: a comprehensive revie... | 93 | 98,375 | **21** (0/7/14) |
| 5 | `PMC13253945.xml` | `PMC13253945` | Hid and reaper differentially regulate apoptotic and non-apoptotic execut... | 38 | 39,256 | **0** (0/0/0) |
| 6 | `PMC13270429.md` | `PMC13270429` | Machine Learning Models of Phase Contrast Images Predict Efficiency of Hu... | 4 | 6,988 | **10** (1/8/1) |
| 7 | `PMC13308020.xml` | `PMC13308020` | Wolbachia-induced cytoplasmic incompatibility produces heritable chromati... | 43 | 43,035 | **3** (0/2/1) |
| 8 | `PMC13320687.xml` | `PMC13320687` | Multivalent assembly of PAR-3/aPKC complexes establishes cell polarity in... | 41 | 56,568 | **11** (0/5/6) |
| 9 | `PMC13335923.xml` | `PMC13335923` | Fine‐Tuned Regulation of mRNA Translation and Transport by STAU2 Condensa... | 88 | 90,765 | **12** (1/3/8) |
| 10 | `PMC13364912.xml` | `PMC13364912` | Urolithin A enhances mitochondrial biogenesis-related markers and maximal... | 46 | 34,004 | **12** (1/10/1) |
| 11 | `PMC13376588.xml` | `PMC13376588` | The importance of seed characteristics in distinguishing the rare and com... | 33 | 45,349 | **5** (0/2/3) |
| 12 | `PMC13402234.xml` | `PMC13402234` | From patient to tumor organoid: Culture protocol choice controls glioblas... | 67 | 56,175 | **3** (0/2/1) |
| 13 | `PMC13422297.xml` | `PMC13422297` | Light quality rewires module–trait networks in Euglena gracilis to drive ... | 89 | 54,982 | **5** (0/4/1) |
| 14 | `PMC13459077.xml` | `PMC13459077` | Spatial and single‐nuclei transcriptomics reveals idiosyncratic and gener... | 120 | 71,857 | **23** (0/12/11) |
| 15 | `PMC13505465.xml` | `PMC13505465` | A Microenvironment‐Adaptive Scaffold Rejuvenates Peripheral Nerve Regener... | 74 | 80,845 | **9** (0/7/2) |
| 16 | `PMC13505469.xml` | `PMC13505469` | The Mitogen‐Activated Protein Kinase GhNTF3 Modulates the Arbuscular Myco... | 61 | 72,105 | **8** (0/3/5) |
| 17 | `PMC13508387.xml` | `PMC13508387` | PhCBP60b positively regulates drought tolerance in Petunia by transcripti... | 57 | 42,742 | **2** (0/2/0) |
| 18 | `PMC13526831.xml` | `PMC13526831` | Cell-type specific early perception of nine phytohormones revealed by sin... | 37 | 54,436 | **2** (0/2/0) |
| 19 | `PMC13616284.xml` | `PMC13616284` | Mapping Embryonic Mouse Lung Development Using Enhanced Spatial Transcrip... | 74 | 63,436 | **1** (0/1/0) |
| 20 | `PMC13643006.xml` | `PMC13643006` | Cellular Mechanisms Enabling Mitochondria Transfer and Transplantation | 143 | 94,430 | **16** (0/3/13) |
| 21 | `PMC13706527.md` | `PMC13706527` | Hierarchy-Aware AI Nuclear Phenotyping in Human iPSC-Derived Cardiomyocyt... | 6 | 10,739 | **22** (3/9/10) |
| 22 | `PMC13809878.xml` | `PMC13809878` | Microbial signals in traditionally sterile and low-biomass human tissues ... | 92 | 50,552 | **4** (0/2/2) |
| 23 | `PMC13811729.xml` | `PMC13811729` | 17β‐Estradiol exerts subtle synaptic and transcriptional effects in human... | 103 | 67,923 | **8** (2/3/3) |
| 24 | `PMC13812348.xml` | `PMC13812348` | CMTM3 is associated with selected unfolded protein response markers and v... | 43 | 51,099 | **2** (0/2/0) |
| 25 | `PMC13814409.xml` | `PMC13814409` | Tektin family in mammalian spermatozoa: structure, function, and disease | 62 | 42,244 | **13** (0/9/4) |
| 26 | `PMC13815643.xml` | `PMC13815643` | Chemical release from electronics in use: mechanisms, exposure, health ri... | 116 | 129,901 | **1** (0/1/0) |
| 27 | `PMC13816146.xml` | `PMC13816146` | Material Biology and Engineering of Silk Fibroin: Translational Medicine ... | 154 | 104,826 | **6** (0/4/2) |
| 28 | `PMC13818752.xml` | `PMC13818752` | The E. coli CNF1 toxin induces fetal reprogramming of intestinal stem cel... | 72 | 69,332 | **10** (0/7/3) |
| 29 | `PMC13825486.xml` | `PMC13825486` | Metabolism-guided precision oncology in hepatocellular carcinoma: vascula... | 98 | 139,218 | **9** (0/2/7) |
| 30 | `PMC13830852.xml` | `PMC13830852` | Human Neural Cells Engineered In Vitro: Emerging Pathways for Neuroimmuno... | 88 | 95,176 | **4** (0/3/1) |
| 31 | `PMC13842931.xml` | `PMC13842931` | Prenatal BPA exposure is associated with a sex-stratified TF–RBP–Ccar1 sp... | 49 | 108,624 | **4** (1/3/0) |
| 32 | `PMC13848933.xml` | `PMC13848933` | Beyond presence and absence: a roadmap for Blastocystis research | 78 | 55,589 | **2** (0/1/1) |
| 33 | `PMC13849989.xml` | `PMC13849989` | Human cellular models of the brain to study lipid homeostasis in Alzheime... | 68 | 101,889 | **13** (0/7/6) |
| 34 | `PMC13850266.xml` | `PMC13850266` | Akkermansia muciniphila modulates age-associated T-cell homeostasis throu... | 112 | 117,698 | **13** (1/8/4) |
| 35 | `PMC13852925.xml` | `PMC13852925` | Advancements in cell tracking and analysis in time-lapse microscopy: a co... | 383 | 164,347 | **45** (0/23/22) |
| 36 | `PMC13853848.xml` | `PMC13853848` | Intratumor microbiota in thyroid cancer: emerging insights into tumorigen... | 52 | 54,395 | **3** (0/2/1) |
| 37 | `PMC13855223.xml` | `PMC13855223` | Red meat-derived hemin and Neu5Gc exhibit cooperative interactions in col... | 40 | 45,487 | **2** (1/0/1) |
| 38 | `PMC13855373.xml` | `PMC13855373` | Inhibition of the EBF1–ITGB8 axis in the bone marrow niche ameliorates ha... | 68 | 106,399 | **11** (0/7/4) |
| 39 | `PMC13856625.xml` | `PMC13856625` | The Renal‐Ocular‐Cerebral Axis in COL4A1‐Related Disorders (Gould Syndrom... | 157 | 59,132 | **4** (0/3/1) |
| 40 | `PMC13876948.xml` | `PMC13876948` | Machine learning approaches for cellular and tissue image classification | 118 | 80,121 | **32** (0/17/15) |
| 41 | `PMC13877891.xml` | `PMC13877891` | Biological pacemaker enables device-free rhythm restoration and rescue of... | 71 | 83,187 | **5** (0/5/0) |
| 42 | `PMC13878061.xml` | `PMC13878061` | Expectations and Challenges of Stereotactic Arrhythmia Radioablation (STA... | 19 | 17,051 | **4** (0/2/2) |
| 43 | `PMC13878500.xml` | `PMC13878500` | Comprehensive Immune Subtyping and Multi-Omics Profiling of the Tumor Mic... | 75 | 56,103 | **8** (0/8/0) |
| 44 | `PMC13878959.xml` | `PMC13878959` | Remodeling metabolic memory: persistent epigenetic injury and therapeutic... | 94 | 82,657 | **3** (0/2/1) |
| 45 | `PMC13878961.xml` | `PMC13878961` | Fusion between mesenchymal stem/stromal cells and tissue specific cells a... | 83 | 85,094 | **21** (0/13/8) |
| 46 | `PMC13879305.xml` | `PMC13879305` | Speckle tracking echocardiography for assessing left ventricular myocardi... | 50 | 49,123 | **14** (0/8/6) |
| 47 | `PMC13879344.xml` | `PMC13879344` | A Review of Rapidly Expanding Molecular and Biological Knowledge of Menin... | 277 | 119,364 | **6** (0/4/2) |
| 48 | `PMC13880251.xml` | `PMC13880251` | Regulation of Cardiac Fibrosis by Tongguan Capsule: Insights Into the RAA... | 364 | 85,106 | **2** (0/2/0) |
| 49 | `PMC13880917.xml` | `PMC13880917` | Heterozygous PLEC variants as candidate susceptibility alleles in trigger... | 104 | 84,723 | **6** (0/3/3) |
| 50 | `PMC13881635.xml` | `PMC13881635` | Adhesive Silk Biomaterial Enables Localized Nanovesicle Delivery to Atten... | 83 | 78,130 | **8** (1/7/0) |
| 51 | `PMC13881724.xml` | `PMC13881724` | Prenatal low-dose bisphenol A exposure disrupts fetal cardiac morphogenes... | 83 | 85,201 | **11** (0/10/1) |
| 52 | `PMC13881779.xml` | `PMC13881779` | Exploring the life cycle of human cardiac organoids differentiated from h... | 92 | 60,105 | **10** (1/8/1) |
| 53 | `PMC13881874.xml` | `PMC13881874` | Desmin filaments extend along actin filaments within the mouse skeletal m... | 78 | 97,555 | **26** (0/14/12) |
| 54 | `PMC13882087.xml` | `PMC13882087` | Cardiac contractions maintain endocardial identity by locally repressing ... | 36 | 56,970 | **6** (1/4/1) |
| 55 | `PMC13882990.xml` | `PMC13882990` | iPS-MSC-derived small extracellular vesicles suppress inflammation in acu... | 53 | 96,926 | **2** (0/1/1) |
| 56 | `PMC13883106.xml` | `PMC13883106` | Microenvironment-responsive liposome-integrated hydrogel microspheres for... | 93 | 76,258 | **11** (1/7/3) |
| 57 | `PMC13883136.xml` | `PMC13883136` | Protocol for layer-resolved free-floating staining and confocal imaging o... | 45 | 50,048 | **6** (0/2/4) |
| 58 | `PMC13884595.xml` | `PMC13884595` | Myeloid cell collaboration network in the cancer-immunity cycle: origins,... | 92 | 104,468 | **3** (0/3/0) |
| 59 | `PMC6988772.md` | `PMC6988772` | Single‐cell high‐content imaging parameters predict functional phenotype ... | 7 | 10,041 | **22** (4/16/2) |
| 60 | `PMC8643194.md` | `PMC8643194` | Role of PD-L1 in licensing immunoregulatory function of dental pulp mesen... | 4 | 3,447 | **3** (1/1/1) |
| **合计** | **60 篇** | — | **开放获取生物医学文献** | **4,883** | **4,058,841** | **549** (`23` / `320` / `206`) |
