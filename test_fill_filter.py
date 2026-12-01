"""局部填写过滤的反例、证据绑定、快照和日志测试；不调用模型。"""

from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from fill_filter import discover_evidence, digest, filter_report, finalize


def write_contract(path, text):
    from xml.sax.saxutils import escape
    with ZipFile(path, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'+escape(text)+'</w:t></w:r></w:p></w:body></w:document>')


def report(before, after, page=91):
    return {"schema_version": "1.0", "status": "complete", "differences": [{"id": "D1", "component": "专用条款", "kind": "fixed_change",
             "clause": "17.3.3", "description": "测试文字", "template_location": {"page": page}, "contract_location": {"paragraph": 1},
             "template_quote": before, "contract_quote": after}], "pending": [], "exclusions": [], "attachment_mapping": [], "coverage": []}


class FillTests(unittest.TestCase):
    def check_case(self, markup, before, after, expected, *, page=91, blank=(), meta=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md, contract = root/"template.md", root/"signed.docx"
            md.write_text('<!-- PDF 物理页 91 -->\n'+markup, encoding="utf-8")
            write_contract(contract, after)
            if meta:
                (root/"extraction.json").write_text(json.dumps(meta), encoding="utf-8")
            result, audit = filter_report(report(before, after, page), md, contract, blank)
            self.assertEqual(result["post_filter"]["filtered_differences"], expected)
            return result, audit

    def test_underlined_formula_and_mixed_label(self):
        result, _ = self.check_case('标准：<u>金额/日*天数</u>', '标准：金额/日*天数', '标准：/', 1)
        self.assertEqual(result["exclusions"][0]["original_difference_id"], "D1")
        self.check_case('缺陷责任期限：<u>24</u>个月', '缺陷责任期限：24个月', '质量保修期限：36个月', 0)
        self.check_case('首付比例：50%', '首付比例：50%', '首付比例：60%', 0)

    def test_wrong_page_duplicate_fragment_and_unsupported(self):
        self.check_case('字段：<u>24</u>', '字段：24', '字段：36', 0, page=92)
        self.check_case('字段：<u>24</u>\n字段：<u>24</u>', '字段：24', '字段：36', 0)
        self.check_case('字段：<u>24</u>', '24', '36', 0)
        self.check_case('<table><tr><td>字段：<u>24</u></td></tr></table>', '字段：24', '字段：36', 0)
        self.check_case('字段：<u>24</u>', '字段：24', '字段：36', 0,
                        meta={"pages": [{"page": 91, "source": "vector_outlines"}]})

    def test_insertion_boundary_fixed_unit(self):
        self.check_case('工期：<u>12</u>天', '工期：12天', '工期：120天', 0)
        self.check_case('工期：<u>12</u>天', '工期：12天', '工期：32工作日', 0)
        self.check_case('工期：<u>123</u>天', '工期：123天', '工期：1023天', 1)

    def test_blank_and_slash_require_confirmed_field(self):
        for value in ('', '/'):
            self.check_case('地点：'+value, '地点：'+value, '地点：北京', 0)
            self.check_case('地点：'+value, '地点：'+value, '地点：北京', 1,
                            blank=[{"page": 91, "field": "地点", "placeholder": value, "evidence": "调用方核对原格确认为填写值"}])
        self.check_case('计算：金额/日', '计算：金额/日', '计算：金额/月', 0)
        self.check_case('付款方式如下：\n分两次付款', '付款方式如下：', '付款方式如下：新增义务', 0)

    def test_pending_exact_link_and_missing_contract_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);md=root/"template.md";contract=root/"signed.docx"
            md.write_text('<!-- PDF 物理页 91 -->\n标准：<u>金额/日</u>', encoding="utf-8")
            write_contract(contract, '标准：/')
            draft = report('标准：金额/日', '标准：/')
            pending = deepcopy(draft["differences"][0]);pending["id"] = "P1"
            draft["pending"] = [pending]
            final, _ = filter_report(draft, md, contract)
            self.assertEqual(final["pending"], [])
            write_contract(contract, '另一条原文')
            final, _ = filter_report(draft, md, contract)
            self.assertEqual(len(final["differences"]), 1)

    def test_provenance_snapshot_and_safe_failure_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/"source.pdf";md=root/"template.md";contract=root/"signed.docx"
            source.write_bytes(b'original')
            md.write_text('<!-- PDF 物理页 91 -->\n标准：<u>金额/日</u>', encoding="utf-8")
            write_contract(contract, '标准：/')
            meta=root/"extraction.json"
            meta.write_text(json.dumps({"source_sha256": digest(source), "markdown_sha256": digest(md)}), encoding="utf-8")
            self.assertEqual(discover_evidence(root, source), md)
            raw=json.dumps(report('标准：金额/日','标准：/'), ensure_ascii=False).encode('utf-8')
            (root/"comparison.json").write_bytes(raw)
            finalize(root, contract, md)
            self.assertEqual((root/"comparison.draft.json").read_bytes(), raw)
            with self.assertRaises(FileExistsError):
                finalize(root, contract, md)
            md.write_text('changed',encoding="utf-8")
            self.assertIsNone(discover_evidence(root, source))
            failed=subprocess.run([sys.executable, '-X', 'utf8', 'fill_filter.py', '--report',str(root/'comparison.draft.json'),
                                   '--template-evidence',str(root/'missing.md'),'--contract',str(contract),'--out',str(root/'new')], capture_output=True,text=True,encoding='utf-8')
            self.assertEqual(failed.returncode,1)
            self.assertIn('fill_filter.failed',failed.stderr)
            self.assertNotIn('金额/日',failed.stderr)

    def test_word_native_underlines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);evidence=root/'extraction.json';contract=root/'signed.docx'
            evidence.write_text(json.dumps({"paragraphs":[{"paragraph":2,"text":"标准：金额/日","location":None,
                     "underlines":[{"start":3,"end":7}]}]}),encoding='utf-8')
            write_contract(contract,'标准：/')
            draft=report('标准：金额/日','标准：/');draft['differences'][0]['template_location']={'paragraph':2}
            final,_=filter_report(draft,evidence,contract)
            self.assertEqual(final['differences'],[])

    def test_single_page_alias_and_clause_deleted_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);md=root/'template.md';contract=root/'signed.docx'
            md.write_text('<!-- PDF 物理页 91 -->\n标准：<u>金额/日</u>',encoding='utf-8')
            write_contract(contract,'标准：/')
            draft=report('标准：金额/日','标准：/')
            item=draft['differences'][0]
            item.update(kind='clause_deleted',template_location={'pdf_pages':'p.91'})
            final,_=filter_report(draft,md,contract)
            self.assertEqual(final['differences'],[])
            item['template_location']={'pdf_pages':'p.90–91'}
            final,_=filter_report(draft,md,contract)
            self.assertEqual(len(final['differences']),1)


if __name__ == '__main__':
    unittest.main()
