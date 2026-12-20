"""Read-only historical comparison. Observations never authorize price changes."""
from collections import Counter
from decimal import Decimal

from django.utils.dateparse import parse_datetime

from .models import KaspiMonitoringSnapshot
from .monitoring import monitoring_display


def archive_monitoring(batch, rows):
    groups = {}
    for key, row in rows.items():
        snapshot = row.get('monitoring')
        if snapshot:
            groups.setdefault(snapshot['snapshot_id'], {})[key] = snapshot
    for snapshot_id, snapshots in groups.items():
        KaspiMonitoringSnapshot.objects.get_or_create(batch=batch, snapshot_id=snapshot_id,
            defaults={'rows': snapshots, 'captured_at': max(
                parse_datetime(s['captured_to']) for s in snapshots.values())})


def observation(snapshot, active_price=None):
    if not snapshot:
        return None
    display = monitoring_display(snapshot)
    own = [o for o in display['offers'] if o['is_own'] and o['merchant_sku'] == snapshot['sku']]
    own_prices = {o['price'] for o in own}
    # Conflicting own offers require review. Never manufacture a historical price.
    price = next(iter(own_prices)) if len(own_prices) == 1 else snapshot.get('active_price', active_price) if not own_prices else None
    return {'own_price': price, 'best': display['best'], 'checked_at': display['checked_at'],
            'own_source': 'Наше предложение' if len(own_prices) == 1 else 'ACTIVE' if not own_prices else 'Разные цены нашего SKU',
            'unconfirmed': True}


def monitoring_history(plan, batch, report_rows):
    has_monitoring = any(row.get('monitoring') for row in report_rows.values())
    runs = list(KaspiMonitoringSnapshot.objects.filter(batch=batch)[:2]) if batch and has_monitoring else []
    counts = Counter()
    for item in plan:
        current = report_rows.get(str(item['id']), {}).get('monitoring')
        # Archive matches are by exact merchant SKU, including leading zeroes.
        previous = next((s for run in runs for s in run.rows.values()
            if s['sku'] == item['sku'] and current
            and s['snapshot_id'] != current['snapshot_id']
            and parse_datetime(s['captured_to']) < parse_datetime(current['captured_to'])), None)
        item['previous_monitoring'] = observation(previous)
        item['new_monitoring'] = observation(current, item['current'])
        item['display_cheaper'] = item['competitor_cheaper']
        item['price_relation'] = 'missing'
        item['comparison_unconfirmed'] = True
        item['comparison_difference'] = None
        item['comparison_percent'] = None
        if current:
            latest = item['new_monitoring']
            best, own_price = latest['best'], latest['own_price']
            if best and own_price:
                difference = Decimal(own_price) - best['price']
                item['comparison_difference'] = abs(difference)
                item['comparison_percent'] = abs(difference) / own_price * 100
                item['price_relation'] = 'cheaper' if difference > 0 else 'equal' if difference == 0 else 'ours_cheaper'
                item['display_cheaper'] = difference > 0
        elif item['normalized'] is not None and item['current']:
            difference = Decimal(item['current']) - item['normalized']
            item['comparison_difference'] = abs(difference)
            item['comparison_percent'] = abs(difference) / item['current'] * 100
            item['comparison_unconfirmed'] = not item['manager_confirmed']
            item['price_relation'] = 'cheaper' if difference > 0 else 'equal' if difference == 0 else 'ours_cheaper'
            item['display_cheaper'] = difference > 0
        counts[item['price_relation']] += 1
        item['relation_label'] = {'cheaper': 'Конкурент дешевле', 'ours_cheaper': 'Мы дешевле',
                                  'equal': 'Цена равна', 'missing': 'Нет данных для сравнения'}[item['price_relation']]
    previous_dates = [i['previous_monitoring']['checked_at'] for i in plan if i['previous_monitoring']]
    current_dates = [i['new_monitoring']['checked_at'] for i in plan if i['new_monitoring']]
    return {'previous_at': max(previous_dates) if previous_dates else None,
            'current_at': max(current_dates) if current_dates else None,
            'counts': {key: counts[key] for key in ('cheaper', 'ours_cheaper', 'equal', 'missing')}}
