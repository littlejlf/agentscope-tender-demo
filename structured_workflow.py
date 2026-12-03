"""分阶段使用原生工具审查材料；目录由模型确认，程序只核验范围与交付证据。"""

from hashlib import sha256
import importlib.util
import json
from pathlib import Path
from copy import deepcopy
from datetime import datetime, timezone
from time import monotonic
import asyncio
import traceback
from types import SimpleNamespace
from review_contract import COMPONENTS, validate_report
from review_delivery import inspect_delivery, preserve_review_content
from execution_trace import trace_stage
from fill_filter import block_references

PARTS = (('agreement','协议书'),('general','通用条款'),('special','专用条款'),('attachments','附件'))
REVERSE_KINDS={'clause_added','clause_deleted','attachment_added','attachment_missing'}


class ReverseEvidenceError(ValueError):
    """反查验收的固定诊断，可写入报告而不回显工具参数。"""


def material_reader(skill):
    spec=importlib.util.spec_from_file_location('_review_materials',skill/'scripts/review_materials.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def dump(path,data):
    """原子替换检查点，异常中断时保留上一份可读文件。"""
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    temporary.replace(path)


def empty_report(description=None, component=None):
    report = {'schema_version': '1.0', 'status': 'partial',
              **{name: [] for name in ('differences', 'pending', 'exclusions', 'attachment_mapping', 'coverage')}}
    if description:
        report['coverage'].append({'component': component, 'description': description})
    return report


def safe_stack(error):
    return '>'.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(error.__traceback__)[-6:])


def source_hash(source):
    if source.is_file():return sha256(source.read_bytes()).hexdigest()
    meta=source/'extraction.json'
    if not meta.is_file():raise ValueError('目录输入缺少原提取来源')
    return json.loads(meta.read_text(encoding='utf-8-sig')).get('source_sha256')


def validate_package(args, module, role, *, require_confirmed=True, check_node_files=True, check_filter_evidence=True):
    """校验单侧材料来源，局部取证可以直接使用已校验的原始块和过滤文件。"""
    source = getattr(args, role)
    state_path = args.out/'materials-state.json'
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
    declared_path = state.get(role, {}).get('path') if isinstance(state.get(role), dict) else None
    folder = args.out / (declared_path or ('materials/' + role))
    index = module.verify(folder, check_node_files=check_node_files, check_filter_evidence=check_filter_evidence)
    expected = source_hash(source)
    if not expected or (require_confirmed and not index['confirmed']) or index.get('source_sha256') != expected:
        raise ValueError('阅读材料未确认范围或未绑定正确原件')
    if source.is_file() and source.suffix.lower()=='.doc':
        from word_source import verify_conversion
        verify_conversion(source,folder/'raw/extraction.json',args.skill)
    return folder, index


def validate_packages(args, require_confirmed=True):
    module = material_reader(args.skill)
    return module, {role: validate_package(args, module, role, require_confirmed=require_confirmed)[1]
                    for role in ('template', 'contract')}


def filter_materials(args):
    """优先独立校验模板证据；合同目录仅为块号提供可选的来源定位。"""
    module = material_reader(args.skill)
    indices = {}
    evidence = None
    for role in ('template', 'contract'):
        try:
            folder, index = validate_package(args, module, role, require_confirmed=False, check_node_files=False,
                                             check_filter_evidence=role == 'template')
        except (OSError, ValueError, KeyError, TypeError):
            continue
        indices[role] = index
        if role == 'template' and index.get('filter_evidence_file'):
            evidence = folder/index['filter_evidence_file']
    return evidence, indices


def recover_materials(args, log):
    """复用同源已核验材料，目录失败时从同源提取恢复；范围冲突不会变成已确认。"""
    module = material_reader(args.skill)
    state, indices = {}, {}
    try:
        declared = json.loads((args.out/'material-inputs.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        declared = {}
    for role, source in (('template', args.template), ('contract', args.contract)):
        try:
            expected = source_hash(source)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            expected = None
        target = args.out/'materials'/role
        entry = {'mode': 'unavailable', 'path': None}
        try:
            index = module.verify(target)
            if not expected or index.get('source_sha256') != expected:
                raise ValueError('原件不匹配')
            if source.suffix.lower() == '.doc':
                from word_source import verify_conversion
                verify_conversion(source, target/'raw/extraction.json', args.skill)
        except (OSError, ValueError, KeyError, TypeError):
            candidates = []
            # 以模型明确登记的提取目录优先；登记失效时只扫描本轮同源证据。
            requested = declared.get(role, {})
            if isinstance(requested, dict) and requested.get('extraction'):
                candidates.append(Path(requested['extraction']))
            if source.is_dir():
                candidates.append(source)
            candidates.extend(p.parent for p in sorted(args.out.rglob('extraction.json'))
                              if 'confirmed-evidence' not in p.parts and '.filter_evidence' not in p.parts)
            index = None
            for candidate in dict.fromkeys(candidates):
                try:
                    meta, blocks = module.blocks_from(candidate)
                    if not expected or meta.get('source_sha256') != expected:
                        continue
                    if source.suffix.lower() == '.doc':
                        from word_source import verify_conversion
                        verify_conversion(source, candidate/'extraction.json', args.skill)
                    # 范围声明仍由Agent提供，程序只验证这些块确实来自本轮该侧。
                    scopes = [args.out/'scopes'/f'{role}.json', args.out/f'drafts-{role}-scope.json',
                              args.out/'drafts'/f'{role}-scope.json']
                    if isinstance(requested, dict) and requested.get('scope'):
                        scopes.insert(0, Path(requested['scope']))
                    scope_path = next((p for p in scopes if p.is_file()), None)
                    if scope_path:
                        statement = json.loads(scope_path.read_text(encoding='utf-8-sig'))
                        block_ids = {b['id'] for b in blocks}
                        explicitly_bound = (isinstance(requested, dict) and requested.get('extraction')
                                            and Path(requested['extraction']).resolve() == candidate.resolve())
                        if not explicitly_bound and any(n.get('start') not in block_ids or n.get('end') not in block_ids
                                                        for n in statement.get('nodes', [])):
                            scope_path = None
                    target = args.out/'materials-recovered'/role
                    count = 1
                    while target.exists():
                        target = args.out/'materials-recovered'/f'{role}-{count}'
                        count += 1
                    module.build(candidate, target, scope_path)
                    index = module.verify(target)
                    break
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
        if index is not None:
            mode = 'confirmed' if index['confirmed'] else 'fulltext'
            entry = {'mode': mode, 'path': target.relative_to(args.out).as_posix()}
            indices[role] = index
        else:
            indices[role] = {'confirmed': False, 'nodes': [], 'unavailable': [], 'blocks': [],
                             'extraction_status': 'unavailable'}
        state[role] = entry
        log(2, '该侧阅读材料已核验，按可用范围继续' if entry['path'] else '该侧无可信提取正文，记录缺口并保留另一侧结果',
            'structured.materials_available', 'INFO' if entry['mode']=='confirmed' else 'WARN', role=role,
            mode=entry['mode'], nodes=len(indices[role]['nodes']),
            retained_absences=len(indices[role]['unavailable']) if entry['mode']=='fulltext' else 0,
            scope_gaps=len(indices[role].get('scope_gaps', [])))
    dump(args.out/'materials-state.json', state)
    return module, indices


def anchored_quote(module, index, component, location, quote):
    """回查单块或连续原文块。归属和引文均应能在同一个已验证节点定位。"""
    blocks = {block['id']: block for block in index['blocks']}
    ids = block_references(location, blocks)
    if not ids or not isinstance(quote, str) or not module.plain(quote):
        return []
    if not any(set(ids).issubset(n['block_ids']) for n in index['nodes'] if n['component'] == component):
        return []
    chosen = [blocks[b] for b in ids]
    parts = [module.plain(b['text']) for b in chosen]
    text, target = ''.join(parts), module.plain(quote)
    start = text.find(target)
    if start < 0 or text.find(target, start+1) >= 0:
        return []
    # 回执可以先引用邻近标题作上下文，页段号仍应落在正文引文起点。
    offset = 0
    for block, part in zip(chosen, parts):
        offset += len(part)
        if start < offset:
            break
    positions = [b for b in ('page', 'paragraph') if type(location.get(b)) is int]
    if any(block.get(key) != location[key] for key in positions):
        return []
    return chosen


def paired_text_confirmed(module, indices, record, check):
    """模型明确核对相同位置时，程序只验证双侧原文锚点与确有文字变化。"""
    if record['kind'] not in ('clause_added','clause_deleted') or check.get('change_scope') != 'paired_text':
        return False
    evidence = check.get('evidence')
    if not isinstance(evidence, dict):
        return False
    quotes = []
    for role in ('template', 'contract'):
        location = evidence.get(f'{role}_location')
        quote = evidence.get(f'{role}_quote')
        if not anchored_quote(module, indices[role], record['component'], location, quote):
            return False
        quotes.append(module.plain(quote))
    return quotes[0] != quotes[1]


def validate_reverse(out, module, indices, before, after, checks_rows=None):
    """核对新增删除的回执结构及声明范围，采纳模型的结论。"""
    rows = checks_rows
    if rows is None:
        checks=json.loads((out/'reverse_checks.json').read_text(encoding='utf-8-sig'))
        rows=checks.get('checks')
    if not isinstance(rows,list):raise ReverseEvidenceError('反向核查记录缺失')
    by_id={x.get('id'):x for x in rows}
    if len(by_id)!=len(rows):raise ReverseEvidenceError('反向核查编号重复')
    originals={x['id']:x for x in before['differences'] if x['kind'] in REVERSE_KINDS}
    finals={x['id']:x for x in after['differences'] if x['kind'] in REVERSE_KINDS}
    for ident,record in {**originals,**finals}.items():
        check=by_id.get(ident,{})
        side='template' if record['kind'] in ('clause_added','attachment_added') else 'contract'
        component=record['component'];index=indices[side]
        nodes = [node for node in index['nodes'] if node['component'] == component]
        targets = {node['id'] for node in nodes}
        if check.get('side')!=side or check.get('component')!=component or not check.get('reason'):
            raise ReverseEvidenceError('新增删除反向核查方向或依据缺失')
        if not check.get('searches'):
            raise ReverseEvidenceError('缺少对应组成的反向检索回执')
        if ident in finals:
            if check.get('decision') != 'confirmed':
                raise ReverseEvidenceError('差异缺少模型确认结论')
            if check.get('change_scope') == 'paired_text':
                if not paired_text_confirmed(module, indices, record, check):
                    raise ReverseEvidenceError('对应原文改写缺少可核验的双侧定位或引文')
            else:
                # 整条增删依赖缺失侧范围，允许附带其他组成的补充检索。
                searched = check.get('searched_nodes')
                if not isinstance(searched, list) or not all(isinstance(n, str) for n in searched) or not targets.issubset(searched):
                    raise ReverseEvidenceError('新增删除未覆盖对方对应组成的全部节点')
                allowed_statuses = {'正文已提取'}
                if record['kind'] in ('attachment_added', 'attachment_missing') and component == '附件':
                    allowed_statuses.add('仅标题')
                if (not module.scope_confirmed(index, component) or not nodes
                        or any(node['status'] not in allowed_statuses or node.get('missing_pages') for node in nodes)
                        or any(entry['component'] == component and entry['status'] == '未确认'
                               for entry in index.get('unavailable', []))):
                    raise ReverseEvidenceError('范围不完整或未核实的新增删除不能作为确定差异')
        elif check.get('decision') not in ('withdrawn','unresolved'):
            raise ReverseEvidenceError('撤回或未解决的原候选缺少记录')
        for receipt in check['searches']:
            # 跨组成查询可以留作模型判断的补充，本组成的查询记录才用于验收。
            if not isinstance(receipt, dict) or receipt.get('component') != component:
                continue
            query = receipt.get('query')
            if not isinstance(query, str) or not query.strip():
                continue
            if isinstance(receipt.get('hits'), list):
                break
        else:
            raise ReverseEvidenceError('缺少对应组成的有效反向检索回执')


def normalize_attachments(report, module, indices):
    """按明确附件类型修正组成；仅合并同源同锚点的重复记录，不做语义配对。"""
    result = deepcopy(report)
    audit, groups = [], {}
    for row in result['differences']:
        kind = row['kind']
        if not kind.startswith('attachment_'):
            continue
        if row['component'] != '附件':
            audit.append({'action': 'attachment_component', 'id': row['id'], 'original': deepcopy(row)})
            row['component'] = '附件'
        side = 'contract' if kind == 'attachment_added' else 'template'
        if kind in ('attachment_added', 'attachment_missing'):
            # 整份附件不存在时，缺失侧只保留范围说明，搜索旁证仍可从审计回查。
            missing_quote = 'template_quote' if side == 'contract' else 'contract_quote'
            if row[missing_quote]:
                audit.append({'action': 'clear_missing_attachment_quote', 'id': row['id'], 'original': deepcopy(row)})
                row[missing_quote] = ''
        block = row[side+'_location'].get('block')
        index = indices[side]
        allowed = {b for n in index['nodes'] if n['component']=='附件' for b in n['block_ids']}
        if not block or block not in allowed:
            continue
        key = (kind, side, block)
        if kind == 'attachment_field_changed':
            other = row['contract_location'].get('block')
            if not other:
                continue
            key += (other, module.plain(row['template_quote']), module.plain(row['contract_quote']))
        groups.setdefault(key, []).append(row)
    remove = set()
    for rows in groups.values():
        if len(rows) < 2:
            continue
        # 专门附件阶段记录优先，其他记录完整保存在审计中。
        keep = next((r for r in rows if r['id'].startswith('attachments-')), rows[0])
        for row in rows:
            if row is keep:
                continue
            remove.add(row['id'])
            audit.append({'action': 'duplicate_attachment', 'id': row['id'], 'kept': keep['id'], 'original': row})
    result['differences'] = [r for r in result['differences'] if r['id'] not in remove]
    return result, audit


def pending_reverse_candidates(report, module, indices):
    """仅把有明确增删类型且能回查原句的待核记录交给反向阶段。"""
    candidates = {}
    for row in report['pending']:
        kind, component = row.get('candidate_kind'), row.get('component')
        if kind not in ('clause_added', 'clause_deleted') or not isinstance(component, str) or component not in COMPONENTS:
            continue
        source, other = ('contract', 'template') if kind == 'clause_added' else ('template', 'contract')
        location, quote, clause = row.get(f'{source}_location'), row.get('candidate_quote'), row.get('clause')
        if not isinstance(location, dict) or not isinstance(clause, str) or not clause.strip():
            continue
        # 待核条目的页码可能填错，已验证块号和原句可用于回填准确位置。
        anchors = {k: location[k] for k in ('block', 'block_ids') if k in location}
        blocks = anchored_quote(module, indices[source], component, anchors, quote)
        if not blocks:
            continue
        block = blocks[0]
        position = {k: block[k] for k in ('page', 'paragraph', 'cell') if k in block}
        position.update(block=block['id'], md_lines=[block['md_lines'][0], blocks[-1]['md_lines'][1]])
        if len(blocks) > 1:
            position['block_ids'] = [b['id'] for b in blocks]
        candidates[row['id']] = {
            'id': row['id'], 'component': component, 'kind': kind, 'clause': clause,
            f'{source}_location': position,
            f'{source}_quote': '\n'.join(b['text'] for b in blocks),
            f'{other}_location': {'section': component}, f'{other}_quote': '',
            'change_quote': quote, 'description': row['description'],
        }
    return candidates


def reconcile_reverse(out, module, indices, before, after, pending_candidates=None, *, accept_receipts=True):
    """逐条核验增删，无法证实的条目转待核，其余差异继续交付。"""
    result, audit = normalize_attachments(after, module, indices)
    baseline, baseline_audit = normalize_attachments(before, module, indices)
    audit.extend(baseline_audit)
    try:
        checks = json.loads((out/'reverse_checks.json').read_text(encoding='utf-8-sig')) if accept_receipts else {}
        rows = checks['checks']
        if not isinstance(rows, list):
            rows = []
    except (OSError, ValueError, KeyError, TypeError):
        rows = []
    pending_candidates = pending_candidates or {}
    if pending_candidates:
        # 待核项的状态由回执决定。恢复原记录后再处理，避免模型直接改数组绕过证据校验。
        result['differences'] = [r for r in result['differences'] if r['id'] not in pending_candidates]
        result['pending'] = [r for r in result['pending'] if r['id'] not in pending_candidates]
        result['pending'].extend(r for r in baseline['pending'] if r['id'] in pending_candidates)
        result['exclusions'] = [r for r in result['exclusions']
                                if not isinstance(r, dict) or r.get('id') not in pending_candidates]
    checks_by_id = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get('id'), str):
            checks_by_id.setdefault(row['id'], []).append(row)
    originals = {r['id']: r for r in baseline['differences']}
    originals.update(pending_candidates)
    finals = {r['id']: r for r in result['differences']}
    for ident, record in {**originals, **finals}.items():
        if record['kind'] not in REVERSE_KINDS:
            # 反向阶段意外漏写固定差异时，恢复检查点，防止文件覆盖丢失已完成成果。
            if ident not in finals and not any(r.get('id')==ident for r in result['pending']+result['exclusions']):
                result['differences'].append(record)
                audit.append({'action': 'restore_checkpoint_record', 'id': ident})
            continue
        matching = checks_by_id.get(ident, [])
        if len(matching) != 1:
            reason = '反向核查回执缺失或编号重复'
        else:
            try:
                # 严格核验器只接收当前条目，异常不会扩散到其他条目。
                check = matching[0]
                from_pending = ident in pending_candidates
                if from_pending and (not isinstance(check.get('reason'), str) or not check['reason'].strip()):
                    raise ValueError('待核增删回执缺少明确核查依据')
                confirmed = check.get('decision') == 'confirmed' if from_pending else ident in finals
                if from_pending and check.get('decision') == 'unresolved':
                    expected_side = 'template' if record['kind'] == 'clause_added' else 'contract'
                    if check.get('side') != expected_side or check.get('component') != record['component']:
                        raise ValueError('待核增删回执方向或组成不符')
                    result['status'] = 'partial'
                    next(row for row in result['pending'] if row['id'] == ident)['verification_note'] = check['reason']
                    audit.append({'action': 'reverse_pending_unresolved', 'id': ident, 'reason': check['reason']})
                    continue
                single_before = empty_report()
                single_after = empty_report()
                single_before['differences'] = [record]
                single_after['differences'] = [record] if confirmed else []
                validate_reverse(out, module, indices, single_before, single_after, matching)
                if confirmed:
                    # 修正只涉及展示证据，候选编号、类型和组成仍由验收流程控制。
                    updated = dict(record)
                    evidence = check.get('evidence')
                    if check.get('change_scope') == 'paired_text':
                        updated.update(kind='fixed_change', description=check['reason'])
                        audit.append({'action': 'reverse_paired_text_confirmed', 'id': ident})
                    if isinstance(evidence, dict):
                        for field in ('clause', 'template_quote', 'contract_quote'):
                            if isinstance(evidence.get(field), str) and evidence[field].strip():
                                updated[field] = evidence[field]
                        for field in ('template_location', 'contract_location'):
                            if isinstance(evidence.get(field), dict) and evidence[field]:
                                updated[field] = evidence[field]
                    if not from_pending:
                        result['differences'][result['differences'].index(finals[ident])] = updated
                if from_pending:
                    decision = check['decision']
                    result['pending'] = [row for row in result['pending'] if row['id'] != ident]
                    if confirmed:
                        other = check['side']
                        updated['description'] = check['reason']
                        if updated['kind'] != 'fixed_change':
                            updated[f'{other}_location'] = {**updated[f'{other}_location'],
                                                            'absence_evidence': check['reason']}
                        result['differences'].append(updated)
                    else:
                        result['exclusions'].append({**record, 'reason': check['reason']})
                    audit.append({'action': 'reverse_pending_' + decision, 'id': ident})
                continue
            except ReverseEvidenceError as error:
                reason = str(error)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                reason = '反向核查的方向、范围、回执或完整性未通过核验'
        result['differences'] = [r for r in result['differences'] if r['id'] != ident]
        if ident in pending_candidates:
            next(row for row in result['pending'] if row['id'] == ident)['verification_note'] = reason
        elif not any(r['id']==ident for r in result['pending']):
            result['pending'].append({**record, 'description': reason+'。原候选结论见original_difference。',
                                      'original_difference': record})
        audit.append({'action': 'reverse_to_pending', 'id': ident, 'reason': reason})
        result['status'] = 'partial'
    result, final_audit = normalize_attachments(result, module, indices)
    audit.extend(final_audit)
    validate_report(result)
    return result, audit


def salvage_report(path, component):
    """保留阶段中结构完整的独立记录，损坏记录留原件并转待核。"""
    try:
        original = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return empty_report('本阶段未交付可读报告，原文件与阶段回复已保留，尚未完成核查。', component)
    result = empty_report('阶段报告结构未通过，已保留可核验记录，其余记录待核。', component)
    seen = set()
    for name in ('differences', 'pending', 'exclusions', 'attachment_mapping', 'coverage'):
        rows = original.get(name, []) if isinstance(original, dict) else []
        if not isinstance(rows, list):
            continue
        for number, row in enumerate(rows, 1):
            test = empty_report()
            test[name] = [row]
            try:
                validate_report(test)
                if name in ('differences', 'pending'):
                    if row['id'] in seen:
                        raise ValueError('编号重复')
                    seen.add(row['id'])
                result[name].append(row)
            except (ValueError, TypeError):
                ident = f'recovered-{name}-{number}'
                while ident in seen:
                    ident += '-r'
                seen.add(ident)
                result['pending'].append({'id': ident, 'description': '阶段记录格式不完整，需核对原始记录。', 'original_record': row})
    return result


def merge_reports(reports, indices, module, incomplete=()):
    """合并已写报告并保存未执行范围；编号冲突仅重编号并记录来源。"""
    merged = empty_report()
    merged['status'] = 'complete'
    seen = set()
    for key, report in reports.items():
        for name in ('differences', 'pending', 'exclusions', 'attachment_mapping', 'coverage'):
            for original in report[name]:
                row = deepcopy(original)
                if name in ('differences', 'pending'):
                    ident = row['id']
                    if ident in seen:
                        row['original_id'] = ident
                        ident = key+'-'+ident
                        while ident in seen:
                            ident += '-r'
                        row['id'] = ident
                    seen.add(ident)
                merged[name].append(row)
        if report['status'] == 'partial':
            merged['status'] = 'partial'
    for component in incomplete:
        merged['coverage'].append({'component': component, 'description': '该组成尚未完成审查，当前结果仅覆盖已交付部分。'})
    # 仅标题的实际附件已满足清单核查；缺页和其他正文缺口继续反映到总状态。
    if incomplete or any(not x.get('confirmed') or x.get('extraction_status')!='complete' or x['unavailable'] or
                         any(n.get('missing_pages') or (n['status'] != '正文已提取'
                             and (n['component'], n['status']) != ('附件', '仅标题')) for n in x['nodes'])
                         for x in indices.values()):
        merged['status'] = 'partial'
    result, audit = normalize_attachments(merged, module, indices)
    validate_report(result)
    return result, audit


async def _review(invoke, task, args, log, repair=None):
    """逐阶段持久化成果；目录、记录和局部阶段错误转为明确缺口后继续。"""
    out = args.out
    script = (args.skill/'scripts/review_materials.py').resolve()
    began = monotonic()
    workflow = {'status': 'started', 'stages': [], 'stage_details': [], 'semantic_accuracy_verified': False,
                'started_at': datetime.now(timezone.utc).isoformat()}
    dump(out/'structured-run.json', workflow)
    response = SimpleNamespace(to_dict=lambda: {'role': 'assistant', 'content': []})
    reports = {}
    module = material_reader(args.skill)
    indices = {role: {'confirmed': False, 'nodes': [], 'unavailable': [], 'extraction_status': 'unavailable'}
               for role in ('template', 'contract')}

    def checkpoint():
        unfinished = [component for key, component in PARTS if key not in reports]
        merged, audit = merge_reports(reports, indices, module, unfinished)
        dump(out/'comparison.json', merged)
        dump(out/'structure_adjustments.json', audit)
        workflow['elapsed_ms'] = int((monotonic()-began)*1000)
        dump(out/'structured-run.json', workflow)
        return merged

    async def stage(name, message):
        nonlocal response
        started = monotonic()
        detail = {'stage': name, 'started_at': datetime.now(timezone.utc).isoformat(), 'status': 'started'}
        workflow['active_stage'] = name
        workflow['stage_details'].append(detail)
        dump(out/'structured-run.json', workflow)
        log(2, '开始结构化审查阶段', 'structured.stage_started', stage=name)
        try:
            with trace_stage(name):
                response = await invoke(message)
            dump(out/('stage-'+name+'-response.json'), response.to_dict())
            workflow['stages'].append(name)
            detail['status'] = 'returned'
            return True
        except asyncio.CancelledError:
            detail['status'] = 'cancelled'
            raise
        except Exception as error:
            detail.update(status='degraded', error_type=type(error).__name__, safe_stack=safe_stack(error))
            log(2, '本阶段调用未完成，保留已写记录并继续可处理部分', 'structured.stage_degraded', 'WARN',
                stage=name, error_type=type(error).__name__, safe_stack=safe_stack(error))
            return False
        finally:
            detail['stage_elapsed_ms'] = int((monotonic()-started)*1000)
            detail['finished_at'] = datetime.now(timezone.utc).isoformat()
            dump(out/'structured-run.json', workflow)
            log(2, '本阶段调用结束，耗时和状态已保存', 'structured.stage_finished', stage=name,
                status=detail['status'], stage_elapsed_ms=detail['stage_elapsed_ms'])

    async def load_report(path, component, stage_name):
        state, report = inspect_delivery(path)
        if state == 'valid':
            return report
        if path.is_file():
            path.with_name('comparison.format-original.json').write_bytes(path.read_bytes())
        # 有可解析原报告才做无工具格式修复，局部格式失败不会触发全文重审。
        if state == 'invalid_schema' and repair is not None and not getattr(args, '_review_budget_exhausted', False):
            original = json.loads(path.read_text(encoding='utf-8-sig'))
            for attempt in range(1, 3):
                try:
                    validate_report(original)
                except ValueError as error:
                    hint = str(error)
                try:
                    with trace_stage(stage_name):
                        fixed = await repair(original, hint)
                    dump(path.with_name(f'format-repair-candidate-{attempt}.json'), fixed)
                    validate_report(fixed)
                    preserve_review_content(original, fixed)
                    dump(path, fixed)
                    return fixed
                except Exception as error:
                    log(2, '格式修复未通过，保留候选并尝试交付可读记录', 'structured.format_degraded', 'WARN',
                        stage=stage_name, error_type=type(error).__name__, attempt=attempt)
                    if getattr(args, '_review_budget_exhausted', False):
                        break
        log(2, '本阶段报告未完整交付，按实际可读记录降级保存', 'structured.report_degraded', 'WARN', delivery_state=state)
        return salvage_report(path, component)

    checkpoint()
    # 准备阶段只登记阅读材料，防止继承完整比对任务后提前审查一遍。
    instructions = f'''本次任务的路径信息如下。当前只完成材料准备，结束后宿主安排比较阶段。
{task}
本阶段唯一交付是双方阅读材料和material-inputs.json，先读Skill。
用 {script} --extraction 提取目录 --out 新候选目录，保留正文、表格、下划线、PDF物理页和MD行号。
优先复用本次输出内摘要已核验的提取结果。需重新提取时先确认合同模板范围，限定实际章节页。
在 {out/'material-inputs.json'} 尽早登记 {{"template":{{"extraction":"提取目录绝对路径","scope":"范围JSON绝对路径"}},"contract":{{"extraction":"提取目录绝对路径","scope":"范围JSON绝对路径"}}}}，随后分侧补齐。
登记附件状态前回读原标题所在物理页及下一附件标题或合同模板结束位置。原件只附格式标题且其余区域确实留空的附件（例如履约担保格式、支付担保格式），状态写“仅标题”，范围保留实际标题和对应页，计入清单。仅凭MD正文短或空白不能确认原件留空。原件有空白表格且表头已完整读出时写“正文已提取”；确认有漏页、漏字或表头缺失时写“提取不完整”，另记具体缺口。
范围JSON写在 {out/'scopes/template.json'} 和 {out/'scopes/contract.json'}，结构{{"confirmed":true,"nodes":[{{"id":"唯一id","title":"实际标题","component":"协议书/通用条款/专用条款/附件","status":"正文已提取/仅标题/仅引用/提取不完整","start":"B000001","end":"B000020","expected_pages":[实际物理页]}}],"unavailable":[{{"component":"通用条款","status":"原件未附","reason":"实际依据"}}]}}。
先用四组成粗目录，附件逐份列出。细分小节是可选导航，不为细目录反复重试。父子重叠由脚本拆分，跨组成未清时保留候选全文和缺口。
用 --scope 范围JSON --extraction 原提取目录 --out {out/'materials/template'} 或 {out/'materials/contract'}。
目录无法确认时直接提交已提取正文与候选位置。准备阶段不比较差异、不写comparison.json、不通读另一侧全部正文来提前审查。完成登记后结束。'''
    await stage('prepare', instructions)
    recovering = monotonic()
    module, indices = recover_materials(args, log)
    log(2, '宿主已完成材料读取与来源校验', 'structured.host_timing', stage='prepare',
        method='recover_materials', method_elapsed_ms=int((monotonic() - recovering) * 1000))
    checkpoint()
    parts = out/'review_sections'
    parts.mkdir(exist_ok=True)
    state = json.loads((out/'materials-state.json').read_text(encoding='utf-8'))
    initial_reports, all_checks, audits = {}, [], []
    for key, component in PARTS:
        folder = parts/key
        folder.mkdir(exist_ok=True)
        # 降级目录可保留经过来源校验的独立缺失声明，未知范围仍交给 Agent 核对。
        absence_evidence = {
            role: [n for n in index['unavailable'] if n['component'] == component
                   and n['status'] in module.ABSENCE_STATES]
            for role, index in indices.items()
        }
        absence_evidence = {role: rows for role, rows in absence_evidence.items() if rows}
        absent = bool(absence_evidence)
        if absent or getattr(args, '_review_budget_exhausted', False):
            reason = ('一侧该组成已核实未附正文，按目录记录覆盖缺口。' if absent else
                      '模型总轮数已用完，本组成尚未审查。')
            reports[key] = empty_report(reason, component)
            if absent:
                reports[key]['coverage'][0]['source_scope'] = absence_evidence
                source = 'confirmed_directory' if any(indices[role]['confirmed'] for role in absence_evidence) else 'preserved_scope'
                log(2, '已核实一侧缺少该组成正文，记录覆盖缺口并继续后续组成', 'structured.stage_skipped',
                    component=component, reason_code='body_unavailable', absence_source=source)
            else:
                log(2, '模型总轮数已用完，登记本组成尚未审查', 'structured.stage_skipped',
                    component=component, reason_code='budget_exhausted')
        else:
            message = f'''本阶段只审查{component}。阅读材料路径和模式见 {out/'materials-state.json'}。
先读各侧目录，再读该组成正文。目录部分降级时使用已保留的节点，并从全文或原件补读 scope_gaps 中的组成。某侧目录路径为空时直接使用原件路径和Skill工具补读该侧。
协议书完整核查并回读重点清单。协议书只比较引用文字，整份附件增减与附件表格字段交给附件阶段。
附件差异仅报告清单增减和表格固定字段名变化，普通正文用于核实归属、用途和位置。实际附出的空白表或仅标题的保函仍计入清单。清单核实后，无同用途对应项时逐份写 attachment_added 或 attachment_missing 候选到 differences，供反向阶段核查。担保约定为“不要求”或“/”不取消清单差异。回读全文中节点首尾相邻块，避免截掉续文。附件正文缺口另记 coverage/pending。只有清单边界、归属或用途对应本身不明确时，才将附件增减列为待核。通用条款已核实未附正文时记录覆盖缺口后结束该组成。
先双向逐项核对双方对应小节、角色下的固定字段和前后原文，从模板查合同的删除与改写，从合同查模板的新增与改写。确认字段对应后，仅依据原招标模板的下划线、已确认空栏或填写占位判断填写值是否排除。合同侧下划线仅作原文展示，无需判断是否可排除。批量排除填写值时，模板证据须覆盖每项；合同独有的固定字段名应登记新增。纯全半角、无影响的纯编号、同格换行均忽略。
同段有多项变化时分别登记，可共用完整引文。总价下的不含税金额、税额及所列税率若仅说明填入总价的构成，可记 exclusions。段末独立的税率调整或付款规则单独判断，字段名改写单独登记。
双方同一位置有对应原文且仅局部文字改写，使用 fixed_change。固定句疑似整项增删且尚待回查时，可在 pending 登记 id、description、clause、component、candidate_kind、candidate_quote，以及原句所在侧 location 的 block 或连续 block_ids。
新增删除在本组成初审后立即反查。写 {folder/'comparison.json'}，用1.0五数组，本阶段id以{key}-开头。
coverage声明component={component}，记录范围、已核实部分及缺口。及时保存，完成后回读。'''
            await stage(key, message)
            reports[key] = await load_report(folder/'comparison.json', component, key)
            if not any(r.get('component')==component for r in reports[key]['coverage']):
                reports[key]['status'] = 'partial'
                reports[key]['coverage'].append({'component': component, 'description': '阶段覆盖说明不完整，保留已有候选。'})
        merged = reports[key]
        initial_reports[key] = merged
        dump(folder/'comparison.accepted.json', merged)
        dump(folder/'comparison.json', merged)
        reverse_stage = key + '-reverse'
        candidates = [r['id'] for r in merged['differences'] if r['kind'] in REVERSE_KINDS]
        pending_candidates = pending_reverse_candidates(merged, module, indices)
        budget_exhausted = getattr(args, '_review_budget_exhausted', False)
        log(2, '已整理反向核查候选', 'structured.reverse_candidates', stage=reverse_stage,
            differences=len(candidates), pending=len(pending_candidates),
            status='skipped_budget' if budget_exhausted else 'ready' if candidates or pending_candidates else 'empty')
        returned = False
        if (candidates or pending_candidates) and not budget_exhausted:
            returned = await stage(reverse_stage, f'''候选在 {folder/'comparison.json'}。核查 differences 中的增删候选 {json.dumps(candidates)}，以及 pending 中的可定位增删候选 {json.dumps(list(pending_candidates))}。
双方实际材料路径见materials-state.json。新增查模板，删除查合同，附件增减查附件范围。
用 {script} --package 对方材料路径 --component 对应组成 --search 原句或片段 --result 新回执文件检索，并回读MD上下文。
同一查询和范围可复用真实回执。整项增删须覆盖缺失侧对应范围，允许补查其他组成；零命中结合范围和邻文解释。
保存 {folder/'reverse_checks.json'}，结构{{"checks":[{{"id":"候选id","side":"template或contract","component":"对应组成","searched_nodes":["实际查过的节点id"],"decision":"confirmed/withdrawn/unresolved","reason":"核查依据","searches":[脚本完整回执]}}]}}。
发现候选其实是双方同一小节、同一角色的局部固定文字改写时，用 change_scope=paired_text，evidence 提供双方原文及已核实的 block 或连续 block_ids；宿主核对后按 fixed_change 交付。附件仍按清单和表格字段名口径判断。
pending 候选按 candidate_kind 指示查询方向，确认或撤回时至少提供一次对应组成内的脚本回执。自行选择查询词并结合上下文判断，可补充跨组成检索。此类候选只写回执，宿主据此处理结果。证据不足时记 unresolved 并写明缺口。
确认候选时，在回执的 evidence 对象记录发现需要修正的 clause、template_location、template_quote、contract_location、contract_quote，宿主验收后回写。核对双方引文、位置和标题。缺失侧以同小节、同角色的相邻原文定位。对原 differences 候选更新 {folder/'comparison.json'} 中错位的条款标题、位置和引文，撤回误报留exclusions，其他记录保留。结束后回读。''')
        final = await load_report(folder/'comparison.json', component, reverse_stage) if returned else merged
        verifying = monotonic()
        final, audit = reconcile_reverse(folder, module, indices, merged, final, pending_candidates,
                                         accept_receipts=returned)
        log(2, '宿主已完成反向回执校验', 'structured.host_timing', stage=reverse_stage,
            method='reconcile_reverse', method_elapsed_ms=int((monotonic() - verifying) * 1000))
        log(2, '已核对增删待核项的交付状态', 'structured.reverse_reconciled', stage=reverse_stage,
            confirmed=sum(r['id'] in pending_candidates for r in final['differences']),
            unresolved=sum(r['id'] in pending_candidates for r in final['pending']),
            withdrawn=sum(r['action'] == 'reverse_pending_withdrawn' for r in audit),
            paired_text=sum(r['action'] == 'reverse_paired_text_confirmed' for r in audit),
            unverified=sum(r['action'] == 'reverse_to_pending' for r in audit))
        reports[key] = final
        dump(folder/'comparison.confirmed.json', final)
        dump(folder/'reverse_validation.json', audit)
        audits.extend(audit)
        reverse_path = folder/'reverse_checks.json'
        if returned and reverse_path.is_file():
            try:
                rows = json.loads(reverse_path.read_text(encoding='utf-8-sig')).get('checks')
                if isinstance(rows, list):
                    all_checks.extend(rows)
            except (OSError, ValueError, AttributeError):
                pass
        dump(out/'reverse_checks.json', {'checks': all_checks})
        dump(out/'reverse_validation.json', audits)
        checkpoint()
    initial, _ = merge_reports(initial_reports, indices, module)
    dump(out/'comparison.before_reverse.json', initial)
    final = checkpoint()
    if any(d['status'] != 'returned' for d in workflow['stage_details']):
        final['status'] = 'partial'
    dump(out/'comparison.json', final)
    workflow.update(status='partial' if final['status']=='partial' else 'completed', active_stage=None,
                    elapsed_ms=int((monotonic()-began)*1000), finished_at=datetime.now(timezone.utc).isoformat())
    dump(out/'structured-run.json', workflow)
    log(2, '已保存可交付结果，未完成范围和待核项见报告', 'structured.completed', report_status=final['status'],
        differences=len(final['differences']), pending=len(final['pending']), review_elapsed_ms=workflow['elapsed_ms'])
    return response


async def review(invoke, task, args, log, repair=None):
    """保留取消、超时和意外异常发生前的检查点。"""
    try:
        return await _review(invoke, task, args, log, repair)
    except BaseException as error:
        path = args.out/'structured-run.json'
        state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        cancelled = isinstance(error, asyncio.CancelledError)
        state.update(status='cancelled' if cancelled else 'failed', error_type=type(error).__name__)
        dump(path, state)
        report_path = args.out/'comparison.json'
        status, report = inspect_delivery(report_path)
        if status == 'valid':
            report['status'] = 'partial'
            report['coverage'].append({'description': '流程中断，当前仅含中断前已交付记录。', 'stage': state.get('active_stage')})
            dump(report_path, report)
        log(2, '流程中断，已保存部分报告和停止阶段', 'structured.cancelled' if cancelled else 'structured.failed',
            'WARN' if cancelled else 'ERROR', stage=state.get('active_stage', 'unknown'),
            error_type=type(error).__name__, safe_stack=safe_stack(error))
        raise
