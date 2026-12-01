# 产物去重与DOC校验

2026-12-01修复，作用于工作目录的autonomous_compare.py、fill_filter.py、word_source.py及随项目Skill。

## 执行链

1. 宿主在模型启动前调用项目根目录的`doc_conversion.py`转换DOC，再调用Skill内word_extract.py读取生成的DOCX，在prepared-template-doc、prepared-contract-doc保存本轮DOCX、extraction.json及各自console.log。Skill本身不启动转换器。
2. Agent 收到已验证 DOCX 路径及其结构提取目录。原 DOC 的路径和摘要保存在来源证据里。转换失败写 `run.json` 的 `preparation_failed`，模型启动前结束。
3. 交付后的证据发现按原件SHA、提取范围、正文/表格/下划线/待核结构和MD内容分组；完全相同的副本合并，不同组继续保持歧义。
4. DOC回读逐项核对原DOC摘要、保存的转换DOCX摘要、结构签名、重新解析的段落/表格/pending；摘要变化、路径越界、提取结构变化及多个不同转换内容均拒绝。通过后再执行原有局部填写过滤。

LibreOffice优先；Windows无LO时使用本机Word备用。两者都缺失则安装转换器再重试。转换器和word_convert.ps1位于宿主项目根目录，不随Skill迁移。Word转换实例通过互斥锁串行创建，模型审查仍可并发；不能据此推断并发2必定提速2倍。转换占用本次总时限，清理阶段可能额外占用时间。

## 日志节点

| 阶段与级别 | 事件 | 含义及排查 |
| --- | --- | --- |
| 步骤1 INFO | doc.prepare_started / doc.prepare_completed | 附role、trace、elapsed_ms；仅表示原件转换和来源核验，不代表审查完成。 |
| 步骤1 INFO/WARN/ERROR | doc.prepare_waiting / doc.prepare_cancelled / doc.prepare_timeout | 等待每30秒输出一次；取消保留文件并等待转换器时限清理；超时停止模型启动。 |
| 步骤1 ERROR | doc.prepare_failed | 附error_type、安全文件/行号/函数栈；检查prepared-*-doc.console.log。未启动模型。 |
| 宿主 INFO/WARN | doc.host_conversion_started / doc.host_conversion_completed / doc.host_verified / doc.host_adjacent_verified / doc.host_adjacent_rejected | `prepared-*-doc.console.log` 记录后端、trace 及累计耗时。`host_verified` 表示 DOC 原件、DOCX 和提取结构核验完成。 |
| 宿主 ERROR | doc.host_timeout / doc.host_failed | 附阶段、异常类型与安全诊断。按 `conversion`、`docx_read`、`source_verification` 或 `publish` 回查。 |
| 步骤3 INFO | fill_filter.evidence_discovered | evidence_groups、evidence_copies、evidence_discovery=selected/conflicting/unavailable；重复副本可选用，冲突需核对来源与范围。 |
| 步骤3 INFO/ERROR | fill_filter.completed / fill_filter.failed | 统计过滤数量及evidence_status；失败不是最终交付。 |
| 提取器 INFO/WARN/ERROR | word.* | 详见Skill的references/extraction-logs.md；不输出正文、工具参数、凭据或完整COM异常。 |

失败/超时保留已写出的日志与文件，输出目录不复用。转换失败不读取相邻DOCX。相邻DOCX的签名核对不是页面或像素一致性证明，域、修订、嵌入对象等仍保留pending。原件、转换文件和证据同处可写文件系统，摘要核验不构成对恶意篡改的安全隔离。

## 真实文件验证

- 宿主迁移后用永乐路真实 DOC 重新验证。Word COM 转换约 34 秒，含 DOCX 读取和来源核验约 45 秒。所得 DOCX 提取出 10,619 段、65 张表和 1,458 条下划线候选，439 项待核。验证到宿主准备和证据核验阶段。

以下为迁移前的历史验证记录。

- 老旧小区DOC合同：本机Word完成新转换，1,164段、3表、772条下划线候选、pending=0；同名DOCX结构核对通过，实际使用新转换结果。output-doc-support-old-20261201-v5。
- 永乐路DOC招标文件：本机Word完成新转换，10,619段、65表、1,458条下划线候选；435条图形、修订、域或嵌入对象待核，status=partial。原DOC来源链可被自动发现；不代表这些待核内容已解决。output-doc-support-tong-tender-20261201。
- 两份原DOC摘要与制作盲测样本时保存的答案摘要一致，确认原件未改；转换证据经过word_source.verify_conversion核验。
- 老旧小区批次两套相同PDF产物：识别为2副本、1组，选用template_extract/template.md。
- 该组冻结报告离线重放：使用真实DOC重新转换核对合同引文，仅排除D04下划线公式误报，其余9条原样保留。结果在output-doc-filter-fixed-20261201，包括comparison.draft.json、comparison.json、filter_decisions.json、validated-contract-doc及日志。其他误报不会因本修复自动消失。
- 隔离目录复制DOC并故意放入不同内容的同名DOCX：真实Word转换后产生word.adjacent_rejected，提取仍为1,164段，错误副本未被覆盖。output-doc-adjacent-rejection-20261201。另用不存在的转换器验证word.unavailable及退出1，没有输出正文或偷偷改读DOCX。

以上为真实转换和冻结报告重放，未重新调用模型审查，不能作为新一轮模型准确率。单元测试的转换替身仅用于损坏、篡改、冲突与失败控制，不称为真实转换联调。运行：`python -m unittest test_word_source test_fill_filter test_review_delivery test_batch_compare test_credentials test_evaluate_review`。

## PDF 转 DOCX 对照实验

本机 Word 后台 PDF 导入三次均在 25 秒内未完成。随后在隔离的实验目录用 `pdf2docx==0.5.8` 完成转换。使用 OOXML 和 Skill 提取结果核对结构，并将合成样本的 DOCX 用 Word 导出为 PDF 检查可见效果。

| 样本 | 实测结果 |
| --- | --- |
| 合成页 | 普通带字线、表格内带字线均转成 `w:u`，键入的 `_` 保持字符。纯绘图空白线在导出的页面上消失。 |
| 海淀老旧小区原 PDF 第 91、96 页 | 第 91 页原 PDF 提取出的 12 条带字下划线，在转档后的对应文字上均未保留 `w:u`。例如逾期付款计算公式的正文还在。第 96 页的 22 组键入下划线仍在，其中 12 组叠加了 `w:u`。转换前后各得到 34 条候选，总数掩盖了原证据的丢失。 |
| 海淀 D 地块原 PDF 第 65 页 | 原页无可读正文文字层，DOCX 中只有图像对象，无可编辑正文及 `w:u` 证据。 |

合同审查继续从原 PDF 提取物理页、下划线端点和覆盖文本。实验文件与结构统计保存在本机 `output-pdf-word-underline-20261201-205607-066/`。
