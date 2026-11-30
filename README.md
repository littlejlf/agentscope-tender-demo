# AgentScope 招标合同 Skill 示例

当前真实项目 compare 入口已改为模型自主检索比较。配置 DASHSCOPE_API_KEY 后运行 real_contract_run.py 的 compare 阶段，结果写入各项目 AgentScope自主比对。模型按需读取的文本会发送至所配置的百炼端点。此前完整比对目录保留历史规则结果。
在 Python 3.12 和 AgentScope 1.0.18 上运行。示例通过 Toolkit.register_agent_skill 注册整个目录，ReActAgent 自动注入 Skill 元数据。两个工具分别读取已注册的 SKILL.md、运行固定的包内 PDF 入口。PDF、物理页范围和输出目录由调用方指定。提取在本地进行，模型只收到 Skill 说明及状态和计数。

从此目录在 PowerShell 运行。

```powershell
$skill = Join-Path $HOME '.codex/skills/tender-contract-compare'
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt -r "$skill/scripts/requirements.txt"
$pdf = '../真实的招标文件/Skill独立复测-水印与表格/样页-原第9至12页.pdf'
& $python demo.py --skill $skill --pdf $pdf --pages 1-4 --out output-water --check-water-sample
```

默认用本地固定模型回包驱动真实 ReAct 工具循环，无需 API 密钥。断言覆盖 4 页、8 条水印、4 个表格、17 条下划线、1 个待核对项及年份右侧的“年”。产物是 output-water 内的 template.md 和 extraction.json。再次运行时指定新输出目录。自定义 PDF 时省略 --check-water-sample。需要真实联调时，先在当前进程配置 DASHSCOPE_API_KEY，再运行下方命令。本示例覆盖模板提取，合同对齐与差异由 Skill 的后续流程处理。

## 百炼真实联调

```powershell
& $python demo.py --skill $skill --pdf $pdf --pages 1-4 --out output-deepseek --check-water-sample --model deepseek-v4.1-flash
```

默认服务地址为 https://dashscope.aliyuncs.com/compatible-mode/v1，可通过 --base-url 指定其他百炼部署地址。本次联调模型依次请求读取 Skill、执行本地提取，并返回总结。样本回归通过，本地与远程模式的两项产物逐字节一致。测试覆盖提取工具调用与结果落盘。

## 控制台日志

| 步骤 | 级别和节点 | 字段和排查方式 |
| --- | --- | --- |
| 1 | INFO 请求接收、Skill 注册，错误时记录拒绝 | 通用字段 event、trace、elapsed_ms。检查 Skill 名称、输入是否存在以及输出目录是否已占用。 |
| 2 | INFO 代理启动、模型请求和回包、说明读取、脚本执行及完成。失败时记录拒绝、失败、超时或取消 | model_mode、status、数量、tool_calls。模型失败补充 http_status 与 error_type。脚本失败补充 exit_code、diagnostic_bytes。检查 PDF 页码、依赖和超时。远程模式故障请检查模型配置及连接。 |
| 3 | INFO 样本核对和交付。错误时记录核对失败、缺失产物 | 汇总 status、pages、watermarks_removed、tables、underlines、pending。partial 表示仍有待核对项。 |

日志仅输出状态和计数，不输出密钥、提示词或 PDF 正文。按 trace 关联三个步骤。磁盘中的模板和 JSON 保留文本与坐标证据。

## PDF 和 Word 合同范围回归

在示例目录使用已配置的虚拟环境。样本基于相邻的“招标合同综合测试样本”目录，执行一次生成器会创建 AgentScope范围测试，若目录已有样本可直接使用。

```powershell
& $python build_scope_fixtures.py
& $python scope_compare_test.py word --skill $skill --out output-scope-word
& $python scope_compare_test.py pdf --skill $skill --out output-scope-pdf --vector-font C:/Windows/Fonts/simhei.ttf
```

如需百炼真实联调，先配置 DASHSCOPE_API_KEY，再在比较命令末尾加上 --model deepseek-v4.1-flash。模型按流程调用工具，模型输入只有 Skill 说明和工具摘要。PDF、DOCX 和所有提取结果留在本地。

回归用两个包内提取入口和同一个 compare_units.py。样本的范围识别基于实际章节标题和 PDF 物理页，字段对齐用样本专用映射与已审 Word 回归清单。采购章的“信息项A：采购登记中心”参与陷阱取证，协议书留空，合同填“合同履约中心”。正确范围下该项为 unchanged。反向对照故意采用采购章同名值，预期产生一项变化。PDF 预期 8 处固定差异、11 个排除范围和 1 项待复核。Word 预期 6 处固定差异和 10 个排除范围。PDF 细矢量线仅比较已确认的固定单位，数字边界保留待核对。Word 样本为 DOCX。

| 回归日志阶段 | 节点和排查 |
| --- | --- |
| 步骤 1 | INFO 校验样本、注册 Skill。ERROR 检查新输出目录、源文件和模型配置。 |
| 步骤 2 | INFO 模型请求及有效回包、两份提取落盘、范围对齐、比对断言。ERROR 检查包内依赖、输入页、对齐或模型状态码。超时或取消会回收脚本进程。 |
| 步骤 3 | INFO 交付结果。ERROR 缺少验收摘要时按同一 trace 回查前序节点。 |

输出的验收摘要包含误报数量、故意越界的对照结果及待核对项。日志只输出 trace、elapsed_ms、阶段和统计。

### 自动定位模板补测

先完成上一节两组真实联调，结果目录分别命名为 PDF联调结果 和 Word联调结果，放在样本的 AgentScope范围测试 目录。再运行 build_scope_holdout.py 生成缺项变体。PDF 变体多一个带目录的封面并删除模板字段，Word 变体加入采购目录提示并删除模板字段。保留采购章节和合同两侧的同名值。

用包内 pdf_extract.py 对缺项 PDF 提取物理页 1–6，指定样本字体 simhei.ttf，写入 自动范围补测/PDF缺项提取。用 word_extract.py 读取缺项 DOCX，写入 自动范围补测/Word缺项提取。配置 DASHSCOPE_API_KEY 后执行：

```powershell
& $python scope_discovery_test.py $skill
```

四个独立代理上下文仅接收虚构样本提取文本和 Skill 说明，不接收预期页码、段落号或结论。INFO 节点为 scope.received、model.requested、scope.submitted、model.completed 和 scope.passed。按 trace、format、case、elapsed_ms 关联。model.failed 时检查接口和访问权限，scope.failed 时对照模型判定 JSON 及提取证据。每个用例单独写模型判定和比对结果，避免将未通过样本记为成功。

## 三个真实项目的本地比对

提取阶段使用本地固定工具调用模型调度 Skill。比较阶段调用自主代理，由代理选择检索和阅读并输出结果。招标路径按相邻工作区三个项目查找，物理页与 Word 段落范围依据已核对的原件目录和正文标题配置。

```powershell
& $python real_contract_run.py old extract --skill $skill
& $python real_contract_run.py old compare --skill $skill
```

项目标识 d 为海淀 D 地块，old 为海淀老旧小区，tongzhou 为永乐路。永乐路旧版 DOC 先在本机 Word 中只读转换为 DOCX，输出置于 AgentScope完整比对/招标转档.docx。该环境未安装 LibreOffice，此次转档使用 Word COM。已有输出时先按项目归档原结果，再重跑对应阶段。

历史本地对齐器按四组成及附件角色隔离原文，旧产物保留用于回查。填写值需要模板证据及可定位的合同边界。无法配对、矢量字形或排除有疑点时进入 comparison.json 的待核清单。通用条款未附或引用时记录材料状态。审查摘要和包内比对结果均落在项目的 AgentScope完整比对 子目录。

| 阶段 | 级别、事件及排查 |
| --- | --- |
| 输入 | INFO request.received、skill.registered，ERROR request.rejected 时核对项目和 Skill 目录。 |
| 包内处理 | INFO skill.read、script.started、script.progress、script.completed，长矢量页等待查看 child_event。ERROR script.failed 时检查依赖、源文件和输出是否已存在。script.interrupted 表示超时或取消并清理脚本进程。 |
| 对齐和交付 | INFO alignment.started、alignment.completed、delivery.completed。ERROR agent.failed 和 delivery.missing 依同一 trace 回看阶段及输出。alignment.prepared 和 alignment.delivered 附项目、对齐数、候选数或待核数，仅输出统计。 |

## 合同附件的新比较口径

2026年11月30日起，附件范围先按合同模板正文核实，目录仅导航。协议书单列，其他附件份数在清单中统计。同一角色附件结合正文用途匹配，改号保留映射。合同多出或缺少的附件直接列名称，投标格式及招标其他章节的同名附件排除。

附件表格核对字段名，先合并同一单元格的所有段落、自动折行和空白。值格与数据行跳过。真实样本的字段提取由 real_attachment_review.py 按已核范围及表头或标签格生成，比较调用 Skill 包内 compare_attachments.py。协议书及通用、专用条款仍按固定文字和确认排除范围比较。

```powershell
& $python real_contract_run.py tongzhou attachments --skill $skill
```

attachments 是历史确定性附件核查的显式入口，输出在原件目录的 AgentScope附件规则更新。compare 现已直接进入下述自主代理入口，结果写入 AgentScope自主比对。其他附件数量不重复统计已单列的协议书。

新增 INFO 节点为 attachments.started、attachments.completed，附 added、missing、pending。包内事件 attachments.accepted、attachments.compared、attachments.written 通过 script.progress 串联。ERROR 仍按 script.failed 或 agent.failed 定位阶段。缺角色映射、字段覆盖不完整时保留待核，排查合同范围、表格结构及身份材料。

已验证三组真实材料的新规则重跑。永乐路三张已配对附件表的字段名全部一致，原材料表同格分段不会造成字段差异。永乐路合同人员表在招标合同模板范围外存在相近表格，本次仍列合同多出，范围外候选可在附件输入和 out_of_scope 核查。仅列标题的附件注明正文未附。

## 代理自主检索比较入口

本轮新增 autonomous_compare.py。Agent 读取 Skill，浏览或检索两份原文，再自主确认范围、字段对应和差异。real_contract_run.py 的 compare 默认转入本入口，历史规则代码和产物保留用于回查。

输入可用 UTF-8 文本、Markdown、Skill 输出的 extraction.json 或其所在目录。工具提供 source_catalog、search_text、read_records、declare_scope、submit_review。读取返回原文、位置及可用下划线证据。条款对应、空栏判断、附件映射和差异由模型决定，结果提交时回查引文、已读记录及声明范围。模型输出 partial 时保留具体缺口。

```powershell
& $python autonomous_compare.py --template fixtures/autonomous/招标文本.txt --contract fixtures/autonomous/合同文本.txt --skill $skill --out output-autonomous
```

模型为 deepseek-v4.1-flash，使用 DASHSCOPE_API_KEY，默认端点为百炼 OpenAI 兼容接口。此入口会将代理读取的原文发送给所配置模型。--max-iters 和 --timeout 控制任务上限，超时或代理没有成功提交报告时返回失败。

INFO 节点包含 review.received、agent.ready、skill.read、source.catalog、source.searched、source.read、scope.declared、model.requested、model.responded、review.saved 和 review.completed。事件附 trace、elapsed_ms、记录数量及安全状态。模型、超时、取消、证据拒绝和缺少结果分别记录 model.failed、review.timeout、review.cancelled、review.validation_rejected、review.missing。错误时回查停止阶段、范围及引文；日志仅输出计数和状态。正文与提示词留在工具及模型通信中，控制台禁用 Agent 原始消息输出。

实测使用虚构双文本，不向模型提供预期条款对应或答案。最终 output-autonomous-acceptance 的 comparison.json 有4处预期差异，正常填写、同格断行和附件改号未计入差异。source_records.json 可回查每条引文。较早试跑曾混入正常填写及编号映射，明确业务输出口径后复测通过。三组真实项目已生成自主首轮报告，均为 partial；首轮有未读原文及尚未核实的结论，不能当作全量验收结果。
Word提取结果按约1800字符分块供自主读取，并保留每段原文及原Word段落号。带下划线的空白段同样保留。该分块只用于控制单次读取量。
引文校验会一次列出多处错误，提示使用工具返回的 record 编号，原 Word 段落号仅作来源定位。对应错误日志保留安全的记录号与问题类别。

每份新报告同时记录 read_records 与 unread_in_scope，分别列出实际阅读全文的记录及声明范围内尚未读到的记录。保存回包会提示未读记录，代理应继续回读并修订。partial 允许保存工作成果，不能据此宣称完整审查完成；引文校验通过仅证明引用有据，不证明模型语义判断正确。

可通过 --previous-review 指定上轮 comparison.json 进行自主复核，并使用新的 --out 目录。上轮报告仅作未确认数据，代理重新检索原文并提交完整修订结果。老旧小区首轮曾将模板整句带下划线的逾期付款公式报成固定差异；已补充提交前回读标线的要求，整句公式及比例同样遵守下划线排除规则。实际追加自审读完模板43条及合同66条记录后，仍将这两项写入差异，另有附件缺项重复登记。因此本轮仅验收自主工具流程与样例，真实报告仍须审核，不能以读完原文或引文校验通过宣称语义结果准确。

本机曾出现异步请求在 TLS 握手中断而同步请求成功的情况。默认仍用异步传输；可在两个比较入口加 --http-transport sync-thread，在工作线程中使用同步 HTTP 传输，仍由 AgentScope 模型封装处理工具调用，TLS证书校验开启。此方式仅支持当前非流式调用。INFO model.transport 记录所选方式；ERROR model.failed 的 cause_chain 仅列异常类型及系统错误号，供定位 TLS、连接或超时阶段，不输出上游异常原文。异步取消会停止代理等待，已在线程中开始的请求受60秒网络超时约束。
