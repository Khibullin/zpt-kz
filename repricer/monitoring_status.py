"""Keep missing evidence distinct from an observed absence of competitors."""
from django.utils.dateparse import parse_datetime

from .market_policy import is_fresh


def row_status(record, work, offers, cities, checks):
    if offers:
        if any(not offer['rejected'] and is_fresh(parse_datetime(offer['checked_at']))
               for offer in offers):
            return 'observed', 'Проверить', ''
        return 'stale', 'Обновить проверку', 'Нет свежей цены конкурента — обновите мониторинг'
    if work:
        if is_fresh(parse_datetime(work.get('checked_at', ''))):
            if work['status'] == 'not_found':
                return 'not_found', 'Не найдено', 'По завершённому поиску подходящий товар не найден'
            if work['status'] == 'no_competitors':
                return 'no_competitors', 'Без конкурентов', 'Проверка завершена: предложений конкурентов нет'
    elif (record.competitor_scan_status == 'NO_OFFERS'
          and is_fresh(record.competitor_checked_at) and cities
          and all(is_fresh(checks.get((record.pk, city))) for city in cities)):
        return 'no_competitors', 'Без конкурентов', 'Проверка завершена: предложений конкурентов нет'
    return 'unverified', 'Не проверено', 'Мониторинг не выполнен'


def summary(plan, monitoring):
    unverified = sum(item['filter_unverified'] for item in plan)
    state = monitoring.get('status')
    if state == 'blocked':
        return 'Мониторинг не выполнен: ' + monitoring['note']
    if state == 'running':
        return f'Мониторинг выполняется. Осталось проверить: {unverified} из {len(plan)}.'
    if not plan or unverified == len(plan):
        return 'Мониторинг не выполнен. Ожидается проверка цен в Work.'
    if unverified:
        return f'Мониторинг не завершён. Осталось проверить: {unverified} из {len(plan)}.'
    return 'Откройте «Подробнее», сравните карточки и сохраните решение.'
