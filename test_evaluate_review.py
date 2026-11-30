"""评分边界测试；不连接模型，不读取真实合同。"""

from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from evaluate_review import digest, run, score


def fixtures():
    def prediction(ident):
        return {"id": ident, "component": "专用条款", "kind": "fixed_change", "clause": "2.3",
                "template_location": {"page": 1}, "contract_location": {"paragraph": 1},
                "template_quote": "原固定文字", "contract_quote": "修改文字", "description": "固定文字变化"}
    report = {"schema_version": "1.0", "status": "partial", "differences": [prediction("P1"), prediction("P2"), prediction("P3")],
              "pending": [{"id": "Q1", "description": "待核文字"}], "exclusions": [], "coverage": [], "attachment_mapping": []}
    answer = {"project": "合成案例", "expected_difference_count": 2, "expected_differences": [{"id": "A1"}, {"id": "A2"}]}
    adjudication = {"matches": [{"prediction_id": "P1", "answer_id": "A1", "reason": "证据一致"}],
                    "false_positives": [{"prediction_id": "P2", "reason": "正常填写误报"}],
                    "duplicates": [{"prediction_id": "P3", "duplicate_of": "P1", "reason": "同一改动重复报告"}],
                    "false_negatives": ["A2"], "pending_matches": [{"pending_id": "Q1", "answer_id": "A2", "reason": "仅待核未确认"}]}
    return report, answer, adjudication


class ScoringTests(unittest.TestCase):
    def test_metrics_duplicates_and_pending(self):
        metrics, errors = score(*fixtures())
        self.assertEqual((metrics["tp"], metrics["fp"], metrics["fn"]), (1, 2, 1))
        self.assertAlmostEqual(metrics["precision"], 1/3)
        self.assertEqual(metrics["recall"], .5)
        self.assertAlmostEqual(metrics["f1"], .4)
        self.assertEqual({e["error_type"] for e in errors}, {"false_positive", "false_negative", "duplicate", "pending_hit"})

    def test_empty_predictions(self):
        report, answer, adj = fixtures()
        report["differences"] = []
        adj.update(matches=[], false_positives=[], duplicates=[], false_negatives=["A1", "A2"])
        metrics, _ = score(report, answer, adj)
        self.assertIsNone(metrics["precision"])
        self.assertEqual((metrics["recall"], metrics["f1"]), (0, 0))

    def test_reject_incomplete_duplicate_or_unknown_ids(self):
        for mutation in (lambda a: a["false_positives"].clear(),
                         lambda a: a["matches"].append(deepcopy(a["matches"][0])),
                         lambda a: a["false_negatives"].clear(),
                         lambda a: a["duplicates"][0].update(duplicate_of="unknown")):
            report, answer, adj = fixtures()
            mutation(adj)
            with self.assertRaises(ValueError):
                score(report, answer, adj)

    def test_draft_completion_hash_guard_and_safe_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report, answer, adj = fixtures()
            for name, data in (("report", report), ("answer", answer)):
                (root/f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
            args = SimpleNamespace(report=root/"report.json", answer=root/"answer.json", out=root/"draft",
                                   adjudication=None, run=None, format="pdf")
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                self.assertEqual(run(args), 2)
                draft = json.loads((args.out/"adjudication.draft.json").read_text(encoding="utf-8"))
                draft.update(adj, unreviewed_prediction_ids=[])
                args.adjudication = root/"judged.json"
                args.adjudication.write_text(json.dumps(draft), encoding="utf-8")
                args.out = root/"scored"
                self.assertEqual(run(args), 0)
                self.assertTrue((args.out/"errors.jsonl").exists())
                args.out = root/"rejected"
                report["status"] = "complete"
                args.report.write_text(json.dumps(report), encoding="utf-8")
                self.assertEqual(run(args), 1)
                self.assertFalse(args.out.exists())
                args.report.write_text('{"secret":"DO_NOT_LOG_THIS"}', encoding="utf-8")
                self.assertEqual(run(args), 1)
                self.assertFalse(args.out.exists())
            self.assertNotIn("DO_NOT_LOG_THIS", log.getvalue())
            self.assertNotIn("原固定文字", log.getvalue())
            self.assertIn("evaluation.completed", log.getvalue())
            self.assertIn("evaluation.rejected", log.getvalue())


if __name__ == "__main__":
    unittest.main()
