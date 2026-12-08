"""Immutable Omega price history and comparison; never changes purchasing facts."""
import hashlib
from datetime import date
from decimal import Decimal
from io import BytesIO
from zipfile import BadZipFile

from django.contrib import messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.paginator import Paginator
from django.http import HttpResponse, Http404
from django.shortcuts import redirect, render, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .analysis import stock_status
from .importing import load_rows, money
from .models import OmegaPriceList, PermanentBuyingItem
from .views import access, context
from .omega_monitoring_report import attach_monitoring, monitoring_filters, RESULTS

FILTERS = [('changed', 'Все изменения'), ('new', 'Новые товары'),
           ('cheaper', 'Подешевели'), ('dearer', 'Подорожали'),
           ('available', 'Появились в наличии'), ('unavailable', 'Пропали из наличия'),
           ('removed', 'Нет в новом прайсе'), ('conflict', 'Дубликаты'), ('all', 'Все')]


def identity(row):
    # Keep complete article and punctuation: different suffixes/sets stay separate.
    return tuple(str(row.get(k) or '').strip().casefold() for k in ('brand', 'article'))


def parse_file(file):
    raw = load_rows(file, max_rows=150000)
    rows = []
    for number, record in raw:
        item = {k: str(record.get(k) or '').strip() for k in ('brand', 'article', 'name')}
        if not all(item.values()):
            raise ValueError(f'Строка {number}: нужны бренд, полный артикул и название.')
        if 'stock' not in record:
            raise ValueError('Не найдена колонка остатка.')
        if record.get('cost') is None or not str(record['cost']).strip():
            raise ValueError(f'Строка {number}: не указана цена.')
        item.update(cost=str(money(record['cost'])), stock=str(record['stock'] if record['stock'] is not None else '').strip())
        rows.append(item)
    return rows


def compare_rows(old_rows, new_rows):
    def indexed(rows):
        result = {}
        for item in rows:
            group = result.setdefault(identity(item), [])
            if item not in group: group.append(item)
        return result
    old, new = indexed(old_rows), indexed(new_rows)
    result = []
    for key in old.keys() | new.keys():
        old_group, new_group = old.get(key, []), new.get(key, [])
        before, after = (old_group[0] if old_group else None), (new_group[0] if new_group else None)
        source = after or before
        if len(old_group) > 1 or len(new_group) > 1:
            def values(group, field):
                return ' / '.join(dict.fromkeys(item.get(field) or 'Не указан' for item in group)) if group else None
            result.append(dict(brand=source['brand'], article=source['article'], name=source['name'],
                old_price=None, new_price=None, old_price_text=values(old_group,'cost'),
                new_price_text=values(new_group,'cost'), delta=None, percent=None,
                old_stock=values(old_group,'stock'), new_stock=values(new_group,'stock'),
                tags=['conflict'], status='Разные строки одного артикула: уточнить'))
            continue
        previous = money(before['cost']) if before else None
        current = money(after['cost']) if after else None
        delta = current - previous if previous is not None and current is not None else None
        tags, labels = [], []
        if before is None:
            tags.append('new'); labels.append('Новый товар')
        elif after is None:
            tags.append('removed'); labels.append('Нет в новом прайсе')
        else:
            if delta < 0:
                tags.append('cheaper'); labels.append('Подешевел')
            elif delta > 0:
                tags.append('dearer'); labels.append('Подорожал')
            old_status, new_status = stock_status(before.get('stock', '')), stock_status(after.get('stock', ''))
            if old_status == 'in_stock' and new_status == 'unavailable':
                tags.append('unavailable'); labels.append('Пропал из наличия')
            elif old_status == 'unavailable' and new_status == 'in_stock':
                tags.append('available'); labels.append('Появился в наличии')
            if before.get('stock') != after.get('stock') and not any(t in tags for t in ('available', 'unavailable')):
                tags.append('stock'); labels.append('Изменился остаток')
            if before.get('name') != after.get('name'):
                tags.append('name'); labels.append('Изменилось название')
        result.append(dict(brand=source['brand'], article=source['article'], name=source['name'],
                           old_price=previous, new_price=current, delta=delta,
                           percent=delta / previous * 100 if previous and delta is not None else None,
                           old_stock=before.get('stock', '') if before else None,
                           new_stock=after.get('stock', '') if after else None,
                           tags=tags, status=', '.join(labels) or 'Без изменений'))
    return sorted(result, key=lambda r: (r['brand'].casefold(), r['article'].casefold()))


def excel_response(rows, old, new, label, profitable, mode, monitoring=None):
    from openpyxl import Workbook
    book = Workbook(write_only=True)
    sheet = book.create_sheet('Сравнение Omega')
    # All source text is literal, including formula-like product names.
    from openpyxl.cell import WriteOnlyCell
    def append(values):
        cells = []
        for value in values:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str): cell.data_type = 's'
            cells.append(cell)
        sheet.append(cells)
    append(['Omega: сравнение прайсов'])
    append(['Старый', old.checked_on.isoformat(), old.filename])
    append(['Новый', new.checked_on.isoformat(), new.filename])
    append(['Фильтр', label, 'Только выгодные' if profitable else 'Все товары'])
    if mode == 'new':
        append(['Бренд', 'Артикул', 'Наименование', 'Новая цена, ₸', 'Остаток'] +
               (['Результат проверки', 'Kaspi, ₸', 'Прибыль, ₸', 'Доходность, %', 'Причина', 'Карточка Kaspi'] if monitoring else []))
    elif mode == 'cheaper':
        append(['Бренд', 'Артикул', 'Наименование', 'Старая цена, ₸', 'Новая цена, ₸',
                'Снижение, ₸', 'Снижение, %', 'Остаток'])
    else:
        append(['Бренд', 'Артикул', 'Наименование', 'Старая цена, ₸', 'Новая цена, ₸',
                'Изменение, ₸', 'Изменение, %', 'Старый остаток', 'Новый остаток', 'Результат'])
    for r in rows:
        values = [r['brand'], r['article'], r['name']]
        if mode == 'new':
            values += [r['new_price'], r['new_stock']]
            if monitoring:
                m = r['monitoring']
                values += [m['label'], m.get('price'), m.get('profit'), m.get('roi'), m.get('reason'), m.get('url')]
        elif mode == 'cheaper':
            values += [r['old_price'], r['new_price'], -r['delta'],
                       round(-r['percent'], 2), r['new_stock']]
        else:
            values += [r.get('old_price_text',r['old_price']), r.get('new_price_text',r['new_price']),
                       r['delta'], round(r['percent'], 2) if r['percent'] is not None else None,
                       r['old_stock'], r['new_stock'], r['status']]
        append(values)
    output = BytesIO(); book.save(output)
    response = HttpResponse(output.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Omega_compare_{old.checked_on}_{new.checked_on}.xlsx"'
    return response


@access('admin', 'sales')
@require_http_methods(['GET', 'POST'])
def omega_prices(request):
    if request.method == 'POST':
        file = request.FILES.get('file')
        try:
            if request.POST.get('supplier', 'Omega') != 'Omega':
                raise ValueError('Здесь загружаются только прайсы Omega.')
            if not file or file.size > 30 * 1024 * 1024 or not file.name.lower().endswith(('.xlsx', '.csv')):
                raise ValueError('Выберите XLSX или CSV до 30 МБ.')
            checked_on = date.fromisoformat(request.POST.get('checked_on', ''))
            if checked_on > timezone.localdate():
                raise ValueError('Дата прайса не может быть в будущем.')
            original = file.read()
            rows = parse_file(SimpleUploadedFile(file.name, original))
            batch, created = OmegaPriceList.objects.get_or_create(
                sha256=hashlib.sha256(original).hexdigest(), defaults=dict(
                    filename=file.name[:255], checked_on=checked_on, rows=rows,
                    row_count=len(rows), uploaded_by=request.user, original=original))
            messages.success(request, 'Прайс сохранён.' if created else 'Этот файл уже загружен. Открыта сохранённая версия.')
            previous = OmegaPriceList.objects.filter(checked_on__lte=batch.checked_on).exclude(pk=batch.pk).order_by('-checked_on', '-pk').first()
            newer = None if previous else OmegaPriceList.objects.filter(checked_on__gte=batch.checked_on).exclude(pk=batch.pk).order_by('checked_on', 'pk').first()
            query = (f'?new={newer.pk}&old={batch.pk}' if newer else
                     f'?new={batch.pk}' + (f'&old={previous.pk}' if previous else ''))
            return redirect(reverse('procurement:supplier_price_comparison') + query)
        except (ValueError, TypeError, OSError, KeyError, UnicodeError, BadZipFile) as error:
            messages.error(request, 'Прайс не загружен: ' + str(error)[:250])
        return redirect('procurement:supplier_price_comparison')

    if request.GET.get('download'):
        if not request.GET['download'].isdigit(): raise Http404
        batch = get_object_or_404(OmegaPriceList, pk=request.GET['download'])
        if not batch.original: raise Http404('Оригинал старой загрузки не сохранился.')
        response = HttpResponse(bytes(batch.original), content_type='application/octet-stream')
        from django.utils.http import content_disposition_header
        response['Content-Disposition'] = content_disposition_header(True, batch.filename)
        return response

    history = list(OmegaPriceList.objects.defer('rows', 'original').order_by('-checked_on', '-pk'))
    batches = {str(batch.pk): batch for batch in history}
    new = batches.get(request.GET.get('new')) or (history[0] if history else None)
    old = batches.get(request.GET.get('old')) or next((b for b in history if new and b.pk != new.pk and b.checked_on <= new.checked_on), None)
    rows = []
    valid_pair = bool(old and new and old.pk != new.pk and old.checked_on <= new.checked_on)
    if valid_pair:
        rows = compare_rows(OmegaPriceList.objects.values_list('rows', flat=True).get(pk=old.pk),
                            OmegaPriceList.objects.values_list('rows', flat=True).get(pk=new.pk))
    elif old and new:
        messages.error(request, 'Выберите разные прайсы: дата старого должна быть не позже нового.')
    mode = request.GET.get('mode', 'new')
    if mode not in dict(FILTERS): mode = 'new'
    q = request.GET.get('q', '').strip()[:120]
    monitoring = attach_monitoring([r for r in rows if 'new' in r['tags']], old, new) if valid_pair and mode == 'new' else None
    result_filter = request.GET.get('result', '') if monitoring else ''
    if result_filter not in dict(RESULTS): result_filter = ''
    profitable = mode == 'cheaper' and request.GET.get('profitable') == '1'
    if q:
        rows = [r for r in rows if q.casefold() in f'{r["brand"]} {r["article"]} {r["name"]}'.casefold()]
    counts = {code: sum(bool(r['tags']) if code == 'changed' else (True if code == 'all' else code in r['tags']) for r in rows) for code, _ in FILTERS}
    if profitable:
        keys = {tuple(str(v).strip().casefold() for v in pair) for pair in
                PermanentBuyingItem.objects.filter(offer__supplier__name__in=['Omega', 'Омега']).values_list('offer__brand', 'offer__article')}
        rows = [r for r in rows if identity(r) in keys]
    if profitable:
        counts['cheaper'] = sum('cheaper' in r['tags'] for r in rows)
    rows = [r for r in rows if mode == 'all' or (bool(r['tags']) if mode == 'changed' else mode in r['tags'])]
    result_filters = monitoring_filters(rows) if monitoring else []
    if result_filter:
        rows = [r for r in rows if r.get('monitoring', {}).get('code') == result_filter]
    if request.GET.get('export') == '1' and valid_pair:
        return excel_response(rows, old, new, dict(FILTERS)[mode] + (f'; поиск: {q}' if q else ''), profitable, mode, monitoring)
    page = Paginator(rows, 50).get_page(request.GET.get('page'))
    params = request.GET.copy(); params.pop('page', None); params.pop('export', None)
    if old: params['old'] = old.pk
    if new: params['new'] = new.pk
    params['mode'] = mode
    if not profitable: params.pop('profitable', None)
    if not result_filter: params.pop('result', None)
    tabs = []
    for code, label in [('new', 'Новые товары'), ('cheaper', 'Подешевели')]:
        query = params.copy(); query['mode'] = code
        if code == 'new': query.pop('profitable', None)
        query.pop('result', None)
        tabs.append(dict(code=code, label=label, count=counts[code], query=query.urlencode()))
    for item in rows:
        if 'cheaper' in item['tags']:
            item['reduction'], item['reduction_percent'] = -item['delta'], -item['percent']
    return render(request, 'procurement/omega_prices.html', context(request,
        history=history, old=old, new=new, valid_pair=valid_pair, page=page, q=q, mode=mode,
        profitable=profitable, tabs=tabs, monitoring=monitoring, result_filters=result_filters, result_filter=result_filter, filters=[(code, label, counts[code]) for code, label in FILTERS if code not in ('new', 'cheaper')],
        page_query=params.urlencode(), today=timezone.localdate().isoformat(), total=len(rows)))
