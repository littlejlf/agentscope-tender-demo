"""验证DOC来源链、冲突拒绝及过滤边界；单元测试不要求安装转换器。"""

import asyncio
from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fill_filter import contract_text, discover_evidence, filter_report, norm
from test_fill_filter import report, write_contract
from word_source import digest, doc_contract_lines, prepare_doc, reader, verify_conversion


def evidence(root, source, text="标准：/", folder="prepared"):
    """构建带内容来源链的证据，用于测试文件被替换或证据被改写的反例。"""
    target = root / folder
    target.mkdir()
    converted = target / "source-converted.docx"
    write_contract(converted, text)
    parser = reader()
    data = parser.read_word(converted)
    data.update(source_sha256=digest(source), format="doc", status="complete",
                conversion={"source_sha256": digest(source), "converted_file": converted.name,
                            "converted_sha256": digest(converted), "content_signature": parser.conversion_signature(converted)})
    metadata = target / "extraction.json"
    metadata.write_text(json.dumps(data), encoding="utf-8")
    return metadata, data


class WordSourceTests(unittest.TestCase):
    def test_duplicate_pdf_evidence_and_conflicting_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "source.pdf"; source.write_bytes(b"source")
            for name in ("template_extract", "review_working/_tpl_extract"):
                folder = root / name; folder.mkdir(parents=True)
                md = folder / "template.md"; md.write_text("相同证据", encoding="utf-8")
                (folder / "extraction.json").write_text(json.dumps({"source_sha256": digest(source),
                    "markdown_sha256": digest(md), "pages": [{"page": 91}]}), encoding="utf-8")
            stats = {}
            self.assertEqual(discover_evidence(root, source, stats), root / "template_extract/template.md")
            self.assertEqual(stats["evidence_copies"], 2)
            meta = root / "review_working/_tpl_extract/extraction.json"
            data = json.loads(meta.read_text(encoding="utf-8")); data["pages"] = [{"page": 92}]
            meta.write_text(json.dumps(data), encoding="utf-8")
            self.assertIsNone(discover_evidence(root, source, stats))
            self.assertEqual(stats["evidence_discovery"], "conflicting")

    def test_original_conversion_structure_and_path_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "signed.doc"; source.write_bytes(b"original DOC test double")
            meta, original = evidence(root, source)
            converted, _ = verify_conversion(source, meta)
            self.assertEqual(contract_text(source, root), [norm("标准：/")])
            for changed in ("source", "converted", "structure", "path"):
                with self.subTest(changed=changed):
                    source_bytes = source.read_bytes(); converted_bytes = converted.read_bytes()
                    data = deepcopy(original)
                    if changed == "source": source.write_bytes(b"different")
                    if changed == "converted": converted.write_bytes(b"different")
                    if changed == "structure": data["paragraphs"][0]["text"] = "篡改证据"
                    if changed == "path": data["conversion"]["converted_file"] = "../../outside.docx"
                    meta.write_text(json.dumps(data), encoding="utf-8")
                    with self.assertRaises(ValueError): verify_conversion(source, meta)
                    source.write_bytes(source_bytes); converted.write_bytes(converted_bytes)
                    meta.write_text(json.dumps(original), encoding="utf-8")

    def test_doc_source_discovery_requires_chain_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "signed.doc"; source.write_bytes(b"DOC")
            meta, data = evidence(root, source)
            self.assertEqual(discover_evidence(root, source), meta)
            shutil.copytree(meta.parent, root / "copy")
            self.assertIsNotNone(discover_evidence(root, source))
            evidence(root, source, "标准：另一版本", "conflicting")
            self.assertIsNone(discover_evidence(root, source))
            with self.assertRaises(ValueError): doc_contract_lines(source, root)
            shutil.rmtree(root / "conflicting"); shutil.rmtree(root / "copy")
            data.pop("conversion"); meta.write_text(json.dumps(data), encoding="utf-8")
            self.assertIsNone(discover_evidence(root, source))

    def test_doc_contract_filters_fill_but_retains_fixed_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "signed.doc"; source.write_bytes(b"DOC")
            evidence(root, source)
            md = root / "template.md"
            md.write_text("<!-- PDF 物理页 91 -->\n标准：<u>金额/日</u>", encoding="utf-8")
            filtered, _ = filter_report(report("标准：金额/日", "标准：/"), md, source, evidence_root=root)
            self.assertEqual(filtered["differences"], [])
            filtered, _ = filter_report(report("标准：金额/日", "标签：/"), md, source, evidence_root=root)
            self.assertEqual(len(filtered["differences"]), 1)

    def test_failed_conversion_never_uses_adjacent_docx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "signed.doc"; source.write_bytes(b"DOC")
            write_contract(source.with_suffix(".docx"), "不要偷偷读取此副本")
            with patch("word_source.convert_doc", side_effect=ValueError("private-converter-diagnostic")):
                with self.assertRaises(ValueError):
                    prepare_doc(source, root / "prepared")
            self.assertFalse((root / "prepared").exists())
            console = (root / "prepared.console.log").read_text(encoding="utf-8")
            self.assertIn("doc.host_failed", console)
            self.assertNotIn("private-converter-diagnostic", console)

    def test_doc_preparation_failure_stops_before_model(self):
        import autonomous_compare
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "signed.doc"; source.write_bytes(b"DOC")
            args = SimpleNamespace(template=source, contract=source, out=root/"output", max_iters=600,
                                   timeout=30, skill=Path("skills/tender-contract-compare"))
            console = io.StringIO()
            with patch("autonomous_compare.get_api_key", return_value="unit-test-secret"), \
                 patch("word_source.prepare_doc", side_effect=ValueError("sensitive-document-content")), \
                 patch("autonomous_compare.OpenAIChatModel") as model, contextlib.redirect_stderr(console):
                self.assertEqual(asyncio.run(autonomous_compare.run(args)), 1)
            model.assert_not_called()
            self.assertIn("doc.prepare_failed", console.getvalue())
            self.assertNotIn("sensitive-document-content", console.getvalue())
            self.assertNotIn("unit-test-secret", console.getvalue())

            args.out = root / "timeout-output"
            console = io.StringIO()
            with patch("autonomous_compare.get_api_key", return_value="unit-test-secret"), \
                 patch("word_source.prepare_doc", side_effect=subprocess.TimeoutExpired(["sensitive-argument"], 1)), \
                 patch("autonomous_compare.OpenAIChatModel") as model, contextlib.redirect_stderr(console):
                self.assertEqual(asyncio.run(autonomous_compare.run(args)), 1)
            model.assert_not_called()
            self.assertIn("doc.prepare_timeout", console.getvalue())
            self.assertNotIn("sensitive-argument", console.getvalue())

    def test_adjacent_mismatch_and_corrupt_copy_are_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); source = root / "signed.doc"; source.write_bytes(b"DOC")
            adjacent = source.with_suffix(".docx")
            def convert(_source, temporary, *, timeout):
                target = temporary / "signed.docx"; write_contract(target, "本轮原件内容")
                return target, "test-double"
            for index, corrupt in enumerate((False, True)):
                if corrupt: adjacent.write_bytes(b"not a zip")
                else: write_contract(adjacent, "错误的同名副本")
                original = adjacent.read_bytes()
                with patch("word_source.convert_doc", side_effect=convert):
                    path = prepare_doc(source, root / f"out-{index}")
                _, data = verify_conversion(source, path)
                console = (root / f"out-{index}.console.log").read_text(encoding="utf-8")
                self.assertEqual(data["paragraphs"][0]["text"], "本轮原件内容")
                self.assertFalse(data["conversion"]["adjacent_docx"]["verified_equal"])
                self.assertFalse(data["conversion"]["adjacent_docx"]["reused"])
                self.assertEqual(adjacent.read_bytes(), original)
                self.assertIn("doc.host_adjacent_rejected", console)
                self.assertIn("word.read_started", console)
                self.assertIn("doc.host_verified", console)
                self.assertNotIn("错误的同名副本", console)

    def test_skill_rejects_legacy_doc_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "template.doc"
            source.write_bytes(b"DOC")
            out = Path(tmp) / "out"
            console = io.StringIO()
            with patch("sys.argv", ["word_extract", str(source), "--out", str(out)]), contextlib.redirect_stderr(console):
                self.assertEqual(reader().main(), 1)
            self.assertFalse(out.exists())
            self.assertIn("旧版DOC须先由宿主转换", console.getvalue())


if __name__ == "__main__":
    unittest.main()
