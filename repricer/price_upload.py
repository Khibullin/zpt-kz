"""Prepare a native Kaspi price file on explicit staff request; never push prices."""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError
from openpyxl.utils.exceptions import InvalidFileException

from .permissions import repricer_access
from django.core import signing
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.contrib import messages
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods
from openpyxl import load_workbook

from .models import KaspiActiveExportRow, KaspiActiveSourceFile, KaspiWorkReport
from .views import _latest_active_batch
from .identity import identity

HEADERS = ('SKU', 'model', 'brand', 'price', 'PP1', 'PP2', 'PP3', 'PP4', 'PP5', 'preorder')
SALT = 'repricer.kaspi-price-upload.v1'
MAX_BYTES = 15 * 1024 * 1024


def price_plan(batch, user=None):
    from .market_policy import is_fresh, floor_records, price_floor
    from .apify_json import saved_rules
    from .models import KaspiActiveCityCheck
    records = list(KaspiActiveExportRow.objects.filter(batch=batch).select_related(
        'listing__product__brand', 'listing__repricer_rule'
    ).prefetch_related('verified_competitor_offers')) if batch else []
    from procurement.models import Preferences
    preferences = (Preferences.objects.filter(user=user).first()
                   if user is not None and any(
                       r.listing_id and r.listing.product.cost_price
                       for r in records) else None)
    cities = set(saved_rules().cities)
    report = KaspiWorkReport.objects.filter(batch=batch).first() if batch else None
    percent = report.discount_percent if report else Decimal('3')
    floors = floor_records(batch) if batch else {}
    checks = {(c.active_row_id, c.city): c.checked_at for c in KaspiActiveCityCheck.objects.filter(active_row__batch=batch)} if batch else {}
    counts = Counter(record.master_sku for record in records)
    from .manual_prices import corrections
    manual_rows = corrections(batch)
    plan = []
    for record in records:
        work = report.rows.get(str(record.pk)) if report else None
        offers = [offer for offer in record.verified_competitor_offers.all() if offer.city in cities and is_fresh(offer.checked_at)]
        best = min(offers, key=lambda offer: offer.price) if offers else None
        minimum = best.price if best else None
        work_offers = work.get('offers', []) if work else []
        fresh_work = [o for o in work_offers if is_fresh(parse_datetime(o['checked_at']))]
        work_best = min(fresh_work, key=lambda o: o['price']) if fresh_work else None
        if work:
            minimum = work_best['price'] if work_best else None
        floor = price_floor(record, floors.get(str(record.pk)), user,
                            preferences=preferences)
        correction = manual_rows.get(str(record.pk), {})
        our_pack = correction.get('our_pack', 1)
        competitor_pack = correction.get('competitor_pack', 1)
        confirmed = correction.get('confirmed', False)
        manual_price = correction.get('manual_price')
        normalized = Decimal(minimum) * our_pack / competitor_pack if minimum else None
        calculated = int((normalized * (100 - percent) / 100).to_integral_value(rounding=ROUND_FLOOR)) if normalized else None
        proposed = manual_price if manual_price is not None else calculated
        manual_ready = confirmed and manual_price is not None
        reason = ''
        if not record.master_sku or counts[record.master_sku] != 1:
            reason = 'Пустой или повторяющийся SKU в ACTIVE'
        elif record.listing_id and not record.listing.is_active:
            reason = 'Связанный товар ZPT.KZ неактивен'
        elif (our_pack != 1 or competitor_pack != 1) and not confirmed:
            reason = 'Подтвердите комплектность'
        elif manual_price is not None and not confirmed:
            reason = 'Подтвердите ручную цену'
        elif work and work['status'] != 'verified' and not confirmed:
            reason = {'analogue': 'Другой бренд или аналог — цена не меняется',
                      'not_found': 'Поиск завершён, подходящее предложение не найдено',
                      'unconfirmed': 'Совпадение товара не подтверждено'}[work['status']]
        elif work and not work_best and not manual_ready:
            reason = 'Нужна свежая проверка Work'
        elif not work and report and report.rows and not manual_ready:
            reason = 'Ожидает проверки Work'
        elif not work and not manual_ready and (record.competitor_scan_status != 'MATCHED' or not record.competitor_min_price):
            reason = 'Нет подтверждённой цены конкурента'
        elif not work and not best and not manual_ready:
            reason = 'Нет свежей цены конкурента в выбранных городах'
        elif not work and not manual_ready and (not cities or any(not is_fresh(checks.get((record.pk, city))) for city in cities)):
            reason = 'Не завершена свежая проверка выбранных городов'
        elif not record.quantity or not record.price:
            reason = 'Нет положительного остатка или текущей цены'
        elif proposed is not None and proposed >= record.price:
            reason = 'Цена не требует снижения'
        elif floor is None:
            reason = 'Укажите минимальную допустимую цену с расходами'
        if not reason and proposed < floor:
            reason = f'Цена −{percent:g}% ниже допустимого минимума'
        if not reason and not (1 <= proposed <= 999999999):
            reason = 'Расчётная цена вне допустимого диапазона'
        plan.append({
            'id': record.pk, 'sku': record.master_sku, 'title': record.product_name,
            'current': record.price, 'minimum': minimum, 'floor': floor,
            'competitor_seller': work_best['seller'] if work_best else best.seller_name if not work and best else '',
            'manual_price': manual_price, 'our_pack': our_pack, 'competitor_pack': competitor_pack,
            'confirmed': confirmed, 'calculated': calculated, 'normalized': normalized,
            'new': proposed, 'delta': proposed - record.price if proposed is not None and record.price else None,
            'final': proposed if not reason else record.price,
            'discount_percent': str(percent),
            'brand': work['manufacturer'] if work else identity(record)[1], 'article': work['article'] if work else identity(record)[2],
            'difference': Decimal(record.price) - normalized if normalized is not None and record.price else None,
            'url': work_best['url'] if work_best else best.product_url if best else record.candidate_url,
            'offers': work_offers if work else [
                {'seller': o.seller_name or o.seller_id, 'price': o.price, 'city': o.city,
                 'url': o.product_url, 'checked_at': o.checked_at.isoformat()}
                for o in record.verified_competitor_offers.all()],
            'note': work['note'] if work else record.competitor_scan_note,
            'match_status': work['status'] if work else '',
            'checked_at': parse_datetime(work_best['checked_at']) if work_best else best.checked_at if best else record.competitor_checked_at, 'reason': reason,
            'needs_floor': reason == 'Укажите минимальную допустимую цену с расходами',
            'outcome': 'lower' if not reason else 'unchanged' if reason in (
                'Подтверждённый конкурент не дешевле нашей цены', 'Цена не требует снижения') else 'review',
        })
    from .review_display import review_details
    for item in plan:
        item.update(review_details(item))
    return plan


def plan_digest(batch, plan):
    raw = json.dumps([batch.pk if batch else None, plan], default=str, sort_keys=True).encode()
    return sha256(raw).hexdigest()


def update_price_file(upload, selected):
    if not upload or not upload.name.lower().endswith('.xlsx'):
        raise ValueError('Выберите прайс-лист Kaspi в формате XLSX: Управление товарами → Прайс-лист → Скачать в Excel.')
    if upload.size > MAX_BYTES:
        raise ValueError('Файл больше 15 МБ.')
    data = BytesIO(upload.read())
    try:
        with ZipFile(data) as archive:
            if sum(info.file_size for info in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError('Слишком большой распакованный файл Excel.')
        data.seek(0)
        workbook = load_workbook(data)
    except (BadZipFile, KeyError, OSError, ParseError, InvalidFileException) as exc:
        raise ValueError('Не удалось прочитать файл Excel.') from exc
    sheet = workbook.worksheets[0]
    headers = [cell.value for cell in sheet[1]]
    if headers != list(HEADERS):
        raise ValueError('Нужен прайс-лист Kaspi с колонками SKU, model, brand, price, PP1–PP5, preorder. Имя файла, включая ACTIVE.xlsx, не влияет на проверку.')
    by_sku = {}
    for cells in sheet.iter_rows(min_row=2):
        cell = cells[0]
        if cell.value is None:
            continue
        if cell.data_type == 'f':
            raise ValueError('SKU должен быть текстом или числом, без формулы.')
        sku = str(cell.value)
        if sku in by_sku:
            raise ValueError(f'В прайс-листе повторяется SKU {sku}.')
        by_sku[sku] = cells
    missing = [item['sku'] for item in selected if item['sku'] not in by_sku]
    if missing:
        raise ValueError('В прайс-листе не найдены выбранные SKU: ' + ', '.join(missing[:5]) + '. Цены не выгружены.')
    for item in selected:
        cells = by_sku[item['sku']]
        if not (1 <= item['new'] < item['current']):
            raise ValueError('Выгрузка разрешает только снижение положительной цены.')
        if cells[3].data_type == 'f' or cells[3].value != item['current']:
            raise ValueError(f"Цена SKU {item['sku']} в прайс-листе отличается от ACTIVE. Обновите ACTIVE и проверьте расчёт повторно.")
    for item in selected:
        by_sku[item['sku']][3].value = item['new']
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def price_panel(request, batch):
    """One authoritative plan for the dashboard, across all pages and filters."""
    plan = price_plan(batch, request.user)
    eligible = [item for item in plan if not item['reason']]
    counts = Counter(item['outcome'] for item in plan)
    source = KaspiActiveSourceFile.objects.filter(batch=batch).defer('content').first() if batch else None
    has_source = bool(source and source.sha256 == batch.file_sha256 and source.filename.lower().endswith('.xlsx'))
    report = KaspiWorkReport.objects.filter(batch=batch).first() if batch else None
    monitored = bool((report and report.rows) or (batch and KaspiActiveExportRow.objects.filter(batch=batch).exclude(competitor_scan_status='').exists()))
    digest = plan_digest(batch, plan)
    downloaded = request.session.get('repricer_download_result', {})
    return {
        'plan': plan, 'eligible': eligible, 'skipped': len(plan) - len(eligible),
        'percent': report.discount_percent if report else Decimal('3'),
        'work_checked': len(report.rows) if report else 0,
        'lower': counts['lower'], 'unchanged': counts['unchanged'], 'review': counts['review'],
        'floor_rows': [item for item in plan if item['needs_floor']],
        'reasons': [{'reason': reason, 'count': count} for reason, count in Counter(
            item['reason'] for item in plan if item['reason']).items()],
        'has_source': has_source, 'needs_source': bool(batch and not source),
        'unsupported_source': bool(source and not has_source),
        'monitored': monitored, 'batch': batch,
        'downloaded': downloaded if downloaded.get('digest') == digest else None,
        'plan_token': signing.dumps({'digest': digest, 'user': request.user.pk}, salt=SALT),
    }


def _dashboard_redirect():
    from django.urls import reverse
    return redirect(reverse('repricer:dashboard') + '#kaspi-output')


def _panel_result(request, batch, status):
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        html = render_to_string('repricer/price_panel.html', {'kaspi_price_panel': price_panel(request, batch)}, request=request)
        return JsonResponse({'panel': html, 'status': status})
    messages.success(request, status)
    return _dashboard_redirect()


def _save_floors(request, batch, plan):
    from procurement.models import Activity
    from django.db import transaction
    changes = []
    for item in plan:
        raw = request.POST.get('floor_' + str(item['id']), '').strip()
        if not raw:
            continue
        if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 999999999:
            raise ValueError('Минимальная цена должна быть целым положительным числом.')
        if int(raw) != item['floor']:
            changes.append((item, int(raw)))
    with transaction.atomic():
        for item, price in changes:
            Activity.objects.create(user=request.user, action='repricer_price_floor', details={
                'batch_id': batch.pk, 'row_id': item['id'], 'sku': item['sku'],
                'price': price, 'previous': item['floor']})
    request.session.pop('repricer_download_result', None)


def _restore_source(request, batch):
    """Legacy imports discarded their original file. Restore only identical bytes."""
    upload = request.FILES.get('active_source')
    if not upload or not upload.name.lower().endswith('.xlsx') or upload.size > MAX_BYTES:
        raise ValueError('Выберите исходный ACTIVE.xlsx не больше 15 МБ.')
    data = upload.read()
    digest = sha256(data).hexdigest()
    if digest != batch.file_sha256:
        raise ValueError('Это другой файл ACTIVE. Выберите тот же оригинал, который загружался ранее. Для нового ассортимента загрузите новый ACTIVE.')
    KaspiActiveSourceFile.objects.get_or_create(batch=batch, defaults={
        'filename': upload.name, 'sha256': digest, 'content': data})


@repricer_access
@require_http_methods(['GET', 'POST'])
def prepare_kaspi_prices(request):
    # Old bookmarks lead back to the same block, never a second preparation page.
    if request.method == 'GET':
        return _dashboard_redirect()
    batch = _latest_active_batch()
    panel = price_panel(request, batch)
    try:
        payload = signing.loads(request.POST.get('plan_token', ''), salt=SALT, max_age=3600)
        digest = plan_digest(batch, panel['plan'])
        if payload != {'digest': digest, 'user': request.user.pk}:
            raise ValueError('Данные контроля цен изменились. Проверьте обновлённый расчёт и повторите скачивание.')
        if not batch:
            raise ValueError('Сначала загрузите ACTIVE.')
        action = request.POST.get('action', 'download')
        if action == 'save_percent':
            try:
                raw = request.POST.get('discount_percent', '').strip().replace(',', '.')
                percent = Decimal(raw)
                if not percent.is_finite() or not Decimal('0') <= percent <= Decimal('99.99') or percent != percent.quantize(Decimal('.01')):
                    raise ValueError
            except (ValueError, InvalidOperation):
                raise ValueError('Укажите процент от 0 до 99,99, максимум два знака после запятой.')
            from django.db import transaction
            from procurement.models import Activity
            with transaction.atomic():
                report, _ = KaspiWorkReport.objects.select_for_update().get_or_create(batch=batch)
                previous = str(report.discount_percent)
                report.discount_percent = percent
                report.save(update_fields=['discount_percent', 'updated_at'])
                Activity.objects.create(user=request.user, action='repricer_discount_percent', details={
                    'batch_id': batch.pk, 'previous': previous, 'percent': str(percent)})
            request.session.pop('repricer_download_result', None)
            return _panel_result(request, batch, 'Процент сохранён. Проверьте новые цены в таблице.')
        if action == 'restore_source':
            _restore_source(request, batch)
            return _panel_result(request, batch, 'Исходный ACTIVE восстановлен. Результаты мониторинга сохранены.')
        if action == 'save_prices':
            from .manual_prices import save_corrections
            save_corrections(request, batch, panel['plan'])
            return _panel_result(request, batch, 'Цены и комплектность сохранены. Подтверждённые ручные цены защищены от пересчёта.')
        if action == 'save_floors':
            _save_floors(request, batch, panel['plan'])
            return _panel_result(request, batch, 'Минимальные цены сохранены. Расчёт обновлён.')
        if action not in ('download', 'download_source'):
            raise ValueError('Неизвестное действие.')
        from .manual_prices import pending_corrections
        if pending_corrections(request, panel['plan']) or any(
                'floor_' + str(item['id']) in request.POST
                and request.POST['floor_' + str(item['id'])].strip() != str(item['floor'] or '')
                for item in panel['plan']):
            raise ValueError('Сначала нажмите «Сохранить цены», затем сформируйте файл.')
        ids = set(request.POST.getlist('selected'))
        selected = [item for item in panel['eligible'] if str(item['id']) in ids]
        if action == 'download' and (not selected or ids != {str(item['id']) for item in selected}):
            raise ValueError('Нет выбранных товаров, доступных для снижения цены. Проверьте причины в этом блоке.')
        source = KaspiActiveSourceFile.objects.filter(batch=batch).first()
        if not source:
            raise ValueError('Оригинал прежнего ACTIVE не сохранён. Восстановите его один раз в этом блоке.')
        data = bytes(source.content)
        if source.sha256 != batch.file_sha256 or sha256(data).hexdigest() != source.sha256:
            raise ValueError('Сохранённый оригинал ACTIVE не соответствует текущей загрузке.')
        from django.core.files.uploadedfile import SimpleUploadedFile
        if action == 'download_source':
            selected = []
            content = data
        else:
            content = update_price_file(SimpleUploadedFile(source.filename, data), selected)
        stamp = timezone.localtime().strftime('%Y%m%d-%H%M')
        filename = f'ACTIVE_original_{stamp}.xlsx' if action == 'download_source' else f'Kaspi_prices_{stamp}.xlsx'
        request.session['repricer_download_result'] = {
            'digest': digest, 'filename': filename, 'count': len(selected),
            'at': timezone.localtime().strftime('%d.%m.%Y %H:%M')}
        response = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        response['Cache-Control'] = 'private, no-store'
        response['X-Kaspi-Changed'] = str(len(selected))
        return response
    except (signing.BadSignature, ValueError) as exc:
        error = 'Расчёт устарел. Обновите расчёт в этом блоке.' if isinstance(exc, signing.BadSignature) else str(exc)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            html = render_to_string('repricer/price_panel.html', {'kaspi_price_panel': price_panel(request, batch)}, request=request)
            return JsonResponse({'error': error, 'panel': html}, status=400)
        messages.error(request, error)
        return _dashboard_redirect()


