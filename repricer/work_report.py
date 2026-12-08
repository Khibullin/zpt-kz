"""Authenticated bridge for explicit Work monitoring; no crawler or paid job."""
import json
from datetime import timedelta
from urllib.parse import urlsplit

from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.contrib import messages
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from .identity import identity, article_key, brand_key, RETAILER_BRANDS, NEUTRAL_BRANDS
from .models import KaspiWorkReport
from .permissions import repricer_access


def validated_report(payload, batch):
    from .apify_output import own_merchant_ids
    from .services import configured_own_merchants
    own_ids = own_merchant_ids()
    own_names = {brand_key(name) for name in configured_own_merchants()[1]} | RETAILER_BRANDS
    if not isinstance(payload, dict) or payload.get('batch_id') != batch.pk or payload.get('source_sha256') != batch.file_sha256:
        raise ValueError('Результаты относятся к другому ACTIVE. Обновите исходные данные Work.')
    rows = {row.pk: row for row in batch.repricer_active_rows.select_related('listing__product__brand')}
    incoming = payload.get('rows')
    if not isinstance(incoming, list) or not incoming or len(incoming) > len(rows):
        raise ValueError('Нужен непустой список проверенных строк ACTIVE.')
    result = {}
    for item in incoming:
        if not isinstance(item, dict) or type(item.get('row_id')) is not int or item['row_id'] not in rows:
            raise ValueError('Неизвестная строка ACTIVE.')
        key = str(item['row_id'])
        if key in result:
            raise ValueError('Повторная строка в результатах Work.')
        row = rows[item['row_id']]
        status = item.get('status')
        if status not in ('verified', 'analogue', 'unconfirmed', 'not_found'):
            raise ValueError('Неизвестный статус Work.')
        note = item.get('note', '')
        if not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise ValueError('Укажите основание проверки товара.')
        _, expected_brand, expected_article = identity(row)
        article = item.get('article', '')
        manufacturer = item.get('manufacturer', '')
        if not isinstance(article, str) or not isinstance(manufacturer, str):
            raise ValueError('Артикул и производитель должны быть текстом.')
        if status == 'verified':
            if (not expected_article or article_key(article) != article_key(expected_article)
                    or brand_key(manufacturer) in RETAILER_BRANDS | NEUTRAL_BRANDS
                    or (expected_brand and brand_key(manufacturer) != brand_key(expected_brand))
                    or item.get('same_variant') is not True
                    or item.get('manufacturer_confirmed') is not True):
                raise ValueError('Не подтверждены полный артикул, производитель или исполнение товара.')
        offers = item.get('offers', [])
        if not isinstance(offers, list) or len(offers) > 500:
            raise ValueError('Некорректные предложения продавцов.')
        cleaned = []
        for offer in offers:
            if not isinstance(offer, dict):
                raise ValueError('Некорректное предложение продавца.')
            price, url = offer.get('price'), offer.get('url', '')
            if not isinstance(url, str):
                raise ValueError('Нужна ссылка на карточку Kaspi.')
            parsed = urlsplit(url)
            seller = offer.get('seller', '')
            if (type(price) is not int or not 1 <= price <= 999999999
                    or len(url) > 500 or parsed.scheme != 'https' or parsed.hostname != 'kaspi.kz'
                    or not parsed.path.startswith('/shop/p/')
                    or not isinstance(seller, str) or not seller.strip()
                    or brand_key(seller) in own_names
                    or str(offer.get('seller_id', '')) in own_ids
                    or offer.get('available') is not True):
                raise ValueError('Нужны цена, наличие, сторонний продавец и ссылка Kaspi.')
            checked = parse_datetime(str(offer.get('checked_at', '')))
            if not checked or timezone.is_naive(checked) or checked > timezone.now() + timedelta(minutes=5):
                raise ValueError('Нужна фактическая дата проверки с часовым поясом.')
            cleaned.append({'price': price, 'seller': seller[:255], 'seller_id': str(offer.get('seller_id', ''))[:128], 'url': url[:500],
                            'city': str(offer.get('city', ''))[:80], 'checked_at': checked.isoformat()})
        if status in ('verified', 'analogue') and not cleaned:
            raise ValueError('Для найденного товара нужны предложения продавцов.')
        if status in ('not_found', 'unconfirmed') and cleaned:
            raise ValueError('Неподтверждённую цену сохраните со статусом аналога.')
        result[key] = {'status': status, 'note': note, 'article': article[:150],
                       'manufacturer': manufacturer[:150], 'offers': cleaned}
    return result


@repricer_access
@never_cache
@require_http_methods(['GET', 'POST'])
def work_report(request):
    from .views import _latest_active_batch
    batch = _latest_active_batch()
    if not batch:
        return JsonResponse({'error': 'Сначала загрузите ACTIVE.'}, status=400)
    if request.method == 'GET':
        if request.GET.get('view') == 'import':
            return render(request, 'repricer/work_import.html', {'batch': batch})
        rows = []
        for row in batch.repricer_active_rows.select_related('listing__product__brand'):
            name, brand, article = identity(row)
            rows.append({'row_id': row.pk, 'sku': row.master_sku, 'title': name,
                         'manufacturer': brand, 'article': article, 'price': row.price})
        return JsonResponse({'batch_id': batch.pk, 'source_sha256': batch.file_sha256,
                             'filename': batch.filename, 'rows': rows})
    form_submission = request.content_type in ('application/x-www-form-urlencoded', 'multipart/form-data')
    try:
        raw = request.POST.get('report', '') if form_submission else request.body
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError('Отчёт больше 5 МБ.')
        payload = json.loads(raw)
        with transaction.atomic():
            # Serialize imports and percentage changes; a report never rebinds to a new file.
            batch.__class__.objects.select_for_update().get(pk=batch.pk)
            if _latest_active_batch().pk != batch.pk:
                raise ValueError('ACTIVE изменился. Обновите исходные данные Work.')
            rows = validated_report(payload, batch)
            report, _ = KaspiWorkReport.objects.select_for_update().get_or_create(batch=batch)
            report.rows = {**report.rows, **rows}
            report.save(update_fields=['rows', 'updated_at'])
            from procurement.models import Activity
            Activity.objects.create(user=request.user, action='repricer_work_import',
                                    details={'batch_id': batch.pk, 'source_sha256': batch.file_sha256,
                                             'rows': rows})
        if form_submission:
            messages.success(request, f'Результаты Work сохранены: {len(rows)} товаров.')
            return redirect('repricer:dashboard')
        return JsonResponse({'saved': len(rows), 'batch_id': batch.pk})
    except (ValueError, TypeError, OverflowError) as exc:
        return JsonResponse({'error': str(exc)}, status=400)
