import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import document_style as d

W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'


class DocumentTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def doc(self, name='test.docx', signed=False):
        p=self.root/name
        xml=f'''<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14"><w:body>
<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>В современном мире сл\u200bово и числа 5000.</w:t></w:r></w:p>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Заг\u200bоловок</w:t></w:r></w:p>
<w:p><w:hyperlink><w:r><w:t>Ссы\u200bлка</w:t></w:r></w:hyperlink></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Таб\u200bлица</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:p><w:r><w:t>«Ци\u200bтата»</w:t></w:r></w:p>
<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r></w:p>
<w:p><w:r><w:t>По\u200bле</w:t></w:r></w:p>
<w:p><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>
<w:p><w:r><w:t>Сохраняем&nbsp;</w:t></w:r></w:p>
</w:body></w:document>'''.replace('&nbsp;', '&#160;').encode()
        with zipfile.ZipFile(p,'w') as z:
            z.writestr('word/document.xml',xml)
            z.writestr('word/styles.xml',b'styles unchanged')
            z.writestr('word/footnotes.xml',b'footnotes unchanged')
            z.writestr('word/media/image1.png',b'image unchanged')
            if signed:z.writestr('_xmlsignatures/sig1.xml',b'signature')
        return p,xml

    def test_docx_copy_keeps_all_markup_and_protected_entries(self):
        p,xml=self.doc()
        before=p.read_bytes()
        report=d.process(p)
        self.assertEqual(report['stock_phrases'][0]['phrase'],'в современном мире')
        q=self.root/'copy.docx'
        self.assertEqual(d.process(p,q)['changed_text_nodes'],1)
        self.assertEqual(p.read_bytes(),before)
        with zipfile.ZipFile(q) as z, zipfile.ZipFile(p) as old:
            self.assertEqual(z.read('word/document.xml'),xml.replace('сл\u200bово'.encode(),'слово'.encode()))
            for name in old.namelist():
                if name!='word/document.xml':self.assertEqual(z.read(name),old.read(name))
        with self.assertRaises(ValueError):d.process(p,q)

    def test_markdown_frontmatter_code_links_quotes_protected(self):
        p=self.root/'a.md';q=self.root/'b.md'
        text='---\nname: сл\u200bово\n---\n\nсл\u200bово\n````\n```\nсл\u200bово\n````\n[сл\u200bово](https://example.org)\n«сл\u200bово»\n'
        p.write_text(text)
        self.assertEqual(d.process(p,q)['changed_lines'],1)
        self.assertEqual(q.read_text(),text.replace('\n\nсл\u200bово\n','\n\nслово\n'))

    def test_apply_precise_copy_preserves_numbers_markup_and_rejects_protected(self):
        p,xml=self.doc()
        plan=self.root/'plan.json'
        plan.write_text(json.dumps([{'paragraph':1,'old':'В современном мире сл\u200bово','new':'Слово'}]))
        q=self.root/'edited.docx'
        self.assertEqual(d.process(p,q,d.load_edits(plan))['changed_text_nodes'],1)
        with zipfile.ZipFile(q) as z:
            self.assertEqual(z.read('word/document.xml'),xml.replace('В современном мире сл\u200bово'.encode(),'Слово'.encode()))
        for number, old, new in [(1,'5000','6000'),(2,'Заг','Но'),(3,'Ссы','Но')]:
            plan.write_text(json.dumps([{'paragraph':number,'old':old,'new':new}]))
            with self.assertRaises(ValueError):d.process(p,self.root/'refused.docx',d.load_edits(plan))
            self.assertFalse((self.root/'refused.docx').exists())

    def test_apply_markdown_protects_code_and_reference(self):
        p=self.root/'a.md';p.write_text('Следует отметить, что пример [1].\n```\nкод\n```\nСтрока для редактирования 7.\n')
        q=self.root/'b.md'
        edits={5:{'paragraph':5,'old':'Строка для редактирования','new':'Пример'}}
        self.assertEqual(d.process(p,q,edits)['changed_lines'],1)
        self.assertIn('Пример 7.',q.read_text())
        for n in (1,3):
            with self.assertRaises(ValueError):d.process(p,self.root/'blocked.md',{n:{'paragraph':n,'old':'код','new':'правка'}})

    def test_signed_docx_and_dtd_refused(self):
        p,_=self.doc(signed=True)
        q=self.root/'copy.docx'
        with self.assertRaises(ValueError):d.process(p,q)
        self.assertFalse(q.exists())
        with self.assertRaises(ValueError):d.docx_paragraphs(b'<!DOCTYPE x [<!ENTITY z "evil">]><x/>')

    def test_repeated_rhythm_and_punctuation_are_review_only(self):
        words=' '.join(['слово']*26)
        p=self.root/'a.txt';p.write_text('\n'.join([f'Тестовая первая строка {words} — — —' for _ in range(4)]))
        report=d.process(p)
        self.assertEqual(report['similar_length_groups'],[[1,2,3,4]])
        self.assertEqual(len(report['punctuation_review']),4)
        self.assertEqual(len(report['repeated_openings']),1)
        self.assertIn('не признаки авторства',report['note'])


if __name__=='__main__':unittest.main()
