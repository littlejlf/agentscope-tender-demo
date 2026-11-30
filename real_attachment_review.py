"""按新规则生成三项目的合同附件清单与表格字段输入。"""

from collections import defaultdict
from html import unescape
import json
from pathlib import Path
import re

from real_contract_alignment import ATTACHMENT_KINDS, DOC_RANGES, PDF_RANGES, WORD_RANGES
from real_contract_run import JOBS, ROOT

LABELS = {"姓名", "身份证编号", "电话", "户籍所在地", "注册证书", "编号", "类别", "专业", "期限", "备注"}
GROUP_TITLES = {"被授权人基本情况", "承诺人信息"}


def text_key(value):
    return re.sub(r"\s+", "", value)


def role_key(title):
    """结合已复核的附件用途别名识别角色，编号保留在原标题中。"""
    name = re.sub(r"^附件[一二三四五六七八九十百\d]+[：:、]?", "", text_key(title))
    name = re.sub(r"[（(][^）)]{1,50}[）)]$", "", name)
    return next((key for key, pattern in ATTACHMENT_KINDS.items() if re.fullmatch(pattern, name)), name)


def is_title(text):
    value = text_key(text)
    return (bool(re.match(r"^附件[一二三四五六七八九十百\d]+[：:]", value))
            or value in {"房屋建筑工程质量保修书", "建设工程廉政责任书", "安全生产管理协议"})


def attachment(title, position, where):
    return {"key": role_key(title), "title": title.strip(), "position": position,
            "identity_evidence": where + "；按正文附件标题、出具角色及已复核用途别名配对", "tables": []}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def word_manifest(path, span, source):
    """仅在已核实的附件正文范围中查找标题，整合同格段落。"""
    audit = read_json(path)
    low, high = span
    items = []
    outside = []
    for paragraph in audit["paragraphs"]:
        if paragraph["location"]:
            continue
        number, title = paragraph["paragraph"], paragraph["text"].strip()
        if not is_title(title):
            if not low <= number <= high and re.fullmatch(r"[（(]一[）)]项目管理机构组成表", text_key(title)):
                outside.append(attachment(title, number, f"Word 第{number}段，投标格式章节"))
            continue
        if not low <= number <= high:
            # 范围外同名附件明确进入排除审计，不能用于补齐缺少附件。
            outside.append(attachment(title, number, f"Word 第{number}段，合同附件范围外"))
            continue
        item = attachment(title, number, f"Word 第{number}段")
        if items and items[-1]["key"] == item["key"] and number - items[-1]["position"] < 6:
            continue
        items.append(item)
    for index, item in enumerate(items):
        stop = items[index + 1]["position"] if index + 1 < len(items) else high + 1
        has_body = any(p["text"].strip() for p in audit["paragraphs"][item["position"]:stop-1])
        item["body_status"] = "正文已读取" if has_body else "仅列标题，正文未附"
    tables = {}
    for para in audit["paragraphs"][low-1:high]:
        loc = para["location"]
        if loc:
            entry = tables.setdefault(loc["table"], {"position": para["paragraph"], "cells": defaultdict(list)})
            entry["cells"][loc["row"], loc["column"]].append(para["text"])
    for number, table in tables.items():
        owners = [item for item in items if item["position"] <= table["position"]]
        if not owners:
            raise ValueError("附件范围内表格没有明确标题归属")
        owner = owners[-1]
        structure = next(t for t in audit["tables"] if t["table"] == number)
        rows = [[{**cell, "parts": table["cells"][cell["row"], cell["column"]]}
                 for cell in row] for row in structure["rows"]]
        location = f"Word 表{number}，起始段落{table['position']}"
        owner["tables"].append({"key": "表" + str(len(owner["tables"])+1), "location": location,
                                "complete": True, "rows": rows, "fields": []})
    return {"scope": {"source": str(source), "start": low, "end": high, "complete": True},
            "attachments": items + outside}


def field(parts, location):
    return {"parts": parts, "location": location}


def column_fields(table):
    """列式表头按合并网格形成完整字段，后续数据行跳过。"""
    rows = table["rows"]
    first = rows[0]
    size = max(c["column"] + c["column_span"] - 1 for c in first)
    two_rows = len(rows) > 1 and any(c.get("vertical_merge") == "restart" for c in first)
    paths = [[] for _ in range(size)]
    for row in rows[:2 if two_rows else 1]:
        for cell in row:
            if cell.get("vertical_merge") == "continue":
                continue
            parts = cell["parts"]
            if not text_key("".join(parts)):
                continue
            for column in range(cell["column"]-1, cell["column"]-1+cell["column_span"]):
                paths[column].extend(parts)
    return [field(parts, f"{table['location']} 表头逻辑列{col}")
            for col, parts in enumerate(paths, 1) if text_key("".join(parts))]


def form_fields(one, two):
    """按模板表单的标签格选择字段，字段与同格填写内容以冒号划界。"""
    expected = {}
    for row in one["rows"]:
        for cell in row:
            name = text_key("".join(cell["parts"])).rstrip("：:")
            if name in GROUP_TITLES or not name:
                continue
            if name not in LABELS:
                one["complete"] = two["complete"] = False
                continue
            expected[cell["row"], cell["column"]] = cell["parts"]
    actual = {(c["row"], c["column"]): c for row in two["rows"] for c in row}
    for (r, c), parts in expected.items():
        one["fields"].append(field(parts, f"{one['location']} 行{r}列{c}"))
        value = actual.get((r, c))
        if not value or not text_key("".join(value["parts"])):
            two["complete"] = False
            continue
        raw = "".join(value["parts"])
        label = re.split(r"[：:]", raw, maxsplit=1)[0]
        two["fields"].append(field([label], f"{two['location']} 行{r}列{c}"))
    # 模板后增加标签或标签移动时须核查新的布局，不凭旧格位宣布字段相同。
    for point, cell in actual.items():
        label = re.split(r"[：:]", text_key("".join(cell["parts"])), maxsplit=1)[0]
        if point not in expected and label in LABELS:
            two["fields"].append(field([label], f"{two['location']} 行{point[0]}列{point[1]}"))


def pdf_manifest(path, span, source):
    """按合同附件物理页读取正文标题及实际 HTML 单元格。"""
    text = path.read_text(encoding="utf-8")
    low, high = span
    chunks = re.split(r"<!-- PDF 物理页 (\d+) -->\s*\n", text)
    items = []
    for index in range(1, len(chunks), 2):
        page, body = int(chunks[index]), chunks[index+1]
        if not low <= page <= high:
            continue
        for part in re.split(r"(<table>.*?</table>)", body, flags=re.S):
            if not part.startswith("<table>"):
                for line in part.splitlines():
                    if is_title(line):
                        item = attachment(line, page, f"PDF 第{page}页正文标题")
                        if not items or items[-1]["key"] != item["key"]:
                            items.append(item)
                continue
            if not items:
                raise ValueError("PDF 附件表格缺少标题")
            rows = []
            for r, row in enumerate(re.findall(r"<tr>(.*?)</tr>", part, re.S), 1):
                column = 1
                cells = []
                for attrs, content in re.findall(r"<td([^>]*)>(.*?)</td>", row, re.S):
                    span_match = re.search(r'colspan="(\d+)"', attrs)
                    colspan = int(span_match[1]) if span_match else 1
                    cells.append({"row": r, "column": column, "column_span": colspan,
                                  "vertical_merge": None,
                                  "parts": [unescape(re.sub(r"</?u>", "", value)) for value in re.split(r"<br\s*/?>", content)]})
                    column += colspan
                rows.append(cells)
            owner = items[-1]
            owner["tables"].append({"key": "表"+str(len(owner["tables"])+1), "location": f"PDF 第{page}页",
                                    "complete": True, "rows": rows, "fields": []})
    return {"scope": {"source": str(source), "start": low, "end": high, "complete": True},
            "attachments": items}


def prepare(job):
    """构建合同模板范围内的附件，只有已核定表头进入字段比较。"""
    project = ROOT / ("合同以及招标-" + JOBS[job][0])
    previous = project / "AgentScope完整比对"
    current = project / "AgentScope附件规则更新"
    current.mkdir(exist_ok=True)
    signed, = project.glob("合同-*.docx")
    contract = word_manifest(previous/"合同提取/extraction.json", WORD_RANGES[job]["附件"], signed)
    if job == "tongzhou":
        original, = project.glob("*.doc")
        template = word_manifest(previous/"招标提取/extraction.json", DOC_RANGES["附件"], original)
    else:
        original, = project.glob("*.pdf")
        template = pdf_manifest(previous/"招标提取/template.md", PDF_RANGES[job]["附件"], original)
    low, high = template["scope"]["start"], template["scope"]["end"]
    left = {item["key"]: item for item in template["attachments"] if low <= item["position"] <= high}
    for item in contract["attachments"]:
        low, high = contract["scope"]["start"], contract["scope"]["end"]
        if not low <= item["position"] <= high:
            continue
        for table in item["tables"]:
            if item["key"] not in left:
                continue
            matching = next((t for t in left[item["key"]]["tables"] if t["key"] == table["key"]), None)
            if matching is None:
                continue
            first = matching["rows"][0]
            columnar = any(text_key("".join(c["parts"])) in {"序号", "职务", "单位工程名称"} for c in first)
            if columnar:
                matching["fields"], table["fields"] = column_fields(matching), column_fields(table)
                if not matching["fields"] or not table["fields"]:
                    matching["complete"] = table["complete"] = False
            else:
                form_fields(matching, table)
    for side in (template, contract):
        for item in side["attachments"]:
            for table in item["tables"]:
                table.pop("rows")
    payload = {"template": template, "contract": contract,
               "counting_note": "仅统计合同模板范围的其他附件。原归属附件一的协议书已单列比较，双方各一次，不在本表重复计数。"}
    (current/"附件输入.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return current


def report(folder):
    """交付附件份数差异和字段名结果，表格内容留在原件。"""
    data = read_json(folder/"附件比对.json")
    payload = read_json(folder/"附件输入.json")
    counts = data["counts"]
    content = ["# 合同附件清单与表格字段比对", "", payload["counting_note"], "",
               f"模板其他附件 {counts['template']} 份，合同其他附件 {counts['contract']} 份，净变化 {counts['delta']:+d} 份。",
               f"双方对应 {len(data['matched'])} 份，多出 {len(data['added'])} 份，缺少 {len(data['missing'])} 份。", "",
               "## 合同多出的附件", ""]
    for section, key in (("合同多出的附件", "added"), ("合同缺少的附件", "missing")):
        if key == "missing":
            content.extend(("", "## "+section, ""))
        content.extend(f"- {a['title']}，原位置 {a['position']}。"
                       + ("仅列标题，正文未附。" if a.get("body_status") == "仅列标题，正文未附" else "")
                       for a in data[key])
        if not data[key]:
            content.append("无。")
    content.extend(("", "## 已对应的附件及表格字段", ""))
    for item in data["matched"]:
        content.extend((f"- 模板「{item['template_title']}」（{item['template_position']}）对应合同"
                        f"「{item['contract_title']}」（{item['contract_position']}）。",))
        for table in item["tables"]:
            content.append(f"  - {table['key']} 字段名{'一致' if table['status']=='unchanged' else '有变化'}。"
                           f"模板 {len(table['template_fields'])} 类字段，合同 {len(table['contract_fields'])} 类字段。")
            for label, key in (("合同缺少字段", "removed_fields"), ("合同多出字段", "added_fields")):
                content.extend(f"  - {label}「{value['name']}」，数量{value['count']}。"
                               for value in table[key])
    content.extend(("", f"范围外资料已排除，招标侧 {len(data['out_of_scope']['template'])} 个标题，"
                    f"合同侧 {len(data['out_of_scope']['contract'])} 个标题。", "", f"字段待核事项 {len(data['pending'])} 项。完整字段与位置见 [附件比对.json](附件比对.json)。",
                    "", "同格段落和折行合并后比较字段名。附件审查采用清单与表格字段口径，填写值跳过。"
                    "协议书及通用、专用条款继续采用原固定内容规则，其他待核项仍保留原件位置。"))
    (folder/"附件审查摘要.md").write_text("\n".join(content)+"\n", encoding="utf-8")
    return data
