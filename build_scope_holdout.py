"""生成陌生版式的模板缺项对照样本。"""
import os
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pymupdf
from build_scope_fixtures import SAMPLES, W, make_paragraph

root = SAMPLES / "AgentScope范围测试"
out = root / "自动范围补测"
out.mkdir(exist_ok=False)
font = os.path.join(os.environ["WINDIR"], "Fonts", "simhei.ttf")
with pymupdf.open(root / "青禾照明改造-招标文件.pdf") as pdf:
    pdf[1].add_redact_annot((50, 440, 220, 464))
    pdf[1].apply_redactions()
    cover = pdf.new_page(pno=0, width=595, height=842)
    cover.insert_text((54,100),"采购文件封面",fontname="fixture",fontfile=font,fontsize=20)
    for index, title in enumerate(("合同协议书","通用合同条款","专用合同条款","合同附件"),3):
        cover.insert_text((54,100+index*28),f"{title}  {index}",fontname="fixture",fontfile=font,fontsize=12)
    pdf.save(out / "招标文件-字段缺失.pdf",garbage=4,deflate=True)

with ZipFile(root / "招标文件.docx") as source:
    original = source.read("word/document.xml")
    xml = ET.fromstring(original)
    body = xml.find(W+"body")
    target = [p for p in body if "".join(t.text or "" for t in p.iter(W+"t")) == "信息项A："]
    if len(target) != 1:
        raise ValueError("Word 原空栏定位失败")
    body.remove(target[0])
    body.insert(1,make_paragraph("采购目录：合同协议书、通用合同条款、专用合同条款、合同附件。"))
    mc = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
    xml.attrib.pop(mc+"Ignorable",None)
    with ZipFile(out/"招标文件-字段缺失.docx","w") as target:
        for item in source.infolist():
            target.writestr(item,ET.tostring(xml,encoding="utf-8",xml_declaration=True)
                            if item.filename == "word/document.xml" else source.read(item))
