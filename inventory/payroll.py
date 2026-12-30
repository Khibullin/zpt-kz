"""Versioned private payroll snapshots; never posts stock or cash movements."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError


def summarize(payload):
    """Recompute the owner's two commission bases from saved, reviewed rows."""
    if not isinstance(payload, dict) or not isinstance(payload.get('rows'), list):
        raise ValidationError('Нужны сохранённые строки расчёта.')
    totals = {k: Decimal('0') for k in ('china_sales', 'omega_sales', 'omega_cost', 'pending_sales')}
    totals['pending_count'] = 0
    seen = set()
    for row in payload['rows']:
        try:
            key = (row['row'], row['order'], row['code'])
            if key in seen:
                raise ValidationError('Повтор строки расчёта.')
            seen.add(key)
            value = Decimal(row['value'])
            if not value.is_finite():
                raise ValueError
            group = row['group']
            if group == 'Китай':
                totals['china_sales'] += value
            elif group == 'Омега':
                cost = Decimal(row['cost'])
                if not cost.is_finite() or (cost < 0 and row.get('operation') != 'Возврат'):
                    raise ValueError
                totals['omega_sales'] += value
                totals['omega_cost'] += cost
            elif group == 'Не определено':
                totals['pending_sales'] += value
                totals['pending_count'] += 1
            else:
                raise ValueError
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise ValidationError('Проверьте суммы, поставщика и закупочную стоимость строк.') from exc
    totals['base_salary'] = Decimal('100000')
    totals['omega_markup'] = totals['omega_sales'] - totals['omega_cost']
    for base, bonus in [('china_sales', 'china_bonus'), ('omega_markup', 'omega_bonus')]:
        totals[bonus] = (totals[base] * Decimal('.20')).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    totals['salary'] = totals['base_salary'] + totals['china_bonus'] + totals['omega_bonus']
    return totals


def validate_payload(payload):
    summarize(payload)
    for key in ('source_name', 'source_digest', 'source_period', 'coverage_note'):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise ValidationError('Не указан источник или период расчёта.')
    digest = payload['source_digest']
    if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValidationError('Некорректная контрольная сумма источника.')


def may_read_payroll(user):
    return bool(user.is_authenticated and user.is_active and user.is_superuser)
