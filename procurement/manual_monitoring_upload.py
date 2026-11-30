"""Keep priced and inconclusive manual checks together without inventing prices."""
import hashlib
import json
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from .models import Activity, Offer, Supplier
from .manual_buying_upload import import_manual_buying_upload

STATUSES = {'observed', 'brand_review', 'not_found', 'fitment_review'}


def resolve_offer(supplier, line):
    try:
        return Offer.objects.get(pk=line['offer_id'], supplier=supplier,
            brand__iexact=line['brand'], article__iexact=line['article'])
    except (Offer.DoesNotExist, KeyError, ValueError, TypeError) as error:
        raise ValidationError('ID не совпадает с поставщиком, брендом и артикулом.') from error


@transaction.atomic
def import_manual_monitoring_upload(payload, user):
    if payload.get('schema_version') != 2:
        raise ValidationError('Неверная версия ручного мониторинга.')
    supplier = Supplier.objects.select_for_update().get(name=payload['supplier'])
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    previous = Activity.objects.filter(action='manual_buying_upload', details__digest=digest).first()
    if previous:
        return previous
    source = payload.get('source', '')
    if not isinstance(source, str) or not 1 <= len(source) <= 255:
        raise ValidationError('Неверное имя загрузки.')
    if not isinstance(payload.get('label'), str) or not 1 <= len(payload['label']) <= 180:
        raise ValidationError('Нужно название загрузки.')
    if Activity.objects.filter(action='manual_buying_upload', details__audit_source=source).exists():
        raise ValidationError('Имя загрузки уже занято другим составом.')
    lines = payload.get('rows')
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        raise ValidationError('Нужно от 1 до 100 товаров.')
    seen, priced, pending, fitment = set(), [], [], []
    for line in lines:
        offer = resolve_offer(supplier, line)
        if offer.pk in seen or line.get('status') not in STATUSES:
            raise ValidationError('Повторный товар или неизвестный статус.')
        seen.add(offer.pk)
        cost = Decimal(str(line['cost']))
        if not cost.is_finite() or cost <= 0:
            raise ValidationError('Закупочная цена должна быть положительной.')
        if len(line.get('candidate_cards', [])) > 20:
            raise ValidationError('Слишком много карточек одного товара.')
        for card in line.get('candidate_cards', []):
            if not str(card.get('url', '')).startswith('https://kaspi.kz/shop/p/'):
                raise ValidationError('Неверная ссылка карточки Kaspi.')
        if line['status'] == 'observed':
            # The selected price must be the lowest actual offer among the
            # explicitly comparable cards, not the most profitable candidate.
            comparable = [c for c in line.get('candidate_cards', []) if c.get('comparable')]
            prices = [Decimal(str(o['price'])) for c in comparable for city in c.get('cities', [])
                      for o in city.get('offers', [])]
            if not prices or any(not p.is_finite() or p <= 0 for p in prices):
                raise ValidationError('Нет положительных предложений продавцов.')
            if Decimal(str(line['price'])) != min(prices):
                raise ValidationError('Выбрана не минимальная цена сопоставимых предложений.')
            selected = next((c for c in comparable if c['id'] == str(line['product_id'])), None)
            normalize = lambda value: ''.join(str(value).upper().split()).replace('-', '')
            for card in comparable:
                if (normalize(card.get('brand')) != normalize(line['brand']) or
                        normalize(card.get('article')) != normalize(line['article'])):
                    raise ValidationError('Разные бренды или артикулы нельзя объединять.')
            if not selected or not any(Decimal(str(o['price'])) == min(prices)
                    and o['seller'] == line['seller'] for city in selected['cities'] for o in city['offers']):
                raise ValidationError('Продавец и карточка не соответствуют минимальной цене.')
            priced.append(line)
        else:
            if line.get('price') is not None or not line.get('reason'):
                raise ValidationError('Неподтверждённому результату нельзя присваивать расчётную цену.')
            (fitment if line['status'] == 'fitment_review' else pending).append(line)
    if priced:
        event = import_manual_buying_upload({**payload, 'rows': priced}, user)
    else:
        event = Activity.objects.create(user=user, action='manual_buying_upload', details={
            'label': payload['label'], 'audit_source': source, 'filename': source,
            'supplier_id': supplier.pk, 'eligible': 0, 'source_type': 'manual_browser'})
    event.details.update(schema_version=2, payload=payload, digest=digest,
        total=len(priced)+len(pending), priced=len(priced), unconfirmed=len(pending),
        pending_rows=pending, fitment_review_rows=fitment,
        fitment_review_count=len(fitment), excluded=len(priced)+len(pending)-event.details['eligible'])
    event.save(update_fields=['details'])
    return event


def pending_upload_entries(sources, supplier=None):
    events = Activity.objects.filter(action='manual_buying_upload',
        details__schema_version=2, details__audit_source__in=sources)
    if supplier:
        events = events.filter(details__supplier_id=supplier.pk)
    result = []
    for event in events.order_by('-created_at', '-pk'):
        for key in ('pending_rows', 'fitment_review_rows'):
            result.extend({**line, 'audit_file': event.details['audit_source'],
                'uploaded_at': event.created_at} for line in event.details.get(key, []))
    return result


def pending_upload_entry(source, offer):
    return next((line for line in pending_upload_entries([source], offer.supplier)
                 if line['offer_id'] == offer.pk), None)
