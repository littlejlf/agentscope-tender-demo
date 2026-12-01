"""无网络验证交付重试、具体诊断及原上下文复用。"""

import json
from pathlib import Path
import tempfile
import unittest
from review_delivery import ensure_delivery, inspect_delivery


class Response:
    def to_dict(self):
        return {"content": "仅本地保存的最终回复"}


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_schema_failure_snapshot_and_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp);calls=[];events=[]
            async def invoke(task):
                calls.append(task)
                value={} if len(calls)==1 else {'schema_version':'1.0','status':'partial','differences':[],
                    'pending':[],'exclusions':[],'attachment_mapping':[],'coverage':[]}
                (out/'comparison.json').write_text(json.dumps(value),encoding='utf-8')
                return Response()
            state,_=await ensure_delivery(invoke,'初始任务',out,lambda *a,**kw:events.append(kw))
            self.assertEqual(state,'valid')
            self.assertEqual(json.loads((out/'comparison.attempt-1.json').read_text()),{})
            self.assertIn('报告版本必须为1.0',calls[1])
    async def test_retry_same_invoker_and_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            calls = []
            async def invoke(task):
                calls.append(task)
                if len(calls) == 2:
                    report = {"schema_version": "1.0", "status": "partial", "differences": [],
                              "exclusions": [], "pending": [], "coverage": [], "attachment_mapping": []}
                    (out/"comparison.json").write_text(json.dumps(report), encoding="utf-8")
                return Response()
            events = []
            state, _ = await ensure_delivery(invoke, "初始请求", out, lambda *a, **k: events.append((a, k)))
            self.assertEqual(state, "valid")
            self.assertEqual(len(calls), 2)
            self.assertTrue((out/"agent-final-2.json").exists())
            self.assertNotIn("仅本地保存", str(events))

    async def test_bounded_missing_and_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            calls = []
            async def invoke(task):
                calls.append(task)
                return Response()
            state, report = await ensure_delivery(invoke, "请求", out, lambda *a, **k: None)
            self.assertEqual((state, report, len(calls)), ("missing", None, 3))
            path = out/"comparison.json"
            path.write_text('{', encoding="utf-8")
            self.assertEqual(inspect_delivery(path)[0], "invalid_json")
            path.write_text('{}', encoding="utf-8")
            self.assertEqual(inspect_delivery(path)[0], "invalid_schema")


if __name__ == "__main__":
    unittest.main()
