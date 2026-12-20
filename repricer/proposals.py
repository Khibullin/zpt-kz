"""Editable export proposals; observation and live catalogue prices stay intact."""
from collections import Counter
from decimal import Decimal, ROUND_FLOOR

from django.utils.dateparse import parse_datetime

from .market_policy import is_fresh

from procurement.models import Activity

# Owner's explicit exception, retained when a new ACTIVE or monitoring arrives.
KEEP_PRICE_ARTICLES = {'8126100U851025'}
ACTION = 'repricer_price_proposal'


def apply_proposals(plan, saved):
    counts = Counter(item['sku'] for item in plan)
    for item in plan:
        observation = item.get('new_monitoring') or {}
        current = observation.get('own_price') or item['current']
        offer = observation.get('best')
        minimum = offer['price'] if offer else item['normalized']
        computed = int((Decimal(minimum) * (100 - Decimal(item['discount_percent'])) / 100)
                       .to_integral_value(rounding=ROUND_FLOOR)) if minimum else None
        if computed is not None and item['current'] and current:
            computed = min(computed, item['current'], current)
        keep = item['article'].strip().upper() in KEEP_PRICE_ARTICLES or (
            item['manager_decision'].get('decision') == 'keep'
            and item['manager_decision'].get('own_identity') == item['own_identity'])
        custom = saved.get(str(item['id']))
        proposed = current if keep else custom if custom is not None else (
            item['new'] if item['manual_ready'] or item['manager_confirmed'] else computed)
        if keep:
            item.update(new=item['current'], final=item['current'], delta=0,
                        reason='Наша цена сохранена менеджером', outcome='unchanged')
        delta = proposed - current if proposed is not None and current else None
        export_reason = ''
        if keep:
            export_reason = 'Оставить нашу цену'
        elif not item['sku'] or counts[item['sku']] != 1:
            export_reason = 'Пустой или повторяющийся SKU'
        elif not item['listing_active'] or not item['quantity'] or not item['current']:
            export_reason = 'Нет активного товара, остатка или нашей цены'
        elif proposed is None or not 1 <= proposed <= 999999999:
            export_reason = 'Нет положительной новой цены'
        elif proposed >= item['current'] or (current and proposed >= current):
            export_reason = 'Цена не требует снижения'
        elif item['floor'] is not None and proposed < item['floor']:
            export_reason = 'Предложенная цена ниже допустимого минимума'
        elif custom is None and not item['manual_ready'] and not is_fresh(
                parse_datetime(offer['checked_at']) if offer else item['checked_at']):
            export_reason = 'Обновите мониторинг цен'
        item.update(proposal=proposed, proposal_current=current,
                    proposal_delta=delta,
                    proposal_percent=Decimal(delta) / current * 100 if delta is not None else None,
                    proposal_edited=custom is not None and not keep,
                    proposal_keep=keep,
                    proposal_selectable=not export_reason, proposal_export_reason=export_reason)


def pending(request, plan):
    changes = []
    for item in plan:
        key = 'proposal_' + str(item['id'])
        if key not in request.POST:
            continue
        raw = request.POST[key].strip()
        if raw == str(item['proposal'] if item['proposal'] is not None else ''):
            continue
        if item['proposal_keep']:
            raise ValueError('Для этого товара сохранена наша цена.')
        if not raw:
            price = None  # Clear an override and return to the calculation.
        elif not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 999999999:
            raise ValueError('Предложение должно быть целой положительной ценой в тенге.')
        else:
            price = int(raw)
            ceiling = min(p for p in (item['current'], item['proposal_current']) if p) if item['current'] else None
            if ceiling is None or price > ceiling:
                raise ValueError('Предложенная цена не должна быть выше нашей текущей цены.')
        changes.append((item, price))
    return changes


def save(request, batch, plan):
    changes = pending(request, plan)  # Validate every row before writing anything.
    for item, price in changes:
        Activity.objects.create(user=request.user, action=ACTION, details={
            'batch_id': batch.pk, 'row_id': item['id'], 'sku': item['sku'],
            'price': price, 'previous': item['proposal']})
    request.session.pop('repricer_download_result', None)
    return len(changes)
