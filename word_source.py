"""DOC原件转换及来源链核验；不根据同目录文件名擅自替代输入。"""

from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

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
    """独立转换当前DOC并留存已验证证据；输出目录与日志均不可覆盖。"""
    skill = Path(skill) if skill else ROOT / "skills/tender-contract-compare"
    if out.exists():
        raise FileExistsError("DOC准备目录已存在")
    log_path = out.parent / (out.name + ".console.log")
    env = os.environ.copy();env["PYTHONUTF8"] = "1"
    with log_path.open("xb") as stream:
        result = subprocess.run([sys.executable, "-X", "utf8", str(skill/"scripts/word_extract.py"), str(source.resolve()),
                                 "--out", str(out.resolve()), "--timeout", str(timeout)],
                                stdout=stream, stderr=subprocess.STDOUT, env=env, timeout=timeout+45)
    if result.returncode:
        raise ValueError("DOC转换未完成，请检查本轮转换日志；禁止替用未验证DOCX")
    metadata = out / "extraction.json"
    verify_conversion(source, metadata, skill)
    return metadata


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
