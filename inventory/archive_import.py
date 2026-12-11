"""Read historical transfer evidence without creating stock movements."""
from io import BytesIO
from itertools import islice
from pathlib import PurePath
import re
from xml.etree import ElementTree
from zipfile import ZipFile, BadZipFile
from django.core.exceptions import ValidationError
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

MAX_ROWS = 20000
WORD_NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}


def parse_archive_plan(raw, filename):
    suffix = PurePath(filename).suffix.lower()
    if suffix not in {'.xlsx', '.docx'}:
        raise ValidationError('Выберите Excel XLSX или Word DOCX. Другие форматы не поддерживаются.')
    if len(raw) > 10 * 1024 * 1024:
        raise ValidationError('Накладная — не более 10 МБ.')
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(info.file_size for info in archive.infolist()) > 50 * 1024 * 1024:
                raise ValidationError('Распакованный файл слишком большой.')
            if suffix == '.docx':
                lines = _word_lines(archive.read('word/document.xml'))
            else:
                lines = _excel_lines(raw)
    except (BadZipFile, OSError, KeyError, ValueError, IndexError, ElementTree.ParseError, InvalidFileException) as exc:
        raise ValidationError('Файл повреждён или его содержимое не соответствует формату XLSX / DOCX. Пересохраните документ и загрузите снова.') from exc
    if not lines:
        raise ValidationError('В документе не найдены товары. В Word укажите каждую позицию отдельной строкой: «Артикул — 40 штук». В Excel нужны колонки «Артикул» и «Количество».')
    seen = set()
    for line in lines:
        if line['article'] in seen:
            raise ValidationError('Повтор артикула в накладной: ' + line['article'])
        seen.add(line['article'])
    return lines


def _excel_lines(raw):
    book = load_workbook(BytesIO(raw), data_only=True, read_only=True)
    try:
        rows = list(islice(book.worksheets[0].values, MAX_ROWS + 1))
    finally:
        book.close()
    if len(rows) > MAX_ROWS:
        raise ValidationError('Не более 20 000 строк.')
    header = next((i for i, row in enumerate(rows) if 'Артикул' in row and 'Количество' in row), None)
    if header is None:
        raise ValidationError('Нужна накладная с колонками «Артикул» и «Количество».')
    columns = {value: i for i, value in enumerate(rows[header]) if value}
    lines = []
    for row in rows[header + 1:]:
        if not row or not isinstance(row[0], int):
            continue
        article = str(row[columns['Артикул']] or '').strip()
        quantity = row[columns['Количество']]
        if not article or isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or quantity < 1 or int(quantity) != quantity:
            raise ValidationError('Некорректная строка накладной.')
        unit = str(row[columns['Ед. изм.']] or 'Не указана') if 'Ед. изм.' in columns else 'Не указана'
        lines.append({'article': article, 'unit': unit, 'planned': int(quantity), 'accepted': None})
    return lines


def _word_lines(xml):
    root = ElementTree.fromstring(xml)
    paragraphs = root.findall('.//w:p', WORD_NS)
    if len(paragraphs) > MAX_ROWS:
        raise ValidationError('Не более 20 000 строк.')
    lines = []
    quantity_pattern = re.compile(r'(?<!\S)(?P<quantity>\d+)\s*(?:штук[аи]?|шт\.?|pcs\.?)\s*$', re.I)
    for paragraph in paragraphs:
        text = ''.join(node.text or '' for node in paragraph.findall('.//w:t', WORD_NS)).strip()
        match = quantity_pattern.search(text)
        if not match:
            if re.search(r'(?:штук[аи]?|шт\.?|pcs\.?)\s*$', text, re.I):
                raise ValidationError('В Word количество должно быть положительным целым числом: ' + text[:150])
            continue
        prefix = text[:match.start()].rstrip(' –—-:;,\t')
        tokens = re.findall(r'[\w][\w./-]*', prefix)
        article = next((token for token in reversed(tokens) if any(c.isdigit() for c in token)), '')
        quantity = int(match['quantity'])
        if not article or quantity < 1:
            raise ValidationError('Не удалось определить артикул или количество в строке Word: ' + text[:150])
        lines.append({'article': article, 'unit': 'шт.', 'planned': quantity, 'accepted': None})
    return lines
