"""无网络验证审查仅一次、格式修复无工具入口及内容保留。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from review_delivery import ensure_delivery, preserve_review_content


class Response:
    def to_dict(self):
        return {"content": "仅本地保存的最终回复"}


def valid():
    return {"schema_version":"1.0","status":"partial","differences":[{
        "id":"D1","component":"专用条款","kind":"fixed_change","clause":"2.3",
        "template_location":{"page":1},"contract_location":{"paragraph":1},
        "template_quote":"原始引文","contract_quote":"合同引文","description":"既有结论"}],
        "pending":[],"exclusions":[],"coverage":[],"attachment_mapping":[]}


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def test_protected_review_fields_and_status(self):
        mutations=[lambda d:d['differences'].clear(),
                   lambda d:d['differences'][0].update(template_quote='替换原文'),
                   lambda d:d['differences'][0].update(contract_location={'paragraph':2}),
                   lambda d:d['differences'][0].update(kind='clause_deleted'),
                   lambda d:d.update(status='complete')]
        for mutation in mutations:
            original=valid();fixed=deepcopy(original);mutation(fixed)
            with self.assertRaises(ValueError):preserve_review_content(original,fixed)

    async def test_format_only_single_agent_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp);calls=[];repairs=[];events=[]
            original=valid();original.pop('schema_version')
            async def invoke(task):
                calls.append(task)
                (out/'comparison.json').write_text(json.dumps(original),encoding='utf-8')
                return Response()
            async def repair(value,hint):
                repairs.append((value,hint));result=deepcopy(value);result['schema_version']='1.0';return result
            state,_=await ensure_delivery(invoke,'原始任务',out,lambda *a,**k:events.append(k),repair=repair)
            self.assertEqual(state,'valid');self.assertEqual(len(calls),1);self.assertEqual(len(repairs),1)
            self.assertIn('报告版本必须为1.0',repairs[0][1])
            self.assertEqual(json.loads((out/'comparison.attempt-1.json').read_text()),original)
            self.assertNotIn('既有结论',str(events))

    async def test_reject_content_changes_and_bounded_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp);calls=[];repairs=[];original=valid();original.pop('schema_version')
            async def invoke(task):
                calls.append(task);(out/'comparison.json').write_text(json.dumps(original),encoding='utf-8');return Response()
            async def repair(value,hint):
                repairs.append(hint);result=valid();result['differences'][0]['description']='偷偷重审的新结论';return result
            state,_=await ensure_delivery(invoke,'任务',out,lambda *a,**k:None,repair=repair)
            self.assertEqual(state,'invalid_schema');self.assertEqual(len(calls),1);self.assertEqual(len(repairs),2)
            self.assertEqual(json.loads((out/'comparison.json').read_text()),original)
            self.assertTrue((out/'format-repair-rejected-2.json').exists())

    async def test_missing_or_invalid_json_never_restarts_review(self):
        for content in (None,'{'):
            with tempfile.TemporaryDirectory() as tmp:
                out=Path(tmp);calls=[];repairs=[]
                async def invoke(task):
                    calls.append(task)
                    if content is not None:(out/'comparison.json').write_text(content,encoding='utf-8')
                    return Response()
                async def repair(value,hint):
                    repairs.append(hint);return valid()
                state,_=await ensure_delivery(invoke,'任务',out,lambda *a,**k:None,repair=repair)
                self.assertEqual(state,'missing' if content is None else 'invalid_json')
                self.assertEqual(len(calls),1);self.assertEqual(repairs,[])

    async def test_valid_report_needs_no_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            async def invoke(task):
                (out/'comparison.json').write_text(json.dumps(valid()),encoding='utf-8');return Response()
            state,_=await ensure_delivery(invoke,'任务',out,lambda *a,**k:None)
            self.assertEqual(state,'valid')


if __name__=='__main__':unittest.main()
