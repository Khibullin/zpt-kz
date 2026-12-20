"""Read-only monitoring observations, separate from approved repricing quotes.

Import writes only KaspiWorkReport JSON and an audit event. It never writes an
ACTIVE price, stock, listing, manager decision or export-ready competitor quote.
"""
from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import KaspiWorkReport


def _text(value, limit=500):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('Некорректное текстовое поле мониторинга.')
    return value


def _date(value):
    result = parse_datetime(_text(value, 60))
    if not result or timezone.is_naive(result) or result > timezone.now() + timedelta(minutes=5):
        raise ValueError('Нужна фактическая дата мониторинга с часовым поясом.')
    return result.isoformat()


def _integer(value, minimum=0, maximum=999999999, optional=False):
    if optional and value is None:
        return None
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError('Некорректное число в мониторинге.')
    return value


def _url(value, cid):
    parsed = urlsplit(_text(value))
    match = re.fullmatch(r'/shop/p/[^/?#]*-(\d+)/?', parsed.path)
    if (parsed.scheme != 'https' or parsed.hostname != 'kaspi.kz'
            or parsed.username or parsed.password or parsed.port or not match or match[1] != cid):
        raise ValueError('Ссылка мониторинга не совпадает с ID карточки Kaspi.')
    return 'https://kaspi.kz' + parsed.path.rstrip('/') + '/'


def validated_monitoring(payload, batch):
    from .apify_output import own_merchant_ids
    if (not isinstance(payload, dict) or payload.get('batch_id') != batch.pk
            or payload.get('source_sha256') != batch.file_sha256):
        raise ValueError('Мониторинг относится к другому ACTIVE.')
    snapshot = payload.get('monitoring_snapshot')
    if not isinstance(snapshot, dict):
        raise ValueError('Нужен снимок мониторинга.')
    summary = snapshot.get('summary', {})
    if not isinstance(summary, dict):
        raise ValueError('Нужны сведения об источнике мониторинга.')
    source_hash = summary.get('source_archive_sha256', '')
    if not isinstance(source_hash, str) or not re.fullmatch('[a-f0-9]{64}', source_hash):
        raise ValueError('Нужна контрольная сумма исходного архива.')
    raw_products, raw_cards, raw_offers = (snapshot.get(k) for k in ('products', 'cards', 'offers'))
    if (not isinstance(raw_products, list) or not isinstance(raw_cards, list)
            or not isinstance(raw_offers, list) or not 1 <= len(raw_cards) <= 5000
            or len(raw_offers) > 50000):
        raise ValueError('Некорректный состав мониторинга.')
    active = list(batch.repricer_active_rows.all())
    by_sku = {row.master_sku: row for row in active}
    if len(by_sku) != len(active) or len(raw_products) != len(active):
        raise ValueError('Мониторинг должен учитывать каждую строку ACTIVE ровно один раз.')
    products, card_skus = {}, defaultdict(set)
    for product in raw_products:
        if not isinstance(product, dict):
            raise ValueError('Некорректный товар мониторинга.')
        sku = product.get('sku')
        if not isinstance(sku, str) or sku not in by_sku or sku in products:
            raise ValueError('Неизвестный или повторный SKU мониторинга.')
        ids = product.get('candidate_card_ids')
        if (not isinstance(ids, list) or not ids or len(ids) > 100
                or any(not isinstance(cid, str) or not cid.isascii() or not cid.isdigit() for cid in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('Нужны уникальные ID карточек товара.')
        products[sku] = ids
        for cid in ids:
            card_skus[cid].add(sku)
    cards = {}
    for raw in raw_cards:
        if not isinstance(raw, dict):
            raise ValueError('Некорректная карточка мониторинга.')
        cid = raw.get('card_id')
        if not isinstance(cid, str) or cid not in card_skus or cid in cards or raw.get('offers_complete') is not True:
            raise ValueError('Не подтверждена полнота карточки мониторинга.')
        cards[cid] = {'card_id': cid, 'url': _url(raw.get('url'), cid),
            'seller_count': _integer(raw.get('seller_count'), maximum=10000),
            'checked_at': _date(raw.get('checked_at')), 'offers_complete': True}
    if set(cards) != set(card_skus):
        raise ValueError('Получены не все карточки мониторинга.')
    offers, seen, per_card = [], set(), Counter()
    own_ids = own_merchant_ids()
    for raw in raw_offers:
        if not isinstance(raw, dict):
            raise ValueError('Некорректное предложение мониторинга.')
        cid, mid = raw.get('card_id'), raw.get('merchant_id')
        if not isinstance(cid, str) or cid not in cards or not isinstance(mid, str) or not mid or len(mid) > 128:
            raise ValueError('Неизвестная карточка или продавец мониторинга.')
        if (cid, mid) in seen or raw.get('city_id') != '750000000' or raw.get('offers_complete') is not True:
            raise ValueError('Повтор продавца, другой город или неполная карточка.')
        if _url(raw.get('card_url'), cid) != cards[cid]['url']:
            raise ValueError('Предложение относится к другой карточке.')
        merchant_sku = _text(raw.get('merchant_sku', ''), 150)
        offer = {'card_id': cid, 'url': cards[cid]['url'], 'seller_id': mid,
            'seller': _text(raw.get('merchant_name'), 255), 'merchant_sku': merchant_sku,
            'title': _text(raw.get('seller_title', '')),
            'price': _integer(raw.get('price_kzt'), minimum=1),
            'preorder': _integer(raw.get('preorder'), maximum=3650, optional=True),
            'delivery_days': _integer(raw.get('delivery_days'), maximum=3650, optional=True),
            'checked_at': _date(raw.get('checked_at')), 'city': 'Алматы',
            'is_own': mid in own_ids, 'identity_confirmed': False}
        if not offer['seller'].strip():
            raise ValueError('Нет названия продавца.')
        offers.append(offer)
        seen.add((cid, mid))
        per_card[cid] += 1
    if any(per_card[cid] != card['seller_count'] for cid, card in cards.items()):
        raise ValueError('Количество продавцов не совпадает с полным ответом карточки.')
    if not offers:
        raise ValueError('В снимке нет наблюдений цен.')
    captured_from = min((o['checked_at'] for o in offers), key=lambda d: parse_datetime(d))
    captured_to = max((o['checked_at'] for o in offers), key=lambda d: parse_datetime(d))
    common = {'source_archive_sha256': source_hash,
        'source_archive': _text(summary.get('source_archive', ''), 150),
        'city': 'Алматы', 'city_id': '750000000',
        'captured_from': captured_from, 'captured_to': captured_to}
    snapshot_id = sha256(json.dumps([common, products, cards, offers], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    result = {}
    for sku, ids in products.items():
        scoped = [o for o in offers if o['card_id'] in ids]
        own_cards = sorted({o['card_id'] for o in scoped if o['is_own'] and o['merchant_sku'] == sku})
        result[str(by_sku[sku].pk)] = {**common, 'snapshot_id': snapshot_id,
            'active_price': by_sku[sku].price,
            'sku': sku, 'own_sku_found': bool(own_cards), 'own_card_ids': own_cards,
            'cards': [cards[cid] for cid in ids], 'offers': scoped}
    return result


def save_monitoring(request, batch, payload):
    from .views import _latest_active_batch
    from procurement.models import Activity
    with transaction.atomic():
        batch.__class__.objects.select_for_update().get(pk=batch.pk)
        latest = _latest_active_batch()
        if not latest or latest.pk != batch.pk:
            raise ValueError('ACTIVE изменился. Обновите исходные данные мониторинга.')
        incoming = validated_monitoring(payload, batch)
        report, _ = KaspiWorkReport.objects.select_for_update().get_or_create(batch=batch)
        from .monitoring_history import archive_monitoring
        archive_monitoring(batch, report.rows)
        previous_dates = [parse_datetime(row['monitoring']['captured_to'])
                          for row in report.rows.values() if row.get('monitoring')]
        if previous_dates and max(parse_datetime(s['captured_to']) for s in incoming.values()) < max(previous_dates):
            raise ValueError('Новый мониторинг старше сохранённого снимка.')
        changed = False
        for key, snapshot in incoming.items():
            previous = report.rows.get(key, {})
            if previous.get('monitoring') != snapshot:
                report.rows[key] = {**previous, 'monitoring': snapshot}
                changed = True
        if changed:
            archive_monitoring(batch, {key: {'monitoring': value} for key, value in incoming.items()})
            report.save(update_fields=['rows', 'updated_at'])
            Activity.objects.create(user=request.user, action='repricer_monitoring_import',
                details={'batch_id': batch.pk, 'source_sha256': batch.file_sha256,
                    'rows': len(incoming), 'snapshot_id': next(iter(incoming.values()))['snapshot_id']})
    return len(incoming), changed


def monitoring_display(snapshot):
    """Presentation only. No field returned here is an approved price quote."""
    if not snapshot:
        return None
    offers = [{**o, 'observed_at': parse_datetime(o['checked_at'])} for o in snapshot['offers']]
    own_cards = set(snapshot['own_card_ids'])
    for offer in offers:
        offer['same_own_card'] = offer['card_id'] in own_cards
    competitors = [o for o in offers if not o['is_own']]
    same_card = [o for o in competitors if o['same_own_card']]
    pool = same_card or competitors
    zero = [o for o in pool if o['preorder'] == 0]
    best = min(zero or pool, key=lambda o: o['price'], default=None)
    return {**snapshot, 'offers': sorted(offers, key=lambda o: (not o['same_own_card'], o['price'], o['seller_id'])),
        'best': best, 'competitor_count': len(competitors), 'same_card_competitor_count': len(same_card),
        'checked_at': parse_datetime(snapshot['captured_to']),
        'label': 'Проверить исполнение и комплектность' if snapshot['own_sku_found'] else 'Проверить нашу карточку',
        'stale': timezone.now() - parse_datetime(snapshot['captured_to']) > timedelta(hours=1)}


def apply_monitoring_display(plan, report_rows):
    cards, offers, merchants, found = {}, set(), set(), 0
    captured = []
    for item in plan:
        snapshot = report_rows.get(str(item['id']), {}).get('monitoring')
        display = monitoring_display(snapshot)
        item['monitoring'] = display
        item['filter_no_competitors'] = not item['offers'] and not display
        if not display:
            continue
        found += int(display['own_sku_found'])
        captured.append(display['checked_at'])
        for card in display['cards']:
            cards[card['card_id']] = card
        for offer in display['offers']:
            offers.add((offer['card_id'], offer['seller_id']))
            merchants.add(offer['seller_id'])
        if not item['filter_confirmed']:
            item['decision_label'] = display['label']
    return {'products': len(captured), 'cards': len(cards), 'offers': len(offers),
        'merchants': len(merchants), 'own_found': found, 'own_missing': len(captured) - found,
        'captured_at': max(captured) if captured else None}
