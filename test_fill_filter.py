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
    def check_case(self, markup, before, after, expected, *, page=91, blank=(), meta=None, contract_text=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md, contract = root/"template.md", root/"signed.docx"
            md.write_text('<!-- PDF 物理页 91 -->\n'+markup, encoding="utf-8")
            write_contract(contract, after if contract_text is None else contract_text)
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

    def test_recover_exact_continuations_and_close_template_display(self):
        middle = '监理人受发包人委托全面检查、监督和管理之职责'
        changed = middle.replace('之', '')
        prefix, suffix = '（4）负责日常监理。', '并实行严格监理。'
        result, audit = self.check_case(
            prefix + '\n<u>' + middle + '</u>\n<u>' + suffix + '</u>',
            middle, prefix + '<u>' + changed + suffix, 1,
            contract_text=prefix + changed + suffix,
        )
        self.assertEqual(result['exclusions'][0]['template_quote'], '<u>' + middle + '</u>')
        self.assertEqual(result['post_filter']['filtered_after_continuation'], 1)
        self.assertEqual(len(audit[0]['proof']['source_rows']), 3)
        self.assertEqual(audit[0]['original_record']['template_quote'], middle)

        # 模板的真实续文可补齐，合同独有的新增条件仍需要核对。
        self.check_case('<u>' + middle + '</u>\n<u>' + suffix + '</u>',
                        '<u>' + middle + '</u>', changed + suffix + '增加赔偿责任。', 0)
        # 模型自带的标签仅供显示，固定原文仍按原模板掩码判断。
        result, _ = self.check_case(middle, '<u>' + middle + '</u>', changed, 0)
        self.assertEqual(result['differences'][0]['template_quote'], middle)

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

    def test_blank_requires_confirmed_field_and_whole_slash_is_placeholder(self):
        self.check_case('地点：', '地点：', '地点：北京', 0)
        self.check_case('地点：', '地点：', '地点：北京', 1,
                        blank=[{"page": 91, "field": "地点", "placeholder": "", "evidence": "调用方核对原格确认为填写值"}])
        self.check_case('地点：/', '地点：/', '地点：北京', 1)
        self.check_case('计算：金额/日', '计算：金额/日', '计算：金额/月', 0)
        self.check_case('付款方式如下：\n分两次付款', '付款方式如下：', '付款方式如下：新增义务', 0)

    def test_whole_none_and_slash_preserve_fixed_anchors(self):
        for value in ('无', '/'):
            result, _ = self.check_case('其他约定：'+value, '其他约定：'+value, '其他约定：双方另行协商', 1)
            self.assertEqual(result['post_filter']['filtered_semantic_placeholders'], 1)
            self.assertEqual(result['exclusions'][0]['filter_reason'], 'exclude_whole_field_placeholder')
            self.check_case('约定:'+value+'。', '约定:'+value+'。', '约定:书面通知。', 1)
            self.check_case('约定：'+value+'。', '约定：'+value+'。', '约定：书面通知；', 0)
            self.check_case('其他约定：'+value, '其他约定：'+value, '其他条件：双方另行协商', 0)
            self.check_case('约定：'+value, '约定：'+value, '约定：填写值；费用：100元', 0)
            self.check_case('约定：'+value, '约定：'+value, '约定：书面通知', 0, page=92)
        self.check_case('费用：0元', '费用：0元', '费用：100元', 0)
        self.check_case('约定：无异议', '约定：无异议', '约定：存在异议', 0)
        self.check_case('费用：/日', '费用：/日', '费用：/月', 0)
        self.check_case('约定：无\n约定：无', '约定：无', '约定：填写值', 0)
        self.check_case('约定：无\n异议。', '约定：无', '约定：填写值', 0)
        self.check_case('约定：无\n费用：100元', '约定：无', '约定：填写值', 1)

    def test_word_whole_placeholder_and_linked_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);meta=root/'extraction.json';contract=root/'signed.docx'
            meta.write_text(json.dumps({'paragraphs':[{'paragraph':2, 'text':'其他约定：无',
                             'underlines':[], 'location':None}]}), encoding='utf-8')
            write_contract(contract,'其他约定：书面通知')
            draft=report('其他约定：无','其他约定：书面通知')
            draft['differences'][0].update(kind='clause_deleted', template_location={'paragraph':2})
            pending=deepcopy(draft['differences'][0]);pending['id']='P1';draft['pending']=[pending]
            final,audit=filter_report(draft,meta,contract)
            self.assertEqual(final['differences'],[])
            self.assertEqual(final['pending'],[])
            self.assertEqual(final['post_filter']['filtered_semantic_placeholders'],1)
            self.assertEqual(audit[0]['proof']['semantic_placeholder']['placeholder'],'无')
            report_path=root/'report.json';report_path.write_text(json.dumps(draft,ensure_ascii=False),encoding='utf-8')
            original_meta=meta.read_bytes()
            result=subprocess.run([sys.executable,'-X','utf8','fill_filter.py','--report',str(report_path),
                                   '--template-evidence',str(meta),'--contract',str(contract),'--out',str(root/'filtered')],
                                  capture_output=True,text=True,encoding='utf-8')
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('semantic_placeholders=1',result.stdout)
            self.assertNotIn('书面通知',result.stdout+result.stderr)
            self.assertEqual(meta.read_bytes(),original_meta)
            self.assertEqual((root/'filtered/comparison.draft.json').read_bytes(),report_path.read_bytes())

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
