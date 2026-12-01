"""验证编号显示、重起与正文偏移，不调用Word或模型。"""

from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from word_source import reader
from fill_filter import contract_text

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def paragraph(text, num=None, level=0, style='', underline=False):
    from xml.sax.saxutils import escape
    props = (f'<w:pStyle w:val="{style}"/>' if style else '')
    if num is not None:
        props += f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{num}"/></w:numPr>'
    return f'<w:p><w:pPr>{props}</w:pPr><w:r>'+('<w:rPr><w:u w:val="single"/></w:rPr>' if underline else '')+f'<w:t>{escape(text)}</w:t></w:r></w:p>'


def fixture(path, body, definitions, styles=''):
    with ZipFile(path,'w') as z:
        z.writestr('word/document.xml',f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
        z.writestr('word/numbering.xml',f'<w:numbering xmlns:w="{W}">{definitions}</w:numbering>')
        z.writestr('word/styles.xml',f'<w:styles xmlns:w="{W}">{styles}</w:styles>')


class NumberingTests(unittest.TestCase):
    def extract(self, body, defs, styles=''):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'source.docx';fixture(p,body,defs,styles)
            result=reader().read_word(p)
            self.assertEqual(contract_text(p),[''.join(x['text'].split()) for x in result['paragraphs'] if x['text'].strip()])
            return result

    def test_mixed_manual_automatic_and_underline_offsets(self):
        defs='<w:abstractNum w:abstractNumId="61"><w:lvl w:ilvl="0"><w:start w:val="2"/><w:numFmt w:val="decimal"/><w:lvlText w:val="(%1)"/></w:lvl></w:abstractNum><w:num w:numId="92"><w:abstractNumId w:val="61"/></w:num>'
        data=self.extract(paragraph('(1)地震')+''.join(paragraph(t,92,underline=True) for t in ['大风','大雨','高温','严寒']),defs)
        self.assertEqual([p['text'] for p in data['paragraphs']],['(1)地震','(2)\t大风','(3)\t大雨','(4)\t高温','(5)\t严寒'])
        for p in data['paragraphs'][1:]:
            self.assertEqual(p['raw_text'],p['text'][4:])
            self.assertEqual(p['underlines'][0]['start'],4)
            self.assertEqual(p['underlines'][0]['text'],p['raw_text'])
        self.assertEqual(data['pending'],[])

    def test_multilevel_restart_override_and_independent_instance(self):
        defs='<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl><w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%1.%2)"/><w:suff w:val="space"/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="7"/></w:lvlOverride></w:num>'
        body=''.join(paragraph('内容',n,l) for n,l in [(1,0),(1,1),(1,1),(1,0),(1,1),(2,0),(1,0)])
        p=self.extract(body,defs)['paragraphs']
        self.assertEqual([x['numbering']['label'] for x in p],['1.','1.a)','1.b)','2.','2.a)','7.','3.'])

    def test_style_inheritance_cancel_and_never_restart(self):
        defs='<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="upperRoman"/><w:lvlText w:val="%1"/></w:lvl><w:lvl w:ilvl="1"><w:numFmt w:val="decimal"/><w:lvlText w:val="%2"/><w:lvlRestart w:val="0"/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>'
        styles='<w:style w:styleId="Base"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style><w:style w:styleId="Child"><w:basedOn w:val="Base"/></w:style>'
        body=paragraph('首级',style='Child')+paragraph('子级',1,1)+paragraph('首级',1)+paragraph('子级',1,1)+paragraph('关闭',0,style='Child')
        p=self.extract(body,defs,styles)['paragraphs']
        self.assertEqual([x.get('numbering',{}).get('label') for x in p],['I','1','II','2',None])

    def test_unknown_format_or_missing_definition_keeps_raw_and_pending(self):
        defs='<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="custom-unknown"/><w:lvlText w:val="%1"/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>'
        result=self.extract(paragraph('正文',1,underline=True)+paragraph('缺定义',99),defs)
        self.assertEqual([p['text'] for p in result['paragraphs']],['正文','缺定义'])
        self.assertEqual(len(result['pending']),2)
        self.assertTrue(all(p['numbering']['status']=='unresolved' for p in result['paragraphs']))
        self.assertEqual(result['paragraphs'][0]['underlines'][0]['start'],0)


if __name__=='__main__':
    unittest.main()
