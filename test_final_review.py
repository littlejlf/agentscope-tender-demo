"""单次交付复核的证据、验收、降级及引文展示测试。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from fill_filter import digest
from final_review import apply_exclusions, balance_report_quotes, build_candidates, review_once
from test_fill_filter import report, write_contract


class FinalReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.evidence = root/'template.md'
        self.args = SimpleNamespace(out=root, contract=root/'signed.docx', skill=None, max_iters=5)
        self.events = []

    def log(self, step, text, event, level='INFO', **fields):
        self.events.append((step, text, event, level, fields))

    def prepare(self, source, after, *, markup=None, marks=None):
        self.evidence.write_text('<!-- PDF 物理页 91 -->\n' + (markup or source), encoding='utf-8')
        write_contract(self.args.contract, after)
        if marks is not None:
            self.evidence.with_name('extraction.json').write_text(json.dumps({
                'markdown_sha256': digest(self.evidence), 'pages': [{'page': 91, 'underlines': marks}],
            }, ensure_ascii=False), encoding='utf-8')
        return report(source, after)

    def candidates(self, result):
        return build_candidates(result, self.evidence, self.args.contract, self.args.out, self.args.skill)[0]

    async def test_literal_multi_sentence_single_isolated_call_and_audit(self):
        label = '双方约定的其他工程保修责任事项：'
        source = label+'\n________。'
        target = label+'收到指令后3天内保修。逾期从保证金中扣除费用。'
        data = self.prepare(source, target, marks=[{
            'id': 'P91-01', 'literal_placeholder': True, 'kind': '空白',
            'text': '________', 'left': '', 'above': label, 'right': '。',
        }])
        data['pending'].append({'id': 'P1', 'description': '不得发送的其他证据'})
        response = {'exclude': [{'id': 'D1', 'reason': 'literal_placeholder', 'evidence': '两句均为同字段填写值'}]}
        model = AsyncMock(return_value=SimpleNamespace(content=[{'type': 'text', 'text': json.dumps(response)}]))
        model.review_requests = 0
        ledger = await review_once(data, self.evidence, self.args, model, self.log, 30)
        model.assert_awaited_once()
        messages = model.call_args.args[0]
        self.assertEqual([message['role'] for message in messages], ['system', 'user'])
        self.assertEqual(model.call_args.kwargs, {'tools': None, '_trace_purpose': 'final_review'})
        self.assertNotIn('不得发送的其他证据', messages[1]['content'])
        self.assertNotIn(label, repr(self.events))
        self.assertEqual(ledger['status'], 'completed')
        self.assertEqual(ledger['decisions'][0]['local_evidence']['template_placeholder_id'], 'P91-01')
        self.assertEqual(data['differences'], [])
        self.assertEqual(data['pending'][0]['id'], 'P1')
        self.assertEqual(data['exclusions'][0]['original_difference_id'], 'D1')
        self.assertEqual(data['difference_summary']['total'], 0)

    def test_width_literal_identifiers_and_fixed_units(self):
        data = self.prepare('（1）', '付款项目(1)', markup='付款项目（1）')
        data['differences'][0]['contract_quote'] = '(1)'
        self.assertEqual(self.candidates(data)[0]['allowed_reason'], 'width_equivalent')
        data = self.prepare('工期：________日历天', '工期：120工作日', markup='工期：<u>________</u>日历天')
        self.assertEqual(self.candidates(data), [])
        data = self.prepare('变量：A_B', '变量：A_C')
        self.assertEqual(self.candidates(data), [])
        data = self.prepare('保修：________。', '保修：三天。', marks=[])
        self.assertEqual(self.candidates(data), [])
        data = self.prepare('工期：30日历天', '工期：35日历天', markup='工期：<u>30</u>日历天')
        candidates = self.candidates(data)
        self.assertEqual(candidates[0]['allowed_reason'], 'template_underline')
        rejected = []
        decisions = apply_exclusions(data, candidates, {'exclude': [
            {'id': 'D1', 'reason': 'template_underline', 'evidence': '模板有下划线'},
            {'id': 'D2', 'reason': 'template_underline', 'evidence': '未知编号'},
        ]}, rejections=rejected)
        self.assertEqual(data['differences'], [])
        self.assertEqual(decisions[0]['original_record']['id'], 'D1')
        self.assertEqual(rejected, [{'reason': 'unknown_candidate'}])

    async def test_final_review_preserves_candidate_with_duplicate_id_and_logs_rejections(self):
        data = self.prepare('交付（%）', '交付(%)')
        original = data['differences'][0]
        data['differences'].append(dict(original, id='D2'))
        valid = {'id': 'D1', 'reason': 'width_equivalent', 'evidence': '仅字符宽度变化'}
        duplicate = dict(valid, id='D2')
        blob = json.dumps({'exclude': [valid, duplicate, duplicate]})
        model = AsyncMock(return_value=SimpleNamespace(content=[{'type': 'text', 'text': blob}]))
        model.review_requests = 0
        ledger = await review_once(data, self.evidence, self.args, model, self.log, 30)
        self.assertEqual(ledger['status'], 'completed')
        self.assertEqual([d['id'] for d in data['differences']], ['D2'])
        self.assertEqual([r['reason'] for r in ledger['rejected_entries']], ['duplicate_candidate'] * 2)
        self.assertEqual(self.events[-1][-1]['rejected'], 2)
        self.assertNotIn(valid['evidence'], repr(self.events))

    def test_block_bound_contract_evidence_supports_short_width_quote(self):
        data = self.prepare('（1）', '付款项目(1)', markup='付款项目（1）')
        row = data['differences'][0]
        row.update(contract_location={'block': 'B000001'}, contract_quote='<u>(1)</u>')
        blocks = {'B000001': {'text': '付款项目(1)', 'paragraph': 1}}
        candidates, _ = build_candidates(data, self.evidence, self.args.contract, self.args.out, self.args.skill,
                                         contract_blocks=blocks)
        self.assertEqual(candidates[0]['allowed_reason'], 'width_equivalent')

    async def test_timeout_invalid_and_exhausted_preserve_report(self):
        data = self.prepare('（1）', '(1)')
        before = deepcopy(data)
        for model, status in (
            (AsyncMock(side_effect=TimeoutError), 'timeout'),
            (AsyncMock(return_value=SimpleNamespace(content=[{'type': 'text', 'text': '{无效'}])), 'invalid_response'),
            (AsyncMock(review_requests=5), 'skipped'),
        ):
            with self.subTest(status=status):
                model.review_requests = 5 if status == 'skipped' else 0
                ledger = await review_once(data, self.evidence, self.args, model, self.log, 30)
                self.assertEqual(ledger['status'], status)
                self.assertEqual(data, before)

    def test_unclosed_cross_line_and_stray_closing_quote_tags(self):
        data = report('正文<u>甲\n乙', '丙</u>；<u>丁')
        self.assertEqual(balance_report_quotes(data), 2)
        row = data['differences'][0]
        self.assertEqual(row['template_quote'], '正文<u>甲</u>\n<u>乙</u>')
        self.assertEqual(row['contract_quote'], '丙；<u>丁</u>')
        self.assertEqual(balance_report_quotes(data), 0)

    async def test_host_final_summary_and_trace_use_final_model_call(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch

        import autonomous_compare

        data = self.prepare('付款项目（1）', '付款项目(1)')
        args = autonomous_compare.build_parser().parse_args([
            '--template', str(self.evidence), '--template-evidence', str(self.evidence),
            '--contract', str(self.args.contract), '--out', str(self.args.out/'run'),
        ])
        calls, closed = [], []

        class Model:
            def __init__(self, **_):
                async def close():
                    closed.append(True)
                self.client = SimpleNamespace(close=close)

            async def __call__(self, messages, tools=None):
                calls.append(messages)
                response = {'exclude': [{'id': 'D1', 'reason': 'width_equivalent', 'evidence': '括号仅宽度不同'}]}
                return SimpleNamespace(content=[{'type': 'text', 'text': json.dumps(response)}])

        class Agent:
            def __init__(self, **_):
                pass

            def set_console_output_enabled(self, *_):
                pass

            async def __call__(self, *_):
                (args.out/'comparison.json').write_text(json.dumps(data), encoding='utf-8')
                return SimpleNamespace(to_dict=lambda: {})

        console = StringIO()
        with (patch.object(autonomous_compare, 'get_api_key', return_value='test-secret-final'),
              patch.object(autonomous_compare, 'OpenAIChatModel', Model),
              patch.object(autonomous_compare, 'ReActAgent', Agent), redirect_stderr(console)):
            self.assertEqual(await autonomous_compare.run(args), 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(closed, [True])
        self.assertEqual(len(calls[0]), 2)
        self.assertEqual(json.loads((args.out/'comparison.json').read_text(encoding='utf-8'))['differences'], [])
        self.assertEqual(len(json.loads((args.out/'comparison.draft.json').read_text(encoding='utf-8'))['differences']), 1)
        self.assertEqual(json.loads((args.out/'final_review.json').read_text(encoding='utf-8'))['status'], 'completed')
        execution = json.loads((args.out/'run.json').read_text(encoding='utf-8'))
        self.assertEqual(execution['model_requests'], 1)
        self.assertEqual(execution['call_timing_by_stage']['final_review']['model_final_review']['calls'], 1)
        self.assertIn('event=final_review.completed', console.getvalue())
        self.assertNotIn('付款项目', console.getvalue())
        self.assertNotIn('test-secret-final', console.getvalue())
