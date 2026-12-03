"""整理独立阅读材料与MD导航；范围由Agent确认，不执行条款配对或语义比较。"""

import argparse
from collections import Counter
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import shutil
import sys
from time import monotonic
from uuid import uuid4

COMPONENTS = ('协议书', '通用条款', '专用条款', '附件')
STATES = ('正文已提取', '仅标题', '仅引用', '提取不完整')
ABSENCE_STATES = ('原件未附', '仅引用')


class MaterialValidationError(ValueError):
    """仅携带代码内固定中文诊断，允许安全输出，不包含文档或查询值。"""



def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def plain(value):
    from html import unescape
    return re.sub(r'\s+', '', unescape(re.sub(r'</?(?:u|table|tr|td|th|br|p|strong|em)(?:\s+[^<>]*)?/?>', '', value,flags=re.I)))


def blocks_from(extraction):
    """保留PDF物理页或Word段落锚点；整张表连续保存，不按短文本丢弃。"""
    meta = json.loads((extraction/'extraction.json').read_text(encoding='utf-8-sig'))
    blocks = []
    if 'pages' in meta:
        md = extraction/'template.md'
        if meta.get('markdown_sha256') != digest(md):
            raise MaterialValidationError('PDF提取MD摘要缺失或不一致，请重新提取')
        page = None
        table = []
        start = 0
        for line_no, line in enumerate(md.read_text(encoding='utf-8-sig').splitlines(), 1):
            marker = re.fullmatch(r'<!-- PDF 物理页 (\d+) -->', line.strip())
            if marker:
                if table:
                    raise MaterialValidationError('表格跨页结构未闭合')
                page = int(marker[1]); continue
            if not line.strip():
                continue
            if page is None:
                raise MaterialValidationError('正文缺少PDF物理页注解')
            if table or '<table' in line:
                if not table: start = line_no
                table.append(line)
                if '</table>' not in line: continue
                text, first = '\n'.join(table), start
                table = []
            else:
                text, first = line, line_no
            blocks.append({'text': text, 'page': page, 'input_lines': [first,line_no],
                           'kind': 'table' if '<table' in text else 'text'})
        if table: raise MaterialValidationError('表格标签未闭合')
    elif 'paragraphs' in meta:
        for p in meta['paragraphs']:
            if not p['text'].strip(): continue
            text = p['text']; cursor = 0; parts = []
            for mark in sorted(p.get('underlines',[]), key=lambda m:m['start']):
                a,b = mark['start'],mark['end']
                if not 0 <= cursor <= a < b <= len(text):
                    continue
                parts.extend((escape(text[cursor:a]), '<u>'+escape(text[a:b])+'</u>'));cursor=b
            parts.append(escape(text[cursor:]))
            location = p.get('location')
            blocks.append({'text': ''.join(parts), 'paragraph':p['paragraph'], 'cell':location,
                           'kind':'table_cell' if location else 'text', 'numbering':p.get('numbering')})
    else:
        raise MaterialValidationError('不是受支持的提取产物')
    for i,b in enumerate(blocks,1): b['id']=f'B{i:06}'
    return meta,blocks


def heading(text):
    """仅提供导航候选，不把标题猜测当作合同范围确认。"""
    value=plain(text)
    if len(value)>100: return None
    if re.match(r'^附件[一二三四五六七八九十百\d]+[：:、.．]',value): return '附件候选'
    if re.match(r'^(?:第[一二三四五六七八九十\d]+[章节部分节]|\d+(?:[.●•]\d+){0,4}[.、．]?)',value) or any(t in value for t in ('合同协议书','通用合同条款','专用合同条款','合同条款通用部分','合同条款专用部分')):
        return '标题候选'
    return None


def validate_scope(scope, blocks, meta):
    """验证明确声明的范围及物理页覆盖，不替Agent认定章节语义。"""
    if scope.get('confirmed') is not True: raise MaterialValidationError('合同范围尚未确认')
    positions={b['id']:i for i,b in enumerate(blocks)}
    used=set();covered=set();nodes=[]
    for node in scope.get('nodes',[]):
        ident=node.get('id','')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',ident) or ident in used: raise MaterialValidationError('目录节点编号无效或重复')
        used.add(ident)
        if node.get('component') not in COMPONENTS or node.get('status') not in STATES or not node.get('title'): raise MaterialValidationError('目录节点组成、状态或标题无效')
        if node.get('start') not in positions or node.get('end') not in positions: raise MaterialValidationError('目录节点起止锚点不存在')
        a,b=positions[node['start']],positions[node['end']]
        if a>b or covered.intersection(range(a,b+1)): raise MaterialValidationError('目录范围倒置或重叠，协议书不能重复计为附件')
        covered.update(range(a,b+1))
        selected=blocks[a:b+1]
        pages=sorted({x['page'] for x in selected if 'page' in x})
        if pages:
            expected=node.get('expected_pages')
            if not isinstance(expected,list) or not expected or any(type(n) is not int for n in expected): raise MaterialValidationError('PDF节点须声明已核实的物理页范围')
            if not set(pages).issubset(expected): raise MaterialValidationError('声明页范围未包含节点实际页')
            available={x['page'] for x in meta['pages']}
            missing=sorted(set(expected)-available)
            if missing and node['status']!='提取不完整': raise MaterialValidationError('声明完整的合同范围存在未提取物理页')
            if set(expected)&available != set(pages):raise MaterialValidationError('声明范围中已有页的正文未纳入目录节点')
            if node['status']!='提取不完整' and set(expected)!=set(range(min(expected),max(expected)+1)):raise MaterialValidationError('单节点完整页范围不连续，应拆分节点或注明缺口')
        else: missing=[]
        nodes.append({**node,'level':node.get('level',1),'original_number':node.get('original_number',''),
                      'block_ids':[x['id'] for x in selected],'missing_pages':missing})
    absent=scope.get('unavailable',[])
    if not isinstance(absent,list) or any(
        x.get('component') not in COMPONENTS or x.get('status') not in (*ABSENCE_STATES, '未确认')
        or not isinstance(x.get('reason'), str) or not x['reason'].strip() for x in absent
    ): raise MaterialValidationError('未附组成须有明确状态与依据')
    node_components = {n['component'] for n in nodes}
    absent_components = {n['component'] for n in absent}
    if node_components & absent_components or len(absent_components) != len(absent):
        raise MaterialValidationError('同一组成的范围和缺口声明重复或冲突')
    if node_components | absent_components != set(COMPONENTS): raise MaterialValidationError('四个合同组成必须分别声明范围或缺口')
    return nodes,absent


def normalize_scope(scope, blocks, meta):
    """拆开同组成父子覆盖并保持正文并集；不明确的跨组成归属留给模型。"""
    from copy import deepcopy
    result = deepcopy(scope)
    positions = {b['id']: i for i, b in enumerate(blocks)}
    nodes = result.get('nodes', [])
    audit = []
    intervals = []
    for node in nodes:
        a, b = positions[node['start']], positions[node['end']]
        if a > b:
            raise MaterialValidationError('目录起止倒置，降级到全文阅读')
        intervals.append((a, b, node))
    for i, (a, b, node) in enumerate(intervals):
        for c, d, other in intervals[:i]:
            if max(a, c) <= min(b, d) and node['component'] != other['component']:
                raise MaterialValidationError('跨组成范围冲突，降级到全文阅读')
    # 范围较小的节点拥有自己的正文，父标题信息仍保存于原范围快照。
    owners = {}
    for a, b, node in sorted(intervals, key=lambda x: x[1] - x[0], reverse=True):
        for i in range(a, b + 1):
            owners[i] = node
    normalized = []
    for a, b, node in intervals:
        owned = [i for i in range(a, b + 1) if owners[i] is node]
        groups = []
        for i in owned:
            if not groups or groups[-1][-1] + 1 != i:
                groups.append([])
            groups[-1].append(i)
        if len(owned) != b - a + 1:
            audit.append({'action': 'split_overlap', 'node': node['id']})
        for number, group in enumerate(groups, 1):
            item = deepcopy(node)
            if len(groups) > 1:
                item['id'] = node['id'][:50] + '-part' + str(number)
                item['parent_id'] = node['id']
            item.update(start=blocks[group[0]]['id'], end=blocks[group[-1]]['id'])
            actual = sorted({blocks[i]['page'] for i in group if 'page' in blocks[i]})
            if actual and len(owned) != b - a + 1:
                # 父节点原有缺页仍需显式留痕，不把拆分当成缺页已补齐。
                missing = set(node.get('expected_pages', [])) - {p['page'] for p in meta['pages']}
                item['expected_pages'] = sorted(set(actual) | missing)
            if actual:
                expected = item.get('expected_pages', actual)
                item['expected_pages'] = expected
                if set(expected) != set(actual) or set(actual) != set(range(min(actual), max(actual) + 1)):
                    item['status'] = '提取不完整'
                    audit.append({'action': 'retain_page_gap', 'node': item['id']})
            normalized.append(item)
    if set(owners) != {i for n in normalized for i in range(positions[n['start']], positions[n['end']] + 1)}:
        raise MaterialValidationError('整理前后正文覆盖不一致')
    result['nodes'] = normalized
    result.setdefault('unavailable', [])
    declared = {n['component'] for n in normalized} | {n['component'] for n in result['unavailable']}
    for component in COMPONENTS:
        if component not in declared:
            result['unavailable'].append({'component': component, 'status': '未确认', 'reason': '范围尚未登记，需模型核对'})
            audit.append({'action': 'undeclared_component', 'component': component})
    return result, audit


def independent_absences(scope, blocks):
    """目录降级时只保留同份材料上明确核实、且与节点无冲突的未附声明。"""
    if not isinstance(scope, dict) or scope.get('confirmed') is not True:
        return []
    nodes, declarations = scope.get('nodes'), scope.get('unavailable')
    if not isinstance(nodes, list) or not nodes or not isinstance(declarations, list):
        return []
    # 起止锚点须能在当前提取中定位，无法定位的声明交回 Agent 核对。
    anchor_ids = {b['id'] for b in blocks}
    if any(not isinstance(n, dict) or n.get('component') not in COMPONENTS
           or any(not isinstance(n.get(k), str) or n[k] not in anchor_ids for k in ('start', 'end'))
           for n in nodes):
        return []
    if any(not isinstance(d, dict) or d.get('component') not in COMPONENTS for d in declarations):
        return []
    node_components = {n['component'] for n in nodes}
    retained = []
    for component in COMPONENTS:
        entries = [d for d in declarations if d['component'] == component]
        # 有正文节点或多份声明时，由 Agent 重新核实，避免误跳过整个组成。
        if component in node_components or len(entries) != 1:
            continue
        entry = entries[0]
        reason = entry.get('reason')
        if entry.get('status') in ABSENCE_STATES and isinstance(reason, str) and reason.strip():
            retained.append({'component': component, 'status': entry['status'], 'reason': reason})
    return retained


def recover_scope(scope, blocks, meta):
    """验证并保留可独立定位的节点，受影响组成仍保留范围缺口。"""
    absent = independent_absences(scope, blocks)
    missing = {row['component'] for row in absent}
    all_components = set(COMPONENTS)
    if not isinstance(scope, dict) or scope.get('confirmed') is not True:
        return [], absent, sorted(all_components - missing)
    nodes = scope.get('nodes')
    declarations = scope.get('unavailable', [])
    if (not isinstance(nodes, list) or not isinstance(declarations, list)
            or any(not isinstance(n, dict) or n.get('component') not in COMPONENTS
                   for n in nodes + declarations)):
        return [], absent, sorted(all_components - missing)

    positions = {b['id']: i for i, b in enumerate(blocks)}
    identities = Counter(n['id'] for n in nodes if isinstance(n.get('id'), str))
    gaps = {row['component'] for row in declarations} - missing
    intervals = {}
    invalid = set()
    for i, node in enumerate(nodes):
        try:
            start, end = positions[node['start']], positions[node['end']]
            intervals[i] = (min(start, end), max(start, end))
            if start > end or identities[node['id']] != 1:
                invalid.add(i)
        except (KeyError, TypeError):
            invalid.add(i)
    # 跨组成重叠的两侧都待核，任何一方都不能替代另一方的归属声明。
    for i, (start, end) in intervals.items():
        for j, (other_start, other_end) in intervals.items():
            if j < i and nodes[i]['component'] != nodes[j]['component'] and max(start, other_start) <= min(end, other_end):
                invalid.update((i, j))

    def validate_subset(selected):
        declared = {n['component'] for n in selected}
        placeholder = [{'component': c, 'status': '未确认', 'reason': '本次仅验证选中节点'}
                       for c in COMPONENTS if c not in declared]
        normalized, _ = normalize_scope({'confirmed': True, 'nodes': selected, 'unavailable': placeholder}, blocks, meta)
        return validate_scope(normalized, blocks, meta)[0]

    valid = []
    for i, node in enumerate(nodes):
        if i not in invalid:
            try:
                validate_subset([node])
                valid.append(node)
                continue
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        gaps.add(node['component'])

    # 分组成重新整理同组成重叠。仅当前组成无法安全生成文件名或范围时才降级它。
    recovered = []
    for component in COMPONENTS:
        selected = [n for n in valid if n['component'] == component]
        if not selected:
            continue
        try:
            recovered.extend(validate_subset(selected))
        except (ValueError, KeyError, TypeError, AttributeError):
            gaps.add(component)
    # 拆分后的子节点名称也可能撞上另一组成的原编号，避免覆盖已生成的正文文件。
    normalized_ids = Counter(n['id'] for n in recovered)
    gaps.update(n['component'] for n in recovered if normalized_ids[n['id']] > 1)
    recovered = [n for n in recovered if normalized_ids[n['id']] == 1]
    gaps.update(all_components - missing - {n['component'] for n in recovered})
    return recovered, absent, sorted(gaps)


def scope_confirmed(index, component):
    """判断该组成目录边界是否已验证，区分可读的局部节点和完整范围。"""
    return index['confirmed'] or ('scope_gaps' in index and component not in index['scope_gaps'])


def build(extraction, out, scope_path=None):
    """生成新目录，索引锚点同时指向MD行号及原页；不覆盖原产物。"""
    if out.exists(): raise FileExistsError('阅读材料目录已存在')
    meta,blocks=blocks_from(extraction)
    scope = None
    scope_original = None
    audit = []
    scope_gaps = None
    if scope_path:
        try:
            scope_original = json.loads(scope_path.read_text(encoding='utf-8-sig'))
            scope, audit = normalize_scope(scope_original, blocks, meta)
            nodes, unavailable = validate_scope(scope, blocks, meta)
        except (ValueError, KeyError, TypeError, AttributeError):
            # 正文完整性已在blocks_from核验。目录声明失效时继续交付可阅读正文。
            scope = None
            audit = [{'action': 'unconfirmed_fulltext', 'reason': '目录范围无法可靠整理，保留原声明供模型核对'}]
    if scope is None:
        nodes, unavailable, scope_gaps = recover_scope(scope_original, blocks, meta)
        if nodes:
            audit = [{'action': 'retain_verified_nodes', 'component': c}
                     for c in COMPONENTS if any(n['component'] == c for n in nodes)]
            audit.extend({'action': 'scope_component_unconfirmed', 'component': c} for c in scope_gaps)
        audit.extend({'action': 'retain_independent_absence', 'component': x['component']} for x in unavailable)
    out.mkdir(parents=True)
    raw=out/'raw';raw.mkdir()
    shutil.copy2(extraction/'extraction.json',raw/'extraction.json')
    if (extraction/'template.md').exists(): shutil.copy2(extraction/'template.md',raw/'template.md')
    converted=meta.get('conversion',{}).get('converted_file')
    if converted:
        src=(extraction/converted).resolve()
        if not src.is_relative_to(extraction.resolve()) or not src.is_file(): raise MaterialValidationError('DOC转换文件缺失或越界')
        target=raw/converted;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,target)
    lines=['# 原样阅读视图','']
    for b in blocks:
        marker=f'<!-- PDF 物理页 {b["page"]} -->' if 'page' in b else f'<!-- Word 段落 {b["paragraph"]}；单元格 {json.dumps(b.get("cell"),ensure_ascii=False)} -->'
        lines.extend([marker,f'<!-- block {b["id"]} -->'])
        b['md_lines']=[len(lines)+1,len(lines)+len(b['text'].splitlines())]
        lines.extend(b['text'].splitlines());lines.append('')
    (out/'全文.md').write_text('\n'.join(lines),encoding='utf-8')
    by_id={b['id']:b for b in blocks}
    short=['# 协议书固定说明和字段候选','', '仅用于醒目展示，必须回读全文及前后文；不由长度判断是否固定或排除。','']
    for node in nodes:
        folder=out/node['component'];folder.mkdir(exist_ok=True)
        target=folder/(node['id']+'.md')
        content=['# '+node['title'],'',f'状态：{node["status"]}；本文件保持全文阅读视图的原始锚点。','']
        for ident in node['block_ids']:
            b=by_id[ident]
            marker=f'<!-- PDF 物理页 {b["page"]} -->' if 'page' in b else f'<!-- Word 段落 {b["paragraph"]}；单元格 {json.dumps(b.get("cell"),ensure_ascii=False)} -->'
            content.extend([marker,f'<!-- block {ident}；全文.md 行 {b["md_lines"][0]}-{b["md_lines"][1]} -->',b['text'],''])
            if node['component']=='协议书' and (len(plain(b['text']))<=160 or '：' in b['text']):
                short.extend([f'## {ident}：全文.md 行 {b["md_lines"][0]}',marker,b['text'],''])
        target.write_text('\n'.join(content),encoding='utf-8');node['file']=target.relative_to(out).as_posix();node['file_sha256']=digest(target)
    (out/'协议书重点.md').write_text('\n'.join(short),encoding='utf-8')
    # 目录只建立单侧层次；附件标题短或仅标题也独立保留，表格/正文仍原样用于身份核实。
    index={'version':'1.0','source_path':meta.get('source_path'),'source_sha256':meta.get('source_sha256'),
           'extraction_status':meta.get('status','partial'),'extraction_pending_count':len(meta.get('pending',[])),
           'extraction_sha256':digest(raw/'extraction.json'),'reading_sha256':digest(out/'全文.md'),
           'confirmed':bool(scope),'nodes':nodes,'unavailable':unavailable,'blocks':blocks,
           'scope_adjustments':audit,
           'heading_candidates':[{'block_id':b['id'],'title':plain(b['text']),'kind':heading(b['text']),'md_lines':b['md_lines'],'page':b.get('page')} for b in blocks if heading(b['text'])]}
    if scope_gaps is not None:
        index['scope_gaps'] = scope_gaps
    if nodes or scope:
        # 最终过滤只绑定已确认的合同节点，探查目录和非合同章节不参与候选选择。
        owner = {ident: n['id'] for n in nodes for ident in n['block_ids']}
        selected_ids = set(owner)
        selected=[b for b in blocks if b['id'] in selected_ids]
        evidence=out/'confirmed-evidence';evidence.mkdir()
        derived={**meta,'scope_derived_from':digest(raw/'extraction.json')}
        derived['scope_blocks'] = [
            {**{k: b[k] for k in ('id', 'page', 'paragraph') if k in b},
             'node': owner[b['id']],
             'next_unverified': i+1 < len(blocks) and blocks[i+1]['id'] not in selected_ids}
            for i, b in enumerate(blocks) if b['id'] in selected_ids
        ]
        derived.pop('conversion',None)
        if 'pages' in meta:
            evidence_lines=[]
            for b in selected:evidence_lines.extend([f'<!-- PDF 物理页 {b["page"]} -->',b['text'],''])
            target=evidence/'template.md';target.write_text('\n'.join(evidence_lines),encoding='utf-8')
            derived['markdown_sha256']=digest(target)
            derived['pages']=[p for p in meta['pages'] if p['page'] in {b['page'] for b in selected}]
        else:
            derived['paragraphs']=[p for p in meta['paragraphs'] if p['paragraph'] in {b['paragraph'] for b in selected}]
            target=evidence/'extraction.json'
        (evidence/'extraction.json').write_text(json.dumps(derived,ensure_ascii=False,indent=2),encoding='utf-8')
        index.update(filter_evidence_file=target.relative_to(out).as_posix(),filter_evidence_sha256=digest(target),filter_metadata_sha256=digest(evidence/'extraction.json'))
    if scope_original is not None:
        archive = out/'scope.original.json'
        archive.write_text(json.dumps(scope_original,ensure_ascii=False,indent=2),encoding='utf-8')
        index['scope_original_sha256'] = digest(archive)
    (out/'目录.json').write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding='utf-8')
    navigation=['# 阅读目录','', '已由Agent确认范围' if scope else
                '已保留可验证节点。范围待核：' + '、'.join(scope_gaps) + '。其余标题候选供回读。','']
    for n in nodes:
        navigation.append(f'- {n["component"]} / {n["title"]} / {n["status"]}：[正文]({n["file"]})；全文.md 行 {by_id[n["start"]]["md_lines"][0]}—{by_id[n["end"]]["md_lines"][1]}；PDF页 {n.get("expected_pages",[])}')
    if not scope:
        navigation.extend(f'- {n["block_id"]} 全文.md行{n["md_lines"][0]} PDF页{n["page"]}：{n["title"]}' for n in index['heading_candidates'])
    navigation.extend('- '+n['component']+'：'+n['status']+'；'+n['reason'] for n in unavailable)
    if audit:
        navigation.append('\n范围整理记录见目录.json的scope_adjustments和scope.original.json；全文及原页号保留。')
    (out/'目录.md').write_text('\n'.join(navigation),encoding='utf-8')
    return index


def verify(package, *, check_node_files=True, check_filter_evidence=True):
    """回读原始证据及各MD摘要，拒绝源文、节点或过滤证据被替换。"""
    data=json.loads((package/'目录.json').read_text(encoding='utf-8-sig'))
    if digest(package/'全文.md')!=data['reading_sha256'] or digest(package/'raw/extraction.json')!=data['extraction_sha256']: raise MaterialValidationError('阅读材料或来源证据被修改')
    meta,expected=blocks_from(package/'raw')
    if [{k:v for k,v in b.items() if k!='md_lines'} for b in data['blocks']]!=expected:raise MaterialValidationError('索引正文与原提取证据不一致')
    reading=(package/'全文.md').read_text(encoding='utf-8').splitlines()
    for block in data['blocks']:
        bounds=block.get('md_lines')
        if not isinstance(bounds,list) or len(bounds)!=2 or any(type(n) is not int for n in bounds):
            raise MaterialValidationError('MD行号格式无效')
        start,end=bounds
        if start<1 or end<start or end>len(reading) or '\n'.join(reading[start-1:end])!=block['text']:
            raise MaterialValidationError('MD行号与正文不一致')
    if data['confirmed']:
        nodes, _ = validate_scope({'confirmed':True,'nodes':data['nodes'],'unavailable':data['unavailable']},data['blocks'],meta)
    elif data['unavailable'] or data['nodes'] or 'scope_gaps' in data:
        archive = package/'scope.original.json'
        scope = None
        if data.get('scope_original_sha256'):
            if not archive.is_file() or digest(archive) != data['scope_original_sha256']:
                raise MaterialValidationError('已保留的范围缺少原声明或摘要不一致')
            scope = json.loads(archive.read_text(encoding='utf-8-sig'))
        if 'scope_gaps' in data:
            nodes, absent, gaps = recover_scope(scope, expected, meta)
            if data['unavailable'] != absent or data['scope_gaps'] != gaps:
                raise MaterialValidationError('已保留的范围与原声明不一致')
        else:
            nodes = []
            if not data.get('scope_original_sha256') or data['unavailable'] != independent_absences(scope, expected):
                raise MaterialValidationError('已保留的未附声明与原声明不一致')
    else:
        nodes = []
    file_keys = {'file', 'file_sha256'}
    if ([{k: v for k, v in n.items() if k not in file_keys} for n in nodes] !=
            [{k: v for k, v in n.items() if k not in file_keys} for n in data['nodes']]):
        raise MaterialValidationError('节点与原范围不一致')
    if check_node_files:
        for n in data['nodes']:
            file=(package/n['file']).resolve()
            if not file.is_relative_to(package.resolve()) or digest(file)!=n['file_sha256']:raise MaterialValidationError('节点正文路径越界或已被修改')
    if check_filter_evidence and (nodes or data['confirmed']):
        file=(package/data['filter_evidence_file']).resolve()
        if not file.is_relative_to(package.resolve()) or digest(file)!=data['filter_evidence_sha256'] or digest(package/'confirmed-evidence/extraction.json')!=data['filter_metadata_sha256']:raise MaterialValidationError('范围绑定的过滤证据被修改')
    return data


def search(package, query, component):
    """在已确认合同组成中返回原始锚点和MD行号；命中不自动判定相同或撤销差异。"""
    data=verify(package, check_node_files=False, check_filter_evidence=False)
    allowed={b for n in data['nodes'] if n['component']==component for b in n['block_ids']}
    if not allowed or not plain(query): raise MaterialValidationError('检索须限定已确认合同节点及非空查询')
    selected=[b for b in data['blocks'] if b['id'] in allowed]
    target=plain(query);hits=[]
    for i,b in enumerate(selected):
        joined='';ids=[]
        for end in selected[i:]:
            if ids and int(end['id'][1:])!=int(ids[-1][1:])+1:break
            joined+=plain(end['text']);ids.append(end['id'])
            if target in joined:
                if joined.find(target)<len(plain(b['text'])):
                    hits.append({'block_ids':ids.copy(),'md_lines':[b['md_lines'][0],end['md_lines'][1]],'page':b.get('page')})
                break
            if len(joined)>max(1000,len(target)*3): break
    return {'query':query,'component':component,'reading_sha256':data['reading_sha256'],
            'scope_confirmed':scope_confirmed(data, component),'hits':hits}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extraction',type=Path);parser.add_argument('--out',type=Path);parser.add_argument('--scope',type=Path)
    parser.add_argument('--package',type=Path);parser.add_argument('--search');parser.add_argument('--component',choices=COMPONENTS)
    parser.add_argument('--result',type=Path,help='检索回执新文件，查询及证据不输出控制台')
    args=parser.parse_args();trace=uuid4().hex[:12];began=monotonic()
    def log(message,event,level='INFO',**counts):
        print(f'[步骤 1/1] {message} | level={level} event={event} trace={trace} elapsed_ms={int((monotonic()-began)*1000)} '+' '.join(f'{k}={v}' for k,v in counts.items()),file=sys.stderr)
    log('收到阅读材料整理或检索请求','materials.received')
    try:
        if args.search is not None:
            if args.result is None:raise MaterialValidationError('检索须指定新回执文件')
            result=search(args.package,args.search,args.component)
            with args.result.open('x',encoding='utf-8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
            log('已保存范围内命中位置，结论仍须上下文核对','materials.searched',hits=len(result['hits']))
        else:
            if args.extraction is None or args.out is None: raise MaterialValidationError('缺少材料目录或输出目录')
            data=build(args.extraction,args.out,args.scope)
            if data['scope_adjustments']:
                log('目录已自动整理或降级，按目录状态继续阅读正文','materials.scope_adjusted','WARN',
                    adjustments=len(data['scope_adjustments']),confirmed=data['confirmed'],
                    scope_gaps=len(data.get('scope_gaps', [])), nodes=len(data['nodes']),
                    retained_absences=sum(a['action']=='retain_independent_absence' for a in data['scope_adjustments']))
            log('阅读材料与MD页号导航已保存','materials.written',blocks=len(data['blocks']),nodes=len(data['nodes']),confirmed=data['confirmed'])
        return 0
    except Exception as error:
        import traceback
        stack='/'.join(f'{Path(x.filename).name}:{x.lineno}:{x.name}' for x in traceback.extract_tb(error.__traceback__))
        log('材料整理或检索失败；检查摘要、范围声明、页覆盖及新输出路径','materials.failed','ERROR',error_type=type(error).__name__,reason=str(error) if isinstance(error,MaterialValidationError) else '原因见安全定位栈',safe_stack=stack)
        return 1


if __name__=='__main__':sys.exit(main())
