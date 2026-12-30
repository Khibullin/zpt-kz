"""Read a complete month from a Kaspi report without touching warehouse accounting."""
import calendar
import hashlib
import json
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import PurePath

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from openpyxl import load_workbook

from .baselines import product_codes
from .check_workspace import _article_code
from .importing import parse_file
from .models import Item, PayrollCalculation, PayrollSalesSource, StockDocument, GoodsDocument
from .payroll import summarize


def month_end(period):
    return period.replace(day=calendar.monthrange(period.year, period.month)[1])


def read_report(raw):
    # Reuse the existing bounded XLSX reader and amount validation, without import_file.
    operations = parse_file(raw, 'sales')
    book = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    coverage = None
    header = None
    row_numbers = []
    try:
        for index, values in enumerate(book.worksheets[0].iter_rows(max_row=100, values_only=True), 1):
            for value in values:
                match = re.fullmatch(r'\s*(\d{2}\.\d{2}\.\d{4})\s*[-–—]\s*(\d{2}\.\d{2}\.\d{4})\s*', str(value or ''))
                if match:
                    coverage = tuple(datetime.strptime(v, '%d.%m.%Y').date() for v in match.groups())
            if 'Номер заказа (ID/RRN)' in values:
                header = {v: i for i, v in enumerate(values) if v}
                header_row = index
                break
        if header:
            order_column = header['Номер заказа (ID/RRN)']
            for index, values in enumerate(book.worksheets[0].iter_rows(min_row=header_row + 1, values_only=True), header_row + 1):
                if len(values) > order_column and values[order_column]:
                    row_numbers.append(index)
    finally:
        book.close()
    if not coverage or coverage[0] > coverage[1]:
        raise ValidationError('В файле не найден период отчёта. Загрузите исходный отчёт Kaspi с указанным периодом.')
    if any(not coverage[0] <= op['occurred_on'] <= coverage[1] for op in operations):
        raise ValidationError('Даты операций выходят за период отчёта.')
    for index, op in zip(row_numbers, operations, strict=True):
        op['row'] = index
        def cell(label):
            position = header.get(label, 0) - 1  # source_row excludes the first sequence column
            return op['source_row'][position] if 0 <= position < len(op['source_row']) else None
        op['document'] = str(cell('№ документа Покупки/Возврата') or '')
        op['time'] = str(cell('Время') or '')
    return operations, coverage


class References:
    def __init__(self, through, reports):
        from procurement.models import PurchaseOrder
        from .operational_evidence import confirmed_order_quantities
        self.codes = defaultdict(list)
        self.prior = defaultdict(list)
        self.receipts = defaultdict(list)
        self.sales = defaultdict(list)
        self.quantities = confirmed_order_quantities(through)
        known = {}
        for report in reports:  # latest reviewed basis wins; prior versions remain immutable
            for row in report.payload.get('rows', []):
                key = _article_code(row['code'])
                if row['group'] in {'Китай', 'Омега'}:
                    known.setdefault(key, (row['code'], row['group'], row.get('source')))
                if row['group'] == 'Омега' and row.get('cost') is not None:
                    self.prior[(str(row['order']), key, row.get('operation', 'Покупка'))].append(row)
        for order in PurchaseOrder.objects.select_related('supplier').exclude(status='cancelled'):
            title = order.title.casefold()
            if 'китай' in title and 'перв' in title:
                for row in order.items:
                    code = str(row.get('article') or '')
                    if code:
                        known.setdefault(_article_code(code), (code, 'Китай', f'/office/accounting/purchases/{order.pk}/'))
        for key, (code, group, source) in known.items():
            self.codes[key].append(dict(code=code, group=group, source=source, item=None))
        for item in Item.objects.all():
            key = _article_code(item.article or item.code)
            supplier = item.source_supplier.casefold()
            group = 'Омега' if supplier in {'omega', 'омега'} else known.get(key, (None, None))[1]
            if group:
                self.codes[key] = [entry for entry in self.codes[key] if entry['item'] is not None]
                self.codes[key].append(dict(code=item.article or item.code, group=group,
                    source=f'/office/accounting/items/{item.pk}/', item=item))
        for doc in StockDocument.objects.filter(kind='receipt', date__lte=through, status__in=['posted','received','partial']).select_related('item'):
            if doc.counterparty.casefold() in {'omega', 'омега'} and doc.unit_cost is not None:
                self.receipts[_article_code(doc.item.article or doc.item.code)].append(
                    (doc.date, doc.unit_cost, doc.item.unit, f'/office/accounting/goods/{doc.bundle_id}/'))
        for doc in GoodsDocument.objects.filter(kind='receipt', date__lte=through, evidence_only=True):
            if doc.counterparty.casefold() not in {'omega', 'омега'}:
                continue
            for row in doc.source_lines:
                code = str(row.get('article') or '')
                key = _article_code(code)
                if code and key not in self.codes:
                    self.codes[key].append(dict(code=code, group='Омега', source=f'/office/accounting/goods/{doc.pk}/', item=None))
                price = row.get('discounted_price')
                if price is not None:
                    self.receipts[key].append((doc.date, Decimal(str(price)), 'pending', f'/office/accounting/goods/{doc.pk}/'))
        for doc in StockDocument.objects.filter(kind__in=['sale', 'return'], status='posted').select_related('item'):
            if doc.external_number and doc.total_cost is not None:
                key = (doc.external_number, _article_code(doc.item.article or doc.item.code), 'Возврат' if doc.kind == 'return' else 'Покупка')
                self.sales[key].append(doc)

    def resolve(self, op):
        matches = [entry for code in product_codes(op['product']) for entry in self.codes.get(code, [])]
        if len(matches) != 1:
            return None
        return matches[0]

    def cost(self, op, ref):
        code = _article_code(ref['code'])
        key = (op['order_id'], code, op['operation'])
        explicit = re.search(r'(?:,\s*|\s)(\d+)\s*шт\.?\s*$', op['product'], re.I)
        quantity = int(explicit[1]) if explicit else None
        evidence = self.quantities.get((op['order_id'], code)) if op['operation'] == 'Покупка' else None
        if quantity is not None and evidence is not None and quantity != evidence:
            return None, 'Количество в отчёте и заказе расходится.'
        quantity = quantity or evidence
        physical = self.sales.get(key, [])
        if len(physical) == 1 and (quantity is None or physical[0].quantity == quantity):
            return abs(physical[0].total_cost), 'Себестоимость проведённой отгрузки / возврата.'
        previous = self.prior.get(key, [])
        if previous:
            prior = previous[0]
            old_quantity = re.search(r'(?:,\s*|\s)(\d+)\s*шт\.?\s*$', prior.get('title', ''), re.I)
            if quantity is None or (old_quantity and quantity == int(old_quantity[1])):
                return abs(Decimal(prior['cost'])), 'Стоимость из предыдущей сохранённой версии этого заказа.'
        if not quantity:
            return None, 'Не подтверждено количество проданного товара.'
        costs = [(cost, unit, source) for day, cost, unit, source in self.receipts.get(code, []) if day <= op['occurred_on']]
        # Do not guess a FIFO lot or convert sets/pairs using a retail title.
        choices = {(cost, unit) for cost, unit, source in costs if unit == 'piece'}
        if len(choices) == 1 and all(unit == 'piece' for cost, unit, source in costs):
            return next(iter(choices))[0] * quantity, f'Закупочная цена по приходам × {quantity} шт.'
        return None, 'Нужно уточнить закупочную партию, цену или единицу товара.'


def build_payload(operations, period, coverage, source_name, digest, references):
    rows, issues, excluded, seen = [], [], [], set()
    relevant = [op for op in operations if (op['occurred_on'].year, op['occurred_on'].month) == (period.year, period.month)]
    canonical = []
    for op in relevant:
        if op['operation'] not in {'Покупка', 'Возврат'}:
            issues.append(f'Строка {op["row"]}: неизвестный тип операции «{op["operation"]}».')
            continue
        if op['revenue'] is None:
            excluded.append(f'Строка {op["row"]}, заказ {op["order_id"]}: сумма отсутствует, начисление не выполнялось.')
            continue
        key = (op['order_id'], op['operation'], op['document'], op['occurred_on'].isoformat(), op['time'], op['product'], str(op['revenue']))
        if key in seen:
            excluded.append(f'Строка {op["row"]}: точный повтор операции исключён.')
            continue
        seen.add(key)
        canonical.append(key)
        value = -abs(op['revenue']) if op['operation'] == 'Возврат' else op['revenue']
        ref = references.resolve(op)
        group, code, source = (ref['group'], ref['code'], ref['source']) if ref else ('Не определено', op['product'], None)
        cost, basis = None, ''
        if group == 'Омега':
            cost, basis = references.cost(op, ref)
            if cost is None:
                group = 'Не определено'
            elif op['operation'] == 'Возврат':
                cost = -cost
        if group == 'Не определено':
            basis = basis or 'Не установлен поставщик / артикул товара.'
        rows.append(dict(row=op['row'], date=op['occurred_on'].strftime('%d.%m.%Y'), order=op['order_id'],
            title=op['product'], code=code, group=group, operation=op['operation'], document=op['document'],
            value=str(value), cost=str(cost) if cost is not None else None, cost_basis=basis, source=source))
    if not relevant:
        issues.append('В выбранном месяце нет строк операций. Проверьте полноту отчёта.')
    cost_groups = defaultdict(list)
    for row in rows:
        if row['group'] == 'Омега':
            cost_groups[(row['order'], row['code'], row['operation'])].append(row)
    for group in cost_groups.values():
        if len(group) > 1:
            for row in group:
                row.update(group='Не определено', cost=None,
                    cost_basis='Несколько операций по одному заказу и артикулу: уточните распределение себестоимости.')
    # Missing amount cannot silently disappear unless a valued counterpart exists.
    valued = {(op['order_id'], op['operation'], op['product']) for op in relevant if op['revenue'] is not None}
    for op in relevant:
        if op['revenue'] is None and (op['order_id'], op['operation'], op['product']) not in valued:
            issues.append(f'Заказ {op["order_id"]}: в отчёте нет суммы продажи / возврата.')
    return dict(rows=rows, source_name=source_name, source_digest=digest,
        source_period=f'{coverage[0]:%d.%m.%Y}–{coverage[1]:%d.%m.%Y}',
        period_start=period.isoformat(), period_end=min(coverage[1], month_end(period)).isoformat(),
        operations_digest=hashlib.sha256(json.dumps(sorted(canonical), ensure_ascii=False).encode()).hexdigest(),
        coverage_note=f'Продажи выбранного месяца из отчёта за {coverage[0]:%d.%m.%Y}–{coverage[1]:%d.%m.%Y}.',
        method_note='Пересчёт месяца целиком по одному файлу. Комиссии Kaspi и доставка не вычитаются. Возвраты уменьшают соответствующую базу. Складских и денежных проводок нет.',
        warnings=issues, notes=excluded)


@transaction.atomic
def upload_sales(raw, filename, period, user):
    if period.day != 1:
        raise ValidationError('Выберите месяц расчёта.')
    # All concurrent payroll uploads by this owner serialize before checking a version.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    digest = hashlib.sha256(raw).hexdigest()
    existing = PayrollCalculation.objects.filter(period=period, payload__source_digest=digest).first()
    operations, coverage = read_report(raw)
    if coverage[0] > period or coverage[1] < period:
        raise ValidationError('Отчёт должен содержать выбранный месяц с первого числа. Другой период не заменяет расчёт.')
    name = PurePath(filename.replace('\\', '/')).name[:255]
    if existing:
        PayrollSalesSource.objects.get_or_create(digest=digest, defaults=dict(filename=name, original_data=raw,
            period_start=coverage[0], period_end=coverage[1], created_by=user))
        return existing, False
    through = min(coverage[1], month_end(period))
    prior = list(PayrollCalculation.objects.order_by('-created_at', '-pk'))
    latest = next((r for r in prior if r.period == period), None)
    if latest:
        old_end = latest.payload.get('period_end')
        if not old_end:
            dates = re.findall(r'\d{2}\.\d{2}\.\d{4}', latest.payload.get('source_period', ''))
            old_end = datetime.strptime(dates[-1], '%d.%m.%Y').date().isoformat() if dates else None
        if old_end and through < min(date.fromisoformat(old_end), month_end(period)):
            raise ValidationError('Этот файл заканчивается раньше текущего расчёта. Загрузите более полный отчёт.')
    payload = build_payload(operations, period, coverage, name, digest, References(through, prior))
    # Different Excel packaging of the same monthly operations is not a new salary.
    identical = PayrollCalculation.objects.filter(period=period, payload__operations_digest=payload['operations_digest'],
        payload__period_end=payload['period_end']).first()
    if identical:
        return identical, False
    totals = summarize(payload)
    source, _ = PayrollSalesSource.objects.get_or_create(digest=digest, defaults=dict(filename=name, original_data=raw,
        period_start=coverage[0], period_end=coverage[1], created_by=user))
    preliminary = (coverage[1] < month_end(period) or timezone.localdate() < month_end(period)
                   or totals['pending_count'] > 0 or bool(payload['warnings']))
    report = PayrollCalculation.objects.create(period=period, preliminary=preliminary, payload=payload, sales_source=source, created_by=user)
    return report, True
