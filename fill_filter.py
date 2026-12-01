"""交付前保守过滤填写值候选；只核对候选局部，不配对整份合同。"""

import argparse
from copy import deepcopy
from difflib import SequenceMatcher
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from review_contract import validate_report


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def norm(value):
    return re.sub(r"\s+", "", value)


class MarkedText(HTMLParser):
    """只解释提取器的u标记；表格、图片和未知标签禁止自动排除。"""
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.text, self.mask, self.depth, self.unsupported = [], [], 0, False
        self.feed(markup)
        self.close()
        if self.depth:
            self.unsupported = True

    def handle_starttag(self, tag, attrs):
        if tag == "u":
            self.depth += 1
        else:
            self.unsupported = True

    def handle_endtag(self, tag):
        if tag == "u" and self.depth:
            self.depth -= 1
        else:
            self.unsupported = True

    def handle_data(self, value):
        for char in value:
            if not char.isspace():
                self.text.append(char)
                self.mask.append(self.depth > 0)


def unit(markup, location):
    parsed = MarkedText(markup)
    return {"text": "".join(parsed.text), "mask": parsed.mask,
            "unsupported": parsed.unsupported, "location": location, "markup": markup}


def load_units(path):
    """PDF按物理页和非空原行建索引；Word按原段落编号及underline区间建索引。"""
    if path.suffix.lower() == ".md":
        content = path.read_text(encoding="utf-8-sig")
        pages = re.findall(r"<!-- PDF 物理页 (\d+) -->\s*([\s\S]*?)(?=<!-- PDF 物理页|\Z)", content)
        if not pages:
            return []
        rows = []
        meta_path = path.with_name("extraction.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig")) if meta_path.exists() else {}
        uncertain = {p.get("page") for p in meta.get("pages", []) if p.get("source") == "vector_outlines" or
                     any(mark.get("requires_review") for mark in p.get("underlines", []))}
        for page, body in pages:
            for line_no, line in enumerate(body.splitlines(), 1):
                if line.strip():
                    entry = unit(line, {"page": int(page), "line": line_no})
                    entry["unsupported"] |= int(page) in uncertain
                    rows.append(entry)
        return rows
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    rows = []
    for p in data.get("paragraphs", []):
        text = p["text"]
        mask = [False] * len(text)
        doubtful = False
        for mark in p.get("underlines", []):
            # 不确定的恢复或超出原文区间不应被提升为确定排除证据。
            start, end = mark.get("start"), mark.get("end")
            if mark.get("requires_review") or not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end <= len(text):
                doubtful = True
                continue
            mask[start:end] = [True] * (end-start)
        chars = [(c, m) for c, m in zip(text, mask) if not c.isspace()]
        # 表格段落仅用于定位，不自动过滤；合并格和层级需另行核实。
        rows.append({"text": "".join(c for c, _ in chars), "mask": [m for _, m in chars],
                     "unsupported": doubtful or bool(p.get("location")),
                     "location": {"paragraph": p.get("paragraph")}, "markup": text})
    return rows


def locate(record, rows):
    """限定物理页或整数段落，并要求引文覆盖完整原行且只出现一次。"""
    position = source_position(record.get("template_location", {}))
    if position is None:
        return None
    key, number = position
    quote = norm(record.get("template_quote", ""))
    if type(number) is not int or not quote:
        return None
    candidates = [r for r in rows if r["location"].get(key) == number]
    hits = []
    for i in range(len(candidates)):
        text, mask, selected = "", [], []
        for row in candidates[i:]:
            text += row["text"]
            mask += row["mask"]
            selected.append(row)
            if text == quote:
                if not any(r["unsupported"] for r in selected):
                    hits.append({"text": text, "mask": mask, "rows": selected})
                break
            if not quote.startswith(text):
                break
    return hits[0] if len(hits) == 1 else None


def source_position(location):
    """兼容明确的单页/单段写法；范围、多个页码或夹杂其他数字的说明不猜测。"""
    for key in ("page", "paragraph"):
        if type(location.get(key)) is int and location[key] > 0:
            return key, location[key]
    for key, field, pattern in (("page", "pdf_pages", r"(?:p\.|第)?\s*(\d+)\s*页?"),
                                ("paragraph", "paragraphs", r"第?\s*(\d+)\s*段?")):
        value = location.get(field)
        match = re.fullmatch(pattern, value.strip()) if isinstance(value, str) else None
        if match and int(match[1]) > 0:
            return key, int(match[1])
    return None


def contract_text(path, evidence_root=None, skill=None):
    """从合同原件核对引文确实存在；不使用合同下划线决定排除边界。"""
    if path.suffix.lower() == ".docx":
        with ZipFile(path) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        return [value for p in root.findall(".//w:p", ns)
                if (value := norm("".join(t.text or "" for t in p.findall(".//w:t", ns))))]
    if path.suffix.lower() == ".pdf":
        import pymupdf
        with pymupdf.open(path) as document:
            return [norm(line) for page in document for line in page.get_text().splitlines() if line.strip()]
    if path.suffix.lower() == ".doc" and evidence_root is not None:
        from word_source import doc_contract_lines
        return [norm(line) for line in doc_contract_lines(path, evidence_root, skill)]
    return []


def quote_exists(quote, lines):
    target = norm(quote)
    if not target:
        return False
    hits = 0
    for start in range(len(lines)):
        value = ""
        for line in lines[start:]:
            value += line
            if value == target:
                hits += 1
                break
            if not target.startswith(value):
                break
    return hits == 1


def whole_field_placeholder(source, target):
    """按用户口径识别整值无或/；保留字段标签与句末锚点，拒绝串接多个字段。"""
    match = re.fullmatch(r"(?P<field>[^:：。；;]{1,80})(?P<colon>[:：])(?P<value>无|/)(?P<tail>[。；;]?)", source)
    if not match or not re.search(r"[A-Za-z\u3400-\u9fff]", match["field"]):
        return None
    prefix, tail = match["field"] + match["colon"], match["tail"]
    if not target.startswith(prefix) or (tail and not target.endswith(tail)):
        return None
    # 值中再出现字段分隔符时无法确认边界，不扩大到下一字段；混合修改保留给Agent核对。
    value = target[len(prefix):len(target)-len(tail) if tail else len(target)]
    if ":" in value or "：" in value or len(target) < len(prefix) + len(tail):
        return None
    return {"field": match["field"], "placeholder": match["value"], "fixed_suffix": tail,
            "template_value_range": [match.start("value"), match.end("value")]}


def decision(record, rows, signed_lines, blanks):
    """变化全部位于确定填写区才排除；插入边界和混合变化保持原记录。"""
    found = locate(record, rows)
    if not found:
        return "keep_unlocated_or_ambiguous", None
    target = norm(record.get("contract_quote", ""))
    if not quote_exists(target, signed_lines):
        return "keep_contract_quote_unverified", None
    source, mask = found["text"], found["mask"]
    changes = [op for op in SequenceMatcher(None, source, target, autojunk=False).get_opcodes() if op[0] != "equal"]
    if not changes:
        return "keep_no_text_change", None
    all_inside = True
    for _, start, end, _, _ in changes:
        if start == end:
            # 插入恰好位于填写边界时无法确定归属，不能靠猜测过滤固定新增词。
            inside = 0 < start < len(mask) and mask[start-1] and mask[start]
        else:
            inside = all(mask[start:end])
        all_inside &= inside
    proof = {"template_location": record["template_location"],
             "range_basis": "去除排版空白后的双方候选引文，Unicode字符零起点左闭右开；原行另行保留",
             "source_rows": [{"location": r["location"], "markup": r["markup"]} for r in found["rows"]],
             "changes": [{"operation": tag, "template_range": [a, b], "contract_range": [c, d]}
                         for tag, a, b, c, d in changes]}
    if all_inside:
        return "exclude_template_underlined_value", proof
    # 原文必须是唯一定位且可读的单行/段完整字段，不能因全卷其他位置有“无”或“/”而排除。
    placeholder = whole_field_placeholder(source, target) if len(found["rows"]) == 1 else None
    if placeholder and not placeholder["fixed_suffix"]:
        # “无”可能恰好断行，下一行继续“异议”等正文；没有句末锚点时仅接受文末或明确下一字段。
        row_index = rows.index(found["rows"][0])
        following = rows[row_index+1] if row_index+1 < len(rows) else None
        if following and not re.match(r"[^:：。；;]{1,80}[:：]", following["text"]):
            placeholder = None
    if placeholder:
        proof["semantic_placeholder"] = placeholder
        return "exclude_whole_field_placeholder", proof
    # 普通空值及自动规则未覆盖的占位仍采用调用方独立配置，不把模型自述当作确认依据。
    for field in blanks:
        location_key = "page" if "page" in field else "paragraph"
        if source_position(record["template_location"]) != (location_key, field.get(location_key)):
            continue
        prefix = norm(field["field"]) + "："
        if len(found["rows"]) == 1 and source == prefix + field["placeholder"] and target.startswith(prefix):
            value = target[len(prefix):]
            if value and "：" not in value and ":" not in value:
                proof["confirmed_blank_field"] = field
                return "exclude_confirmed_blank_value", proof
    return "keep_fixed_or_mixed_change", proof


def filter_report(report, evidence, contract, blanks=(), evidence_root=None, skill=None):
    """保留全部原始记录与决策，P仅在同一页/段落及双方引文完全一致时联动排除。"""
    validate_report(report)
    result = deepcopy(report)
    rows = load_units(evidence) if evidence else []
    signed = contract_text(contract, evidence_root, skill) if evidence else []
    audit, removed, exclusions, used_ids = [], [], [], set()
    existing = {x.get("id") for name in ("differences", "pending", "exclusions") for x in report[name]}
    for item in report["differences"]:
        # 模型可能把值改为/标成条款删除；依据双方完整原文及固定锚点判断，不能由kind决定绕过过滤。
        reason, proof = decision(item, rows, signed, blanks) if item["kind"] in {"fixed_change", "clause_added", "clause_deleted"} else ("keep_non_text_change", None)
        audit.append({"id": item["id"], "reason": reason, "proof": proof, "original_record": item})
        if reason.startswith("exclude_"):
            removed.append(item)
            ident = "AUTO-FILL-" + item["id"]
            while ident in existing:
                ident += "-1"
            existing.add(ident)
            exclusions.append({**deepcopy(item), "id": ident, "original_difference_id": item["id"],
                               "original_description": item["description"],
                               "description": "程序核对后排除：变化完全位于已确认的模板填写范围。",
                               "filter_reason": reason, "filter_evidence": proof})
            used_ids.add(item["id"])
    result["differences"] = [d for d in report["differences"] if d["id"] not in used_ids]
    kept_pending = []
    for item in report["pending"]:
        match = next((d for d in removed if source_position(item.get("template_location", {})) is not None and
                      source_position(item.get("template_location", {})) == source_position(d["template_location"]) and
                      norm(item.get("template_quote", "")) == norm(d["template_quote"]) and
                      norm(item.get("contract_quote", "")) == norm(d["contract_quote"])), None)
        if match:
            audit.append({"id": item["id"], "reason": "exclude_pending_same_evidence", "difference_id": match["id"], "original_record": item})
        else:
            kept_pending.append(item)
    result["pending"] = kept_pending
    if "summary" in result:
        result["model_summary_before_filter"] = result.pop("summary")
    result["exclusions"].extend(exclusions)
    result["excluded_count"] = len(result["exclusions"])
    if "difference_count" in result:
        result["difference_count"] = len(result["differences"])
    if "pending_count" in result:
        result["pending_count"] = len(result["pending"])
    result["difference_summary"] = {"total": len(result["differences"]), "by_component": {
        name: sum(d["component"] == name for d in result["differences"]) for name in ("协议书", "通用条款", "专用条款", "附件")}}
    result["post_filter"] = {"filtered_differences": len(removed), "filtered_pending": len(report["pending"])-len(kept_pending),
                             "filtered_semantic_placeholders": sum(a["reason"] == "exclude_whole_field_placeholder" for a in audit),
                             "evidence_status": "available" if evidence else "unavailable_no_automatic_exclusion",
                             "note": "仅过滤确定填写变化；不证明模型报告及其他解释全部正确。原始说明和汇总以draft为准。"}
    validate_report(result)
    return result, audit


def discover_evidence(out, template, diagnostics=None, skill=None):
    """按原件、范围与内容去重；不同证据组保持歧义，不按目录名擅选。"""
    if not template.is_file():
        return None
    source_hash = digest(template)
    choices = {}
    for meta in out.rglob("extraction.json"):
        data = json.loads(meta.read_text(encoding="utf-8-sig"))
        if data.get("source_sha256") != source_hash:
            continue
        if template.suffix.lower() == ".doc":
            from word_source import verify_conversion
            # 声称DOC来源却缺少原件转换链的产物不自动采信。
            if not data.get("conversion"):
                continue
            verify_conversion(template, meta, skill)
        # 摘要相同不代表证据相同；页范围、标记/待核结构和MD内容必须同时一致。
        payload = {key:data.get(key) for key in ("pages", "paragraphs", "tables", "pending", "status", "page_count", "underline_counts", "watermark_patterns")}
        structural_hash = sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True).encode("utf-8")).hexdigest()
        md = meta.with_name("template.md")
        if md.is_file() and data.get("markdown_sha256") == digest(md):
            choices.setdefault((source_hash, structural_hash, digest(md)), []).append(md)
        elif not md.exists() and "paragraphs" in data:
            choices.setdefault((source_hash, structural_hash, None), []).append(meta)
    if diagnostics is not None:
        diagnostics.update(evidence_groups=len(choices), evidence_copies=sum(map(len, choices.values())),
                           evidence_discovery="selected" if len(choices) == 1 else "conflicting" if choices else "unavailable")
    return min(next(iter(choices.values())), key=lambda p:(len(p.parts),str(p))) if len(choices) == 1 else None


def finalize(out, contract, evidence=None, blank_path=None, skill=None):
    """先保存原报告快照，再原子替换最终报告；不覆盖既有审计快照。"""
    report_path = out / "comparison.json"
    draft_path = out / "comparison.draft.json"
    if draft_path.exists() or (out / "filter_decisions.json").exists():
        raise FileExistsError("过滤输出已存在")
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    blanks = json.loads(blank_path.read_text(encoding="utf-8-sig")) if blank_path else []
    if not isinstance(blanks, list) or any(not isinstance(x, dict) or not isinstance(x.get("field"), str) or
                                         x.get("placeholder") not in ("", "/") or not x.get("evidence") or
                                         not (type(x.get("page")) is int or type(x.get("paragraph")) is int) for x in blanks):
        raise ValueError("已确认空栏配置无效")
    final, audit = filter_report(report, evidence, contract, blanks, evidence_root=out, skill=skill)
    with draft_path.open("xb") as stream:
        stream.write(report_path.read_bytes())
    ledger = {"report_sha256": digest(draft_path), "contract_sha256": digest(contract),
              "evidence_sha256": digest(evidence) if evidence else None,
              "evidence_path": str(evidence.resolve()) if evidence else None,
              "confirmed_blank_fields_sha256": digest(blank_path) if blank_path else None,
              "decisions": audit, **final["post_filter"]}
    with (out/"filter_decisions.json").open("x", encoding="utf-8") as stream:
        json.dump(ledger, stream, ensure_ascii=False, indent=2)
    temporary = out / "comparison.filtered.tmp"
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(final, stream, ensure_ascii=False, indent=2)
    os.replace(temporary, report_path)
    return final["post_filter"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--template-evidence", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--confirmed-blank-fields", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    trace, started = uuid4().hex[:12], monotonic()
    print(f"[步骤 1/2] 收到报告过滤请求 | level=INFO event=fill_filter.received trace={trace}", flush=True)
    try:
        if args.out.exists():
            raise FileExistsError()
        args.out.mkdir(parents=True)
        (args.out/"comparison.json").write_bytes(args.report.read_bytes())
        stats = finalize(args.out, args.contract, args.template_evidence, args.confirmed_blank_fields)
        print(f"[步骤 2/2 成功] 过滤完成，原报告与依据已保留 | level=INFO event=fill_filter.completed trace={trace} elapsed_ms={int((monotonic()-started)*1000)} filtered={stats['filtered_differences']} semantic_placeholders={stats['filtered_semantic_placeholders']}", flush=True)
        return 0
    except Exception as error:
        import traceback
        stack = "/".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in traceback.extract_tb(error.__traceback__))
        print(f"[过滤失败] 未交付过滤结果，请检查证据格式、字段配置与输出路径；已生成文件保留 | level=ERROR event=fill_filter.failed trace={trace} error_type={type(error).__name__} safe_stack={stack}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
