"""比对报告的结构约定；仅验证交付格式，不判断条款语义。"""

COMPONENTS = {"协议书", "通用条款", "专用条款", "附件"}
KINDS = {"fixed_change", "clause_added", "clause_deleted", "attachment_added",
         "attachment_missing", "attachment_field_changed"}
REPORT_INSTRUCTION = """结果使用 schema_version=1.0；status为complete或partial。
顶层必须包含 differences、exclusions、pending、attachment_mapping、coverage 五个数组。
differences每条必须有唯一非空id、component（协议书/通用条款/专用条款/附件）、
kind（fixed_change/clause_added/clause_deleted/attachment_added/attachment_missing/attachment_field_changed）、
clause、template_location、contract_location、template_quote、contract_quote、description。
位置使用对象，可用page（PDF物理页）、paragraph、table、cell、section、absence_evidence等字段；
整份新增或删除时缺失一侧仍提供合同范围核对依据，不虚构页码。引文和说明用字符串。 整份附件缺失的一侧，quote 字段填空字符串，在对应 location 的 absence_evidence 写实际附件清单、核查范围和结果。将其他附件的关键词命中保留在反查回执中。
pending每条有唯一非空id及description，并尽可能保留双方位置和引文。
没有内容的数组使用[]。不要读取或寻找测试答案。"""
REPORT_FORMAT_INSTRUCTION = REPORT_INSTRUCTION
REPORT_INSTRUCTION += """已确认属于原模板下划线或空栏的值变化一律排除，即使填写为/、无、0，
或看似改变金额、责任，也不得增加实质变化例外。合同侧是否有下划线不改变模板边界。
字段名、单位、条件等固定部分变化仍报告；明确变化只放differences，不因业务疑问重复放pending。
pending只记录影响差异判断的证据缺口，未填写是否合理不属本次任务；原件未附全文写coverage限制。
定位请给PDF物理页或Word整数段落；引文须为完整原行/段落，不使用省略号或拼接概述。
在 template_quote 和 contract_quote 分别照录各自提取证据中的下划线。遇到引文跨行或截取局部，每段实际引用的下划线文字仍须用完整成对的 <u> 和 </u> 包裹，逐段闭合。即使片段在原下划线的中间开始或结束，也在引文第一段下划线文字之前开标签，并在该段实际引用结束处闭合；例如 <u>已引用片段</u>。模板换行有续文时，先回读相邻原行，使双方证据覆盖同一处实际变化。字面下划线字符按原文保留。
保留包内提取器的MD及extraction.json，后续程序需核对原件摘要。"""
REPORT_INSTRUCTION += """原模板命名字段的完整值仅为无或/时，按本次规则视为填写占位，等同下划线范围，
例如其他约定：无、约定：/；无需可见下划线，对应值变化不进入differences或pending，在exclusions留痕。
先核查后续行、页或相邻格无承接内容，只排除值，字段名、范围外单位和固定标点仍比较。
无异议等正文、金额/日等公式片段不是整值占位；0不因本条自动排除。不得伪造原件下划线标记。"""
REPORT_INSTRUCTION += """忽略文档级标题的新增、重复及排版变化：首页、封面或页眉新增的
“项目名称＋施工合同/建设工程施工合同”等名称，仅标识文件且未新增权利义务时，
不作为条款新增，不写入differences或pending。此规则仅适用于文档级标题；
正文项目名称字段、条款标题、附件名称及内容变化仍按原有比对规则处理。"""
REPORT_INSTRUCTION += """仅字符宽度不同、文字含义及结构一致的全半角变化视为排版等价，
不写入differences或pending，例如有效损耗率（%）与有效损耗率(%)；实际单位或括号内容变化仍比较。
轮廓识别误差忽略须同时满足：差异至少一侧的具体字符可追溯为矢量轮廓识别所得；
双方字符形近、易混淆，有该位置的字形候选或原件对照支持；对应位置、前后固定文字及条款结构一致。
差异仅涉及这些疑似误识字符时，仅忽略对应字符，不进入differences或pending；
在exclusions保留双方原文、位置、轮廓来源和形近证据。不得仅凭同页存在矢量文字或requires_review整页忽略。
原生PDF文字层、DOC/DOCX直接读取、普通OCR以及来源不明或字符不形近的变化，均不适用此例外，正常比对。
数字、金额、比例、日期、单位、运算符和否定词不能仅凭形近忽略，仍须上述来源和具体证据支持。
仅对轮廓来源已确认、字符形近但仍无法判定的疑点，记coverage识别缺口，影响结论时status=partial，
不进differences或pending、不称已核无差异；不满足上述条件的变化不能借本例外移入coverage。
其余已核实变化照常报告。保留提取器原始待核证据，不改写MD或JSON。
上述识别缺口口径优先于一般pending规则；范围归属、配对及填写边界等非识别疑点仍按原规则处理。"""
REPORT_INSTRUCTION += """先恢复核对Word自动编号，不把提取未恢复的编号判为删除。
双方内容和归属一致时，不影响合同内容的纯编号、序号、自动/手工格式或编号重排不进differences或pending；
同用途附件改号记录映射。编号改变引用目标、责任归属或实际内容时仍报告；引用目标未核清则pending。
正文期限、金额、比例等数值变化不属纯编号。判断新增或删除前须核实对应组成的完整范围，
未提取的页不能当作原文不存在，须写coverage缺口；在原MD中检索原句、同义标题和上下文回查，不能凭局部阅读断言新增。"""
REPORT_INSTRUCTION += """每条差异记录只表达一项可独立核查的变化。多项变化可共享完整段落引文和位置，由各自说明指出实际变化片段。
同一段先区分固定字段、填写值和独立履约规则。固定字段的改写与整句新增或删除分别登记，避免在固定改写说明中附带尚待核查的其他变化。
不含税金额、税金及所列税率仅用于说明模板总价填写值的构成，且未引入独立计价规则时，可按填写说明排除。
同段另有税率变更后重算未付款等独立规则时，按原模板填写边界单独核查该规则。"""


def validate_report(report):
    """拒绝无法评分的结构；不将格式通过等同于语义正确。"""
    if not isinstance(report, dict) or report.get("schema_version") != "1.0":
        raise ValueError("报告版本必须为1.0")
    if report.get("status") not in {"complete", "partial"}:
        raise ValueError("报告状态无效")
    for name in ("differences", "exclusions", "pending", "attachment_mapping", "coverage"):
        if not isinstance(report.get(name), list):
            raise ValueError("报告数组缺失")
    seen = set()
    for name in ("differences", "pending"):
        for item in report[name]:
            if not isinstance(item, dict):
                raise ValueError("报告记录必须为对象")
            ident = item.get("id")
            if not isinstance(ident, str) or not ident.strip() or ident in seen:
                raise ValueError("报告记录编号缺失或重复")
            seen.add(ident)
            if not isinstance(item.get("description"), str) or not item["description"].strip():
                raise ValueError("记录缺少说明")
            if name == "differences":
                if item.get("component") not in COMPONENTS or item.get("kind") not in KINDS:
                    raise ValueError("差异类型或组成无效")
                for field in ("clause", "template_quote", "contract_quote"):
                    if not isinstance(item.get(field), str):
                        raise ValueError("差异文字字段缺失")
                for field in ("template_location", "contract_location"):
                    if not isinstance(item.get(field), dict) or not item[field]:
                        raise ValueError("差异位置证据缺失")
