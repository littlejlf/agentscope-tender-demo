# PDF 提取日志

AgentScope 宿主的新运行用 `execution-trace.jsonl` 关联模型轮次、工具调用和白名单脚本事件。脚本事件从工具结果提取固定事件名、级别、子流程 trace 与耗时，原命令、查询、路径参数和标准输出正文不进入宿主日志。详见项目 `docs/结构化审查.md` 的调用计时说明。

结构化阅读材料另有INFO materials.received/written/searched和ERROR materials.failed，附trace、elapsed_ms及块/节点/命中数。查询及原文保存回执文件，日志不回显。宿主structured.stage_started/returned、materials_validated、completed、failed/cancelled记录范围整理、四组成和反向核查；stage_returned不是验证成功。fill_filter.evidence_discovered增加merged_compatible_pages与confirmed_scope_bound，真正同页冲突仍不可用。具体格式与排查见structured-review.md及宿主docs/结构化审查.md。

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

INFO word.numbering_checked记录restored与unresolved段落数，附trace、阶段及elapsed_ms。unresolved的具体原因和段落位置写入extraction.json的pending，先检查编号定义、样式继承、起始值及格式，再回查页面；不把编号未恢复称为原文删除。恢复成功不代表编号调整影响合同内容，须按比对规则另判。失败、不可用、超时仍使用原有word.failed/unavailable/timeout节点，不输出编号正文或原件全文。

宿主局部填写过滤另支持用户指定的命名字段整值“无”或“/”占位口径；fill_filter.completed的INFO统计增加semantic_placeholders，对应产物filtered_semantic_placeholders。统计不改变真实下划线识别数量，不输出字段原文；按filter_decisions.json的exclude_whole_field_placeholder回查具体依据。它不代表表格、续行、范围不明或缺证据的值已自动处理。

PDF输出现在记录source_path、source_sha256及markdown_sha256；Word输出记录source_path、source_sha256，用于宿主区分模板、合同及被修改的中间产物。摘要只写产物，不在控制台输出正文。旧产物缺少摘要时宿主不能自动认定来源，需调用方显式提供模板证据。提取事件和级别不变。

INFO 记录 word.accepted、word.read_started 或 word.conversion_started、word.converted、word.extracted 和 word.output_written。按 trace 关联校验、转换、读取和落盘。word.extracted 附段落、表格、下划线、待核对数量和状态。ERROR 记录 word.failed、word.unavailable 或 word.timeout。转换器缺失时检查 TENDER_SOFFICE 和 LibreOffice 安装，超时时核对文件及 --timeout，输出失败时检查目录及权限。日志不写正文和转换器输出。

DOC转换另记录 INFO word.conversion_verified：表示已建立原件与本轮转换结果的摘要关联，不代表全文验收。INFO word.adjacent_verified 或 WARN word.adjacent_rejected：表示同名DOCX结构内容核对通过或拒绝，均继续使用本轮转换结果。不存在同名副本时不产生该事件。Word辅助程序只向父进程返回固定stage（validate/lock/create/owner/configure/open/save）、HRESULT、异常类型及脚本行号，不透传COM异常全文；word.failed可包含这些安全字段。按stage检查目标占用、转换锁、Word安装、独立进程判定及读写状态。word.timeout说明超时并尝试清理本轮实例，不等于提取完成。未找到LibreOffice时auto可使用本机Word；两者都不可用才停止。

排版等价与识别误差忽略由比对Agent按comparison.md判断，不改变以上提取事件及级别，也不清空提取器的pending或doubtful_glyphs。轮廓识别且形近的具体字符、来源和依据保存于报告exclusions；满足该来源与形近条件但仍无法判定的疑点写coverage。普通文本或仅有页级待核标记不能套用。不能把提取成功或报告交付日志解读为这些字符已核无误。控制台仍只记录阶段、状态和统计，不输出字形原文；排查时回查原提取证据与报告位置。
