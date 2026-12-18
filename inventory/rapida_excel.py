"""Round-trip the exact, dated Rapida file without parsing untrusted uploads."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import re
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

from django.http import HttpResponse
from django.utils.http import content_disposition_header
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .models import ImportBatch, StockSnapshot, Item


def latest(kind):
    return ImportBatch.objects.defer('original_data').filter(kind=kind).order_by('-as_of', '-pk').first()


def workbook(batch):
    wb = Workbook()
    wb.properties.created = datetime.combine(batch.as_of, datetime.min.time())
    wb.properties.identifier = f'PP2-{batch.pk}-{batch.digest}'
    ws = wb.active
    ws.title = 'PP2 Rapida'
    ws.freeze_panes = 'B2'
    ws.sheet_view.showGridLines = False
    ws.append(['Артикул', 'Наименование', 'Бренд', 'Остаток PP2', 'Дата сверки'])
    for c, width in zip(ws[1], (26, 76, 22, 18, 19)):
        ws.column_dimensions[c.column_letter].width = width
        c.fill = PatternFill('solid', fgColor='13324F')
        c.font = Font(bold=True, color='FFFFFF')
    ws.row_dimensions[1].height = 24
    data = list(StockSnapshot.objects.filter(batch=batch).order_by('sku'))
    if not data:
        raise ValueError('Нет остатков Rapida.')
    names = {}
    for article, name, brand in Item.objects.filter(article__in=[s.sku for s in data]).values_list('article','name','brand'):
        names[article] = (name, brand) if article not in names else ('','')
    for n, s in enumerate(data, 2):
        name, brand = names.get(s.sku, ('',''))
        ws.append([s.sku, name or s.name, brand or s.brand, s.quantity, batch.as_of])
        for c in ws[n][:3]:
            c.data_type = 's'
        ws.cell(n, 5).number_format = 'dd.mm.yyyy'
        if n % 2 == 0:
            for c in ws[n]:
                c.fill = PatternFill('solid', fgColor='EAF5F6')
    ws.auto_filter.ref = ws.dimensions
    raw, result = BytesIO(), BytesIO()
    wb.save(raw)
    # Normalize volatile timestamps so another web worker can verify exact bytes.
    with ZipFile(raw) as src, ZipFile(result, 'w') as dst:
        for key in sorted(src.namelist()):
            content = src.read(key)
            if key == 'docProps/core.xml':
                content = re.sub(rb'(<dcterms:modified[^>]*>)[^<]*', lambda m: m[1] + batch.as_of.isoformat().encode() + b'T00:00:00Z', content)
            dst.writestr(ZipInfo(key), content, compress_type=ZIP_DEFLATED)
    return result.getvalue()


def download(batch):
    response = HttpResponse(workbook(batch), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = content_disposition_header(True, f'Остатки_PP2_{batch.as_of:%d.%m.%Y}.xlsx')
    return response


def verify(upload, batch):
    if not upload or upload.size > 10 * 1024 * 1024 or not upload.name.lower().endswith('.xlsx'):
        raise ValueError('Выберите исходный файл XLSX из раздела «Сверка остатков» до 10 МБ.')
    digest = sha256(upload.read()).hexdigest()
    if digest != sha256(workbook(batch)).hexdigest():
        raise ValueError('Файл изменён или устарел. Скачайте актуальные остатки PP2 из сверки без изменений.')
    return digest
