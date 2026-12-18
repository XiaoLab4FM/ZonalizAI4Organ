# 论文输入目录

七个 `PMC*.md` 文件是七篇开放获取论文的**英文原文节选**，不是七份完整论文，也不是已审核的知识库。各文件按 CC BY 4.0 署名，头部保留作者、题目、出处、许可链接、版本、原始 XML 摘要值和节选位置。整理时统一章节标题、压平行内标记、略去嵌套浮动元素。再分发时须保留署名、许可和修改说明。`family` 是暂定家族键，不证明研究之间相互独立。

| 阅读目的 | 节选 |
|---|---|
| 核宽长比、核形状与核面积的区别 | [Kowal 等](PMC6988772.md) |
| GLCM 对比度的平方差定义，原任务为 MRI，不能直接推断细胞终点 | [Kushol 等](PMC10527875.md) |
| 核纹理的实际使用、分组验证与未改善 ROC-AUC 的结果 | [核表型研究](PMC13706527.md) |
| 明场局部特征与不同留出策略 | [Yang 等](PMC10244346.md)、[Feeney 等](PMC13270429.md) |
| 多通道影像分类与 Ki-67 比例的分母 | [Hoffman 等](PMC11321037.md)、[Di Tinco 等](PMC8643194.md) |

## 添加新论文

将获准处理的 JATS XML、UTF-8 Markdown 或 TXT 文件平铺在输入目录。**未获再分发许可时不要放进 Git**；改用独立的私有目录并在运行时指定 `--papers`。程序跳过隐藏文件、子目录和 `README.md`，不下载论文，不接受 PDF。只保留同一文章的一个版本。

Markdown 和 TXT 采用简单的元数据头，示意见 [Kowal 的输入文件](PMC6988772.md)。以单独一行 `---` 开始和结束，每行一个 `key: value`。支持纯文本、JSON 双引号字符串，以及 `authors`、`locations` 的单行 JSON 字符串数组；不支持多行 YAML。正文用 `## Methods` 等标题标识章节，用空行分段。

- `title`、`license` 和至少一个 `doi`、`pmid` 或 `pmcid` 必填。推荐提供 `authors`、`source`（或 `source_url`）、`version`（或 `published`）、`family`、`license_url` 与 `changes`。
- JATS 从 `article-meta` 读取文献标识、标题和许可，解析摘要、正文、表格行等文本。三种格式都可用同名旁注补元数据，例如 `article.xml` 配 `article.json`。旁注不是可执行配置，不可覆盖冲突的文献标识。
- `file_sha256` 校验收到的文件字节，不等于来源头中声明的 `source_xml_sha256`。MD/TXT 的 `start`、`end` 对应整个 UTF-8 文件解码后的 Unicode 字符序列，包括元数据头。XML 的偏移对应 `kb.json` 中渲染后的 `papers[].text`，不是 XML 标签的位置。右端点均不包含在引文内。

在仓库根目录运行 `python3 -B -m paper2kb.pipeline --papers papers --out outputs/pipeline`。输出目录须不存在。`kb.json` 含输入文本和原文引句，报告也会引用原句；与论文一样管理其访问权限。
