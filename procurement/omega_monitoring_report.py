"""Display saved monitoring evidence only for its exact archived price pair."""
from decimal import Decimal, InvalidOperation

from .models import Activity

REPORT_JOB = 'omega_price_monitoring_report'
RESULTS = [('eligible', 'В «Выгодных»'), ('financial', 'Не проходит условия'),
           ('not_found', 'Не найдено точное совпадение артикула'), ('oem_conflict', 'Не совпал OEM'),
           ('no_stock', 'Нет в наличии'), ('unchecked', 'Не проверен')]


def attach_monitoring(rows, old, new):
    event = Activity.objects.filter(action='manual_monitoring_checkpoint',
        details__job=REPORT_JOB,
        details__records__0__pricelist_sha256=new.sha256,
        details__records__0__old_pricelist_sha256=old.sha256).order_by('-id').first()
    if not event:
        return None
    report = event.details['records'][0]
    entries = {(r['brand'].strip().casefold(), r['article'].strip().casefold()): r
               for r in report.get('rows', [])}
    labels = dict(RESULTS)
    for row in rows:
        entry = entries.get((row['brand'].strip().casefold(), row['article'].strip().casefold()))
        result = dict(code='unchecked', label=labels['unchecked'], reason='Для этого товара проверки нет.')
        if entry:
            try:
                matches = Decimal(str(entry['cost'])) == row['new_price']
            except (KeyError, InvalidOperation, TypeError):
                matches = False
            if matches and entry.get('code') in labels:
                result = {**entry, 'label': labels[entry['code']]}
                # Keep numbers numeric for templates and Excel; never evaluate source formulas.
                for key in ('price', 'profit', 'roi'):
                    result[key] = Decimal(str(entry[key])) if entry.get(key) is not None else None
                url = entry.get('url', '')
                result['url'] = url if url.startswith('https://kaspi.kz/shop/p/') else ''
        row['monitoring'] = result
    return dict(checked_on=report.get('checked_on'), published_at=event.created_at,
                scope=report.get('scope', ''), source_id=event.pk)


def monitoring_filters(rows):
    return [dict(code=code, label=label,
                 count=sum(r.get('monitoring', {}).get('code') == code for r in rows))
            for code, label in RESULTS]
