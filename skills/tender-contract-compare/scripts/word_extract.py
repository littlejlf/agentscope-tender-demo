"""读取 Word 正文、表格及下划线证据，供核对模板排除范围。"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from hashlib import sha256

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
W = "{" + NS["w"] + "}"


def attr(element, name="val"):
    return element.get(W + name) if element is not None else None


class WordNumbering:
    """按文档顺序恢复OOXML列表编号；不支持的格式保留缺口，绝不猜造序号。"""

    def __init__(self, root):
        self.instances = {attr(n, "numId"): n for n in root.findall("w:num", NS)}
        self.abstracts = {attr(n, "abstractNumId"): n for n in root.findall("w:abstractNum", NS)}
        self.counters = {}

    def level(self, num_id, depth):
        """按实例覆盖及抽象定义取有效层级，优先使用startOverride。"""
        instance = self.instances[num_id]
        abstract = self.abstracts[attr(instance.find("w:abstractNumId", NS))]
        override = instance.find(f"w:lvlOverride[@w:ilvl='{depth}']", NS)
        definition = override.find("w:lvl", NS) if override is not None else None
        if definition is None:
            definition = abstract.find(f"w:lvl[@w:ilvl='{depth}']", NS)
        if definition is None:
            raise ValueError("编号层级缺失或间接编号样式尚不支持")
        start = override.find("w:startOverride", NS) if override is not None else None
        if start is None:
            start = definition.find("w:start", NS)
        return definition, int(attr(start) or "1")

    @staticmethod
    def format(value, fmt):
        """将计数转换为已支持的显示格式，未知格式交由待核流程。"""
        if fmt in {"decimal", "decimalZero"}:
            return str(value).zfill(2) if fmt == "decimalZero" else str(value)
        if fmt in {"upperLetter", "lowerLetter"} and value > 0:
            result = ""
            while value:
                value, digit = divmod(value-1, 26)
                result = chr(65+digit) + result
            return result.lower() if fmt == "lowerLetter" else result
        if fmt in {"upperRoman", "lowerRoman"} and 0 < value < 4000:
            result = ""
            for number, symbol in ((1000,"M"),(900,"CM"),(500,"D"),(400,"CD"),(100,"C"),(90,"XC"),
                                   (50,"L"),(40,"XL"),(10,"X"),(9,"IX"),(5,"V"),(4,"IV"),(1,"I")):
                count, value = divmod(value, number)
                result += symbol * count
            return result.lower() if fmt == "lowerRoman" else result
        # 中文序号、图片项目符号等不能误用阿拉伯数字替代，否则会制造固定文字差异。
        raise ValueError("当前编号格式尚不能可靠恢复")

    def resolve(self, properties):
        """合并基础样式至直接段落格式，numId=0显式关闭自动编号。"""
        merged = {}
        for ppr in properties:
            num = ppr.find("w:numPr", NS) if ppr is not None else None
            if num is not None:
                for key in ("numId", "ilvl"):
                    value = attr(num.find("w:"+key, NS))
                    if value is not None:
                        merged[key] = value
        num_id = merged.get("numId")
        if not num_id or num_id == "0":
            return None
        depth = int(merged.get("ilvl", "0"))
        if not 0 <= depth <= 8:
            raise ValueError("编号层级超出OOXML范围")
        return num_id, depth

    def render(self, num_id, depth):
        """推进独立列表计数并恢复显示前缀；正文与编号保持可分离。"""
        definition, start = self.level(num_id, depth)
        counts = self.counters.setdefault(num_id, {})
        counts[depth] = counts[depth]+1 if depth in counts else start
        # 父级递进后按lvlRestart清除子级；0表示不因父级递进重置。
        for child in list(counts):
            if child <= depth:
                continue
            level, _ = self.level(num_id, child)
            restart = attr(level.find("w:lvlRestart", NS))
            restart_value = int(restart) if restart is not None else child
            if restart_value < 0:
                raise ValueError("编号重起层级无效")
            trigger = child-1 if restart_value > child else restart_value-1
            if trigger == depth:
                del counts[child]
        fmt = attr(definition.find("w:numFmt", NS)) or "decimal"
        pattern = attr(definition.find("w:lvlText", NS))
        if fmt == "none":
            label = ""
        elif fmt == "bullet":
            if pattern is None or any(0xE000 <= ord(c) <= 0xF8FF for c in pattern):
                raise ValueError("图片或符号字体项目号须核对")
            label = pattern
        else:
            if pattern is None:
                raise ValueError("编号显示模板缺失")
            legal = definition.find("w:isLgl", NS)
            def substitute(match):
                reference = int(match[1])-1
                if reference > depth:
                    raise ValueError("编号模板引用尚未定义的子级")
                level, initial = self.level(num_id, reference)
                form = "decimal" if legal is not None and attr(legal) not in {"0", "false", "off"} else (attr(level.find("w:numFmt", NS)) or "decimal")
                return self.format(counts.get(reference, initial), form)
            label = re.sub(r"%([1-9])", substitute, pattern)
        suffix = attr(definition.find("w:suff", NS)) or "tab"
        if suffix not in {"tab", "space", "nothing"}:
            raise ValueError("编号后缀格式未知")
        return {"num_id": num_id, "level": depth, "label": label,
                "prefix": label + ({"tab":"\t", "space":" ", "nothing":""}[suffix] if label else ""),
                "status": "restored"}


def read_word(path):
    """按正文顺序回读段落及物理单元格，保留字符偏移和样式来源。"""
    with ZipFile(path) as archive:
        body = ET.fromstring(archive.read("word/document.xml")).find("w:body", NS)
        styles = (ET.fromstring(archive.read("word/styles.xml"))
                  if "word/styles.xml" in archive.namelist() else ET.Element("styles"))
        numbering = WordNumbering(ET.fromstring(archive.read("word/numbering.xml"))
                                  if "word/numbering.xml" in archive.namelist() else ET.Element("numbering"))
    if body is None:
        raise ValueError("缺少可读的 Word 正文")
    definitions = {attr(style, "styleId"): style for style in styles.findall("w:style", NS)}
    defaults = styles.find("w:docDefaults/w:rPrDefault/w:rPr", NS)
    default_paragraph = next((key for key, style in definitions.items()
                              if attr(style, "type") == "paragraph" and attr(style, "default") in {"1", "true"}), None)
    paragraphs, tables, pending = [], [], []

    def cascade(style_id):
        seen = set()
        while style_id in definitions and style_id not in seen:
            seen.add(style_id)
            style = definitions[style_id]
            yield style
            style_id = attr(style.find("w:basedOn", NS))

    def inline_runs(node):
        # 文本框、删除修订等结构保留为待核对，避免并入主段落。
        for child in node:
            if child.tag == W + "r":
                yield child
            elif child.tag in {W + "hyperlink", W + "smartTag", W + "sdt", W + "sdtContent", W + "ins", W + "fldSimple"}:
                yield from inline_runs(child)

    def paragraph(node, location):
        ppr = node.find("w:pPr", NS)
        pstyle = attr(node.find("w:pPr/w:pStyle", NS)) or default_paragraph
        pchain = list(cascade(pstyle))
        tab_stops = {}
        for properties in [*(s.find("w:pPr", NS) for s in reversed(pchain)), ppr]:
            if properties is None:
                continue
            for tab in properties.findall("w:tabs/w:tab", NS):
                position = attr(tab, "pos")
                if attr(tab) == "clear":
                    tab_stops.pop(position, None)
                else:
                    tab_stops[position] = attr(tab, "leader")
        content, marks, offset = [], [], 0
        for run in inline_runs(node):
            text = "".join((part.text or "") if part.tag == W + "t" else
                           "\t" if part.tag == W + "tab" else "\n" if part.tag in {W + "br", W + "cr"} else ""
                           for part in run)
            if not text:
                continue
            rpr = run.find("w:rPr", NS)
            character = cascade(attr(run.find("w:rPr/w:rStyle", NS)))
            levels = [("直接格式", rpr), *(("字符样式", s.find("w:rPr", NS)) for s in character),
                      *(("段落样式", s.find("w:rPr", NS)) for s in pchain), ("文档默认", defaults)]
            for source, props in levels:
                underline = props.find("w:u", NS) if props is not None else None
                if underline is None:
                    continue
                style = attr(underline) or "single"
                if style != "none":
                    # words 样式只绘制非空白字符下的线。
                    regions = re.finditer(r"\S+" if style == "words" else r"[^\t\n]+", text)
                    for region in regions:
                        a, b = offset + region.start(), offset + region.end()
                        if marks and marks[-1]["end"] == a and (marks[-1]["style"], marks[-1]["source"]) == (style, source):
                            marks[-1]["end"] = b
                        else:
                            marks.append({"start": a, "end": b, "style": style, "source": source})
                break
            content.append(text)
            offset += len(text)
        original = "".join(content)
        number_info = None
        raw_text = original
        try:
            identity = numbering.resolve([*(s.find("w:pPr", NS) for s in reversed(pchain)), ppr])
            if identity:
                number_info = numbering.render(*identity)
                prefix = number_info["prefix"]
                original = prefix + original
                # 原有下划线偏移仅覆盖正文，不把新恢复的编号误标为填写范围。
                for mark in marks:
                    mark["start"] += len(prefix)
                    mark["end"] += len(prefix)
        except (KeyError, ValueError, TypeError):
            number_info = {"status": "unresolved"}
            pending.append({"paragraph": len(paragraphs)+1, "reason": "自动编号定义或格式未能可靠恢复，须核对页面"})
        for mark in marks:
            mark["kind"] = "带字格式线" if original[mark["start"]:mark["end"]].strip() else "空白格式线"
        for match in re.finditer(r"_{2,}|＿{2,}", original):
            marks.append({"start": match.start(), "end": match.end(), "kind": "连续下划线字符"})
        if "underscore" in tab_stops.values():
            for match in re.finditer("\t", original):
                marks.append({"start": match.start(), "end": match.end(), "kind": "制表位底线候选",
                              "requires_review": True})
        for mark in marks:
            a, b = mark["start"], mark["end"]
            mark.update(text=original[a:b], left=original[:a], right=original[b:])
        number = len(paragraphs) + 1
        if any(node.find("w:pPr/w:pBdr/w:bottom", NS) is not None for node in [node, *pchain]):
            pending.append({"paragraph": number, "reason": "段落底边框须核实填写用途"})
        if any(node.find(".//w:" + tag, NS) is not None for tag in
               ("drawing", "pict", "ins", "del", "fldChar", "fldSimple", "object")):
            pending.append({"paragraph": number, "reason": "包含图形、修订、域或嵌入对象，须核对正文范围"})
        paragraphs.append({"paragraph": number, "text": original, "style": pstyle,
                           "location": location, "underlines": sorted(marks, key=lambda mark: mark["start"])})
        if number_info:
            paragraphs[-1].update(raw_text=raw_text, numbering=number_info)

    def walk(container, location=None):
        for child in container:
            if child.tag == W + "p":
                paragraph(child, location)
            elif child.tag == W + "tbl":
                table = {"table": len(tables) + 1, "parent_cell": location, "rows": []}
                tables.append(table)
                for row_no, row in enumerate(child.findall("w:tr", NS), 1):
                    column = int(attr(row.find("w:trPr/w:gridBefore", NS)) or 0) + 1
                    cells = []
                    for cell in row.findall("w:tc", NS):
                        span = int(attr(cell.find("w:tcPr/w:gridSpan", NS)) or 1)
                        merge = cell.find("w:tcPr/w:vMerge", NS)
                        reference = {"table": table["table"], "row": row_no, "column": column}
                        cells.append({**reference, "column_span": span,
                                      "vertical_merge": (attr(merge) or "continue") if merge is not None else None})
                        walk(cell, reference)
                        column += span
                    table["rows"].append(cells)
            elif child.tag in {W + "sdt", W + "sdtContent", W + "customXml"}:
                walk(child, location)

    walk(body)
    return {"paragraphs": paragraphs, "tables": tables, "pending": pending}


def conversion_signature(path):
    """核对正文、表格、下划线及数学/嵌入资源，忽略ZIP时间等打包元数据。"""
    data = read_word(path)
    content = {"paragraphs": [{"text": p["text"], "location": p["location"],
                               "underlines": [{k:m.get(k) for k in ("start", "end", "style", "kind", "requires_review")} for m in p["underlines"]]}
                              for p in data["paragraphs"]], "tables": data["tables"], "pending": data["pending"]}
    with ZipFile(path) as archive:
        content["resources"] = sorted(sha256(archive.read(n)).hexdigest() for n in archive.namelist()
                                       if n.startswith(("word/media/", "word/embeddings/", "word/charts/")) and not n.endswith("/"))
        root = ET.fromstring(archive.read("word/document.xml"))
        content["math"] = [ET.canonicalize(ET.tostring(n, encoding="unicode")) for n in root.iter()
                           if n.tag == "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"]
        content["headers_footers"] = sorted(ET.canonicalize(archive.read(n).decode("utf-8")) for n in archive.namelist()
                                            if re.fullmatch(r"word/(header|footer)\d+\.xml", n))
    return sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def convert_doc(source, temporary, soffice, timeout, converter="auto"):
    """在独立临时目录转换DOC；优先LibreOffice，Windows无LO时可用隐藏Word实例。"""
    executable = soffice or os.environ.get("TENDER_SOFFICE") or shutil.which("soffice")
    if not executable and sys.platform == "win32":
        for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if root:
                candidate = Path(root) / "LibreOffice/program/soffice.com"
                if candidate.is_file():
                    executable = str(candidate)
                    break
    target = temporary / (source.stem + ".docx")
    if target.exists() or target.resolve() == source.resolve():
        raise ValueError("转换目标必须是新的临时文件")
    if executable and converter != "word-com":
        profile = (temporary / "profile").as_uri()
        result = subprocess.run([executable, f"-env:UserInstallation={profile}", "--headless",
                             "--convert-to", "docx:Office Open XML Text", "--outdir",
                             str(temporary), str(source)], capture_output=True, timeout=timeout)
        backend = "libreoffice"
    elif converter != "libreoffice" and sys.platform == "win32":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            raise FileNotFoundError("无可用DOC转换器：需要LibreOffice或Windows Word与PowerShell")
        helper = Path(__file__).with_name("word_convert.ps1")
        owner = temporary / "word-owner.json"
        options = {"capture_output": True, "creationflags": subprocess.CREATE_NO_WINDOW}
        arguments = [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(helper)]
        try:
            result = subprocess.run([*arguments, "-Source", str(source), "-Destination", str(target), "-OwnerFile", str(owner),
                                     "-LockTimeoutSeconds", str(min(86400, timeout))],
                                    timeout=timeout, **options)
        finally:
            if owner.exists():
                cleanup = subprocess.run([*arguments, "-OwnerFile", str(owner), "-Cleanup"], timeout=20, **options)
                if cleanup.returncode:
                    raise ValueError("本轮Word实例清理失败，请按进程所有者记录排查")
        backend = "word-com"
    else:
        raise FileNotFoundError("未找到LibreOffice；Windows可另选已安装的Microsoft Word")
    if result.returncode or not target.is_file():
        # 仅透传辅助进程固定格式诊断，COM异常全文可能包含原文或敏感路径。
        safe = re.search(rb"word_com_failed stage=([a-z]+) hresult=(-?\d+) type=([A-Za-z]+) line=(\d+)", result.stderr or b"")
        if safe:
            raise ValueError("Word转换失败，请检查本机Word状态 | " + safe.group().decode("ascii"))
        raise ValueError("转换器未生成有效DOCX，请核对文件及转换器安装")
    (temporary / "converter.txt").write_text(backend, encoding="utf-8")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("word", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="新建的输出目录")
    parser.add_argument("--soffice", help="LibreOffice 可执行文件路径")
    parser.add_argument("--converter", choices=("auto", "libreoffice", "word-com"), default="auto")
    parser.add_argument("--timeout", type=int, default=90, help="旧版 DOC 转换超时秒数")
    args = parser.parse_args()
    trace = uuid4().hex[:12]
    start = monotonic()
    step = 1

    def log(message, event, level="INFO"):
        print(f"[步骤 {step}/3] {message} | level={level} event={event} trace={trace} "
              f"elapsed_ms={int((monotonic()-start)*1000)}", file=sys.stderr)

    log("收到 Word 提取请求，开始校验", "word.accepted")
    try:
        source = args.word.resolve()
        suffix = source.suffix.lower()
        if suffix not in {".doc", ".docx"} or not source.is_file() or args.out.exists() or args.timeout <= 0:
            raise ValueError("请核对输入文件、格式、超时及输出目录")
        step = 2
        source_hash = sha256(source.read_bytes()).hexdigest()
        converted_bytes = None
        conversion = None
        if suffix == ".doc":
            with TemporaryDirectory(prefix="tender-word-") as tmp:
                log("开始在独立临时目录转换DOC，原件只读", "word.conversion_started")
                converted = convert_doc(source, Path(tmp), args.soffice, args.timeout, args.converter)
                log("已生成临时 DOCX，开始读取结构", "word.converted")
                result = read_word(converted)
                converted_bytes = converted.read_bytes()
                conversion = {"backend": (Path(tmp)/"converter.txt").read_text(encoding="utf-8"),
                              "source_sha256": source_hash, "converted_file": "source-converted.docx",
                              "converted_sha256": sha256(converted_bytes).hexdigest(),
                              "content_signature": conversion_signature(converted)}
                adjacent = source.with_suffix(".docx")
                if adjacent.exists():
                    try:
                        equal = conversion_signature(adjacent) == conversion["content_signature"]
                    except (BadZipFile, ET.ParseError, KeyError, ValueError, OSError):
                        # 同目录副本损坏不能阻断有效DOC原件的本轮转换。
                        equal = False
                    conversion["adjacent_docx"] = {"sha256": sha256(adjacent.read_bytes()).hexdigest(), "verified_equal": equal, "reused": False}
                    log("同目录DOCX一致性核对通过，仍使用本轮转换结果" if equal else "同目录DOCX内容不一致，拒绝复用；继续读取真实DOC的本轮转换结果",
                        "word.adjacent_verified" if equal else "word.adjacent_rejected", "INFO" if equal else "WARN")
                log("DOC原件与本轮转换结果已建立摘要关联", "word.conversion_verified")
        else:
            log("开始直接读取 OOXML", "word.read_started")
            result = read_word(source)
        if not result["paragraphs"]:
            result["pending"].append({"reason": "未读取到正文段落"})
        marks = sum(len(p["underlines"]) for p in result["paragraphs"])
        review = any(m.get("requires_review") for p in result["paragraphs"] for m in p["underlines"])
        status = "partial" if result["pending"] or review else "complete"
        result.update(format=suffix[1:], status=status, source_path=str(source),
                      source_sha256=source_hash)
        if sha256(source.read_bytes()).hexdigest() != source_hash:
            raise ValueError("原件在读取期间发生变化，拒绝保存证据")
        if conversion:
            result["conversion"] = conversion
        log(f"已读取正文、表格和下划线候选 | paragraphs={len(result['paragraphs'])} "
            f"tables={len(result['tables'])} underlines={marks} pending={len(result['pending'])} status={status}",
            "word.extracted")
        numbered = [p["numbering"] for p in result["paragraphs"] if "numbering" in p]
        log(f"已核对Word自动编号 | restored={sum(n['status']=='restored' for n in numbered)} "
            f"unresolved={sum(n['status']=='unresolved' for n in numbered)}", "word.numbering_checked")
        step = 3
        args.out.mkdir(parents=True, exist_ok=False)
        if converted_bytes is not None:
            (args.out/"source-converted.docx").write_bytes(converted_bytes)
        (args.out / "extraction.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        log("已写出 Word 提取证据", "word.output_written")
    except subprocess.TimeoutExpired:
        log("DOC转换超时，已尝试清理本轮实例；请检查转换器与文件", "word.timeout", "ERROR")
        return 1
    except FileNotFoundError as error:
        message = str(error) if not error.filename else "无法启动转换器或读写文件，请核对路径"
        log(message, "word.unavailable", "ERROR")
        return 1
    except (BadZipFile, ET.ParseError, KeyError, ValueError, OSError) as error:
        message = (str(error) if type(error) is ValueError and not str(error).startswith("invalid literal")
                   else "Word 读取或写出失败，请核对文件完整性与目录权限")
        log(message, "word.failed", "ERROR")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
