# 产物去重与DOC校验

2026-12-01修复，作用于工作目录的autonomous_compare.py、fill_filter.py、word_source.py及随项目Skill。

## 执行链

1. 宿主在模型启动前，分别为DOC模板/合同运行包内word_extract.py，在prepared-template-doc、prepared-contract-doc保存本轮DOCX、extraction.json及各自console.log。
2. Agent读取这些已验证产物，并获得原件路径供定位；提示词禁止替用未经验证的相邻DOCX。转换失败写run.json preparation_failed并停止，不创建模型。
3. 交付后的证据发现按原件SHA、提取范围、正文/表格/下划线/待核结构和MD内容分组；完全相同的副本合并，不同组继续保持歧义。
4. DOC回读逐项核对原DOC摘要、保存的转换DOCX摘要、结构签名、重新解析的段落/表格/pending；摘要变化、路径越界、提取结构变化及多个不同转换内容均拒绝。通过后再执行原有局部填写过滤。

LibreOffice优先；Windows无LO时使用本机Word备用。两者都缺失则安装转换器再重试。Skill不包含转换器安装包。Word转换实例通过互斥锁串行创建，模型审查仍可并发；不能据此推断并发2必定提速2倍。转换占用本次总时限，清理阶段可能额外占用时间。

## 日志节点

| 阶段与级别 | 事件 | 含义及排查 |
| --- | --- | --- |
| 步骤1 INFO | doc.prepare_started / doc.prepare_completed | 附role、trace、elapsed_ms；仅表示原件转换和来源核验，不代表审查完成。 |
| 步骤1 INFO/WARN/ERROR | doc.prepare_waiting / doc.prepare_cancelled / doc.prepare_timeout | 等待每30秒输出一次；取消保留文件并等待转换器时限清理；超时停止模型启动。 |
| 步骤1 ERROR | doc.prepare_failed | 附error_type、安全文件/行号/函数栈；检查prepared-*-doc.console.log。未启动模型。 |
| 步骤3 INFO | fill_filter.evidence_discovered | evidence_groups、evidence_copies、evidence_discovery=selected/conflicting/unavailable；重复副本可选用，冲突需核对来源与范围。 |
| 步骤3 INFO/ERROR | fill_filter.completed / fill_filter.failed | 统计过滤数量及evidence_status；失败不是最终交付。 |
| 提取器 INFO/WARN/ERROR | word.* | 详见Skill的references/extraction-logs.md；不输出正文、工具参数、凭据或完整COM异常。 |

失败/超时保留已写出的日志与文件，输出目录不复用。转换失败不读取相邻DOCX。相邻DOCX的签名核对不是页面或像素一致性证明，域、修订、嵌入对象等仍保留pending。原件、转换文件和证据同处可写文件系统，摘要核验不构成对恶意篡改的安全隔离。

## 真实文件验证

- 老旧小区DOC合同：本机Word完成新转换，1,164段、3表、772条下划线候选、pending=0；同名DOCX结构核对通过，实际使用新转换结果。output-doc-support-old-20261201-v5。
- 永乐路DOC招标文件：本机Word完成新转换，10,619段、65表、1,458条下划线候选；435条图形、修订、域或嵌入对象待核，status=partial。原DOC来源链可被自动发现；不代表这些待核内容已解决。output-doc-support-tong-tender-20261201。
- 两份原DOC摘要与制作盲测样本时保存的答案摘要一致，确认原件未改；转换证据经过word_source.verify_conversion核验。
- 老旧小区批次两套相同PDF产物：识别为2副本、1组，选用template_extract/template.md。
- 该组冻结报告离线重放：使用真实DOC重新转换核对合同引文，仅排除D04下划线公式误报，其余9条原样保留。结果在output-doc-filter-fixed-20261201，包括comparison.draft.json、comparison.json、filter_decisions.json、validated-contract-doc及日志。其他误报不会因本修复自动消失。
- 隔离目录复制DOC并故意放入不同内容的同名DOCX：真实Word转换后产生word.adjacent_rejected，提取仍为1,164段，错误副本未被覆盖。output-doc-adjacent-rejection-20261201。另用不存在的转换器验证word.unavailable及退出1，没有输出正文或偷偷改读DOCX。

以上为真实转换和冻结报告重放，未重新调用模型审查，不能作为新一轮模型准确率。单元测试的转换替身仅用于损坏、篡改、冲突与失败控制，不称为真实转换联调。运行：`python -m unittest test_word_source test_fill_filter test_review_delivery test_batch_compare test_credentials test_evaluate_review`。
