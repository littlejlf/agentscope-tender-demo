# 结构化阅读与反向核查

本模式把阅读材料分组成组织，条款与附件的对应关系由Agent确认。无需新增自定义读取/检索工具，使用宿主原生文件与执行工具运行包内脚本。

## 1. 单侧候选目录

先用现有 `pdf_extract.py` 或 Word DOCX 读取入口提取，保留原件摘要与全部原始产物。旧版 DOC 先由宿主转换和核验，转换后的 DOCX 目录再交给 Skill。然后分别运行：

```text
python <Skill>/scripts/review_materials.py --extraction <单侧提取目录> --out <新候选目录>
```

输出全文.md、目录.md、目录.json。标题正则只是导航候选，不判合同范围。全文保留每个短句、表格及下划线显示；PDF带`<!-- PDF 物理页 96 -->`，Word带段落和单元格注解。目录中的md_lines指生成的全文.md行号；input_lines是原提取MD行号，两者不能混用。block编号用于同份提取内稳定定位，不是条款配对编号。

不要只读目录摘要。先核对原目录、实际章节标题、首尾及同页边界，确认协议书、通用、专用、附件的归属。其他章节同名字段和投标格式附件不纳入。

## 2. Agent确认范围

scope JSON示例，仅示意结构，不能照搬页号或锚点：

```json
{
  "confirmed": true,
  "nodes": [
    {"id":"agreement01","title":"附件一：合同协议书","component":"协议书","level":1,"original_number":"附件一","status":"正文已提取","start":"B000101","end":"B000150","expected_pages":[96,97,98]}
  ],
  "unavailable": [
    {"component":"通用条款","status":"原件未附","reason":"完整合同章及引用核查依据"}
  ]
}
```

四个组成须分别提供节点或缺口，示例省略的组成也必须补齐。节点按起止block选取，区间不能重叠；协议书若属附件一，只登记一次。附件每份独立节点，标题、原编号、层级、用途由模型核对；无可确认编号留空，不编造。默认层级为组成目录下第1级，可保留更细的实际层级标记。通用、专用按实际小节建立连续叶子节点，父标题通过层级与原编号保留，不登记重叠父范围。

节点状态为正文已提取、仅标题、仅引用、提取不完整。原件已核实只附格式标题、其余区域留空的保函或担保格式，登记为“仅标题”并计入附件清单。空白表格的表头已完整读取时登记为“正文已提取”。先回查原页和相邻附件边界以区分原件留空与解析缺口。PDF节点明确声明已核实的expected_pages；正文缺页不可声明完整，单节点完整页范围须连续，不连续组成拆成多个节点。存在缺页先补提取并在新目录重建，不能凭已有MD断言原件没有某条。

```text
python <Skill>/scripts/review_materials.py --extraction <同一单侧提取目录> --scope <确认范围.json> --out <新正式材料目录>
```

正式目录包括：

```text
全文.md、目录.md、目录.json
协议书重点.md
协议书/<节点id>.md
通用条款/<节点id>.md
专用条款/<节点id>.md
附件/<每份附件id>.md
raw/原始提取证据及必要DOC转换文件
confirmed-evidence/仅确认节点的过滤证据
```

每个节点MD保留原物理页/Word段落及全文行号锚点。协议书重点.md显式列出短说明、字段及邻近正文的定位，不能代替协议书全文。附件表格原样保留或保留Word单元格行列，字段范围由模型判断；非表格正文只作身份和位置证据，不能扩大比较口径。

目录 confirmed只说明范围已由Agent声明核实，不证明所有文字识别无误。原提取status为partial、未附组成或节点有缺口时，宿主总报告保持partial，不能据MD生成成功宣称已核无差异。

## 3. 分阶段审查

依次审查协议书、通用条款、专用条款、附件，双方目录独立，自主配对。协议书核查短说明、指引、固定字段名、合同文件组成清单，排除填写值不意味着跳过周边固定句。附件逐份核清单，逐表核字段名，填写值跳过。

每阶段产出该组成的1.0报告，差异与待核编号使用独立前缀，coverage说明双方节点与缺口。宿主合并数组和验证结构，不做相似度对齐，不替模型判断条款含义。

## 4. 新增/删除反向核查

新增到模板侧检索，删除到合同侧检索；附件增减同样核查。限定已确认组成，使用原句与关键词，多种合理写法结合标题、改号及上下文回读。不要以全卷相同字符串自动判等，也不要以零命中直接断言不存在。

每项独立变化单列。可定位的疑似正文增删，在 `pending` 保留 `id`、`description`、`component`、`clause`、`candidate_kind`（`clause_added` 或 `clause_deleted`）、`candidate_quote`（本条变化的实际原句）及原句所在侧的 `contract_location.block` 或 `template_location.block`。普通待核项可照常撰写。宿主只受理在对应组成正文块中找到的候选原句，并与 `differences` 的增删候选在同一阶段核查。

对这类待核候选，Agent 在 `reverse_checks.json` 用原编号填写回执。确认或撤回时至少提供一次对应组成内的真实回执，查询词可为 `candidate_quote` 整句或至少 8 个规范化字符的连续原文片段，跨组成检索可作为补充，结合必要的同义检索和上下文判断。宿主根据回执把确认项移入 `differences`、撤回项移入 `exclusions`。选择 `unresolved` 时，说明证据缺口，宿主将理由写入原待核项的 `verification_note`。缺少有效回执时也保留原待核记录。

```text
python <Skill>/scripts/review_materials.py --package <对方正式材料目录> --component 专用条款 --search <原句或关键词> --result <新检索回执.json>
```

回执含query、component、阅读材料摘要、命中block、MD行号和PDF页号。用原生文件工具读取回执和相邻MD正文，查询与原文不输出控制台。没有命中也正常生成空hits，不表示工具失败或审查完成。

reverse_checks.json中每个原增删候选及最终新增增删候选保留：id、side（template/contract）、component、searched_nodes（该侧组成全部节点id）、decision（confirmed/withdrawn/unresolved）、reason、searches（脚本实际返回的JSON回执）。撤销的候选也保留记录，不覆盖原合并快照。

宿主核验来源摘要、目录范围和检索回执。正文条款的增删需要核实对应正文范围。附件增减需要核实对应附件清单，归属已确认且无缺页的实际标题页可以参与清单核查。发现目录漏纳续文时，回读全文核实边界。仅有引用、清单范围未确认或存在未核实缺页时，记录具体缺口。Agent须回读上下文判断用途是否对应。

## 5. 迁移与日志

脚本仅用Python标准库，随整个Skill迁移，不依赖AgentScope。AgentScope分阶段入口是宿主示例，不是Skill迁移必需品。迁移宿主须落实同样的范围、分组成及反向核查约定。

materials.received/written/searched为INFO，附trace、耗时及blocks/nodes/confirmed/hits统计；materials.failed为ERROR，附安全文件/行号/函数栈，不输出查询、提示词、正文及完整参数。输出已存在、来源摘要变化、范围缺页、结构不完整或回执路径不可写时停止并保留已有文件；新目录重试，不覆盖原件。


## 6. 失败降级与可交付性

结构化宿主按“健壮性”处理局部异常。目录不存在、范围冲突或摘要暂不可用时，先保留不可用状态并继续调用组成阶段，Agent可从原件路径或全文材料补读。父子重叠由脚本拆分，跨组成冲突降级为全文阅读，不能据此确认新增或删除。

每个组成独立保存报告和耗时。单条反向回执校验失败只把该条移到 `pending` 并写入 `reverse_validation.json`，其他差异继续交付。附件增删和附件字段差异统一使用 `component=附件`，协议书阶段只核对附件引用。阶段异常、超时或预算耗尽保留检查点，最终可交付 `status=partial`。`delivery_state=valid` 仅表示 JSON 结构有效。
