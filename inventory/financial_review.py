"""Read-only explanations of financial observations; never warehouse evidence."""
from collections import defaultdict
from datetime import date

from .models import KaspiOperation


def attach_financial_review(analysis, baseline, resolve_event, resolve_row):
    # Imported reports overlap. Reuse the goods identity (order/product/direction)
    # instead of counting payment rows, and never infer a missing quantity as one.
    from .baselines import goods_events
    through = analysis['rollforward']['through']
    sales = analysis['sources'].get('sales', {}).get('batch')
    if not sales:
        return
    observed = list(KaspiOperation.objects.filter(occurred_on__lte=through).values(
        'order_id', 'occurred_on', 'operation', 'product'))
    events = goods_events(observed)
    latest = sales.period_end or max((r['occurred_on'] for r in observed), default=None)
    analysis['sales_last_operation'] = latest
    if latest and latest < through:
        analysis['sales_period_note'] = (
            f'Последняя операция в отчёте: {latest:%d.%m.%Y}. '
            'Более поздние продажи и возвраты этим файлом не подтверждены.')
    indexed = defaultdict(list)
    for key, event in events.items():
        code = resolve_event(event)
        if code:
            indexed[code].append(dict(event, key=key))
    for row in analysis['comparisons']:
        # Keep routine matching rows compact. Details belong to an actual review.
        if not row.get('needs_review') and not row.get('review_hold'):
            continue
        code = resolve_row(row)
        if not code:
            continue
        found = sorted(indexed.get(code, []), key=lambda e: (e['date'], e['order']))
        recent = [e for e in found if e['date'] >= baseline.as_of.isoformat()
                  and e['key'] not in baseline.sales_events]
        earlier = [e for e in found if e not in recent]
        details = []
        for event in recent:
            day = date.fromisoformat(event['date']).strftime('%d.%m.%Y')
            quantity = (f"{event['quantity']} шт." if event['quantity'] is not None
                        else 'количество не указано')
            if event['ambiguous']:
                quantity = 'количество противоречиво'
            repeated = (f"; финансовых строк: {event['rows']}, один заказ"
                        if event['rows'] > 1 else '')
            kind = 'Покупка' if event['operation'] == 'Покупка' else 'Возврат денег'
            details.append((f'{kind} · {day}', f"№{event['order']}; {quantity}{repeated}"))
        if not recent:
            details.append(('После контрольной точки',
                            'Покупок и возвратов в загруженных данных не найдено.'))
        purchases = [e for e in earlier if e['operation'] == 'Покупка']
        if purchases:
            event = purchases[-1]
            day = date.fromisoformat(event['date']).strftime('%d.%m.%Y')
            details.append(('Последняя ранее учтённая покупка', f"{day} · №{event['order']}"))
        returns = [e for e in earlier if e['operation'] == 'Возврат']
        for event in returns:
            day = date.fromisoformat(event['date']).strftime('%d.%m.%Y')
            details.append(('Ранее учтённый возврат денег', f"{day} · №{event['order']}"))
        if recent or returns:
            details.append(('Фактическая отгрузка / приёмка',
                            'Финансовая операция не подтверждает дату складского движения.'))
        if analysis.get('sales_period_note'):
            details.append(('Период отчёта', analysis['sales_period_note']))
        row['financial_details'] = details
