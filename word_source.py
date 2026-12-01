"""DOC原件转换及来源链核验；不根据同目录文件名擅自替代输入。"""

from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from shutil import copy2, copytree
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from doc_conversion import DocConversionError, convert_doc

ROOT = Path(__file__).resolve().parent


def reader(skill=None):
    """加载随项目Skill的纯解析函数，不执行CLI或转换。"""
    script = (Path(skill) if skill else ROOT / "skills/tender-contract-compare") / "scripts/word_extract.py"
    spec = importlib.util.spec_from_file_location("_tender_word_source", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def verify_conversion(source, metadata, skill=None):
    """核对原DOC、转换文件及提取结构三者一致，拒绝路径越界或旧副本。"""
    data = json.loads(metadata.read_text(encoding="utf-8-sig"))
    conversion = data.get("conversion", {})
    source_hash = digest(source)
    if data.get("source_sha256") != source_hash or conversion.get("source_sha256") != source_hash:
        raise ValueError("DOC原件摘要与转换来源不一致")
    relative = conversion.get("converted_file")
    if not isinstance(relative, str):
        raise ValueError("缺少本轮DOC转换文件")
    candidate = (metadata.parent / relative).resolve()
    if not candidate.is_relative_to(metadata.parent.resolve()) or not candidate.is_file():
        raise ValueError("转换文件缺失或超出本轮证据目录")
    if digest(candidate) != conversion.get("converted_sha256"):
        raise ValueError("转换文件摘要发生变化")
    parser = reader(skill)
    if parser.conversion_signature(candidate) != conversion.get("content_signature"):
        raise ValueError("转换内容签名不一致")
    actual = parser.read_word(candidate)
    if any(actual[key] != data.get(key) for key in ("paragraphs", "tables", "pending")):
        raise ValueError("转换文件与提取证据不一致")
    return candidate, data


def prepare_doc(source, out, skill=None, timeout=180):
    """由宿主转换当前DOC，再调用Skill的DOCX读取器留存已验证证据。"""
    skill = Path(skill) if skill else ROOT / "skills/tender-contract-compare"
    if out.exists():
        raise FileExistsError("DOC准备目录已存在")
    log_path = out.parent / (out.name + ".console.log")
    env = {**os.environ, "PYTHONUTF8": "1"}
    started, trace = monotonic(), uuid4().hex[:12]
    with log_path.open("x", encoding="utf-8", newline="") as stream, TemporaryDirectory(prefix="tender-doc-host-") as tmp:
        def log(message, event, level="INFO", **fields):
            details = " ".join(f"{key}={value}" for key, value in fields.items())
            line = (f"[步骤 1/3] {message} | level={level} event={event} trace={trace} "
                    f"elapsed_ms={int((monotonic()-started)*1000)} {details}\n")
            stream.write(line)
            stream.flush()

        log("宿主开始转换DOC原件", "doc.host_conversion_started")
        stage = "conversion"
        try:
            source_hash = digest(source)
            converted, backend = convert_doc(source, Path(tmp), timeout=timeout)
            log("宿主已生成DOCX，开始提取结构", "doc.host_conversion_completed", backend=backend)
            stage = "docx_read"
            staged = Path(tmp) / "extraction"
            remaining = timeout - (monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("DOC准备已达到时限")
            result = subprocess.run([sys.executable, "-X", "utf8", str(skill/"scripts/word_extract.py"),
                                     str(converted), "--out", str(staged)],
                                    stdout=stream, stderr=subprocess.STDOUT, env=env, timeout=remaining)
            if result.returncode:
                raise DocConversionError("DOCX读取未完成，请回查同一日志中的Word提取事件")
            stage = "source_verification"
            parser = reader(skill)
            metadata = staged / "extraction.json"
            data = json.loads(metadata.read_text(encoding="utf-8-sig"))
            target = staged / "source-converted.docx"
            copy2(converted, target)
            converted_hash = digest(target)
            if data.get("source_sha256") != converted_hash:
                raise DocConversionError("DOCX提取摘要与转换结果不一致")
            conversion = {"backend": backend, "source_sha256": source_hash, "converted_file": target.name,
                          "converted_sha256": converted_hash, "content_signature": parser.conversion_signature(target)}
            adjacent = source.with_suffix(".docx")
            if adjacent.exists():
                adjacent_hash = None
                try:
                    adjacent_hash = digest(adjacent)
                    equal = parser.conversion_signature(adjacent) == conversion["content_signature"]
                except (BadZipFile, ParseError, KeyError, ValueError, OSError):
                    equal = False
                conversion["adjacent_docx"] = {"sha256": adjacent_hash, "verified_equal": equal, "reused": False}
                log("同名DOCX已核对，本轮使用实际转换结果", "doc.host_adjacent_verified" if equal else "doc.host_adjacent_rejected",
                    "INFO" if equal else "WARN")
            data.update(format="doc", source_path=str(source.resolve()), source_sha256=source_hash, conversion=conversion)
            metadata.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            verify_conversion(source, metadata, skill)
            stage = "publish"
            copytree(staged, out)
            log("已保存通过原件与结构核验的DOCX及证据", "doc.host_verified")
        except Exception as error:
            event = "doc.host_timeout" if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) else "doc.host_failed"
            message = (str(error) if isinstance(error, DocConversionError) else
                       "请检查转换器、原件和输出路径")
            log("宿主DOC准备未完成，" + message, event, "ERROR", stage=stage, error_type=type(error).__name__)
            raise
    return out / "extraction.json"


def doc_contract_lines(source, out, skill=None):
    """复用同源且内容唯一的已验证转换，否则转换当前DOC，不读相邻DOCX替代。"""
    source_hash = digest(source)
    groups = {}
    for metadata in sorted(out.rglob("extraction.json")):
        data = json.loads(metadata.read_text(encoding="utf-8-sig"))
        if data.get("source_sha256") != source_hash or not data.get("conversion"):
            continue
        candidate, verified = verify_conversion(source, metadata, skill)
        groups.setdefault(verified["conversion"]["content_signature"], []).append((candidate, verified))
    if len(groups) > 1:
        raise ValueError("同一DOC存在不同内容的转换证据，拒绝任意选择")
    if groups:
        _, verified = next(iter(groups.values()))[0]
    else:
        metadata = prepare_doc(source, out / "validated-contract-doc", skill)
        _, verified = verify_conversion(source, metadata, skill)
    return [p["text"] for p in verified["paragraphs"] if p["text"].strip()]
