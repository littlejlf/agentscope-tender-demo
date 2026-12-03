# AgentScope 招标合同 Skill 示例

新增分阶段入口[structured_compare.py](structured_compare.py)：双方独立MD目录→协议书/通用/专用/逐份附件审查→新增删除反向检索→范围绑定过滤。PDF保留原物理页注解并提供全文MD行号；Word保留真实段落/单元格。仍使用四个内置工具，不添加条款配对算法。旧入口须传--structured-review才启用，原命令不会自动切换。命令、阶段日志、全流程600轮预算与测试边界见[结构化审查](docs/结构化审查.md)。

准备和各合同组成使用独立上下文，同一组成的初审与即时反查共享记忆。通过 `structured.context_started` 查看新上下文的阶段及名称。阶段间使用本轮落盘结果继续审查。

每次新运行会在结果目录生成 `execution-trace.jsonl`，`run.json` 的 `call_timing_by_stage` 汇总模型审查、格式修复和各内置工具的调用次数与累计耗时。逐条事件可用阶段、模型轮次和工具流水号关联。提示词、命令和原文只记录统计或固定分类标签。字段、级别及排查方式见[调用计时与等待诊断](docs/结构化审查.md#调用计时与等待诊断)。

结构化审查的反向阶段同时接收可定位的增删待核项。INFO 事件 `structured.reverse_candidates` 记录候选数和执行状态，`structured.reverse_reconciled` 汇总确认、撤回和保留待核的数量。逐条理由在报告及反向核查产物中查看。

Word提取现恢复自动编号并保留raw_text/numbering来源；合同引文回读使用同一读取器。新增word.numbering_checked统计恢复及未解决段落数，遇未知编号回查extraction.json及页面。不影响正文及归属的纯编号调整由Agent忽略，引用目标和正文数值变化仍核对。须新建目录重提取，旧报告和旧评估不自动改写；支持范围见Skill的references/source-layout.md。

当前单组及批量入口通过credentials.py读取密钥：环境变量优先，否则读取本机local_credentials.py中的DASHSCOPE_API_KEY字符串常量。本机配置已按用户要求填入，且由.gitignore排除；不需要在PowerShell重复输入。读取器只解析常量，不执行配置代码，不输出凭据。迁移时本地配置需单独提供，不在Git仓库内。

剩余五组批量入口为[batch_compare.py](batch_compare.py)，默认并发2组、每组600轮；跳过D地块和已跑的老旧小区DOCX，按需显式选择。使用独立进程/上下文/输出目录，保留无效JSON、子日志和batch-summary.json，不向模型提供答案。[批量运行命令与日志节点](docs/批量运行.md)。

最终报告先应用局部填写过滤（fill_filter.py），保留原报告和过滤依据。自动发现需提取器原件与MD摘要一致；无证据则保留候选。按用户口径，命名字段整值“无”或“/”等同下划线；程序对唯一定位的可读单行/段字段做局部过滤，普通空字段仍需独立确认。新增semantic_placeholders统计，原文只写证据文件。用法、边界、日志及离线验证见[填写过滤](docs/填写过滤.md)。 两个入口随后可用一次无历史、无工具的模型请求复核已定位的下划线、字符占位与全半角嫌疑。`final_review.json` 记录排除依据，`final_review.*` 记录状态、耗时和数量，最终 `comparison.json` 的引文按行闭合 `<u>` 标签。

相同来源、范围与内容的提取副本现合并选用，冲突副本仍不擅选。DOC输入由项目根目录的`doc_conversion.py`在模型启动前转换并保存原件来源链，Skill内的`word_extract.py`只读取已验证DOCX；禁止使用同名DOCX默默替代。LibreOffice优先，Windows可使用本机Word备用。实现、日志与真实文件验证见[产物去重与DOC校验](docs/产物去重与DOC校验.md)。

过滤兼容明确单页/单段位置，不按模型的条款增删标签跳过实际文本核对。交付事件delivery.checked新增固定格式诊断validation_hint，失败现场保存在comparison.attempt-N.json；格式诊断不含正文，模型补交能收到具体原因。实跑与离线重放结果分开记录，详见运行与评分、填写过滤文档。

全部项目实现位于本目录：`skills/tender-contract-compare/` 是完整Skill（SKILL.md、references、scripts、依赖说明），`autonomous_compare.py` 是AgentScope入口，`review_contract.py`、`review_delivery.py` 是报告约定和交付检查，`evaluate_review.py` 是离线评分。`test-materials/` 保存本地合同与隔离答案，不纳入Git。各CLI的Skill默认指向脚本所在目录的随项目Skill；可用--skill显式覆盖。测试命令设置 `$skill = Join-Path $PWD 'skills/tender-contract-compare'`。已有PowerShell窗口须重新设置该变量；搬迁项目后沿用新目录即可，系统字体、Python依赖、DOC转换器等运行环境仍需按Skill依赖说明准备。

当前内置工具入口为 autonomous_compare.py，报告结构为1.0；离线评分入口为 evaluate_review.py。完整命令、人工判分约定、公式及错误案例输出见 [运行与评分](docs/运行与评分.md)。评分端不调用模型；答案只供离线验收。结构校验通过不代表语义正确。新增评分日志含接收、等待人工核定、校验通过、完成、拒绝和异常节点；字段与排查见该文档。

报告交付失败现区分具体原因；原Agent只审查一次，末次回复保存到agent-final-1.json。结构修复最多2次，每次只调用一次无工具模型，不重启原审查Agent，沿用总超时。delivery.checked/retry/missing与run.json的delivery_state用于定位交付阶段，不代表审查语义验收。该文件可能含合同引文，不输出至控制台。

当前真实项目 compare 入口已改为模型自主检索比较。配置 DASHSCOPE_API_KEY 后运行 real_contract_run.py 的 compare 阶段，结果写入各项目 AgentScope自主比对。模型按需读取的文本会发送至所配置的百炼端点。此前完整比对目录保留历史规则结果。
在 Python 3.12 和 AgentScope 1.0.18 上运行。示例通过 Toolkit.register_agent_skill 注册整个目录，ReActAgent 自动注入 Skill 元数据。两个工具分别读取已注册的 SKILL.md、运行固定的包内 PDF 入口。PDF、物理页范围和输出目录由调用方指定。提取在本地进行，模型只收到 Skill 说明及状态和计数。

从此目录在 PowerShell 运行。

```powershell
$skill = Join-Path $PWD 'skills/tender-contract-compare'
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

项目标识 d 为海淀 D 地块，old 为海淀老旧小区，tongzhou 为永乐路。永乐路提取阶段在启动 Agent 前由宿主只读转换旧版 DOC，DOCX 与来源证据保存在 `AgentScope完整比对/招标提取/`。已有输出时先按项目归档原结果，再重跑对应阶段。

历史本地对齐器按四组成及附件角色隔离原文，旧产物保留用于回查。填写值需要模板证据及可定位的合同边界。无法配对、矢量字形或排除有疑点时进入 comparison.json 的待核清单。通用条款未附或引用时记录材料状态。审查摘要和包内比对结果均落在项目的 AgentScope完整比对 子目录。

| 阶段 | 级别、事件及排查 |
| --- | --- |
| 输入 | INFO request.received、skill.registered，ERROR request.rejected 时核对项目和 Skill 目录。 |
| 包内处理 | INFO skill.read、script.started、script.progress、script.completed，长矢量页等待查看 child_event。ERROR script.failed 时检查依赖、源文件和输出是否已存在。script.interrupted 表示超时或取消并清理脚本进程。 |
| 对齐和交付 | INFO alignment.started、alignment.completed、delivery.completed。ERROR agent.failed 和 delivery.missing 依同一 trace 回看阶段及输出。alignment.prepared 和 alignment.delivered 附项目、对齐数、候选数或待核数，仅输出统计。 |

## 合同附件的新比较口径

2026年11月30日起，附件范围先按合同模板正文核实，目录仅导航。协议书单列，其他附件份数在清单中统计。同一角色附件结合正文用途匹配，改号保留映射。合同多出或缺少的附件直接列名称，投标格式及招标其他章节的同名附件排除。

附件表格核对字段名，先合并同一单元格的所有段落、自动折行和空白。值格与数据行跳过。当前附件身份、范围及字段差异由模型自主判断。协议书及通用、专用条款仍按固定文字和确认排除范围比较。

```powershell
& $python real_contract_run.py tongzhou attachments --skill $skill
```

attachments 是历史确定性附件核查的显式入口，输出在原件目录的 AgentScope附件规则更新。compare 现已直接进入下述自主代理入口，结果写入 AgentScope自主比对。其他附件数量不重复统计已单列的协议书。

新增 INFO 节点为 attachments.started、attachments.completed，附 added、missing、pending。包内事件 attachments.accepted、attachments.compared、attachments.written 通过 script.progress 串联。ERROR 仍按 script.failed 或 agent.failed 定位阶段。缺角色映射、字段覆盖不完整时保留待核，排查合同范围、表格结构及身份材料。

已验证三组真实材料的新规则重跑。永乐路三张已配对附件表的字段名全部一致，原材料表同格分段不会造成字段差异。永乐路合同人员表在招标合同模板范围外存在相近表格，本次仍列合同多出，范围外候选可在附件输入和 out_of_scope 核查。仅列标题的附件注明正文未附。

## 代理自主检索比较入口

`autonomous_compare.py` 挂载 tender-contract-compare Skill，直接向代理提供两份材料路径。`real_contract_run.py` 的 compare 转入同一入口。输入可为原始 PDF/Word、UTF-8 文本、Markdown 或 Skill 已生成的提取目录；需要提取原件时由代理通过内置执行工具调用 Skill 包内脚本，已有提取结果则直接读取。

当前注册四个工具。Python 和 Shell 工具使用本地执行器，文件读写沿用 AgentScope SDK。

| 内置工具 | 用途 |
| --- | --- |
| view_text_file | 读取 Skill、规则说明、正文和提取证据，支持按行查看。 |
| execute_shell_command | 浏览目录、文本检索和运行本机命令。Windows 默认命令解释器为 cmd，可显式选择 PowerShell。通过临时文件采集输出，支持 UTF-8 和 Windows 本地代码页。默认时限为 100 秒。超时记录 `tool.timeout`，子进程清理状态查 `cleanup_unconfirmed`。 |
| execute_python_code | 按需执行 Python。stdout 和 stderr 写入临时文件，避免管道积压。仍用 `tool.completed`、`tool.timeout` 和 `tool.cancelled` 追踪退出及耗时。 |
| write_text_file | 直接写出 comparison.json 等结果文件。 |

六个原专用工具已删除：read_skill、source_catalog、search_text、read_records、declare_scope、submit_review。前三类读取检索需求由内置工具承担；合同范围由代理在报告中说明；结果由代理直接写文件。原来的 load_records 分块与 validate_report 提交协议也已删除，不再要求记录编号、固定读取条数、范围预登记或已读清单。没有新增同功能的专用工具替代它们。工具日志中间件只观察执行状态，不改变工具参数、内容或访问范围。

```powershell
& $python autonomous_compare.py --template fixtures/autonomous/招标文本.txt --contract fixtures/autonomous/合同文本.txt --skill $skill --out output-builtin-tools-acceptance --http-transport sync-thread
```

模型为 deepseek-v4.1-flash，使用 DASHSCOPE_API_KEY，默认端点为百炼 OpenAI 兼容接口。代理使用工具读取的原文会发送给该模型。Skill 保留合同范围、下划线/语义空栏排除、附件清单及字段名比较规则，由代理自主应用。主程序只校验输入路径和结果 JSON 可读性，不对条款对应、引用、已读覆盖或模型结论做算法判定。

代理直接生成 comparison.json。run.json 由主程序另行记录 trace、model、实际工具名称及代理执行状态，semantic_accuracy_verified 固定为 false，不能作为报告语义准确的证明。旧版 source_records.json 及阅读覆盖字段保留在历史产物中，新入口不再生成这些中间件专用记录。

--max-iters 和 --timeout 保留 AgentScope 任务运行上限。--previous-review 可提供上轮报告路径，代理自行回读；原报告内容是待核数据。输出使用新目录，避免覆盖既有结果。原始输入在任务要求中为只读材料，内置工具本身沿用 AgentScope 的本机执行权限。

| 节点 | 级别、字段与排查 |
| --- | --- |
| review.received / review.rejected | INFO 接收输入；ERROR 时检查文件路径、Skill、凭据、输出目录与运行上限。 |
| agent.ready | INFO 表示 Skill 和内置工具已就绪，附 transport；不代表合同审查已完成。 |
| model.requested / model.responded / model.failed | INFO 记录请求和返回的工具调用数量；ERROR 保留脱敏 cause_chain、HTTP状态。未获得HTTP状态表示尚无服务端错误响应，不猜测密钥或服务故障。 |
| tool.started / tool.completed | INFO 记录工具名称、阶段、调用编号、耗时和结果长度。Shell 另记录白名单命令名线索和重定向线索。文件读取记录整份或按行读取。中间件只输出脱敏元数据。 |
| tool.failed / tool.timeout / tool.cancelled | ERROR 记录执行失败或超时，INFO 记录取消；使用 `failure_code` 区分明确超时、输出解码失败、非零退出和其他错误。配置时限后失败但缺少明确回执时保留失败状态，并记录 `deadline_reached=true`。按 `snapshot_ref` 回看本机调用详情。exit_code=-1 是工具未正常结束的内部退出标记，非HTTP状态。 |
| review.waiting / review.timeout / review.cancelled / review.failed | 每30秒低频等待；ERROR 超时或失败，INFO 取消。已有文件保留，按 trace 回查停止阶段。 |
| model.closed / model.cleanup_failed | 记录模型连接资源清理完成或失败。 |
| delivery.completed / delivery.missing | INFO 仅表示代理生成了可读JSON，report_status来自模型；ERROR 表示代理结束后缺少可读结果。均不代表语义准确率已验收。 |

所有节点附 trace、elapsed_ms。Agent 原始消息控制台输出关闭，日志禁止输出凭据、提示词、文档全文、工具参数和完整返回。同步线程兼容方式用于本机异步 TLS 握手失败的场景，TLS证书校验保持开启，仅适用于当前非流式请求；已开始的线程请求受60秒网络超时约束。

历史专用工具版本的样例曾检出4处预期差异；真实项目曾出现下划线公式误报与附件重复计数。那些结果属于历史版本，不能沿用为当前内置工具入口的准确率或召回率证据。

本次内置工具入口已通过实际 deepseek-v4.1-flash 联调，结果保存在 output-builtin-tools-acceptance。模型检出工期固定单位、回复期限、附件多出和附件缺少4项预期变化；正常填写、同格断行及附件改号没有进入 differences。模型另保留4项待核，status 为 partial，不能称为完整语义验收通过。历史联调时四个注册对象均为 SDK 原函数，中文读写、Python执行、失败/超时及日志脱敏检查通过。日志中的 safe_stack 只含文件名、行号和函数名，不含源码行、局部变量或请求正文。

工作目录Skill已移除固定文字比较、附件比较及对应回归脚本。旧scope_compare_test.py、scope_discovery_test.py和real_contract_run.py的attachments阶段为历史验收入口，现明确拒绝执行；请使用autonomous_compare.py和离线评分。长PDF先由模型定位实际合同范围，再调用提取入口处理必要页面，不默认全卷矢量恢复。

格式修复仅接收既有报告和格式诊断，缺少文件或JSON不可读时停止，不重新审查。format_repair.requested/completed/rejected/unavailable分别表示请求、完成、内容保护拒绝和无法修复；日志不输出原报告。规则、次数及排查见docs/运行与评分.md。


结构化流程现在按健壮性设计：材料目录缺失时仍会让模型从原件路径继续，父子范围重叠自动拆分，单条反向回执失败只转为pending，阶段中断保留检查点并交付partial。`delivery_state=valid`仅表示报告结构可读，不表示语义准确。详见[结构化审查](docs/结构化审查.md)。

目录降级时，保留可独立验证的节点和缺失声明。用 `structured.materials_available` 的 `scope_gaps`、`retained_absences` 排查。反查允许补充检索，逐条验收，局部改写可用双侧原文核实。程序过滤可使用已验证的模板节点，最后一轮复核逐条验收排除依据。[降级日志与证据](docs/结构化审查.md#健壮性与局部降级2026-12-01)

## 本地合同对比工作台

双击项目根目录的 `open-review-panel.cmd`，或在项目目录运行 `.\.venv\Scripts\python.exe -X utf8 review_panel.py`。页面只监听 `127.0.0.1:8765`。可直接浏览项目根目录下一层已有的 `comparison.json`，也可粘贴双方本机文件路径启动结构化比对，沿用现有模型凭据配置。每次运行使用独立的 `panel-review-*` 目录及同名 `.console.log`。报告按确认差异、待核、已排除查看，可按组成或关键词筛选并导出 JSON。

面板控制台的 `panel.received`、`panel.started` 和 `panel.completed` 均记录任务 trace、阶段和耗时。完成事件记录进程退出码，报告是否为部分交付看页面状态。路径或格式失败看 `panel.rejected`，无法启动看 `panel.failed`；模型及工具诊断在本次子进程日志内查看。面板日志不输出凭据、提示词和原文。刷新或关闭浏览器不会中断已启动的审查，历史报告在交付后可重新选取。

排查模型是否收到某段原文时，本地上下文快照默认开启，可在 Python 比对命令末尾加 `--no-debug-snapshot` 关闭，记录内容和失败排查见[本地上下文快照](docs/结构化审查.md#本地上下文快照)。
