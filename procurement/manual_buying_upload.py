"""Record explicitly supplied browser observations without rewriting source offers."""
import hashlib
import json
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from .analysis import stock_status
from .catalog_paging import MIN_PROFITABLE_COST, MIN_PROFITABLE_ROI, net_buying_profit
from .models import Activity, KaspiPriceAudit, Offer, PermanentBuyingItem, Preferences, Supplier


@transaction.atomic
def import_manual_buying_upload(payload, user):
    # Supplier lock serializes retries without adding a second product catalogue.
    supplier = Supplier.objects.select_for_update().get(name=payload['supplier'])
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    previous = Activity.objects.filter(action='manual_buying_upload',
        details__digest=digest).first()
    if previous:
        return previous
    preferences = Preferences.objects.get(user=user)
    if preferences.commission is None or preferences.expenses is None:
        raise ValidationError('Для расчёта нужны сохранённые комиссия и расходы пользователя.')
    source = payload['source']
    if not isinstance(source, str) or not source or len(source) > 255:
        raise ValidationError('Неверное имя загрузки.')
    if not isinstance(payload.get('label'), str) or not 1 <= len(payload['label']) <= 180:
        raise ValidationError('Нужно название загрузки длиной до 180 символов.')
    if Activity.objects.filter(action='manual_buying_upload', details__audit_source=source).exists():
        raise ValidationError('Имя загрузки уже занято другим составом.')
    if not payload.get('rows') or len(payload['rows']) > 100:
        raise ValidationError('Ручная партия должна содержать от 1 до 100 товаров.')
    admitted = 0
    seen = set()
    for line in payload['rows']:
        key = (line['brand'], line['article'])
        if key in seen:
            raise ValidationError('Повторный артикул в партии.')
        seen.add(key)
        try:
            offer = Offer.objects.get(supplier=supplier, brand__iexact=line['brand'],
                article__iexact=line['article'], **({'pk': line['offer_id']} if line.get('offer_id') else {}))
        except (Offer.DoesNotExist, Offer.MultipleObjectsReturned) as exc:
            raise ValidationError('Не найден однозначный товар: ' + ' '.join(key)) from exc
        cost, price = Decimal(str(line['cost'])), Decimal(str(line['price']))
        if not cost.is_finite() or not price.is_finite() or cost <= 0 or price <= 0:
            raise ValidationError('Закупка и цена продавца должны быть положительными.')
        product_id = str(line['product_id'])
        url = line['url']
        if not product_id.isdecimal() or not url.startswith('https://kaspi.kz/shop/p/'):
            raise ValidationError('Нужна проверенная карточка Kaspi.')
        if not url.split('?')[0].rstrip('/').endswith('-' + product_id):
            raise ValidationError('Код товара не совпадает со ссылкой Kaspi.')
        profit = net_buying_profit(price, cost, preferences.commission, preferences.expenses)
        roi = profit * Decimal(100) / cost
        evidence = {
            'source_type': 'manual_browser', 'checked_on': payload['checked_on'],
            'city': '750000000', 'city_name': 'Алматы',
            'coverage': 'viewed_cards_and_sellers_only', 'national_minimum_confirmed': False,
            'supplier_stock': str(line['stock']),
            'supplier_pricelist': payload['supplier_pricelist'],
            'supplier_pricelist_sha256': payload['supplier_pricelist_sha256'],
            'supplier_source_row': line['source_row'],
            'supplier_pricelist_date': payload.get('supplier_pricelist_date'),
            'application': line.get('application', ''),
            'seller': {'name': line['seller'], 'price': str(price)},
        }
        for key in ('cities_checked', 'cities_checked_names', 'coverage', 'searches',
                    'candidate_cards', 'monitoring_notes', 'supplier_oem', 'supplier_title',
                    'supplier_category', 'supplier_brand', 'supplier_article', 'supplier_stock'):
            if key in line:
                evidence[key] = line[key]
        audit, created = KaspiPriceAudit.objects.get_or_create(
            offer=offer, source_filename=source, defaults={
                'min_price': price, 'product_id': product_id, 'card_url': url,
                'card_title': line.get('card_title') or ' '.join((line['brand'], line.get('name') or 'рычаг подвески', line['article'])),
                'seller_name': line['seller'], 'cost_snapshot': cost,
                'commission_snapshot': preferences.commission,
                'expenses_snapshot': max(Decimal(250), preferences.expenses),
                'profit': profit, 'roi': roi, 'card_ids': line.get('card_ids') or [product_id],
                'identity_status': 'needs_review', 'minimum_review_status': 'needs_review',
                'price_evidence': evidence,
            })
        if not created:
            raise ValidationError('Для этого источника уже есть расчёт; прежние данные не перезаписаны.')
        if line.get('comparison'):
            from .models import BuyingComparisonMaterial
            comparison = line['comparison']
            BuyingComparisonMaterial.objects.get_or_create(offer=offer,
                source_filename=source, kaspi_product_id=product_id, defaults={
                    'supplier_data': comparison.get('supplier', {}),
                    'kaspi_data': comparison.get('kaspi', {})})
        if (cost >= MIN_PROFITABLE_COST and profit >= max(Decimal(1000), preferences.best_min_profit)
                and roi >= MIN_PROFITABLE_ROI and stock_status(str(line['stock'])) == 'in_stock'):
            PermanentBuyingItem.objects.get_or_create(offer=offer, defaults={
                'source': 'manual', 'product_id': product_id, 'title': audit.card_title,
                'kaspi_url': url, 'cost_snapshot': cost, 'kaspi_price_snapshot': price,
                'commission_snapshot': audit.commission_snapshot,
                'expenses_snapshot': audit.expenses_snapshot, 'profit_snapshot': profit,
                'roi_snapshot': roi, 'identity_status': 'candidate'})
            admitted += 1
    return Activity.objects.create(user=user, action='manual_buying_upload', details={
        'label': payload['label'], 'supplier_id': supplier.pk, 'digest': digest,
        'audit_source': source, 'filename': source, 'total': len(seen),
        'eligible': admitted, 'excluded': len(seen) - admitted,
        'source_type': 'manual_browser', 'payload': payload,
    })
