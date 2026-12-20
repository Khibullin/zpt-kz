"""Batch-bound operator prices and pack sizes; originals and observations stay intact."""
from django.db import transaction
from procurement.models import Activity


def corrections(batch, include_proposals=False):
    result, proposals = {}, {}
    if batch:
        actions = ['repricer_manual_price', 'repricer_price_proposal'] if include_proposals else ['repricer_manual_price']
        for event in Activity.objects.filter(action__in=actions, details__batch_id=batch.pk).order_by('pk'):
            if event.action == 'repricer_price_proposal':
                proposals[str(event.details['row_id'])] = event.details.get('price')
            else:
                result[str(event.details['row_id'])] = event.details
    return (result, proposals) if include_proposals else result


def pending_corrections(request, plan):
    changes = []
    for item in plan:
        key = str(item['id'])
        if 'manual_' + key not in request.POST:
            continue
        def integer(name, default, limit):
            raw = request.POST.get(name + key, '').strip()
            if not raw:
                return default
            if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= limit:
                raise ValueError('Цена должна быть целым положительным числом; количество в комплекте — от 1 до 1000.')
            return int(raw)
        value = {
            'manual_price': integer('manual_', None, 999999999),
            'our_pack': integer('our_pack_', 1, 1000),
            'competitor_pack': integer('competitor_pack_', 1, 1000),
            'confirmed': request.POST.get('confirm_' + key) == 'on',
        }
        previous = {name: item[name] for name in value}
        if value != previous:
            changes.append((item, value, previous))
    return changes


def save_corrections(request, batch, plan):
    changes = pending_corrections(request, plan)
    with transaction.atomic():
        # Validate every row before writing anything, including floor inputs.
        from .price_upload import _save_floors
        _save_floors(request, batch, plan)
        for item, value, previous in changes:
            Activity.objects.create(user=request.user, action='repricer_manual_price', details={
                'batch_id': batch.pk, 'row_id': item['id'], 'sku': item['sku'],
                **value, 'previous': previous})
    request.session.pop('repricer_download_result', None)
