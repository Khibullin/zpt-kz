import hashlib
import json
from itertools import islice
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import ZipFile
from openpyxl import load_workbook
from django.db import transaction
from catalog.retired_maintenance_kits import retired_kit
from .models import ImportBatch, StockSnapshot, KaspiOperation, RapidaReference, OperationalEvidence

def money(value, nullable=False):
    if value is None or value == '':
        return None if nullable else Decimal('0')
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.quantize(Decimal('.01')):
            raise ValueError('Некорректная денежная сумма')
        return number
    except (InvalidOperation, TypeError):
        raise ValueError('Некорректная денежная сумма')

def parse_file(raw, kind):
    if len(raw) > 10 * 1024 * 1024:
        raise ValueError('Максимальный размер файла — 10 МБ')
    with ZipFile(BytesIO(raw)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 50 * 1024 * 1024:
            raise ValueError('Слишком большой распакованный файл')
    workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        if sheet.max_row is not None and sheet.max_row > 20000:
            raise ValueError('Не более 20 000 строк за загрузку')
        rows = list(islice(sheet.iter_rows(values_only=True),20001))
        if len(rows)>20000:
            raise ValueError('Не более 20 000 строк за загрузку')
        result = []
        if kind in ('orders','rapida_events'):
            from .evidence_import import parse_evidence
            result=parse_evidence(rows,kind)
        elif kind == 'stock':
            if list(rows[0][:6]) != ['SKU','model','brand','price','PP1','PP2']:
                raise ValueError('Ожидается выгрузка остатков Kaspi с колонками SKU, model, brand, price, PP1, PP2')
            seen = set()
            for r in rows[1:]:
                if not r[0]:
                    continue
                sku = str(r[0]).strip()
                if sku in seen:
                    raise ValueError(f'Повтор SKU: {sku}')
                seen.add(sku)
                q = Decimal(str(r[5]))
                if not q.is_finite() or q < 0 or q != q.to_integral_value():
                    raise ValueError(f'Неверное количество PP2: {sku}')
                result.append(dict(sku=sku, name=str(r[1] or ''), brand=str(r[2] or ''), quantity=int(q), price=money(r[3], True)))
        elif kind == 'pp2':
            # The native Rapida fulfilment export uses "Продукт" and "Кол-во";
            # "Штрих коды" is an optional additional identifier, not a required field.
            aliases={'Артикул':'sku','SKU':'sku','Штрихкод Rapida':'sku','Штрихкод':'sku',
                     'Продукт':'sku','Кол-во':'quantity','Количество':'quantity',
                     'Остаток':'quantity','Количество, шт.':'quantity','Остаток PP2':'quantity',
                     'Наименование':'name','Название':'name','Бренд':'brand',
                     'Штрих коды':'barcode','Штрих-коды':'barcode'}
            def normalized(value):
                return str(value).strip() if value is not None else ''
            header=next((i for i,r in enumerate(rows)
                         if 'sku' in [aliases.get(normalized(v)) for v in r]
                         and 'quantity' in [aliases.get(normalized(v)) for v in r]),None)
            if header is None:
                raise ValueError('Не найдены колонки «Продукт» и «Кол-во» (либо «Артикул» и «Количество»). Загрузите исходный Excel Rapida без изменений.')
            columns={}
            for i,v in enumerate(rows[header]):
                key=aliases.get(normalized(v))
                if key and key not in columns:columns[key]=i
            seen=set()
            for row in rows[header+1:]:
                code=normalized(row[columns['sku']] if len(row)>columns['sku'] else None)
                if not code:continue
                if code in seen:raise ValueError(f'Повтор товара Rapida: {code}. Проверьте строки файла.')
                seen.add(code)
                raw_q=row[columns['quantity']] if len(row)>columns['quantity'] else None
                qty=None if raw_q in [None,''] else Decimal(str(raw_q))
                if qty is not None and (not qty.is_finite() or qty<0 or qty!=qty.to_integral_value()):
                    raise ValueError(f'Неверное количество Rapida для товара {code}')
                title=normalized(row[columns['name']]) if 'name' in columns and len(row)>columns['name'] else code
                brand=normalized(row[columns['brand']]) if 'brand' in columns and len(row)>columns['brand'] else ''
                result.append(dict(sku=code,name=title or code,brand=brand,
                                   quantity=int(qty) if qty is not None else None,price=None))
        elif kind == 'rapida':
            header = next((i for i,r in enumerate(rows) if 'Штрихкод Rapida' in r and 'Принято Rapida' in r), None)
            if header is None: raise ValueError('Ожидается акт приёмки Rapida с артикулами и штрихкодами')
            columns = {v:i for i,v in enumerate(rows[header]) if v}
            for r in rows[header+1:]:
                if not isinstance(r[0],int): continue
                article=str(r[columns['Артикул']] or '').strip()
                barcode=str(r[columns['Штрихкод Rapida']] or '').strip()
                def count(label):
                    n=Decimal(str(r[columns[label]]))
                    if not n.is_finite() or n<0 or n!=n.to_integral_value():raise ValueError('Неверное количество в акте Rapida')
                    return int(n)
                if not article or not barcode:raise ValueError('В акте отсутствует артикул или штрихкод')
                result.append(dict(article=article,barcode=barcode,planned=count('По накладной'),accepted=count('Принято Rapida')))
        elif kind == 'pp1':
            header = next((i for i,r in enumerate(rows) if 'PP1 после, шт.' in r and 'Артикул' in r), None)
            if header is None:
                raise ValueError('Ожидается файл остатков PP1 после перемещения')
            columns = {v:i for i,v in enumerate(rows[header]) if v}
            seen = set()
            for r in rows[header+1:]:
                if not isinstance(r[0], int) or not r[columns['Артикул']]:
                    continue
                sku = str(r[columns['Артикул']]).strip()
                if sku in seen:
                    raise ValueError(f'Повтор артикула: {sku}')
                seen.add(sku)
                raw_q = r[columns['PP1 после, шт.']]
                q = None if raw_q is None else Decimal(str(raw_q))
                if q is not None and (not q.is_finite() or q < 0 or q != q.to_integral_value()):
                    raise ValueError(f'Неверное количество PP1: {sku}')
                result.append(dict(sku=sku,name=sku,brand='',quantity=None if q is None else int(q),price=None))
        elif kind == 'sales':
            header = next((i for i,r in enumerate(rows) if 'Номер заказа (ID/RRN)' in r), None)
            if header is None:
                raise ValueError('Не найдены колонки отчёта операций Kaspi')
            columns = {v:i for i,v in enumerate(rows[header]) if v}
            def value(r, label):
                if label not in columns:
                    raise ValueError(f'Нет колонки: {label}')
                return r[columns[label]]
            occurrences = Counter()
            for r in rows[header+1:]:
                order = value(r, 'Номер заказа (ID/RRN)')
                if not order:
                    continue
                canonical = json.dumps([str(v) if v is not None else None for v in r], ensure_ascii=False)
                # Ignore Excel sequence number; retain repeated identical operations by occurrence.
                canonical = json.dumps(json.loads(canonical)[1:], ensure_ascii=False)
                occurrences[canonical] += 1
                fingerprint = hashlib.sha256((canonical + ':' + str(occurrences[canonical])).encode()).hexdigest()
                result.append(dict(fingerprint=fingerprint, order_id=str(order), occurred_on=datetime.strptime(str(value(r,'Дата операции')), '%d.%m.%Y').date(), operation=str(value(r,'Тип операции')), product=str(value(r,'Детали покупки') or ''), revenue=money(value(r,'Сумма операции (т)'),True), commission=money(value(r,'Комиссия за операции (т)')), pay_fee=money(value(r,'Комиссия Kaspi Pay (т)')), delivery=money(value(r,'Стоимость услуги за Kaspi Доставку')), product_bonus=money(value(r,'Оплата услуг за акцию Бонусы на товар')), review_bonus=money(value(r,'Оплата услуг за акцию Бонусы за отзыв')), other_fees=sum((money(value(r,k)) for k in ['Комиссия за операции по карте (т)','Комиссия за обеспечение платежа (т)','Комиссия Kaspi Travel (т)']), Decimal('0')), source_row=json.loads(canonical)))
        else:
            raise ValueError('Неизвестный формат')
        if kind in ('stock', 'pp1', 'pp2', 'rapida'):
            result = [r for r in result if not retired_kit(r.get('sku'), r.get('name'), r.get('article'))]
        if not result:
            raise ValueError('В файле нет данных')
        return result
    finally:
        workbook.close()

@transaction.atomic
def import_file(raw, kind, filename, as_of, user, observed_at=None):
    parsed = parse_file(raw, kind)
    if kind in ('orders','rapida_events'):
        # Serialize evidence revisions with final stock confirmation.
        from .models import Item
        list(Item.objects.select_for_update().order_by('pk').values_list('pk',flat=True))
    if observed_at and observed_at.date()!=as_of:
        raise ValueError('Время формирования и дата данных должны относиться к одному дню.')
    if kind in ('orders','rapida_events') and any(r['occurred_at'].date()>as_of for r in parsed):
        raise ValueError('В файле есть события после даты исходных данных.')
    if observed_at and kind in ('orders','rapida_events') and any(r['occurred_at']>observed_at for r in parsed):
        raise ValueError('Время события позже времени формирования файла.')
    dates=[r.get('occurred_on') or r['occurred_at'].date() for r in parsed if r.get('occurred_on') or r.get('occurred_at')]
    metadata=dict(observed_at=observed_at,source_rows=len(parsed),period_start=min(dates) if dates else None,period_end=max(dates) if dates else None)
    batch, created = ImportBatch.objects.get_or_create(kind=kind, digest=hashlib.sha256(raw).hexdigest(), defaults=dict(filename=filename[:255], as_of=as_of, created_by=user, original_data=raw, **metadata))
    if not created:
        if observed_at and batch.observed_at and observed_at!=batch.observed_at:
            raise ValueError('Для этого файла уже сохранено другое время формирования. Исходные данные не перезаписаны.')
        if observed_at and not batch.observed_at:
            batch.observed_at=observed_at
            batch.save(update_fields=['observed_at'])
        if not batch.original_data:
            batch.original_data=raw
            batch.save(update_fields=['original_data'])
        if batch.source_rows is None:
            for key,value in metadata.items():setattr(batch,key,value)
            batch.save(update_fields=list(metadata))
        return batch, 0
    count = 0
    for data in parsed:
        if kind in ('orders','rapida_events'):
            OperationalEvidence.objects.create(batch=batch,**data)
            count+=1
        elif kind in ['stock','pp1','pp2']:
            StockSnapshot.objects.create(batch=batch, warehouse='PP1' if kind == 'pp1' else 'PP2', **data)
            count += 1
        elif kind == 'rapida':
            RapidaReference.objects.create(batch=batch,**data)
            count += 1
        else:
            _, created = KaspiOperation.objects.get_or_create(fingerprint=data['fingerprint'], defaults=dict(batch=batch, **{k:v for k,v in data.items() if k != 'fingerprint'}))
            count += int(created)
    return batch, count
