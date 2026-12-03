"""交付前保守过滤填写值候选；只核对候选局部，不配对整份合同。"""

import argparse
from copy import deepcopy
from difflib import SequenceMatcher
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic
from uuid import uuid4

from review_contract import validate_report


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def norm(value):
    return ''.join(fold_char(c) for c in value if not c.isspace())


def fold_char(char):
    """只折叠单字符全角ASCII，保留单位等兼容字符，字符掩码长度不改变。"""
    return chr(ord(char)-0xFEE0) if 0xFF01 <= ord(char) <= 0xFF5E else char


class MarkedText(HTMLParser):
    """只解释提取器的u标记；表格、图片和未知标签禁止自动排除。"""
    def __init__(self, markup, *, display_quote=False):
        super().__init__(convert_charrefs=True)
        self.text, self.mask, self.depth, self.unsupported = [], [], 0, False
        self.raw = [] if display_quote else None
        self.feed(markup)
        self.close()
        if self.depth and not display_quote:
            self.unsupported = True

    def handle_starttag(self, tag, attrs):
        if tag == "u":
            self.depth += 1
        else:
            self.unsupported = True

    def handle_endtag(self, tag):
        if tag == "u" and self.depth:
            self.depth -= 1
        elif tag != "u" or self.raw is None:
            self.unsupported = True

    def handle_data(self, value):
        if self.raw is not None:
            self.raw.append(value)
        for char in value:
            if not char.isspace():
                self.text.append(fold_char(char))
                self.mask.append(self.depth > 0)


def unit(markup, location):
    parsed = MarkedText(markup)
    return {"text": "".join(parsed.text), "mask": parsed.mask,
            "unsupported": parsed.unsupported, "location": location, "markup": markup}


def block_references(location, known_blocks):
    """读取同侧索引中的连续块，支持显式列表或单块/起止块。"""
    if not isinstance(location, dict):
        return ()
    ids = location.get('block_ids')
    if ids is None:
        reference = location.get('block')
        match = re.fullmatch(r'(B\d{6})(?:[-–—](B\d{6}))?', reference) if isinstance(reference, str) else None
        if not match:
            return ()
        start = int(match[1][1:])
        end = int((match[2] or match[1])[1:])
        if not 0 <= end - start < len(known_blocks):
            return ()
        ids = [f'B{i:06}' for i in range(start, end + 1)]
    if (not isinstance(ids, list) or not ids or not all(isinstance(b, str) and b in known_blocks
                                                       and re.fullmatch(r'B\d{6}', b) for b in ids)
            or any(int(b[1:]) != int(a[1:]) + 1 for a, b in zip(ids, ids[1:]))):
        return ()
    return tuple(ids)


def has_block_reference(location):
    return isinstance(location, dict) and ('block_ids' in location or 'block' in location)


def quote_text(value):
    """报告引文可带u展示标记，但排除掩码始终只取原提取证据。"""
    # 报告截断时展示标签可能失配，文本仍须回查原件；原提取标记保持严格解析。
    parsed = MarkedText(value, display_quote=True)
    return None if parsed.unsupported else ''.join(parsed.text)


def mark_template_quote(quote, mask):
    """用原模板掩码生成成对标记，保留引文中的原字和空白。"""
    raw = ''.join(MarkedText(quote, display_quote=True).raw)
    parts, marked = [], False
    flags = iter(mask)
    for char in raw:
        if char in '\r\n' and marked:
            parts.append('</u>')
            marked = False
        if not char.isspace():
            flag = next(flags)
            if flag != marked:
                parts.append('<u>' if flag else '</u>')
                marked = flag
        parts.append(escape(char, quote=False))
    if marked:
        parts.append('</u>')
    return ''.join(parts)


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
        anchors = meta.get('scope_blocks', [])
        mapped = len(anchors) == len(pages) and all(a.get('page') == int(p) for a, (p, _) in zip(anchors, pages))
        for i, (page, body) in enumerate(pages):
            for line_no, line in enumerate(body.splitlines(), 1):
                if line.strip():
                    location = {"page": int(page), "line": line_no}
                    if mapped:
                        anchor = anchors[i]
                        location.update(block=anchor['id'], node=anchor.get('node'),
                                        next_unverified=bool(anchor.get('next_unverified')))
                    entry = unit(line, location)
                    entry["unsupported"] |= int(page) in uncertain
                    rows.append(entry)
        return rows
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    rows = []
    anchors = {b['paragraph']: b for b in data.get('scope_blocks', []) if 'paragraph' in b}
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
        chars = [(fold_char(c), m) for c, m in zip(text, mask) if not c.isspace()]
        # 表格段落仅用于定位，不自动过滤；合并格和层级需另行核实。
        location = {"paragraph": p.get("paragraph")}
        anchor = anchors.get(p.get('paragraph'))
        if anchor:
            location.update(block=anchor['id'], node=anchor.get('node'),
                            next_unverified=bool(anchor.get('next_unverified')))
        rows.append({"text": "".join(c for c, _ in chars), "mask": [m for _, m in chars],
                     "unsupported": doubtful or bool(p.get("location")),
                     "location": location, "markup": text})
    return rows


def continuous_rows(rows):
    """有来源块的片段只能跨同一节点中连续保留的正文。"""
    anchors = [(r['location']['block'], r['location'].get('node'))
               for r in rows if 'block' in r['location']]
    return all(a_node == b_node and int(b[1:]) - int(a[1:]) in (0, 1)
               for (a, a_node), (b, b_node) in zip(anchors, anchors[1:]))


def locate(record, rows, *, allow_short=False):
    """限定物理页或段落精确唯一定位，允许带锚点的长片段，拒绝短值猜测。"""
    location = record.get("template_location", {})
    position = source_position(location)
    quote = quote_text(record.get("template_quote", ""))
    if not quote:
        return None
    known = {r['location']['block']: r['location'] for r in rows if 'block' in r['location']}
    anchors = block_references(location, known)
    if known and has_block_reference(location):
        if not anchors or (position and known[anchors[0]].get(position[0]) != position[1]):
            return None
        first = known[anchors[0]]
        if any(known[b].get('node') != first.get('node') for b in anchors):
            return None
        positions = {source_position(known[b]) for b in anchors}
        candidates = [r for r in rows if source_position(r['location']) in positions
                      and r['location'].get('node') == first.get('node')]
    elif position:
        key, number = position
        candidates = [r for r in rows if r['location'].get(key) == number]
    else:
        return None
    joined=''.join(r['text'] for r in candidates);mask=[m for r in candidates for m in r['mask']]
    offsets=[];cursor=0
    for r in candidates:offsets.append((cursor,cursor+len(r['text']),r));cursor+=len(r['text'])
    hits=[];start=0
    while (start:=joined.find(quote,start))>=0:
        end=start+len(quote)
        selected=[r for a,b,r in offsets if a<end and b>start]
        complete=''.join(r['text'] for r in selected)==quote
        # 短值通常不能独立定位；纯宽度复核可在位置内唯一命中后再核对原始字符。
        anchored=len(quote)>=6 and (bool(re.search(r'[:：]',quote)) or (len(quote)>=16 and len(re.findall(r'[\u3400-\u9fff]',quote))>=4))
        if (selected and (complete or anchored or allow_short) and not any(r['unsupported'] for r in selected)
                and continuous_rows(selected)
                and (not anchors or all(r['location'].get('block') in anchors for r in selected))):
            hits.append({'text':quote,'mask':mask[start:end],'rows':selected,'quote_offset':start,
                         'position_rows': offsets, 'position_text': joined, 'position_mask': mask})
        start+=1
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


def contract_anchor_rows(location, blocks):
    """对已核验的合同块号绑定原位置；没有块证据时沿用直接读合同的路径。"""
    if not blocks or not has_block_reference(location):
        return None
    anchors = block_references(location, blocks)
    if not anchors:
        return []
    selected = [blocks[b] for b in anchors]
    position = source_position(location)
    if position and selected[0].get(position[0]) != position[1]:
        return []
    return selected


def contract_text(path, evidence_root=None, skill=None):
    """从合同原件核对引文确实存在；不使用合同下划线决定排除边界。"""
    if path.suffix.lower() == ".docx":
        from word_source import reader
        return [norm(p["text"]) for p in reader(skill).read_word(path)["paragraphs"] if p["text"].strip()]
    if path.suffix.lower() == ".pdf":
        import pymupdf
        with pymupdf.open(path) as document:
            return [norm(line) for page in document for line in page.get_text().splitlines() if line.strip()]
    if path.suffix.lower() == ".doc" and evidence_root is not None:
        from word_source import doc_contract_lines
        return [norm(line) for line in doc_contract_lines(path, evidence_root, skill)]
    return []


def quote_exists(quote, lines, *, allow_short=False):
    target = norm(quote)
    if not target:
        return False
    hits = 0
    anchored=allow_short or (len(target)>=6 and
                            (bool(re.search(r'[:：]',target)) or (len(target)>=16 and len(re.findall(r'[\u3400-\u9fff]',target))>=4)))
    for start in range(len(lines)):
        first=lines[start]
        if first==target:hits+=1
        elif anchored:hits+=first.count(target)
        value=first
        for line in lines[start+1:]:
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


def compare_changes(source, target):
    """计算规范化引文中的文字变化。"""
    return [op for op in SequenceMatcher(None, source, target, autojunk=False).get_opcodes() if op[0] != 'equal']


def changes_inside(changes, mask):
    """插入点两侧均须有模板下划线证据，避免吞掉栏外新增规则。"""
    return bool(changes) and all(
        all(mask[start:end]) if start != end else 0 < start < len(mask) and mask[start-1] and mask[start]
        for _, start, end, _, _ in changes
    )


def align_quote_continuations(found, target, changes):
    """补齐同一节点中逐字相符的紧邻续文。"""
    source = found['text']
    start = found['quote_offset']
    end = start + len(source)
    left = right = 0
    retained = []
    original = found['position_text']
    for tag, at, until, begin, stop in changes:
        extra = target[begin:stop]
        if tag == 'insert' and at == 0 and start >= len(extra) and original[start - len(extra):start] == extra:
            left = len(extra)
        elif tag == 'insert' and at == len(source) and original.startswith(extra, end):
            right = len(extra)
        else:
            retained.append((tag, at, until, begin, stop))
    if not (left or right):
        return None
    lower, upper = start - left, end + right
    selected = [row for a, b, row in found['position_rows'] if a < upper and b > lower]
    if any(row['unsupported'] for row in selected) or not continuous_rows(selected):
        return None
    # 续文字面一致时只移除对应的首尾插入操作，保留其余实际改动的匹配位置。
    shifted = [(tag, at + left, until + left, begin, stop) for tag, at, until, begin, stop in retained]
    return shifted, found['position_mask'][lower:upper], selected, (left, right)


def decision(record, rows, signed_lines, blanks, contract_blocks=None):
    """变化全部位于确定填写区才排除；插入边界和混合变化保持原记录。"""
    found = locate(record, rows)
    if not found:
        return "keep_unlocated_or_ambiguous", None
    target = quote_text(record.get("contract_quote", ""))
    if target is None:return "keep_contract_quote_unverified",None
    anchored = contract_anchor_rows(record['contract_location'], contract_blocks)
    if anchored is not None and not quote_exists(target, [quote_text(b['text']) or '' for b in anchored]):
        return "keep_contract_quote_unverified", None
    if not quote_exists(target, signed_lines):
        return "keep_contract_quote_unverified", None
    source, mask = found["text"], found["mask"]
    changes = compare_changes(source, target)
    if not changes:
        return "keep_no_text_change", {"template_quote_display": mark_template_quote(record['template_quote'], mask)}
    all_inside = changes_inside(changes, mask)
    aligned = align_quote_continuations(found, target, changes) if not all_inside and any(mask) else None
    source_rows = found['rows']
    continuation = None
    if aligned:
        expanded_changes, expanded_mask, expanded_rows, lengths = aligned
        if changes_inside(expanded_changes, expanded_mask):
            all_inside, changes, source_rows = True, expanded_changes, expanded_rows
            continuation = {'prefix_chars': lengths[0], 'suffix_chars': lengths[1]}
    proof = {"template_location": record["template_location"],
             "range_basis": "规范化模板核对文本与合同引文，Unicode字符零起点左闭右开；原行另行保留",
             "template_quote_display": mark_template_quote(record['template_quote'], mask),
             "source_rows": [{"location": r["location"], "markup": r["markup"]} for r in source_rows],
             "changes": [{"operation": tag, "template_range": [a, b], "contract_range": [c, d]}
                         for tag, a, b, c, d in changes]}
    if all_inside:
        if continuation:
            proof['verified_continuation'] = continuation
        return "exclude_template_underlined_value", proof
    # 原文必须是唯一定位且可读的单行/段完整字段，不能因全卷其他位置有“无”或“/”而排除。
    placeholder = whole_field_placeholder(source, target) if len(found["rows"]) == 1 else None
    if placeholder and not placeholder["fixed_suffix"]:
        # “无”可能恰好断行，下一行继续“异议”等正文；没有句末锚点时仅接受文末或明确下一字段。
        row_index = rows.index(found["rows"][0])
        following = rows[row_index+1] if row_index+1 < len(rows) else None
        if (found["rows"][0]['location'].get('next_unverified')
                or following and not re.match(r"[^:：。；;]{1,80}[:：]", following["text"])):
            placeholder = None
    if placeholder:
        proof["semantic_placeholder"] = placeholder
        return "exclude_whole_field_placeholder", proof
    # 普通空值及自动规则未覆盖的占位仍采用调用方独立配置，不把模型自述当作确认依据。
    for field in blanks:
        location_key = "page" if "page" in field else "paragraph"
        if source_position(record["template_location"]) != (location_key, field.get(location_key)):
            continue
        prefix = norm(field["field"] + "：")
        if len(found["rows"]) == 1 and source == prefix + field["placeholder"] and target.startswith(prefix):
            value = target[len(prefix):]
            if value and "：" not in value and ":" not in value:
                proof["confirmed_blank_field"] = field
                return "exclude_confirmed_blank_value", proof
    return "keep_fixed_or_mixed_change", proof


def filter_report(report, evidence, contract, blanks=(), evidence_root=None, skill=None, contract_blocks=None):
    """保留全部原始记录与决策，P仅在同一页/段落及双方引文完全一致时联动排除。"""
    validate_report(report)
    result = deepcopy(report)
    rows = load_units(evidence) if evidence else []
    signed = contract_text(contract, evidence_root, skill) if evidence else []
    audit, removed, exclusions, kept = [], [], [], []
    existing = {x.get("id") for name in ("differences", "pending", "exclusions") for x in report[name]}
    for item in report["differences"]:
        # 模型可能把值改为/标成条款删除；依据双方完整原文及固定锚点判断，不能由kind决定绕过过滤。
        reason, proof = (decision(item, rows, signed, blanks, contract_blocks)
                         if item["kind"] in {"fixed_change", "clause_added", "clause_deleted"} else ("keep_non_text_change", None))
        audit.append({"id": item["id"], "reason": reason, "proof": proof, "original_record": item})
        rendered = deepcopy(item)
        if proof and 'template_quote_display' in proof:
            rendered['template_quote'] = proof['template_quote_display']
        if reason.startswith("exclude_"):
            removed.append(item)
            ident = "AUTO-FILL-" + item["id"]
            while ident in existing:
                ident += "-1"
            existing.add(ident)
            exclusions.append({**rendered, "id": ident, "original_difference_id": item["id"],
                               "original_description": item["description"],
                               "description": "程序核对后排除：变化完全位于已确认的模板填写范围。",
                               "filter_reason": reason, "filter_evidence": proof})
        else:
            kept.append(rendered)
    result["differences"] = kept
    kept_pending = []
    for item in report["pending"]:
        match = next((d for d in removed if source_position(item.get("template_location", {})) is not None and
                      source_position(item.get("template_location", {})) == source_position(d["template_location"]) and
                      quote_text(item.get("template_quote", "")) is not None and
                      quote_text(item.get("template_quote", "")) == quote_text(d["template_quote"]) and
                      quote_text(item.get("contract_quote", "")) is not None and
                      quote_text(item.get("contract_quote", "")) == quote_text(d["contract_quote"])), None)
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
                             "filtered_after_continuation": sum(bool((a.get('proof') or {}).get('verified_continuation')) for a in audit),
                             "evidence_status": "available" if evidence else "unavailable_no_automatic_exclusion",
                             "note": "仅过滤确定填写变化；不证明模型报告及其他解释全部正确。原始说明和汇总以draft为准。"}
    validate_report(result)
    return result, audit


def merge_pdf_evidence(out, choices, source_hash):
    """只合并来源一致且重叠页完全一致的证据；缺页保留缺页，不补造正文。"""
    pages={};origins=[];base=None
    for path in sorted({p for group in choices.values() for p in group},key=str):
        if path.suffix.lower()!='.md':return None
        meta=json.loads(path.with_name('extraction.json').read_text(encoding='utf-8-sig'))
        if not isinstance(meta.get('pages'),list):return None
        if base is None:base=meta
        chunks=re.findall(r'<!-- PDF 物理页 (\d+) -->\s*([\s\S]*?)(?=<!-- PDF 物理页|\Z)',path.read_text(encoding='utf-8-sig'))
        bodies={}
        for number,body in chunks:bodies.setdefault(int(number),[]).append(body.rstrip())
        audits={p['page']:p for p in meta['pages']}
        if set(bodies)!=set(audits):return None
        for number,body in bodies.items():
            item={'audit':audits[number],'body':'\n'.join(body)}
            if number in pages and pages[number]!=item:return None
            pages[number]=item
        origins.append({'metadata_sha256':digest(path.with_name('extraction.json')),'markdown_sha256':digest(path)})
    if not pages:return None
    content='\n\n'.join(f'<!-- PDF 物理页 {n} -->\n{pages[n]["body"]}' for n in sorted(pages))+'\n'
    fingerprint=sha256(json.dumps(pages,ensure_ascii=False,sort_keys=True).encode('utf-8')).hexdigest()[:16]
    folder=out/'.filter_evidence'/fingerprint
    metadata={**base,'source_sha256':source_hash,'pages':[pages[n]['audit'] for n in sorted(pages)],
              'markdown_sha256':sha256(content.encode('utf-8')).hexdigest(),'merged_from':origins,
              'merge_note':'兼容页证据合并；不代表合同模板范围已经完整确认'}
    if folder.exists():
        if not (folder/'template.md').is_file() or digest(folder/'template.md')!=metadata['markdown_sha256']:raise ValueError('已存在的合并证据与当前来源不一致')
        stored=json.loads((folder/'extraction.json').read_text(encoding='utf-8-sig'))
        if stored.get('pages')!=metadata['pages'] or stored.get('source_sha256')!=source_hash:raise ValueError('合并证据元数据已被修改')
        return folder/'template.md'
    folder.mkdir(parents=True)
    (folder/'template.md').write_text(content,encoding='utf-8',newline='\n')
    (folder/'extraction.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding='utf-8')
    return folder/'template.md'


def discover_evidence(out, template, diagnostics=None, skill=None):
    """按原件、范围与内容去重；不同证据组保持歧义，不按目录名擅选。"""
    if not template.is_file():
        return None
    source_hash = digest(template)
    choices = {}
    for meta in out.rglob("extraction.json"):
        if '.filter_evidence' in meta.relative_to(out).parts:continue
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
    if len(choices)==1:return min(next(iter(choices.values())),key=lambda p:(len(p.parts),str(p)))
    merged=merge_pdf_evidence(out,choices,source_hash) if len(choices)>1 else None
    if merged and diagnostics is not None:diagnostics['evidence_discovery']='merged_compatible_pages'
    return merged


def finalize(out, contract, evidence=None, blank_path=None, skill=None, contract_blocks=None):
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
    final, audit = filter_report(report, evidence, contract, blanks, evidence_root=out, skill=skill,
                                 contract_blocks=contract_blocks)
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
        print(f"[步骤 2/2 成功] 过滤完成，原报告与依据已保留 | level=INFO event=fill_filter.completed trace={trace} elapsed_ms={int((monotonic()-started)*1000)} filtered={stats['filtered_differences']} semantic_placeholders={stats['filtered_semantic_placeholders']} continuation_filtered={stats['filtered_after_continuation']}", flush=True)
        return 0
    except Exception as error:
        import traceback
        stack = "/".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in traceback.extract_tb(error.__traceback__))
        print(f"[过滤失败] 未交付过滤结果，请检查证据格式、字段配置与输出路径；已生成文件保留 | level=ERROR event=fill_filter.failed trace={trace} error_type={type(error).__name__} safe_stack={stack}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
