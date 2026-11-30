"""从已核对的真实招标合同章生成可复现的合同盲测材料和隔离答案。"""

import argparse
from copy import deepcopy
from dataclasses import asdict, dataclass
from hashlib import sha256
from html import escape, unescape
import json
from pathlib import Path
import re
import shutil
import sys
from time import monotonic
from uuid import uuid4

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from lxml import html


@dataclass
class Unit:
    """正文或完整表格，保留原件位置；id只供答案核验，不写入合同。"""
    id: str
    markup: str
    location: dict
    component: str = "专用条款"
    attachment: str = ""
    native_xml: str = ""


def visible(value):
    return unescape(re.sub(r"</?(?:u|br|table|tr|td|th)\b[^>]*>", "", value))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def pdf_units(folder, key):
    """读取逐页提取文本，并去除已视觉确认的页眉、页码及重复章标题。"""
    text = (folder / "template.md").read_text(encoding="utf-8")
    units = []
    for page, body in re.findall(r"<!-- PDF 物理页 (\d+) -->\s*([\s\S]*?)(?=<!-- PDF|\Z)", text):
        parts = re.findall(r"<table>[\s\S]*?</table>|[^\n]+", body)
        for line, raw in enumerate(parts, 1):
            raw = raw.strip()
            plain = visible(raw).strip()
            if not plain and "<table>" not in raw:
                continue
            if plain == page or plain == "第六章  工程量清单专用部分":
                continue
            if "第四章" in plain and "合同条款专用部分" in plain:
                if any("合同条款专用部分" in visible(u.markup) for u in units):
                    continue
                raw = "合同条款专用部分"
            if key == "d":
                # 原D文件的编号分隔点被矢量识别为圆点，按视觉原件还原编号。
                raw = re.sub(r"(?<=\d)[●•‧．](?=\d)", ".", raw)
                raw = re.sub(r"^(\d+)[●•‧．](?=[^\d])", r"\1.", raw)
                raw = raw.replace("承包人ｏ", "承包人。")
            if raw.startswith("<table>"):
                # PDF网格识别会把多行表头拆到下一网格行；按逐页视觉原件重建同格字段。
                number = int(page)
                if number in {76, 99}:
                    headers = ["单位工程名称", "建设规模", "建筑面积(平方米)", "结构", "层数", "跨度(米)", "设备安装内容", "工程造价(元)", "开工日期", "竣工日期"]
                elif number in {77, 78, 100}:
                    headers = ["序号", "材料设备名称", "规格型号", "单位", "数量", "单价", "交货<br>方式", "交货地点", "计划交货时间", "备注"]
                elif number == 101:
                    headers = ["序号", "材料设备名称", "规格型号", "单位", "数量", "单价(元)", "合价(元)", "其中：有效损耗率(%)", "交货<br>方式", "交货地点", "计划交货时间", "备注"]
                else:
                    raise ValueError("未视觉核对的PDF表格")
                raw = "<table><tr>" + "".join(f"<td>{value}</td>" for value in headers) + "</tr>"
                raw += "<tr>" + "".join("<td></td>" for _ in headers) + "</tr></table>"
            units.append(Unit(f"{key}-P{page}-L{line}", raw, {"page": int(page), "line": line}))
    return units


def paragraph_markup(item):
    """用原Word字符区间恢复下划线，保留空白格式线。"""
    text, marks = item["text"], item["underlines"]
    indices = set()
    for mark in marks:
        indices.update(range(mark["start"], mark["end"]))
    result, marked = [], False
    for i, char in enumerate(text):
        current = i in indices
        if current != marked:
            result.append("<u>" if current else "</u>")
            marked = current
        result.append(escape(char))
    if marked:
        result.append("</u>")
    return "".join(result)


def word_units(folder):
    """按原Word段落与单元格组装合同章，范围由实际章标题及首尾视觉核对确定。"""
    audit = json.loads((folder / "extraction.json").read_text(encoding="utf-8-sig"))
    paragraphs = audit["paragraphs"]
    original = Document(folder.parent / "招标转档.docx")
    original_paragraphs = list(original.element.body.iter(qn("w:p")))
    if len(original_paragraphs) != len(paragraphs):
        raise ValueError("原Word段落与提取定位数量不一致")
    start = next(p["paragraph"] for p in paragraphs if p["paragraph"] > 1000 and p["text"].strip() == "第一节 通用合同条款")
    stop = next(p["paragraph"] for p in paragraphs if p["paragraph"] > start and p["text"].strip().startswith("第五章"))
    cells, selected, consumed = {}, [], set()
    for item in paragraphs:
        loc = item["location"]
        if loc:
            cells.setdefault((loc["table"], loc["row"], loc["column"]), []).append(item)
    tables = {t["table"]: t for t in audit["tables"]}
    for item in paragraphs:
        number = item["paragraph"]
        if not start <= number < stop:
            continue
        loc = item["location"]
        if loc:
            tid = loc["table"]
            if tid in consumed:
                continue
            consumed.add(tid)
            rows = []
            for row in tables[tid]["rows"]:
                values = []
                for cell in row:
                    content = "<br>".join(paragraph_markup(p) for p in cells.get((tid, cell["row"], cell["column"]), []))
                    values.append(f'<td colspan="{cell["column_span"]}">{content}</td>')
                rows.append("<tr>" + "".join(values) + "</tr>")
            selected.append(Unit(f"tong-T{tid}", "<table>" + "".join(rows) + "</table>", {"paragraph": number, "table": tid}))
        elif item["text"].strip() or original_paragraphs[number-1].xpath(".//w:object|.//w:drawing|.//m:oMath|.//w:pict"):
            raw = paragraph_markup(item)
            if raw.strip() == "第一节 通用合同条款":
                raw = "合同条款通用部分"
            elif raw.strip() == "第二节 专用合同条款":
                raw = "合同条款专用部分"
            elif raw.strip() == "第三节 合同附件格式":
                continue
            objects = original_paragraphs[number-1].xpath(".//w:object|.//w:drawing|.//m:oMath|.//w:pict")
            native = original_paragraphs[number-1].xml if objects else ""
            selected.append(Unit(f"tong-P{number}", raw, {"paragraph": number}, native_xml=native))
    return selected


def classify(units):
    """按真实合同章中的附件标题分配角色，协议书单列、不重复统计为其他附件。"""
    component, attachment = "专用条款", ""
    for unit in units:
        text = visible(unit.markup).strip()
        if text in {"合同条款通用部分", "通用合同条款"}:
            component, attachment = "通用条款", ""
        elif text == "合同条款专用部分":
            component, attachment = "专用条款", ""
        elif re.match(r"^附件[一二三四五六七八九十]+[：:]", text):
            attachment = text
            component = "协议书" if "合同协议书" in text else "附件"
        unit.component, unit.attachment = component, attachment


def replace_once(units, match, old, new, changes, code, reason, excluded=False):
    """只修改唯一定位的原文，校验固定差异位于模板下划线之外。"""
    hits = [u for u in units if match(u) and old in u.markup]
    if len(hits) != 1 or hits[0].markup.count(old) != 1:
        raise ValueError(f"{code} 原文定位不唯一或不存在")
    unit = hits[0]
    offset = unit.markup.index(old)
    underlined = unit.markup.rfind("<u>", 0, offset) > unit.markup.rfind("</u>", 0, offset)
    if not excluded and underlined:
        raise ValueError(f"{code} 固定差异落入模板下划线")
    before = unit.markup
    unit.markup = before.replace(old, new, 1)
    changes.append({"id": code, "unit": unit.id, "component": unit.component, "source_location": unit.location,
                    "type": "excluded_fill" if excluded else "fixed_change", "reason": reason,
                    "before": old, "after": new, "source_context": visible(before), "contract_context": visible(unit.markup)})


def reorganize(units):
    """协议书置前，随后通用、专用条款及附件；各组成内部保持原顺序。"""
    return [u for part in ("协议书", "通用条款", "专用条款", "附件") for u in units if u.component == part]


def normal_fills(units, key, employer, project, changes):
    """填入虚构主体及常见字段；填写控制不改变模板的固定标签、单位与条件。"""
    company = "北京青禾样本市政建设有限公司"
    for unit in units:
        raw = unit.markup
        if unit.component == "附件" and raw.startswith("<table>") and "材料" in unit.attachment:
            table = html.fromstring(raw)
            rows = table.xpath(".//tr")
            headers = [re.sub(r"\s+", "", c.text_content()) for c in rows[0].xpath("./td")]
            values = {"序号": "1", "材料设备名称": "预制检查井", "规格型号": "DN1000", "单位": "座", "数量": "12",
                      "单价": "3200", "单价(元)": "3200", "合价(元)": "38400", "其中：有效损耗率(%)": "2",
                      "交货方式": "现场交货", "交货地点": "项目现场", "计划交货时间": "2027年1月18日", "备注": "合格品"}
            blank = next((row for row in rows[1:] if not row.text_content().strip()), None)
            if blank is not None:
                for header, cell in zip(headers, blank.xpath("./td")):
                    cell.text = values.get(header, "按清单执行")
                raw = html.tostring(table, encoding="unicode")
        if unit.component == "专用条款" and "缺陷责任期期限" in visible(raw):
            raw = raw.replace("<u>24个</u>", "<u>36个</u>").replace("<u>24</u>", "<u>36</u>")
        if key == "old" and unit.location.get("page") == 91 and "逾期付款违约金的计算" in visible(raw):
            raw = re.sub(r"<u>[^<]+</u>", "<u>/</u>", raw)
        if unit.component == "专用条款" and "承包人：" in raw:
            raw = re.sub(r"(?<=承包人：)(?:<u>待定</u>|_+|<u>\s*</u>)", f"<u>{company}</u>", raw, count=1)
        if unit.component == "专用条款" and "监理人：" in raw:
            raw = re.sub(r"(?<=监理人：)(?:<u>待定</u>|_+|<u>\s*</u>)", "<u>北京青禾样本工程监理有限公司</u>", raw, count=1)
        if unit.component == "协议书":
            plain = visible(raw)
            if re.search(r"发包人[（(]全称[）)]", plain):
                raw = re.sub(r"_+|<u>[\s_]*</u>", f"<u>{employer}</u>", raw, count=1)
            elif re.search(r"承包人[（(]全称[）)]", plain):
                raw = re.sub(r"_+|<u>[\s_]*</u>", f"<u>{company}</u>", raw, count=1)
            elif "工程名称" in plain or ("发包人为建设" in plain and "本工程" in plain):
                raw = re.sub(r"_+|<u>[\s_]*</u>", f"<u>{project}</u>", raw, count=1)
            elif "工程立项批准文号" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", "<u>京样测发改〔2026〕001号</u>", raw, count=1)
            elif "资金来源" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", "<u>项目建设资金</u>", raw, count=1)
            elif "工程地点" in plain or "法定注册地址" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", "<u>北京市项目所在地样本办公区</u>", raw, count=1)
            elif "工程内容" in plain or "承包范围：" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", "<u>施工图纸及工程量清单所示工程</u>", raw, count=1)
            elif "工程质量标准" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", "<u>合格</u>", raw, count=1)
            elif "本合同采用" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", "<u>固定单价</u>", raw, count=1)
            elif "编号：" in plain:
                raw = re.sub(r"_+|<u>[\s_]*</u>", f"<u>HT-2026-{key.upper()}-001</u>", raw, count=1)
        if raw != unit.markup:
            changes.append({"id": f"{key}-FILL-{len(changes)+1}", "unit": unit.id, "component": unit.component,
                            "source_location": unit.location, "type": "excluded_fill", "reason": "模板原有填空正常填写",
                            "before": unit.markup, "after": raw})
            unit.markup = raw


def patch_contract(units, key, changes):
    """植入每份八项确定差异，同时保留可核实的下划线正常填写控制。"""
    if key == "d":
        edits = [
            (57, "天前移交给承包人", "工作日前移交给承包人", "2.3固定时间单位变化"),
            (62, "天内给予批复", "天内给予<u>书面</u>批复", "9.2.1固定文字新增；合同自带下划线不扩大排除"),
            (68, "不含当日", "含当日", "17.1.3计量截止日期条件变化"),
            (74, "发包人承诺按照合同约定的条件、期限和方式向承包人支付合同价款。", "", "协议书删除发包人支付承诺"),
        ]
    elif key == "old":
        edits = [
            (66, "缺陷责任期期限", "质量保修期限", "1.1.4.5固定字段名称变化，24个月值仍排除"),
            (83, "天内给予批复", "天内给予<u>书面</u>批复", "9.2.1固定文字新增；合同自带下划线不扩大排除"),
            (91, "总额的50%一次性预付", "总额的60%一次性预付", "17.2.1非下划线的安全文明施工费比例变化"),
            (98, "发包人承诺按照合同约定的条件、期限和方式向承包人支付合同价款。", "", "协议书删除发包人支付承诺"),
        ]
    else:
        edits = [
            (4272, "48小时内", "72小时内", "通用3.3.3固定答复期限变化"),
            (4306, "颁发后28天内", "颁发后14天内", "通用4.2履约担保返还期限变化"),
            (next(u.location["paragraph"] for u in units if visible(u.markup).strip().startswith("4.3.1")), "不得", "可以", "通用4.3.1转包禁令改变"),
        ]
        # 协议书优先顺序句可能处于长段，按原文唯一句定位。
        agreement = [u for u in units if u.component == "协议书" and "上述文件互相补充和解释" in visible(u.markup)]
        if len(agreement) != 1:
            raise ValueError("永乐路协议书原句定位失败")
        text = agreement[0].markup
        sentence = text[text.index("上述文件互相补充和解释"):]
        edits.append((agreement[0].location["paragraph"], sentence, "", "协议书删除文件解释优先顺序约定"))
    for index, (loc, old, new, reason) in enumerate(edits, 1):
        field = "paragraph" if key == "tong" else "page"
        def candidate(unit):
            if unit.location.get(field) != loc:
                return False
            # 同页的安全、环境保护审批均有“给予批复”，按已核实的条款语义定位。
            return key == "tong" or index != 2 or "施工安全措施计划" in visible(unit.markup)
        replace_once(units, candidate, old, new, changes, f"{key}-D{index:02}", reason)

    # 新增专用条款独立成段，避免把附件正文或正常填写当成固定条款差异。
    marker = "25. 资料交付\n承包人应在工程竣工验收后5个工作日内另行提交一套可编辑的竣工资料，相关费用由承包人承担。"
    last = max(i for i, u in enumerate(units) if u.component == "专用条款")
    new_unit = Unit(f"{key}-ADDED-CLAUSE", marker, {}, "专用条款")
    units.insert(last + 1, new_unit)
    changes.append({"id": f"{key}-D05", "unit": new_unit.id, "component": "专用条款", "type": "added_clause", "before": "", "after": marker,
                    "reason": "新增固定资料交付义务，模板合同章无对应条款"})

    # 只改变一个表格字段；其他表格值与同格换段均作为正常控制。
    table = next(u for u in units if "<table>" in u.markup and "承包人提供的材料" in u.attachment)
    old_field, new_field = ("单价", "含税单价") if key == "d" else (("数量", "验收数量") if key == "old" else ("交货地点", "验收地点"))
    tree = html.fromstring(table.markup)
    field_cells = []
    # 原旧小区表头跨两个网格行，先按视觉原件合并同一字段的碎片。
    for cell in tree.xpath(".//td"):
        if re.sub(r"\s+", "", cell.text_content()) == old_field:
            field_cells.append(cell)
    if not field_cells:
        raise ValueError(f"{key} 目标表头字段不存在")
    before = table.markup
    cell = field_cells[0]
    cell.clear();cell.text = new_field
    table.markup = html.tostring(tree, encoding="unicode")
    changes.append({"id": f"{key}-D06", "unit": table.id, "component": "附件", "source_location": table.location,
                    "type": "table_field_changed", "before": before, "after": table.markup,
                    "source_field": old_field, "contract_field": new_field, "reason": "附件表格固定字段名变化"})

    missing = "承包人履约担保格式" if key == "old" else ("预付款担保格式" if key == "tong" else "支付担保格式")
    removed = [u for u in units if missing in u.attachment]
    if not removed:
        raise ValueError(f"{key} 待删除附件未找到")
    units[:] = [u for u in units if missing not in u.attachment]
    changes.append({"id": f"{key}-D07", "component": "附件", "type": "attachment_removed", "attachment": removed[0].attachment,
                    "source_location": removed[0].location, "removed_units": [asdict(u) for u in removed],
                    "reason": "整份附件缺少，按一项清单差异计数"})

    title = "附件十一：现场资料保密协议" if key == "tong" else "附件九：现场资料保密协议"
    body = "双方应妥善保管项目图纸、人员名册及往来资料，未经对方书面同意，不得向项目无关人员提供。"
    added = [Unit(f"{key}-ADDED-ATT-TITLE", title, {}, "附件", title), Unit(f"{key}-ADDED-ATT-BODY", body, {}, "附件", title)]
    units.extend(added)
    changes.append({"id": f"{key}-D08", "component": "附件", "type": "attachment_added", "attachment": title,
                    "added_units": [asdict(u) for u in added], "reason": "合同模板范围之外新增的一整份附件"})


def add_runs(paragraph, markup):
    """将来源下划线转为原生Word格式，合同中不插入差异标签、批注或答案编号。"""
    marked = False
    for part in re.split(r"(<u>|</u>|<br\s*/?>)", markup):
        if part == "<u>":
            marked = True
        elif part == "</u>":
            marked = False
        elif re.fullmatch(r"<br\s*/?>", part):
            paragraph.add_run().add_break()
        elif part:
            run = paragraph.add_run(unescape(part))
            run.underline = marked


def make_docx(units, path, project, reference=None):
    """生成保留条款与表单字段的正式排版合同，按结构分页而非复制PDF断行。"""
    doc = Document()
    # 默认Word模板可能给标题继承蓝色底边框，合同采用纯黑文字与留白。
    for border in doc.styles.element.xpath(".//w:pBdr"):
        border.getparent().remove(border)
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.top_margin = section.bottom_margin = Inches(0.8)
    section.left_margin = section.right_margin = Inches(0.75)
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3"):
        style = doc.styles[name]
        style.font.name = "宋体"
        style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.font.size = Pt(11 if name == "Normal" else (18 if name == "Title" else 12))
    normal = doc.styles["Normal"].paragraph_format
    normal.line_spacing = 1.25
    normal.space_after = Pt(3)
    doc.add_paragraph(project + "施工合同", "Title")
    component, locations = None, {}
    for unit in units:
        plain = visible(unit.markup).strip()
        if not plain and not unit.native_xml:
            continue
        changed_component = component != unit.component
        if changed_component:
            if component is not None:
                doc.add_page_break()
            component = unit.component
        if unit.native_xml:
            # 纯文本提取不能承载原件中的公式OLE和图形，复制原生段落并重连全部关系。
            from lxml import etree
            element = etree.fromstring(unit.native_xml.encode("utf-8"))
            for node in element.iter():
                for attribute in (qn("r:id"), qn("r:embed"), qn("r:link")):
                    rid = node.get(attribute)
                    if rid:
                        relation = reference.part.rels[rid]
                        target = relation.target_ref if relation.is_external else relation.target_part
                        node.set(attribute, doc.part.relate_to(target, relation.reltype, is_external=relation.is_external))
            doc.element.body.insert(len(doc.element.body)-1, element)
            locations[unit.id] = {"paragraph": len(doc.element.body.xpath(".//w:p")), "native_object": True}
            continue
        if unit.markup.startswith("<table>"):
            source = html.fromstring(unit.markup)
            rows = source.xpath(".//tr")
            columns = max(sum(int(c.get("colspan", 1)) for c in row.xpath("./td|./th")) for row in rows)
            table = doc.add_table(rows=0, cols=columns)
            locations[unit.id] = {"table": len(doc.tables), "heading": unit.attachment}
            table.autofit = False
            for column in table.columns:
                column.width = Inches(7 / columns)
            borders = OxmlElement("w:tblBorders")
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                item = OxmlElement("w:" + edge);item.set(qn("w:val"), "single");item.set(qn("w:sz"), "4");item.set(qn("w:color"), "D9D9D9");borders.append(item)
            table._tbl.tblPr.append(borders)
            # 空数据行缩减为两行；这属于附件值格排版，字段与已填写内容均保留。
            empty_rows = 0
            for row_no, source_row in enumerate(rows):
                if row_no and not source_row.text_content().strip():
                    empty_rows += 1
                    if empty_rows > 2:
                        continue
                dest = table.add_row()
                dest.height = None
                if row_no == 0:
                    repeat = OxmlElement("w:tblHeader");dest._tr.get_or_add_trPr().append(repeat)
                col = 0
                for cell_node in source_row.xpath("./td|./th"):
                    span = int(cell_node.get("colspan", 1))
                    cell = dest.cells[col]
                    if span > 1:
                        cell = cell.merge(dest.cells[col + span - 1])
                    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    p = cell.paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p.paragraph_format.space_after = Pt(3)
                    p.paragraph_format.space_before = Pt(3)
                    content = (cell_node.text or "") + "".join(html.tostring(c, encoding="unicode") for c in cell_node)
                    add_runs(p, content)
                    for run in p.runs:
                        run.font.size = Pt(10)
                    if row_no == 0:
                        shade = OxmlElement("w:shd");shade.set(qn("w:fill"), "F0F0F0");cell._tc.get_or_add_tcPr().append(shade)
                    col += span
            doc.add_paragraph()
            continue
        heading = (plain.startswith("附件") or plain in {"合同协议书", "合同条款专用部分", "合同条款通用部分", "通用合同条款"})
        if plain.startswith("附件") and unit.component == "附件" and not changed_component:
            doc.add_page_break()
        p = doc.add_paragraph(style="Heading 1" if heading else "Normal")
        p.paragraph_format.keep_together = heading
        add_runs(p, unit.markup)
        locations[unit.id] = {"paragraph": len(doc.element.body.xpath(".//w:p"))}
    doc.core_properties.author = ""
    doc.core_properties.last_modified_by = ""
    doc.core_properties.title = project + "施工合同"
    doc.save(path)
    return locations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    trace, began = uuid4().hex[:12], monotonic()
    def log(step, message, event, **fields):
        print(f"[步骤 {step}/4] {message} | event={event} trace={trace} elapsed_ms={int((monotonic()-began)*1000)} "
              + " ".join(f"{k}={v}" for k, v in fields.items()), flush=True)
    configs = [
        ("d", "海淀区D地块", "海淀区D地块规划道路及市政管线工程", "北京实创科技园开发建设股份有限公司"),
        ("old", "海淀区老旧小区", "海淀区老旧小区市政管线改造项目（学知园及乔建社区）", "北京海房投资管理集团有限公司"),
        ("tong", "通州区于家务次中心区永乐路", "通州区于家务次中心区永乐路工程", "北京青禾样本项目建设单位"),
    ]
    log(1, "收到三组真实模板样本构建请求", "fixture.received", projects=3)
    all_answers = []
    for key, name, title, employer in configs:
        project = args.root / ("合同以及招标-" + name)
        source = next(project.glob("*.pdf")) if key != "tong" else next(project.glob("*.doc"))
        extracted = project / "AgentScope完整比对/招标提取"
        units = word_units(extracted) if key == "tong" else pdf_units(extracted, key)
        classify(units)
        log(2, "已载入视觉核对的合同章及表格", "fixture.loaded", project=key, units=len(units))
        changes = []
        normal_fills(units, key, employer, title, changes)
        baseline = deepcopy(units)
        patch_contract(units, key, changes)
        target = args.out / "盲测输入" / name
        target.mkdir(parents=True, exist_ok=True)
        answer = args.out / "答案与核验" / name
        answer.mkdir(parents=True, exist_ok=True)
        contract = target / "施工合同.docx"
        reference = Document(project / "AgentScope完整比对/招标转档.docx") if key == "tong" else None
        locations = make_docx(reorganize(units), contract, title, reference)
        (answer / "基线结构.json").write_text(json.dumps([asdict(u) for u in baseline], ensure_ascii=False, indent=2), encoding="utf-8")
        (answer / "合同结构.json").write_text(json.dumps([asdict(u) for u in units], ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.copy2(source, target / ("招标文件" + source.suffix))
        if key == "tong":
            shutil.copy2(project / "AgentScope完整比对/招标转档.docx", target / "招标文件转档.docx")
        positive = [c for c in changes if c["type"] != "excluded_fill"]
        for change in changes:
            change["contract_location"] = locations.get(change.get("unit", ""), {"status": "整份增删或原句删除，见条款及附件名称"})
        assert len(positive) == 8
        inventory = lambda rows: list(dict.fromkeys(u.attachment for u in rows if u.component == "附件"))
        result = {"project": name, "source": str(source.resolve()), "source_sha256": digest(source),
                  "contract": str(contract.resolve()), "contract_sha256": digest(contract),
                  "expected_difference_count": 8, "expected_differences": positive,
                  "normal_fill_controls": [c for c in changes if c["type"] == "excluded_fill"],
                  "template_other_attachments": inventory(baseline), "contract_other_attachments": inventory(units),
                  "general_terms": "原卷未附全文，保留原引用，不虚构通用条款" if key != "tong" else "原合同章全文保留",
                  "visual_source_range": "PDF物理页56-86" if key == "d" else ("PDF物理页66-108" if key == "old" else "原件转档PDF物理页112-198，印刷页111-197"),
                  "note": "用于比对测试；主体填写为示例数据。合同不包含答案编号；格式与断行不计差异。"}
        (answer / "差异答案.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        all_answers.append(result)
        log(3, "合同与隔离答案已生成", "fixture.written", project=key, expected_differences=8)
    (args.out / "答案与核验/总清单.json").write_text(json.dumps(all_answers, ensure_ascii=False, indent=2), encoding="utf-8")
    log(4, "三组合同样本已构建，继续进行原文及版面核验", "fixture.completed", contracts=3, expected_differences=24)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # 原文匹配失败不能继续交付；不回显可能包含合同正文的异常参数。
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        safe_stack = [{"file": Path(f.filename).name, "line": f.lineno, "function": f.name} for f in frames]
        print("[构建失败] 停止生成合同样本；请检查输入提取目录、原件版本及写入权限。"
              "已核实异常类型见 error_type；具体业务原因须按定位信息复查。 | event=fixture.failed "
              + json.dumps({"error_type": type(exc).__name__, "safe_stack": safe_stack}, ensure_ascii=False),
              file=sys.stderr, flush=True)
        sys.exit(1)
