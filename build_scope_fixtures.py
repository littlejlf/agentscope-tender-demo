"""为现有 PDF、DOCX 回归样本追加采购章节同名字段陷阱。"""
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import os
import re

import pymupdf

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT.parent / "招标合同综合测试样本"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def add_pdf(destination):
    """在招标说明和合同协议书的不同物理页放入同名字段。"""
    font = Path(os.environ["WINDIR"]) / "Fonts" / "simhei.ttf"
    for role, additions in {
        "招标文件": [(0, 270, "信息项A：采购登记中心"), (1, 456, "信息项A：")],
        "对应合同": [(0, 456, "信息项A：合同履约中心")],
    }.items():
        name = f"青禾照明改造-{role}.pdf"
        with pymupdf.open(SAMPLES / name) as doc:
            for page, y, text in additions:
                doc[page].insert_text((54, y), text, fontsize=13, fontname="fixture", fontfile=str(font))
            doc.save(destination / name, garbage=4, deflate=True)


def add_word(destination):
    """保留原 Word 下划线与表格样式，仅在 OOXML 正文插入测试段落。"""
    for role in ("招标合同模板", "对应合同"):
        with ZipFile(SAMPLES / "Word测试" / f"{role}.docx") as source:
            original = source.read("word/document.xml")
            xml = ET.fromstring(original)
            # ElementTree 不会自动保留 mc:Ignorable 值所引用的前缀声明。
            compatibility = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
            for prefix in xml.get(compatibility + "Ignorable", "").split():
                binding = re.search(rb'xmlns:' + prefix.encode() + rb'="([^"]+)"', original)
                if binding:
                    xml.set("xmlns:" + prefix, binding[1].decode())
            body = xml.find(W + "body")
            title = body[0]
            heading = body[1]
            if role == "招标合同模板":
                title.find(".//" + W + "t").text = "青禾照明改造工程招标文件"
                additions = ["第一章 招标说明", "投标人应在开标前提交资格文件。",
                             "信息项A：采购登记中心", "第二章 合同模板"]
                for index, text in enumerate(additions, 1):
                    body.insert(index, make_paragraph(text))
                body.insert(list(body).index(heading) + 1, make_paragraph("信息项A："))
            else:
                body.insert(2, make_paragraph("信息项A：合同履约中心"))
            dest_name = "招标文件" if role == "招标合同模板" else role
            with ZipFile(destination / f"{dest_name}.docx", "w") as archive:
                for entry in source.infolist():
                    archive.writestr(entry, ET.tostring(xml, encoding="utf-8", xml_declaration=True)
                                     if entry.filename == "word/document.xml" else source.read(entry))


def make_paragraph(text):
    paragraph = ET.Element(W + "p")
    ET.SubElement(ET.SubElement(paragraph, W + "r"), W + "t").text = text
    return paragraph


if __name__ == "__main__":
    destination = SAMPLES / "AgentScope范围测试"
    destination.mkdir(exist_ok=False)
    add_pdf(destination)
    add_word(destination)
