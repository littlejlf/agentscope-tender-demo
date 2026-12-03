"""结构化材料与阶段协议测试；假模型仅验证编排，不能声称语义联调成功。"""
import asyncio
import contextlib
import io
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from structured_workflow import empty_report, material_reader, review, validate_packages, reconcile_reverse
from structured_workflow import filter_materials, merge_reports, pending_reverse_candidates, validate_reverse
from fill_filter import discover_evidence,filter_report
from test_fill_filter import report,write_contract

SKILL=Path(__file__).resolve().parent/'skills/tender-contract-compare'


def pdf_fixture(root,name='extract',pages=None):
    folder=root/name;folder.mkdir()
    source=root/(name+'.pdf');source.write_bytes(b'fixture original '+name.encode())
    pages=pages or [(1,'采购说明\n信息项A：采购登记中心'),(2,'附件一：合同协议书\n群体工程应附一览表。\n详细承包范围见第五章。'),(3,'通用合同条款\n固定约定。'),(4,'专用合同条款\n付款清单（8）发包人在收到进度款付款单后，\n按照发包人确认的当期应当支付工程进度款。'),(5,'附件二：材料表\n<table><tr><td>交货<br>方式</td><td>数量</td></tr><tr><td></td><td></td></tr></table>')]
    md=folder/'template.md';md.write_text('\n'.join(f'<!-- PDF 物理页 {n} -->\n{text}' for n,text in pages),encoding='utf-8')
    (folder/'extraction.json').write_text(json.dumps({'source_path':str(source),'source_sha256':sha256(source.read_bytes()).hexdigest(),'markdown_sha256':sha256(md.read_bytes()).hexdigest(),'pages':[{'page':n,'source':'text','underlines':[]} for n,_ in pages]}),encoding='utf-8')
    return source,folder


def scope_for(module,extract):
    _,blocks=module.blocks_from(extract)
    nodes=[]
    for page,component in [(2,'协议书'),(3,'通用条款'),(4,'专用条款'),(5,'附件')]:
        selected=[b for b in blocks if b['page']==page]
        nodes.append({'id':'part'+str(page),'title':selected[0]['text'],'component':component,'status':'正文已提取','start':selected[0]['id'],'end':selected[-1]['id'],'expected_pages':[page]})
    return {'confirmed':True,'nodes':nodes,'unavailable':[]}


def write_json(path,data):path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')


def scope_with_cross_component_overlap(module, extract):
    scope = scope_for(module, extract)
    scope['nodes'] = [node for node in scope['nodes'] if node['component'] != '通用条款']
    scope['nodes'][-2]['end'] = scope['nodes'][-1]['start']
    scope['unavailable'] = [{'component': '通用条款', 'status': '仅引用',
                             'reason': '测试依据：合同章只有引用'}]
    return scope


class MaterialTests(unittest.TestCase):
    def test_fulltext_preserves_only_unambiguous_absence_with_verifiable_archive(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, extract = pdf_fixture(root, pages=[
                (2, '合同协议书'), (3, '详见通用合同条款'), (4, '专用合同条款'), (5, '附件二：材料表'),
            ])
            scope = scope_with_cross_component_overlap(module, extract)
            scope_file = root/'scope.json'
            write_json(scope_file, scope)
            package = root/'package'
            index = module.build(extract, package, scope_file)
            self.assertFalse(index['confirmed'])
            self.assertEqual([n['component'] for n in index['nodes']], ['协议书'])
            self.assertEqual(set(index['scope_gaps']), {'专用条款', '附件'})
            self.assertEqual(module.verify(package)['unavailable'], scope['unavailable'])
            self.assertEqual(index['scope_adjustments'][-1],
                             {'action': 'retain_independent_absence', 'component': '通用条款'})
            self.assertTrue(module.search(package, '合同协议书', '协议书')['scope_confirmed'])
            with self.assertRaisesRegex(ValueError, '已确认合同节点'):
                module.search(package, '材料表', '附件')

            altered = deepcopy(index)
            altered['unavailable'][0]['status'] = '原件未附'
            write_json(package/'目录.json', altered)
            with self.assertRaisesRegex(ValueError, '与原声明不一致'):
                module.verify(package)
            write_json(package/'目录.json', index)
            write_json(package/'scope.original.json', {})
            with self.assertRaisesRegex(ValueError, '摘要不一致'):
                module.verify(package)

            def without_preserved_claim(modify):
                candidate = deepcopy(scope)
                modify(candidate)
                return candidate

            original_general = scope_for(module, extract)['nodes'][1]
            variations = (
                without_preserved_claim(lambda s: s.update(confirmed=False)),
                without_preserved_claim(lambda s: s['unavailable'][0].update(status='未确认')),
                without_preserved_claim(lambda s: s['unavailable'][0].update(reason=' ')),
                without_preserved_claim(lambda s: s['unavailable'].extend(deepcopy(s['unavailable']))),
                without_preserved_claim(lambda s: s['nodes'].append(original_general)),
                without_preserved_claim(lambda s: s['nodes'][0].update(start='B999999')),
            )
            for number, candidate in enumerate(variations):
                with self.subTest(number=number):
                    destination = root/f'variant-{number}'
                    write_json(scope_file, candidate)
                    module.build(extract, destination, scope_file)
                    self.assertEqual(module.verify(destination)['unavailable'], [])

    def test_filter_uses_verified_template_nodes_with_contract_index_missing(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template, extraction = pdf_fixture(root, 'template', pages=[
                (2, '合同协议书\n规格：<u>24</u>件'), (3, '详见通用合同条款'),
                (4, '专用合同条款'), (5, '附件二：材料表'),
            ])
            contract = root/'signed.docx'
            write_contract(contract, '规格：36件')
            scope = root/'scope.json'
            write_json(scope, scope_with_cross_component_overlap(module, extraction))
            package = root/'materials/template'
            index = module.build(extraction, package, scope)
            # 过滤只消费原提取与范围绑定证据，阅读用节点MD可以由宿主另行恢复。
            (package/index['nodes'][0]['file']).write_text('损坏的阅读视图', encoding='utf-8')
            self.assertTrue(module.search(package, '规格', '协议书')['scope_confirmed'])
            args = SimpleNamespace(out=root, skill=SKILL, template=template, contract=contract)
            evidence, indices = filter_materials(args)
            self.assertEqual(list(indices), ['template'])
            self.assertEqual(evidence, package/'confirmed-evidence/template.md')
            data = report('规格：24件', '规格：36件')
            data['differences'][0]['template_location'] = {'block': 'B000002'}
            final, _ = filter_report(data, evidence, contract)
            self.assertEqual(len(final['exclusions']), 1)
            data['differences'][0]['template_location'] = {'block': 'B000003'}
            final, _ = filter_report(data, evidence, contract)
            self.assertEqual(len(final['differences']), 1)

    def test_cross_page_anchors_bound_filter_and_pending_quote(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, extraction = pdf_fixture(root, pages=[
                (2, '合同协议书\n规格：<u>24</u>'), (3, '件，按期交付。'),
            ])
            scope = root/'scope.json'
            scope_json = {
                'confirmed': True,
                'nodes': [{'id': 'agreement', 'title': '协议书', 'component': '协议书',
                           'status': '正文已提取', 'start': 'B000001', 'end': 'B000003',
                           'expected_pages': [2, 3]}],
                'unavailable': [],
            }
            write_json(scope, scope_json)
            package = root/'package'
            index = module.build(extraction, package, scope)
            contract = root/'signed.docx'
            write_contract(contract, '规格：36件，按期交付。')
            original = '规格：24件，按期交付。'
            data = report(original, '规格：36件，按期交付。')
            location = {'block_ids': ['B000002', 'B000003']}
            data['differences'][0]['template_location'] = location
            final, _ = filter_report(data, package/index['filter_evidence_file'], contract)
            self.assertEqual(len(final['exclusions']), 1)

            data = empty_report()
            data['pending'] = [dict(id='p1', component='协议书', clause='交付约定',
                                    description='回查是否缺少', candidate_kind='clause_deleted',
                                    candidate_quote=original, template_location=location)]
            candidates = pending_reverse_candidates(data, module, {'template': index, 'contract': index})
            self.assertEqual(candidates['p1']['template_location']['block_ids'], location['block_ids'])
            self.assertEqual(candidates['p1']['template_location']['page'], 2)
            data['pending'][0]['template_location'] = {'block_ids': ['B000001', 'B000003']}
            self.assertEqual(pending_reverse_candidates(data, module, {'template': index, 'contract': index}), {})

    def test_search_cli_saves_receipt_without_query_in_logs(self):
        module=material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);_,extract=pdf_fixture(root);scope=root/'scope.json';write_json(scope,scope_for(module,extract))
            module.build(extract,root/'package',scope)
            query='群体工程应附一览表'
            command=[sys.executable,'-X','utf8',str(SKILL/'scripts/review_materials.py'),'--package',str(root/'package'),'--component','协议书','--search',query,'--result',str(root/'receipt.json')]
            result=subprocess.run(command,capture_output=True,text=True,encoding='utf-8')
            self.assertEqual(result.returncode,0,result.stderr);self.assertIn('materials.searched',result.stderr)
            self.assertNotIn(query,result.stdout+result.stderr)
            self.assertTrue(json.loads((root/'receipt.json').read_text(encoding='utf-8'))['hits'])
            rejected=subprocess.run(command,capture_output=True,text=True,encoding='utf-8')
            self.assertEqual(rejected.returncode,1);self.assertIn('materials.failed',rejected.stderr);self.assertNotIn(query,rejected.stderr)

    def test_md_page_lines_short_sentences_and_scoped_reverse_search(self):
        module=material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);_,extract=pdf_fixture(root)
            scope=root/'scope.json';write_json(scope,scope_for(module,extract))
            index=module.build(extract,root/'material',scope)
            module.verify(root/'material')
            text=(root/'material/全文.md').read_text(encoding='utf-8').splitlines()
            for block in index['blocks']:
                a,b=block['md_lines'];self.assertEqual('\n'.join(text[a-1:b]),block['text'])
            self.assertIn('群体工程',(root/'material/协议书重点.md').read_text(encoding='utf-8'))
            self.assertEqual(module.search(root/'material','采购登记中心','协议书')['hits'],[])
            receipt=module.search(root/'material','（8）发包人在收到进度款付款单后，按照发包人确认的当期应当支付工程进度款。','专用条款')
            self.assertEqual(len(receipt['hits']),1)
            self.assertEqual(receipt['hits'][0]['page'],4)
            filtered=(root/'material/confirmed-evidence/template.md').read_text(encoding='utf-8')
            self.assertNotIn('采购登记中心',filtered)
            self.assertIn('<!-- PDF 物理页 2 -->',filtered)
            altered=deepcopy(index);altered['blocks'][0]['md_lines']=[1,1]
            write_json(root/'material/目录.json',altered)
            with self.assertRaisesRegex(ValueError,'MD行号与正文'):module.verify(root/'material')
            write_json(root/'material/目录.json',index)
            node=root/'material'/index['nodes'][0]['file'];node.write_text('tampered',encoding='utf-8')
            with self.assertRaises(ValueError):module.verify(root/'material')

    def test_missing_page_refuses_complete_scope_and_keeps_explicit_gap(self):
        module=material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);_,extract=pdf_fixture(root)
            scope=scope_for(module,extract);scope['nodes'][0]['expected_pages']=[2,58]
            with self.assertRaisesRegex(ValueError,'未提取'):module.validate_scope(scope,module.blocks_from(extract)[1],module.blocks_from(extract)[0])
            scope['nodes'][0]['status']='提取不完整'
            nodes,_=module.validate_scope(scope,module.blocks_from(extract)[1],module.blocks_from(extract)[0])
            self.assertEqual(nodes[0]['missing_pages'],[58])

    def test_only_title_attachment_and_word_table_cells_preserve_evidence(self):
        module=material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);extract=root/'extract';extract.mkdir()
            rows=[{'paragraph':1,'text':'合同协议书','underlines':[],'location':None},
                  {'paragraph':2,'text':'附件二：担保格式','underlines':[],'location':None},
                  {'paragraph':3,'text':'交货方式','underlines':[],'location':{'table':1,'row':1,'column':1}}]
            write_json(extract/'extraction.json',{'source_sha256':'source','paragraphs':rows,'tables':[],'pending':[]})
            scope={'confirmed':True,'nodes':[{'id':'a','component':'协议书','title':'协议书','status':'正文已提取','start':'B000001','end':'B000001'},
                {'id':'b','component':'附件','title':'附件二','status':'仅标题','start':'B000002','end':'B000003'}],
                'unavailable':[{'component':c,'status':'原件未附','reason':'原卷核实仅引用'} for c in ('通用条款','专用条款')]}
            s=root/'scope.json';write_json(s,scope);index=module.build(extract,root/'package',s)
            text=(root/'package/附件/b.md').read_text(encoding='utf-8')
            self.assertIn('仅标题',text);self.assertIn('单元格',text);self.assertIn('交货方式',text)
            data=json.loads((root/'package/目录.json').read_text(encoding='utf-8'));data['blocks'][0]['text']='伪造'
            write_json(root/'package/目录.json',data)
            with self.assertRaisesRegex(ValueError,'索引正文'):module.verify(root/'package')


class EvidenceTests(unittest.TestCase):
    def test_merge_disjoint_ranges_keep_overlap_conflicts_and_cache_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'original.pdf';source.write_bytes(b'original')
            def extract(name,pages):
                _,folder=pdf_fixture(root,name,pages)
                meta=json.loads((folder/'extraction.json').read_text(encoding='utf-8'));meta['source_sha256']=sha256(source.read_bytes()).hexdigest();write_json(folder/'extraction.json',meta)
                return folder
            extract('one',[(56,'字段：<u>24</u>个月')]);two=extract('two',[(57,'其他固定内容')])
            diag={};merged=discover_evidence(root,source,diag)
            self.assertTrue(merged);self.assertEqual(diag['evidence_discovery'],'merged_compatible_pages')
            self.assertEqual(discover_evidence(root,source),merged)
            meta=json.loads(merged.with_name('extraction.json').read_text(encoding='utf-8'));meta['pages'][0]['source']='changed';write_json(merged.with_name('extraction.json'),meta)
            with self.assertRaises(ValueError):discover_evidence(root,source)
            # 使用新根，证明真实同页冲突不会选择其中一份。
            conflict=root/'conflict';conflict.mkdir()
            for name,text in [('a','值：<u>24</u>'),('b','值：24')]:
                _,folder=pdf_fixture(conflict,name,[(56,text)])
                data=json.loads((folder/'extraction.json').read_text(encoding='utf-8'));data['source_sha256']=sha256(source.read_bytes()).hexdigest();write_json(folder/'extraction.json',data)
            self.assertIsNone(discover_evidence(conflict,source))

    def test_report_html_and_long_fragment_do_not_promote_report_masks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);md=root/'template.md';contract=root/'contract.docx'
            md.write_text('<!-- PDF 物理页 91 -->\n监理人应全面履职，<u>及时、公正、合理的处理</u>\n<u>合同事宜。</u>',encoding='utf-8')
            write_contract(contract,'及时、公正、合理地处理合同事宜。')
            draft=report('<u>及时、公正、合理的处理合同事宜。</u>','及时、公正、合理地处理合同事宜。')
            result,_=filter_report(draft,md,contract);self.assertEqual(result['differences'],[])
            md.write_text('<!-- PDF 物理页 91 -->\n标准：金额/日',encoding='utf-8');write_contract(contract,'标准：/')
            result,_=filter_report(report('标准：<u>金额/日</u>','标准：/'),md,contract)
            self.assertEqual(len(result['differences']),1)


class WorkflowTests(unittest.TestCase):
    def test_paired_text_uses_two_verified_anchors_and_extra_search_is_allowed(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            indices = {}
            originals = {'template': '提交书面通知。', 'contract': '提交书面和电子通知。'}
            for side, original in originals.items():
                _, extract = pdf_fixture(root, side, [(2, '合同协议书'), (3, '通用条款'), (4, '专用条款'),
                                                       (5, original), (6, '附件三：保函格式')])
                scope = scope_for(module, extract)
                scope['nodes'].append({'id': 'title-only', 'component': '附件', 'title': '保函格式',
                                       'status': '仅标题', 'start': 'B000005', 'end': 'B000005',
                                       'expected_pages': [6]})
                scope_file = root/f'{side}.scope.json'
                write_json(scope_file, scope)
                module.build(extract, root/f'{side}-package', scope_file)
                indices[side] = module.verify(root/f'{side}-package')
            before = report(originals['template'], originals['contract'])
            change = before['differences'][0]
            change.update(kind='clause_added', component='附件')
            receipt = {'id': change['id'], 'side': 'template', 'component': '附件', 'decision': 'confirmed',
                       'reason': '同一位置原文存在局部改写', 'change_scope': 'paired_text',
                       'searched_nodes': ['part5'], 'searches': [module.search(root/'template-package', '书面通知', '附件')],
                       'evidence': {f'{s}_{key}': value for s, original in originals.items()
                                    for key, value in [('location', {'block': 'B000004', 'page': 5}), ('quote', original)]}}
            write_json(root/'reverse_checks.json', {'checks': [receipt]})
            result, audit = reconcile_reverse(root, module, indices, before, before)
            self.assertEqual(result['differences'][0]['kind'], 'fixed_change')
            self.assertEqual(audit[0]['action'], 'reverse_paired_text_confirmed')
            invalid = deepcopy(receipt)
            invalid['evidence']['template_location']['block'] = 'B000005'
            with self.assertRaisesRegex(ValueError, '双侧定位'):
                validate_reverse(root, module, indices, before, before, [invalid])

            change['kind'] = 'attachment_added'
            receipt.pop('change_scope')
            receipt['searched_nodes'] = ['part5', 'title-only', 'part2']
            validate_reverse(root, module, indices, before, before, [receipt])
            receipt['searched_nodes'].remove('title-only')
            with self.assertRaisesRegex(ValueError, '全部节点'):
                validate_reverse(root, module, indices, before, before, [receipt])
            for index in indices.values():
                index['extraction_status'] = 'complete'
            complete = empty_report()
            complete['status'] = 'complete'
            combined, _ = merge_reports({'attachments': complete}, indices, module)
            self.assertEqual(combined['status'], 'complete')

    def exercise(self, bad_receipt=False, partial=False, attachment_status=None):
        module=material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);template,te=pdf_fixture(root,'template');contract,ce=pdf_fixture(root,'contract')
            out=root/'out';out.mkdir();args=SimpleNamespace(template=template,contract=contract,out=out,skill=SKILL)
            calls=[];logs=[]
            class Response:
                def to_dict(self):return {'content':'完成'}
            async def invoke(message):
                calls.append(message)
                if len(calls)==1:
                    for role,extract in [('template',te),('contract',ce)]:
                        declared=scope_for(module,extract)
                        if partial and role=='template':declared['nodes'][0]['status']='提取不完整'
                        if attachment_status and role == 'template':
                            declared['nodes'][-1]['status'] = attachment_status
                        scope=root/(role+'-scope.json');write_json(scope,declared);module.build(extract,out/'materials'/role,scope)
                elif not message.startswith('候选在 '):
                    key,component=(('agreement','协议书'),('general','通用条款'),('special','专用条款'),('attachments','附件'))[sum(m.startswith('本阶段只审查') for m in calls)-1]
                    data={'schema_version':'1.0','status':'complete','differences':[],'pending':[],'exclusions':[],'attachment_mapping':[],'coverage':[{'component':component,'description':'已核该组成'}]}
                    if component == ('附件' if attachment_status else '协议书'):
                        row = report('', '确实新增的文字')['differences'][0]
                        row.update(id=f'{key}-D1', component=component,
                                   kind='attachment_added' if attachment_status else 'clause_added')
                        data['differences'] = [row]
                    write_json(out/'review_sections'/key/'comparison.json',data)
                else:
                    component = '附件' if attachment_status else '协议书'
                    key = 'attachments' if attachment_status else 'agreement'
                    receipt=module.search(out/'materials/template','确实新增的文字',component)
                    if bad_receipt:receipt.pop('hits')
                    write_json(out/'review_sections'/key/'reverse_checks.json',{'checks':[{'id':f'{key}-D1','side':'template','component':component,'searched_nodes':['part5' if attachment_status else 'part2'],'decision':'confirmed','reason':'完整回读对应节点后核定','searches':[receipt], 'evidence': {'clause': '反查修正标题', 'template_location': {'page': 2}}}]})
                return Response()
            async def run():return await review(invoke,'task',args,lambda *a,**k:logs.append((a,k)))
            asyncio.run(run())
            self.assertEqual(len(calls),6)
            final=json.loads((out/'comparison.json').read_text(encoding='utf-8'))
            pending = bad_receipt or partial or attachment_status in ('仅引用', '提取不完整')
            self.assertEqual(len(final['differences']), 0 if pending else 1)
            self.assertEqual(len(final['pending']), 1 if pending else 0)
            if not pending:
                self.assertEqual(final['differences'][0]['clause'], '反查修正标题')
                self.assertEqual(final['differences'][0]['template_location'], {'page': 2})
            state=json.loads((out/'structured-run.json').read_text(encoding='utf-8'))
            self.assertEqual(state['status'],'partial')
            self.assertTrue(all('stage_elapsed_ms' in d for d in state['stage_details']))
            validate_packages(args)

    def test_attachment_reverse_receipt_component_mismatch_is_local_pending(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, template_extract = pdf_fixture(root, 'template')
            _, contract_extract = pdf_fixture(root, 'contract')
            template_scope = root / 'template-scope.json'
            contract_scope = root / 'contract-scope.json'
            write_json(template_scope, scope_for(module, template_extract))
            write_json(contract_scope, scope_for(module, contract_extract))
            out = root / 'out'; out.mkdir()
            module.build(template_extract, out / 'materials' / 'template', template_scope)
            module.build(contract_extract, out / 'materials' / 'contract', contract_scope)
            write_json(out / 'materials-state.json', {
                'template': {'mode': 'confirmed', 'path': 'materials/template'},
                'contract': {'mode': 'confirmed', 'path': 'materials/contract'},
            })
            template_block = module.verify(out / 'materials' / 'template')['nodes'][-1]['block_ids'][0]
            row = {
                'id': 'attachments-M1', 'component': '协议书', 'kind': 'attachment_missing',
                'clause': '附件二', 'description': '附件候选',
                'template_location': {'block': template_block, 'page': 5},
                'contract_location': {'absence_evidence': '合同附件范围'},
                'template_quote': '附件二：材料表', 'contract_quote': '',
            }
            before = {'schema_version': '1.0', 'status': 'complete', 'differences': [row],
                      'pending': [], 'exclusions': [], 'attachment_mapping': [], 'coverage': []}
            after = deepcopy(before)
            write_json(out / 'reverse_checks.json', {'checks': [{
                'id': row['id'], 'side': 'contract', 'component': '协议书',
                'searched_nodes': ['part2'], 'decision': 'confirmed', 'reason': '模型误把附件回执归入协议书',
                'searches': [],
            }]})
            result, audit = reconcile_reverse(out, module, {
                'template': module.verify(out / 'materials' / 'template'),
                'contract': module.verify(out / 'materials' / 'contract'),
            }, before, after)
            self.assertEqual(result['status'], 'partial')
            self.assertEqual(result['differences'], [])
            self.assertEqual(result['pending'][0]['id'], row['id'])
            self.assertTrue(any(x['action'] == 'reverse_to_pending' for x in audit))

    def test_missing_material_directories_still_runs_component_stages(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template, _ = pdf_fixture(root, 'template')
            contract, _ = pdf_fixture(root, 'contract')
            out = root / 'out'; out.mkdir()
            args = SimpleNamespace(template=template, contract=contract, out=out, skill=SKILL)
            calls = []

            class Response:
                def to_dict(self):
                    return {'content': 'completed'}

            async def invoke(message):
                calls.append(message)
                if len(calls) >= 2:
                    component = [('协议书'), ('通用条款'), ('专用条款'), ('附件')][len(calls) - 2]
                    key = ['agreement', 'general', 'special', 'attachments'][len(calls) - 2]
                    folder = out / 'review_sections' / key
                    folder.mkdir(parents=True, exist_ok=True)
                    write_json(folder / 'comparison.json', {
                        'schema_version': '1.0', 'status': 'complete', 'differences': [],
                        'pending': [], 'exclusions': [], 'attachment_mapping': [],
                        'coverage': [{'component': component, 'description': '阶段完成'}],
                    })
                return Response()

            async def run():
                return await review(invoke, 'task', args, lambda *a, **k: None)

            asyncio.run(run())
            self.assertEqual(len(calls), 5)
            state = json.loads((out / 'materials-state.json').read_text(encoding='utf-8'))
            self.assertIsNone(state['template']['path'])
            self.assertIsNone(state['contract']['path'])
            final = json.loads((out / 'comparison.json').read_text(encoding='utf-8'))
            self.assertEqual(final['status'], 'partial')
            self.assertEqual(len(final['coverage']), 4)

    def test_serial_review_skips_preserved_general_absence_only(self):
        module = material_reader(SKILL)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            template, template_extract = pdf_fixture(root, 'template', pages=[
                (2, '合同协议书'), (3, '详见通用合同条款'), (4, '专用合同条款'), (5, '附件二：材料表'),
            ])
            contract, contract_extract = pdf_fixture(root, 'contract')
            out = root/'out'
            out.mkdir()
            args = SimpleNamespace(template=template, contract=contract, out=out, skill=SKILL)
            reviewed = []
            skipped = []

            async def invoke(message):
                if not reviewed:
                    self.assertIn('准备', message)
                    scopes = out/'scopes'
                    scopes.mkdir()
                    # 用同源提取重建模板目录，复现真实运行的降级路径。
                    write_json(scopes/'template.json', scope_with_cross_component_overlap(module, template_extract))
                    write_json(out/'material-inputs.json', {'template': {'extraction': str(template_extract)}})
                    write_json(scopes/'contract.json', scope_for(module, contract_extract))
                    module.build(contract_extract, out/'materials/contract', scopes/'contract.json')
                    reviewed.append('prepare')
                else:
                    key, component = [('agreement', '协议书'), ('special', '专用条款'),
                                      ('attachments', '附件')][len(reviewed) - 1]
                    self.assertIn(f'本阶段只审查{component}', message)
                    folder = out/'review_sections'/key
                    write_json(folder/'comparison.json', {
                        'schema_version': '1.0', 'status': 'complete', 'differences': [],
                        'pending': [], 'exclusions': [], 'attachment_mapping': [],
                        'coverage': [{'component': component, 'description': '阶段完成'}],
                    })
                    reviewed.append(key)
                return SimpleNamespace(to_dict=lambda: {'content': 'completed'})

            def log(step, message, event, level='INFO', **fields):
                self.assertNotIn('合同章只有引用', message + str(fields))
                if event == 'structured.stage_skipped':
                    skipped.append(fields)

            asyncio.run(review(invoke, 'task', args, log))
            self.assertEqual(reviewed, ['prepare', 'agreement', 'special', 'attachments'])
            self.assertEqual(skipped, [{'component': '通用条款', 'reason_code': 'body_unavailable',
                                        'absence_source': 'preserved_scope'}])
            final = json.loads((out/'comparison.json').read_text(encoding='utf-8'))
            self.assertEqual(final['status'], 'partial')
            general = next(row for row in final['coverage'] if row['component'] == '通用条款')
            self.assertEqual(general['source_scope']['template'][0]['status'], '仅引用')
            self.assertEqual(final['differences'], [])

    def test_staged_reading_and_reverse_delivery(self):self.exercise()
    def test_incomplete_search_receipt_rejected(self):self.exercise(True)
    def test_partial_range_cannot_confirm_addition(self):self.exercise(partial=True)

    def test_attachment_presence_can_use_title_only_nodes(self):
        for status in ('仅标题', '仅引用', '提取不完整'):
            with self.subTest(status=status):
                self.exercise(attachment_status=status)

    def test_reverse_stage_resolves_locatable_pending_clause(self):
        rule = '税率调整时，未付金额按新税率重新计算。'
        added_id, fixed_id, invalid_id = 'agreement-P1', 'agreement-D1', 'agreement-P2'
        module = material_reader(SKILL)
        for outcome in ('confirmed', 'model_selected_query', 'unresolved', 'withdrawn'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                shared_pages = [(3, '通用合同条款'), (4, '专用合同条款'), (5, '附件二：材料表')]
                template_line = '金额（含税）：____元。' + (rule if outcome == 'withdrawn' else '')
                contract_line = '金额：<u>100</u>元，其中不含税金额与税金合计100元。' + rule
                template, te = pdf_fixture(root, 'template', [(2, '合同协议书\n' + template_line), *shared_pages])
                contract, ce = pdf_fixture(root, 'contract', [(2, '合同协议书\n' + contract_line), *shared_pages])
                out = root / 'out'; out.mkdir()
                args = SimpleNamespace(template=template, contract=contract, out=out, skill=SKILL)
                calls, logs = [], []

                async def invoke(message):
                    calls.append(message)
                    if len(calls) == 1:
                        for role, extraction in [('template', te), ('contract', ce)]:
                            scope = root / f'{role}-scope.json'
                            write_json(scope, scope_for(module, extraction))
                            module.build(extraction, out / 'materials' / role, scope)
                    elif not message.startswith('候选在 '):
                        key, component = (('agreement', '协议书'), ('general', '通用条款'),
                                          ('special', '专用条款'), ('attachments', '附件'))[sum(m.startswith('本阶段只审查') for m in calls)-1]
                        stage = empty_report('已核该组成', component)
                        if key == 'agreement':
                            stage['differences'] = [dict(report(template_line, contract_line)['differences'][0],
                                                         id=fixed_id, component=component, clause='签约合同价')]
                            stage['exclusions'] = [{'id': 'agreement-E1', 'description': '总价构成说明'}]
                            candidate = dict(id=added_id, component=component, clause='签约合同价',
                                             candidate_kind='clause_added', candidate_quote=rule,
                                             contract_location={'block': 'B000002', 'page': 99},
                                             description='需反查模板同义约定')
                            stage['pending'] = [candidate, dict(candidate, id=invalid_id,
                                                               candidate_quote='来源正文中不存在')]
                        write_json(out / 'review_sections' / key / 'comparison.json', stage)
                    else:
                        self.assertEqual(len(calls), 3)
                        self.assertTrue(calls[-2].startswith('本阶段只审查协议书'))
                        self.assertIn(added_id, message)
                        self.assertNotIn(invalid_id, message)
                        self.assertNotIn(rule, message)
                        checks = [] if outcome == 'unresolved' else [module.search(
                            out / 'materials/template', '计价依据' if outcome == 'model_selected_query' else rule, '协议书')]
                        write_json(out / 'review_sections/agreement/reverse_checks.json', {'checks': [dict(
                            id=added_id, side='template', component='协议书', searched_nodes=['part2'],
                            decision='confirmed' if outcome == 'model_selected_query' else outcome,
                            reason='已核对原句及上下文' if checks else '模板范围缺口待确认', searches=checks,
                            evidence={'clause': '签约合同价的新增计价规则', 'template_location': {'page': 2},
                                      'template_quote': template_line})]})
                    return SimpleNamespace(to_dict=lambda: {'content': '完成'})

                asyncio.run(review(invoke, 'task', args, lambda *a, **k: logs.append((a, k))))
                final = json.loads((out / 'comparison.json').read_text(encoding='utf-8'))
                self.assertEqual(len(calls), 6)
                self.assertEqual([row['id'] for row in final['differences']],
                                 [fixed_id, added_id] if outcome in ('confirmed', 'model_selected_query') else [fixed_id])
                self.assertEqual([row['id'] for row in final['exclusions']],
                                 ['agreement-E1', added_id] if outcome == 'withdrawn' else ['agreement-E1'])
                pending = {row['id']: row for row in final['pending']}
                self.assertIn(invalid_id, pending)
                if outcome in ('confirmed', 'model_selected_query'):
                    candidate = final['differences'][-1]
                    self.assertEqual(candidate['contract_location']['page'], 2)
                    self.assertEqual(candidate['clause'], '签约合同价的新增计价规则')
                    self.assertEqual(candidate['template_quote'], template_line)
                    self.assertEqual(candidate['change_quote'], rule)
                    self.assertEqual(candidate['contract_quote'], contract_line)
                    self.assertNotIn(added_id, pending)
                elif outcome != 'withdrawn':
                    self.assertIn('verification_note', pending[added_id])
                self.assertNotIn(rule, repr(logs))

    def test_global_model_budget_stops_and_logs_without_secret(self):
        import autonomous_compare
        class Client:
            async def close(self):pass
        class Model:
            calls=0
            def __init__(self,**kwargs):self.client=Client()
            async def __call__(self,*args,**kwargs):
                Model.calls+=1
                return SimpleNamespace(content=[])
        class Agent:
            def __init__(self,**kwargs):self.model=kwargs['model']
            def set_console_output_enabled(self,*args):pass
            async def __call__(self,*args):
                for _ in range(4):await self.model()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source.pdf';source.write_bytes(b'fixture')
            args=SimpleNamespace(out=root/'output',template=source,contract=source,skill=SKILL,
                max_iters=3,timeout=30,model='fake',base_url='https://example.invalid',structured_review=True,http_transport='async')
            console=io.StringIO()
            with patch.object(autonomous_compare,'get_api_key',return_value='unit-secret'),patch.object(autonomous_compare,'OpenAIChatModel',Model),patch.object(autonomous_compare,'ReActAgent',Agent),contextlib.redirect_stderr(console):
                self.assertEqual(asyncio.run(autonomous_compare.run(args)),0)
            self.assertEqual(Model.calls,3)
            self.assertIn('review.budget_rejected',console.getvalue());self.assertNotIn('unit-secret',console.getvalue())
            self.assertEqual(json.loads((args.out/'comparison.json').read_text(encoding='utf-8'))['status'],'partial')
            self.assertEqual(json.loads((args.out/'run.json').read_text(encoding='utf-8'))['delivery_state'],'valid')


if __name__=='__main__':unittest.main()
