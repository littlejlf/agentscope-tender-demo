# PDF 提取日志

日志使用标准错误输出中文阶段说明。每条事件都有 `trace`、阶段和 `elapsed_ms`。同一提取任务按 `trace` 关联。日志仅含统计、页码和安全诊断，原文和字形证据在输出文件内。

| 级别 | 事件 | 字段和排查方式 |
| --- | --- | --- |
| INFO | `pdf.accepted`、`pdf.validated` | 已受理，随后核实物理页范围和筛查水印。检查 `pages` 和 `watermark_patterns`。 |
| INFO | `pdf.vector_started`、`pdf.vector_index_progress`、`pdf.vector_indexed` | 无可读正文文字层时开始索引，按已完成字体记录 `font_count` 和 `glyphs`，结束时记录总字形数及 `skipped_fonts`。 |
| INFO | `pdf.vector_page_progress` | 恢复矢量页时记录 `page`、`completed`、`pages`、`found`。连续处理时最多约每 15 秒输出一次，单页尚未完成时不会增加页数。 |
| WARN | `pdf.vector_unavailable` | 查看 `package` 或 `status`，核对依赖和字体来源，回读缺文字层的页级待核对项。 |
| INFO | `pdf.extracted`、`output.written` | 前者记录候选数量、`literal_placeholders` 和 `status`，后者确认两个文件成功写出。`partial` 表示输出含待核对证据。 |
| WARN | `pdf.cancelled` | 查看停止阶段。进程返回 130。 |
| ERROR | `error` | 查看停止阶段，核对物理页范围、现有输出目录、权限和 `errno`。意外异常留存异常类型与函数、行号组成的安全栈。 |

## Word 入口

PDF输出现在记录source_path、source_sha256及markdown_sha256；Word输出记录source_path、source_sha256，用于宿主区分模板、合同及被修改的中间产物。摘要只写产物，不在控制台输出正文。旧产物缺少摘要时宿主不能自动认定来源，需调用方显式提供模板证据。提取事件和级别不变。

INFO 记录 word.accepted、word.read_started 或 word.conversion_started、word.converted、word.extracted 和 word.output_written。按 trace 关联校验、转换、读取和落盘。word.extracted 附段落、表格、下划线、待核对数量和状态。ERROR 记录 word.failed、word.unavailable 或 word.timeout。转换器缺失时检查 TENDER_SOFFICE 和 LibreOffice 安装，超时时核对文件及 --timeout，输出失败时检查目录及权限。日志不写正文和转换器输出。
