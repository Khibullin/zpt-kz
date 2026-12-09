"""Batch-bound manager decisions. Price observations never imply human approval."""
from hashlib import sha256
import json
from urllib.parse import urlsplit, urlunsplit


def card_url(value):
    parsed = urlsplit(str(value or ''))
    if parsed.scheme != 'https' or parsed.hostname != 'kaspi.kz' or not parsed.path.startswith('/shop/p/'):
        return ''
    return urlunsplit(('https', 'kaspi.kz', parsed.path.rstrip('/') + '/', '', ''))


def fingerprint(own, offer):
    # A price/time refresh is not a change of product. Card, seller and factual
    # characteristics are: approval must never silently move to another offer.
    facts = {key: offer.get(key, '') for key in ('title', 'manufacturer', 'article', 'pack', 'characteristics')}
    raw = [own, card_url(offer.get('url')), offer.get('seller_id') or offer.get('seller'), offer.get('city', ''), facts]
    return sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def decisions(batch):
    from procurement.models import Activity
    result = {}
    if batch:
        for event in Activity.objects.filter(action='repricer_manager_review', details__batch_id=batch.pk).select_related('user').order_by('pk'):
            result[str(event.details['row_id'])] = {**event.details,
                'reviewed_at': event.created_at,
                'reviewed_by': (event.user.get_full_name() or event.user.get_username()) if event.user else 'Сотрудник'}
    return result


def prepare_offers(own, offers, decision):
    rejected = set(decision.get('rejected', []))
    result = []
    for offer in offers:
        key = fingerprint(own, offer)
        result.append({**offer, 'key': key, 'rejected': key in rejected})
    return result


def save_decision(request, batch, plan):
    from django.db import transaction
    from procurement.models import Activity
    from .price_upload import _save_floors

    action = request.POST.get('action')
    if action not in ('review_confirm', 'review_keep', 'review_reject', 'review_manual', 'review_reset'):
        raise ValueError('Неизвестное решение.')
    item = next((r for r in plan if str(r['id']) == request.POST.get('row_id')), None)
    if item is None:
        raise ValueError('Товар не относится к текущему ACTIVE.')
    key = str(item['id'])
    chosen = next((o for o in item['offers'] if o['key'] == request.POST.get('offer_' + key)), None)
    if action in ('review_confirm', 'review_reject') and (not chosen or chosen['rejected']):
        raise ValueError('Выберите предложение конкурента для сравнения.')
    if action == 'review_confirm':
        from .market_policy import is_fresh
        from django.utils.dateparse import parse_datetime
        if not is_fresh(parse_datetime(chosen['checked_at'])):
            raise ValueError('Цена конкурента устарела. Обновите мониторинг; подтверждение товара сохранится после проверки.')

    def integer(name, default, limit):
        raw = request.POST.get(name + key, '').strip()
        if not raw:
            return default
        if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= limit:
            raise ValueError('Цена — целое положительное число; комплект — от 1 до 1000.')
        return int(raw)

    manual = integer('manual_', None, 999999999)
    our_pack = integer('our_pack_', 1, 1000)
    competitor_pack = integer('competitor_pack_', 1, 1000)
    if action == 'review_manual' and manual is None:
        raise ValueError('Укажите ручную цену перед сохранением.')
    previous = item['manager_decision']
    rejected = list(previous.get('rejected', []))
    if action == 'review_reject':
        rejected = sorted(set(rejected) | {chosen['key']})
    value = {'decision': {'review_confirm': 'confirmed', 'review_keep': 'keep',
                         'review_reject': 'review', 'review_manual': 'manual', 'review_reset': 'review'}[action],
             'offer_key': chosen['key'] if action == 'review_confirm' else '',
             'own_identity': item['own_identity'], 'rejected': rejected}
    # Reject/reset/keep must remove any earlier manual override for this row.
    correction = {'manual_price': manual if action in ('review_confirm', 'review_manual') else None,
                  'our_pack': our_pack, 'competitor_pack': competitor_pack,
                  'confirmed': action in ('review_confirm', 'review_manual')}
    with transaction.atomic():
        batch.__class__.objects.select_for_update().get(pk=batch.pk)
        from .views import _latest_active_batch
        if _latest_active_batch().pk != batch.pk:
            raise ValueError('ACTIVE изменился. Обновите страницу.')
        # Serialize with Work imports and percentage changes. Recheck the exact
        # plan after taking the lock so a concurrent observation cannot be approved.
        from .price_upload import price_plan, plan_digest
        if plan_digest(batch, price_plan(batch, request.user)) != plan_digest(batch, plan):
            raise ValueError('Данные изменились. Откройте обновлённое сравнение.')
        _save_floors(request, batch, [item])
        Activity.objects.create(user=request.user, action='repricer_manual_price', details={
            'batch_id': batch.pk, 'row_id': item['id'], 'sku': item['sku'], **correction,
            'previous': {k: item[k] for k in correction}})
        Activity.objects.create(user=request.user, action='repricer_manager_review', details={
            'batch_id': batch.pk, 'row_id': item['id'], 'sku': item['sku'], **value,
            'offer': {k: v for k, v in chosen.items() if k != 'observed_at'} if chosen else {},
            'previous': {k: previous[k] for k in ('decision', 'offer_key', 'own_identity', 'rejected') if k in previous}})
    request.session.pop('repricer_download_result', None)
    return {'review_confirm': 'Товар и цена подтверждены. Решение сохранено.',
            'review_keep': 'Наша цена оставлена без изменения. Решение сохранено.',
            'review_reject': 'Предложение исключено из сравнения. Выберите другое.',
            'review_manual': 'Ручная цена сохранена и защищена от пересчёта.',
            'review_reset': 'Решение сброшено. Товар возвращён на проверку.'}[action]
