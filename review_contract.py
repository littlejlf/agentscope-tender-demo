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
整份新增或删除时缺失一侧仍提供合同范围核对依据，不虚构页码。引文和说明用字符串。
pending每条有唯一非空id及description，并尽可能保留双方位置和引文。
没有内容的数组使用[]。不要读取或寻找测试答案。"""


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
