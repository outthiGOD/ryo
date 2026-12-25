#!/usr/bin/env python3
"""Local editorial diagnostics and conservative copy-only typography cleanup."""
from __future__ import annotations

import argparse
import collections
import json
import re
import statistics
import sys
import zipfile
from pathlib import Path
from xml.parsers import expat
from xml.sax.saxutils import escape

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main|'
MAX_FILE = 80 * 1024 * 1024
MAX_XML = 16 * 1024 * 1024
PHRASES = (
    'в современном мире', 'нельзя не отметить', 'следует отметить, что',
    'стоит отметить, что', 'важно подчеркнуть, что', 'играет важную роль',
    'является неотъемлемой частью', 'подводя итог', 'таким образом',
    'в заключение', 'в рамках данного исследования', 'в данной работе',
    'не только', 'с одной стороны', 'с другой стороны',
    'it is important to note', 'in today’s world', 'in conclusion', 'not only',
    'plays a crucial role', 'it is worth noting',
)
WORD = re.compile(r'[^\W\d_]+', re.UNICODE)
# Remove only accidental invisible characters between Cyrillic characters or
# ordinary spaces; retain discretionary hyphens, NBSP, ZWJ/ZWNJ and valid marks.
ARTIFACT = re.compile(r'(?<=[А-Яа-яЁё ])(?:\u200b|\ufeff)+(?=[А-Яа-яЁё ])')
PROTECTED = {'tbl', 'hyperlink', 'fldSimple', 'fldChar', 'instrText', 'footnoteReference',
             'endnoteReference', 'commentRangeStart', 'commentRangeEnd', 'commentReference',
             'ins', 'del', 'moveFrom', 'moveTo', 'drawing', 'object', 'pict', 'sdt', 'numPr', 'oMath', 'oMathPara'}


def clean_text(text):
    return ARTIFACT.sub('', text)


def read_plain(path):
    data = path.read_bytes()
    if len(data) > MAX_XML:
        raise ValueError('Текстовый файл слишком большой')
    return data.decode('utf-8-sig'), data.startswith(b'\xef\xbb\xbf')


def markdown_blocks(text):
    """Only plain prose blocks; leave markup, inline code, URLs and quotes untouched."""
    fenced = None
    frontmatter = text.startswith("---\n") or text.startswith("---\r\n")
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        stripped = line.lstrip()
        if frontmatter:
            if number > 1 and stripped.strip() in ("---", "..."):
                frontmatter = False
            yield number, line, False
            continue
        fence = re.match(r'^(`{3,}|~{3,})', stripped)
        if fence:
            mark = fence[1]
            if fenced is None:
                fenced = mark
            elif mark[0] == fenced[0] and len(mark) >= len(fenced) and not stripped[len(mark):].strip():
                fenced = None
            yield number, line, False
            continue
        prose = not fenced and not line.startswith(('    ', '\t')) and not stripped.startswith(('#','>','|','- ','* ','+ ','!','<','---',':::'))
        prose = prose and not any(token in line for token in ('`','http://','https://','[',']','«','»','"'))
        yield number, line, prose


def docx_content(path):
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) > 4000 or len({i.filename for i in infos}) != len(infos):
            raise ValueError('Неподдерживаемая структура DOCX')
        if sum(i.file_size for i in infos) > 4 * MAX_FILE:
            raise ValueError('Распакованный DOCX слишком большой')
        if any(i.flag_bits & 1 for i in infos):
            raise ValueError('Зашифрованный файл не поддерживается')
        info = archive.getinfo('word/document.xml')
        if info.file_size > MAX_XML:
            raise ValueError('Основной текст DOCX слишком большой')
        xml = archive.read(info)
        signed = any(i.filename.startswith('_xmlsignatures/') for i in infos)
    return xml, signed


def docx_paragraphs(data):
    # Expat byte offsets let us change only literal w:t text, without
    # reserializing namespaces, styles, relationships, fields or other XML.
    if b'\x00' in data[:100] or re.search(br'encoding\s*=\s*[\"\'](?!utf-8[\"\'])', data[:200], re.I):
        raise ValueError('Поддерживается DOCX с UTF-8 XML')
    parser = expat.ParserCreate(namespace_separator='|')
    stack, rows, paragraphs, current = [], [], [], None
    number = 0
    field_depth = 0
    node = None

    def invalid(*_):
        raise ValueError('DTD/внешние сущности в XML не поддерживаются')
    parser.StartDoctypeDeclHandler = invalid
    parser.ExternalEntityRefHandler = invalid

    def start(name, attrs):
        nonlocal current, field_depth, node, number
        local = name.rsplit('|', 1)[-1]
        stack.append(local)
        if name == W + 'p':
            if current is not None:
                current['protected'] = True
                paragraphs.append(current)
            number += 1
            current = {'number': number, 'text': [], 'segments': [], 'protected': bool(paragraphs or field_depth or any(x in PROTECTED for x in stack[:-1]))}
        if current is not None:
            if local in PROTECTED:
                current['protected'] = True
            if name == W+'pStyle' and attrs.get(W+'val', '') not in ('', 'Normal', 'Обычный'):
                current['protected'] = True
        if name == W + 'fldChar':
            typ = attrs.get(W+'fldCharType')
            if typ == 'begin': field_depth += 1
            elif typ == 'end': field_depth = max(0, field_depth-1)
        if current is not None and name == W + 't':
            pos = parser.CurrentByteIndex
            end = data.find(b'>', pos)
            if end < 0: raise ValueError('Некорректный XML')
            node = (end+1, [])

    def text(content):
        if node is not None:
            node[1].append(content)

    def end(name):
        nonlocal current, node
        if name == W+'t' and node is not None and current is not None:
            start_pos, parts = node
            value = ''.join(parts)
            current['text'].append(value)
            stop = parser.CurrentByteIndex
            # A self-closing node has no text; entity escapes aren't modified.
            if stop >= start_pos and value and b'&' not in data[start_pos:stop] and data[start_pos:stop] == value.encode('utf-8'):
                current['segments'].append((start_pos, stop, value))
            node = None
        if name == W+'p' and current is not None:
            current['text'] = ''.join(current['text'])
            rows.append(current)
            current = paragraphs.pop() if paragraphs else None
        stack.pop()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.Parse(data, True)
    return sorted(rows, key=lambda row: row["number"])


def diagnostics(rows):
    paragraphs = [(n, text.strip()) for n, text, prose in rows if prose and text.strip()]
    phrases = []
    repeated_starts = collections.defaultdict(list)
    lengths = []
    punctuation = []
    artifacts = []
    for number, text in paragraphs:
        low = text.casefold()
        for phrase in PHRASES:
            count = len(re.findall(r'(?<!\w)'+re.escape(phrase)+r'(?!\w)', low))
            if count:
                phrases.append({'paragraph': number, 'phrase': phrase, 'count': count})
        words = WORD.findall(low)
        if len(words) >= 5:
            repeated_starts[' '.join(words[:3])].append(number)
            lengths.append((number, len(words)))
        signs = {'em_dash': text.count('—'), 'en_dash': text.count('–'), 'semicolon': text.count(';'), 'ellipsis': text.count('…')}
        if sum(signs.values()) >= 3:
            punctuation.append({'paragraph': number, **signs})
        n = len(ARTIFACT.findall(text))
        if n: artifacts.append({'paragraph': number, 'count': n})
    similar = []
    for i in range(len(lengths)-3):
        group = lengths[i:i+4]
        if group[-1][0] - group[0][0] <= 5:
            counts = [length for _, length in group]
            avg = statistics.mean(counts)
            if avg >= 25 and (max(counts)-min(counts))/avg <= .12:
                similar.append([number for number, _ in group])
    return {'paragraphs_checked': len(paragraphs), 'protected_or_empty': len(rows)-len(paragraphs),
            'stock_phrases': phrases, 'repeated_openings': [{'opening': k, 'paragraphs': v} for k,v in repeated_starts.items() if len(v)>1],
            'similar_length_groups': similar, 'punctuation_review': punctuation,
            'invisible_artifacts': artifacts,
            'note': 'Редакторские подсказки, не признаки авторства. Сохраняйте обоснованный формат, цитаты, ссылки и смысл.'}


def load_edits(path):
    if path.stat().st_size > 256 * 1024:
        raise ValueError('План правок слишком большой')
    edits = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(edits,list) or not 1 <= len(edits) <= 100:
        raise ValueError('План должен содержать 1–100 правок')
    seen = set()
    for edit in edits:
        if (not isinstance(edit,dict) or set(edit) != {'paragraph','old','new'}
                or type(edit['paragraph']) is not int or edit['paragraph'] < 1
                or not isinstance(edit['old'],str) or not edit['old']
                or not isinstance(edit['new'],str) or any(c in edit['old']+edit['new'] for c in '\r\n\t')
                or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF or ord(c) in (0xFFFE,0xFFFF) for c in edit['new'])
                or len(edit['old']) > 8000 or len(edit['new']) > 8000 or edit['paragraph'] in seen):
            raise ValueError('Неверная или повторная правка: paragraph, old, new')
        seen.add(edit['paragraph'])
    return {e['paragraph']: e for e in edits}


def changed_text(value, edit):
    if value.count(edit['old']) != 1:
        raise ValueError(f"Абзац {edit['paragraph']}: исходный фрагмент не найден однозначно")
    replacement = value.replace(edit['old'],edit['new'],1)
    if re.findall(r'\d+',value) != re.findall(r'\d+',replacement) or re.findall(r'\[[^\]\n]+\]',value) != re.findall(r'\[[^\]\n]+\]',replacement):
        raise ValueError(f"Абзац {edit['paragraph']}: правка меняет число или ссылку")
    return replacement


def process(source, output=None, edits=None, paragraph=None):
    if not source.is_file() or source.stat().st_size > MAX_FILE:
        raise ValueError('Нужен существующий файл до 80 МиБ')
    suffix = source.suffix.lower()
    if suffix not in ('.docx','.txt','.md'):
        raise ValueError('Поддерживаются DOCX, Markdown и TXT (UTF-8)')
    if output is not None:
        if output.suffix.lower() != suffix or output.exists() or output.is_symlink() or output.resolve()==source.resolve():
            raise ValueError('Укажите отдельный несуществующий файл того же формата')
    if suffix == '.docx':
        xml, signed = docx_content(source)
        rows = docx_paragraphs(xml)
        if paragraph is not None:
            row = next((r for r in rows if r['number']==paragraph),None)
            if row is None: raise ValueError('Абзац не найден')
            return {'paragraph':paragraph,'text':row['text'],'protected':row['protected']}
        result = diagnostics([(r['number'],r['text'],not r['protected']) for r in rows])
        if output is not None:
            if signed: raise ValueError('Подписанный DOCX нельзя изменять')
            patches = []
            applied = set()
            for row in rows:
                edit = edits.get(row['number']) if edits is not None else None
                if row['protected'] or any(p in row['text'] for p in ('«','»','"','http://','https://')):
                    continue
                if edits is not None:
                    if edit is None:
                        continue
                    # Replacements that span formatting runs are not flattened.
                    matching = [(start,stop,value) for start,stop,value in row['segments'] if edit['old'] in value]
                    if len(matching) != 1 or row['text'].count(edit['old']) != 1:
                        raise ValueError(f"Абзац {row['number']}: правка пересекает форматирование или неоднозначна")
                    start,stop,value = matching[0]
                    cleaned = changed_text(value,edit)
                    if (value.startswith(' ') != cleaned.startswith(' ') or value.endswith(' ') != cleaned.endswith(' ')):
                        raise ValueError(f"Абзац {row['number']}: правка затрагивает границы текстового фрагмента")
                    patches.append((start,stop,escape(cleaned).encode()))
                    applied.add(row['number'])
                else:
                    for start, stop, value in row['segments']:
                        cleaned = clean_text(value)
                        if cleaned != value: patches.append((start, stop, cleaned.encode()))
            if edits is not None and applied != set(edits):
                raise ValueError('Одна или несколько правок относятся к защищённому или отсутствующему абзацу')
            for start, stop, replacement in reversed(patches):
                xml = xml[:start]+replacement+xml[stop:]
            with zipfile.ZipFile(source) as original, zipfile.ZipFile(output, 'x') as out:
                out.comment = original.comment
                for item in original.infolist():
                    out.writestr(item, xml if item.filename=='word/document.xml' else original.read(item))
            result['changed_text_nodes'] = len(patches)
    else:
        text, bom = read_plain(source)
        rows = list(markdown_blocks(text)) if suffix=='.md' else [(n,line,not any(token in line for token in ('«','»','"','http://','https://'))) for n,line in enumerate(text.splitlines(keepends=True),1)]
        if paragraph is not None:
            row = next((r for r in rows if r[0]==paragraph),None)
            if row is None: raise ValueError('Строка не найдена')
            return {'paragraph':paragraph,'text':row[1].rstrip('\r\n'),'protected':not row[2]}
        result = diagnostics(rows)
        if output is not None:
            changed = 0
            pieces = []
            applied = set()
            for number, line, prose in rows:
                if edits is not None:
                    edit = edits.get(number)
                    replacement = changed_text(line,edit) if prose and edit is not None else line
                    if prose and edit is not None: applied.add(number)
                else:
                    replacement = clean_text(line) if prose else line
                changed += replacement != line
                pieces.append(replacement)
            if edits is not None and applied != set(edits):
                raise ValueError('Одна или несколько правок относятся к защищённой или отсутствующей строке')
            with output.open('xb') as f:
                if bom: f.write(b'\xef\xbb\xbf')
                f.write(''.join(pieces).encode())
            result['changed_lines'] = changed
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check','read','clean','apply'))
    parser.add_argument('file', type=Path)
    parser.add_argument('-o','--output', type=Path)
    parser.add_argument('--edits', type=Path, help='JSON-план для apply')
    parser.add_argument('--paragraph', type=int, help='Номер абзаца DOCX или строки TXT/MD для read')
    args = parser.parse_args(argv)
    if ((args.action in ('clean','apply')) != (args.output is not None) or (args.action=='apply') != (args.edits is not None)
            or (args.action=='read') != (args.paragraph is not None) or (args.paragraph is not None and args.paragraph < 1)):
        parser.error('clean/apply требуют -o НОВЫЙ_ФАЙЛ; apply требует --edits ПЛАН.json; read требует --paragraph N')
    try:
        print(json.dumps(process(args.file,args.output,load_edits(args.edits) if args.edits else None,args.paragraph),ensure_ascii=False,indent=2))
    except (OSError,ValueError,KeyError,zipfile.BadZipFile,expat.ExpatError) as error:
        print(f'Ошибка: {error}',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
