"""Apply an explicitly reviewed Rapida snapshot to the PP2 ledger, never sales twice."""
from catalog.retired_maintenance_kits import retired_kit
from collections import Counter, defaultdict
import hashlib
import json

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max, Sum

from .costing import available_lots
from .models import (ImportBatch, Item, ItemAlias, ReconciliationStockChange,
                     StockDocument, StockEntry, StockSnapshot)
from .services import post_document

SALT = 'inventory.confirm-rapida-stock.v1'


def source_batches(rapida_id, kaspi_id, sales_id=None):
    try:
        rapida = ImportBatch.objects.defer('original_data').get(pk=rapida_id, kind='pp2')
        kaspi = ImportBatch.objects.defer('original_data').get(pk=kaspi_id, kind='stock')
        sales = ImportBatch.objects.defer('original_data').get(pk=sales_id, kind='sales') if sales_id else None
    except (ImportBatch.DoesNotExist, ValueError, TypeError):
        raise ValueError('Выберите сохранённые файлы Rapida и Kaspi.')
    if rapida.as_of != kaspi.as_of or (sales and sales.as_of != rapida.as_of):
        raise ValueError('Для подтверждения нужны файлы на одну дату.')
    for batch in (rapida, kaspi, sales):
        if batch and ImportBatch.objects.filter(kind=batch.kind).order_by('-as_of', '-pk').values_list('pk', flat=True).first() != batch.pk:
            raise ValueError('Есть более свежий файл. Повторите сверку по последним данным.')
    if not StockSnapshot.objects.filter(batch=kaspi).exists():
        raise ValueError('В файле Kaspi нет строк.')
    return rapida, kaspi, sales


def stock_plan(rapida, kaspi, sales=None, *, source=''):
    """Only exact, unique, unit-confirmed links. Missing rows never mean zero."""
    items = list(Item.objects.all().order_by('pk'))
    by_article = defaultdict(list)
    by_id = {i.pk: i for i in items}
    for item in items:
        if item.article:
            by_article[item.article].append(item)
    aliases = {a.code: a for a in ItemAlias.objects.filter(source='rapida')}
    balances = {r['document__item_id']: r for r in StockEntry.objects.filter(warehouse='PP2').values('document__item_id').annotate(qty=Sum('quantity'))}
    # Include transfers and supplier/lot changes in the optimistic preview guard.
    cursors = {r['document__item_id']: r for r in StockEntry.objects.values('document__item_id').annotate(cursor=Max('pk'), last_date=Max('effective_on'))}
    applied = set(ReconciliationStockChange.objects.filter(rapida_batch=rapida).values_list('item_id', flat=True))
    snapshots = [r for r in StockSnapshot.objects.filter(batch=rapida).order_by('sku') if not retired_kit(r.sku, r.name)]
    if not snapshots:
        raise ValueError('В файле Rapida нет строк.')
    from .baselines import current_baseline, add_rollforward
    from .check_workspace import analyze
    point=current_baseline()
    holds={}
    if point:
        audit=add_rollforward(analyze(['pp2','stock']+(['sales'] if sales else []),batches={'pp2':rapida,'stock':kaspi,'sales':sales}),point)
        holds={r.get('rapida_code'):r['review_hold'] for r in audit['comparisons'] if r.get('review_hold')}
    evidence_versions=list(ImportBatch.objects.filter(kind__in=('orders','rapida_events')).values_list('pk','observed_at'))
    from .pending_receipts import pending_documents, pending_keys
    pending = list(pending_documents())
    pending_identity = pending_keys(pending)
    rows = []
    for snap in snapshots:
        alias = aliases.get(snap.sku)
        matches = [by_id[alias.item_id]] if alias and alias.item_id in by_id else by_article.get(snap.sku, [])
        row = dict(code=snap.sku, name=snap.name, item_id=None, before=None, target=None,
                   delta=None, reason='', applied=False, cursor=0)
        rows.append(row)
        if len(matches) != 1:
            row['reason'] = 'Сначала подтвердите однозначную связь с товаром.'
            continue
        item = matches[0]
        row.update(item_id=item.pk, name=item.name, unit=item.unit,
                   multiplier=alias.multiplier if alias else 1,
                   cursor=cursors.get(item.pk, {}).get('cursor', 0))
        if (item.brand.strip().casefold(), item.article.strip().casefold()) in pending_identity:
            row['reason'] = 'Есть поставка, которую Рапида ещё не оприходовала. Сначала подтвердите её учёт; списание по сверке заблокировано.'
            continue
        if item.pk in applied:
            row.update(applied=True, reason='Этот остаток Rapida уже применён; последующие движения сохранены.')
            continue
        if snap.quantity is None:
            row['reason'] = 'В Rapida не указано количество.'
            continue
        if item.unit == 'pending' or (item.unit == 'set' and not alias):
            row['reason'] = 'Подтвердите единицу и пересчёт количества Rapida в штуки / комплекты.'
            continue
        last_date = cursors.get(item.pk, {}).get('last_date')
        if last_date and last_date > rapida.as_of:
            row['reason'] = 'Есть складские движения после даты файла Rapida.'
            continue
        if source and snap.sku in holds:
            row['warning'] = holds[snap.sku]
        elif snap.sku in holds:
            row['reason'] = 'На проверке: '+holds[snap.sku]+'; автоматическое списание запрещено.'
            continue
        row['before'] = balances.get(item.pk, {}).get('qty', 0)
        row['has_ledger'] = item.pk in balances
        row['target'] = snap.quantity * row['multiplier']
        row['delta'] = row['target'] - row['before']
        if row['before'] < 0:
            row['reason'] = 'Отрицательный учётный остаток; сначала проверьте движения.'
        elif row['delta'] != 0 and row['has_ledger'] and point is None and not source:
            row['reason'] = 'Изменение без документа: нет исходной сверки для проверки. Остаток остаётся на проверке.'
        elif row['delta'] < 0:
            try:
                lots = available_lots(item)['PP2']
                if sum(lot['quantity'] for lot in lots) < -row['delta']:
                    raise ValidationError('Недостаточно партий.')
            except ValidationError:
                row['reason'] = 'Не удалось определить партии для корректировки; проверьте движения.'
    counts = Counter(r['item_id'] for r in rows if r['item_id'] is not None)
    for row in rows:
        if row['item_id'] is not None and counts[row['item_id']] > 1:
            row['reason'] = 'Несколько строк Rapida связаны с одним товаром; подтвердите распределение.'
    eligible = [r for r in rows if not r['reason']]
    plan = dict(rapida=rapida.pk, kaspi=kaspi.pk, sales=sales.pk if sales else None,
                as_of=rapida.as_of.isoformat(), rows=rows, identity_versions=list(Item.objects.order_by('pk').values_list('pk','catalog_product_id','kaspi_stock_mode')), alias_versions=list(ItemAlias.objects.order_by('pk').values_list('source','code','item_id','multiplier')), source_times=[b.observed_at.isoformat() if b.observed_at else None for b in (rapida,kaspi)], evidence_versions=[(pk,when.isoformat() if when else None) for pk,when in evidence_versions])
    plan.update(source=source, total=sum(s.quantity or 0 for s in snapshots),
                warnings=sum(bool(r.get('warning')) for r in rows))
    plan['pending_receipts'] = [(d.pk, d.source_lines) for d in pending]
    plan['fingerprint'] = hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    plan.update(eligible=len(eligible), changed=sum(r['delta'] != 0 for r in eligible),
                unchanged=sum(r['delta'] == 0 for r in eligible),
                skipped=sum(bool(r['reason']) and not r['applied'] for r in rows),
                already=sum(r['applied'] for r in rows))
    return plan


def review_token(plan, user):
    return signing.dumps({k: plan[k] for k in ('rapida', 'kaspi', 'sales', 'fingerprint', 'source')} | {'user': user.pk}, salt=SALT, compress=True)


@transaction.atomic
def confirm_stock(token, user):
    try:
        data = signing.loads(token, salt=SALT, max_age=3600)
    except signing.BadSignature:
        raise ValueError('Предпросмотр истёк или изменён. Проведите сверку заново.')
    if data.get('user') != user.pk:
        raise ValueError('Подтвердить сверку может только сотрудник, открывший предпросмотр.')
    rapida, kaspi, sales = source_batches(data.get('rapida'), data.get('kaspi'), data.get('sales'))
    from procurement.staff_access import allowed
    if not (allowed(user,'reconciliation','change') and allowed(user,'stock','change')) or (sales and not allowed(user,'money')):
        raise PermissionDenied('Нет права подтверждать изменения складских остатков.')
    # Serialize repeated confirmations of one source and concurrent stock postings.
    ImportBatch.objects.select_for_update().only('pk').get(pk=rapida.pk)
    list(Item.objects.select_for_update().order_by('pk').values_list('pk', flat=True))
    source = data.get('source', '')
    if source and source != 'Rapida':
        from .rapida_excel import workbook
        if hashlib.sha256(workbook(rapida)).hexdigest() != source:
            raise ValueError('Данные файла изменились. Повторите выгрузку и проверку.')
    plan = stock_plan(rapida, kaspi, sales, source=source)
    if plan['fingerprint'] != data.get('fingerprint'):
        raise ValueError('Остатки, связи или подтверждения изменились. Обновите предпросмотр; повторного списания нет.')
    changed = 0
    for row in plan['rows']:
        if row['reason']:
            continue
        doc = None
        if row['delta']:
            kind = 'writeoff' if row['delta'] < 0 else ('adjustment' if row['has_ledger'] else 'opening')
            item = Item.objects.get(pk=row['item_id'])
            doc = StockDocument.objects.create(kind=kind, item=item, warehouse='PP2',
                quantity=abs(row['delta']), date=rapida.as_of, created_by=user,
                external_number=f'СВ-R{rapida.pk}-{item.pk}', counterparty=item.source_supplier,
                note=(f'PP2 {source}. ' if source else '') + f'Подтверждение сверки Rapida №{rapida.pk} / Kaspi №{kaspi.pk}: '
                     f'{row["before"]} → {row["target"]}. Продажи уже учтены в остатке Rapida и повторно не списываются.')
            post_document(doc.pk, user)
            changed += 1
        ReconciliationStockChange.objects.create(rapida_batch=rapida, kaspi_batch=kaspi, sales_batch=sales,
            item_id=row['item_id'], document=doc, previous_quantity=row['before'],
            target_quantity=row['target'], created_by=user)
    return plan, changed
