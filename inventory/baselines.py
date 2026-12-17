"""Source checkpoints and read-only stock roll-forward; no warehouse postings."""
from catalog.retired_maintenance_kits import retired_kit
from collections import defaultdict
from datetime import date
import hashlib
import json
import re
import unicodedata
from django.db import transaction
from django.db.models import Max
from .models import (ImportBatch, StockSnapshot, KaspiOperation, StockEntry,
                     ReconciliationBaseline, SaleReconciliation, ItemAlias, Item)
from .check_workspace import _article_code


def product_codes(text):
    return {_article_code(t) for t in re.findall(r'[^\W_]+(?:[-./‐‑–—][^\W_]+)*',
            unicodedata.normalize('NFKC', text)) if len(_article_code(t)) >= 5 and any(c.isdigit() for c in t)}


def goods_events(rows):
    """One goods event per order/product/direction, even across payment dates."""
    events={}
    for r in rows:
        if r['operation'] not in ('Покупка','Возврат'):continue
        product=r['product'].strip()
        if retired_kit(product):continue
        match=re.search(r',\s*(\d+)\s*шт\.?\s*$',product,re.I)
        qty=int(match.group(1)) if match else None
        title=product[:match.start()] if match else product
        codes=product_codes(title)
        identity=';'.join(sorted(codes)) or title.casefold()
        occurred=r['occurred_on'].isoformat() if hasattr(r['occurred_on'],'isoformat') else str(r['occurred_on'])[:10]
        key=hashlib.sha256(json.dumps([str(r['order_id']),r['operation'],identity],ensure_ascii=False).encode()).hexdigest()
        if key in events:
            if events[key]['quantity']!=qty:events[key]['ambiguous']=True
            events[key]['rows']+=1
            events[key]['date']=min(events[key]['date'],occurred)
        else:
            events[key]={'order':str(r['order_id']),'date':occurred,'operation':r['operation'],
                'product':title,'quantity':qty,'explicit':bool(match),'ambiguous':False,'rows':1}
    return events


def current_baseline():
    return ReconciliationBaseline.objects.select_related('rapida_batch','kaspi_batch','sales_batch').defer(
        'rapida_batch__original_data','kaspi_batch__original_data','sales_batch__original_data').order_by('-as_of','-pk').first()


@transaction.atomic
def create_baseline(as_of, rapida, kaspi, sales, user, kaspi_confirmed=False):
    if (rapida.kind,kaspi.kind,sales.kind)!=('pp2','stock','sales'):
        raise ValueError('Для контрольной точки нужны Rapida, ACTIVE Kaspi и отчёт продаж.')
    if rapida.as_of!=as_of or kaspi.as_of!=as_of or sales.as_of!=as_of:
        raise ValueError('Дата данных всех трёх файлов должна совпадать с датой контрольной точки.')
    if not StockSnapshot.objects.filter(batch=rapida).exists() or not StockSnapshot.objects.filter(batch=kaspi).exists():
        raise ValueError('В файлах остатков нет строк.')
    existing=ReconciliationBaseline.objects.filter(as_of=as_of,rapida_batch=rapida,kaspi_batch=kaspi,sales_batch=sales).first()
    if existing:return existing
    previous=current_baseline()
    if previous and as_of < previous.as_of:
        raise ValueError('Новая сверка не может быть старше предыдущей.')
    # Read only this explicitly selected original during checkpoint creation.
    original=ImportBatch.objects.only('original_data').get(pk=sales.pk).original_data
    if not original:raise ValueError('Оригинал отчёта продаж недоступен. Загрузите тот же файл повторно.')
    from .importing import parse_file
    parsed=parse_file(bytes(original),'sales')
    events=goods_events(parsed)
    if not events:raise ValueError('Отчёт не содержит покупок или возвратов.')
    if max(r['occurred_on'] for r in parsed)>as_of:
        raise ValueError('Отчёт продаж содержит операции после даты контрольной точки.')
    from .check_workspace import analyze
    frozen=analyze(['pp2','stock','sales'],batches={'pp2':rapida,'stock':kaspi,'sales':sales})
    if previous:
        add_rollforward(frozen,previous)
        if frozen.get('unexplained_count'):
            raise ValueError('Есть необъяснённые изменения остатков. Контрольная точка не перенесена; позиции остаются на проверке.')
        events={**previous.sales_events,**events}
    else:
        for row in frozen['comparisons']:row['sold']=0
    keep=('article','code','rapida_code','kaspi_code','rapida_name','kaspi_name','brand','rapida','kaspi','sold')
    # Freeze all known events already covered by this date, including overlapping
    # reports. A later payment row must not restart an already closed period.
    known=goods_events(KaspiOperation.objects.filter(occurred_on__lte=as_of).values(
        'order_id','occurred_on','operation','product'))
    events={**events,**known}
    rows=[{k:r.get(k) for k in keep} for r in frozen['comparisons']]
    return ReconciliationBaseline.objects.create(as_of=as_of,rapida_batch=rapida,kaspi_batch=kaspi,
        sales_batch=sales,sales_events=events,comparison_rows=rows,period_start=previous.as_of if previous else as_of,
        ledger_cursor=StockEntry.objects.aggregate(last=Max('pk'))['last'] or 0,
        created_by=user,kaspi_confirmed=kaspi_confirmed)


def add_rollforward(analysis, baseline):
    """Attach checkpoint, subsequent physical movements and distinct sales."""
    analysis['baseline']=baseline
    if not baseline:return analysis
    rapida=analysis['sources'].get('pp2',{}).get('batch')
    kaspi=analysis['sources'].get('stock',{}).get('batch')
    if not rapida or not kaspi:return analysis
    through=min(rapida.as_of,kaspi.as_of)
    sales=analysis['sources'].get('sales',{}).get('batch')
    sales_ready=bool(sales and sales.as_of>=through)
    if through<baseline.as_of:
        analysis['warning']+=' Текущие остатки старше контрольной точки; расчёт движений не выполнен.'
        return analysis
    opening={_article_code(r.sku):r for r in StockSnapshot.objects.filter(batch=baseline.rapida_batch).only('sku','name','quantity')}
    item_codes={}
    for i in Item.objects.values('pk','code','article'):
        item_codes[i['pk']]={_article_code(i['code']),_article_code(i['article'])}-{''}
    aliases=defaultdict(set)
    for a in ItemAlias.objects.filter(source='rapida').values('item_id','code','multiplier'):
        aliases[a['item_id']].add((_article_code(a['code']),a['multiplier']))
    item_openings={}
    factors={}
    for item_id,codes in item_codes.items():
        candidates={(c,1) for c in codes if c in opening}|{(c,f) for c,f in aliases[item_id] if c in opening}
        if len({c for c,f in candidates})==1:
            c=next(iter(candidates))[0]
            factor=next((f for ac,f in aliases[item_id] if ac==c),1)
            item_openings[item_id]=(c,factor)
            factors[c]=factor
    article_openings=defaultdict(set)
    for item_id,(code,factor) in item_openings.items():
        for alias in item_codes[item_id]:article_openings[alias].add(code)
    def match_codes(codes):
        matches=(codes&set(opening))|set().union(*(article_openings[c] for c in codes))
        return next(iter(matches)) if len(matches)==1 else None
    def row_code(row):
        if row['rapida_code']:
            c=match_codes({_article_code(s.strip()) for s in row['rapida_code'].split(',')})
            if c:return c
        return match_codes(product_codes(row.get('kaspi_name',''))|{_article_code(row.get('article',''))})
    titles=defaultdict(set)
    for s in StockSnapshot.objects.filter(batch_id__in={baseline.kaspi_batch_id,kaspi.pk}).values('sku','name'):
        direct=_article_code(s['sku'])
        code=direct if direct in opening else match_codes(product_codes(s['name']))
        if code:titles[s['name'].strip().casefold()].add(code)
    financial=goods_events(KaspiOperation.objects.filter(occurred_on__gte=baseline.as_of,
        occurred_on__lte=through).values('order_id','occurred_on','operation','product'))
    quantities=defaultdict(lambda:dict(incoming=0,outgoing=0,sales_since=0,sold=0,returns_review=0,issues=[],sale_orders=set()))
    physical_orders=set();unmapped_moves=0
    # Every entry is counted once; only entries created after the checkpoint.
    from .models import ReconciliationStockChange
    same_snapshot_docs=ReconciliationStockChange.objects.filter(rapida_batch=baseline.rapida_batch,
        document__isnull=False).values('document_id')
    for e in StockEntry.objects.filter(pk__gt=baseline.ledger_cursor,warehouse='PP2',
            effective_on__gte=baseline.as_of,effective_on__lte=through).exclude(document_id__in=same_snapshot_docs).select_related('document'):
        mapped=item_openings.get(e.document.item_id)
        if not mapped:unmapped_moves+=1;continue
        code,factor=mapped
        if e.quantity>=0:quantities[code]['incoming']+=e.quantity
        else:quantities[code]['outgoing']-=e.quantity
        if e.document.kind in ('sale','return'):
            if e.document.external_number:physical_orders.add((e.document.external_number,code,e.document.kind))
    for link in SaleReconciliation.objects.filter(document__entries__pk__gt=baseline.ledger_cursor,
            document__entries__warehouse='PP2',document__entries__effective_on__gte=baseline.as_of,
            document__entries__effective_on__lte=through).select_related('operation','document'):
        mapped=item_openings.get(link.document.item_id)
        if mapped:physical_orders.add((link.operation.order_id,mapped[0],link.document.kind))
    from .operational_evidence import confirmed_order_quantities
    cutoff=min((b.observed_at for b in (rapida,kaspi) if b.observed_at),default=None)
    order_quantities=confirmed_order_quantities(through,cutoff)
    unmatched=[];new_events=0
    for key,event in financial.items():
        code=match_codes(product_codes(event['product']))
        named=titles.get(event['product'].strip().casefold(),set())
        if not code and len(named)==1:code=next(iter(named))
        # A fulfilled purchase cannot supply the quantity of a partial refund.
        order_quantity=order_quantities.get((event['order'],code)) if event['operation']=='Покупка' else None
        if event['quantity'] is None:
            event['quantity'] = order_quantity
        elif order_quantity is not None and event['quantity']!=order_quantity:
            event['ambiguous']=True
        prior=baseline.sales_events.get(key)
        if prior:
            if code and ((prior.get('quantity') is not None and event['quantity'] is not None and prior['quantity']!=event['quantity']) or event['ambiguous']):
                quantities[code]['issues'].append('Изменилось количество ранее учтённой покупки; требуется проверка.')
            continue
        if not code:unmatched.append(event);continue
        new_events+=1
        if event['ambiguous']:
            quantities[code]['issues'].append('Разные количества в строках одного заказа.');continue
        if event['quantity'] is None:
            quantities[code]['issues'].append('Количество продажи не подтверждено: в финансовом отчёте нет количества.')
            continue
        if factors.get(code,1)!=1:
            quantities[code]['issues'].append('Требуется подтверждение единицы продажи и пересчёт упаковок.');continue
        direction='sale' if event['operation']=='Покупка' else 'return'
        if direction=='sale':quantities[code]['sale_orders'].add(event['order'])
        if direction=='sale':quantities[code]['sold']+=event['quantity']
        if (event['order'],code,direction) in physical_orders:continue
        if direction=='sale':quantities[code]['sales_since']+=event['quantity']
        else:
            quantities[code]['returns_review']+=event['quantity']
            quantities[code]['issues'].append('Есть возврат денег без подтверждённого физического возврата.')
    represented=set()
    for row in analysis['comparisons']:
        code=row_code(row)
        row.update(opening=None,incoming=None,outgoing=None,sales_since=None,returns_review=None,
                   expected=None,delta_rapida=None,delta_kaspi=None,sold=None,movement_note='Нет исходного остатка Rapida.')
        if code:
            represented.add(code)
            source=opening[code];q=quantities[code]
            start=source.quantity*factors.get(code,1) if source.quantity is not None else None
            row.update(opening=start,**{k:q[k] for k in ('incoming','outgoing','sales_since','returns_review')})
            row['sale_order_ids']=q['sale_orders']|{order for order,c,d in physical_orders if c==code and d=='sale'}
            issues=list(q['issues'])
            if (',' in row['rapida_code'] or ',' in row['kaspi_code']) and not row.get('group_confirmed'):
                issues.append('Несколько кодов / карточек: сначала подтвердите распределение остатка.')
            if source.quantity is None:issues.append('В исходном файле количество неизвестно.')
            if not sales_ready:issues.append('Нет отчёта продаж на дату новых остатков.')
            row['sold']=q['sold'] if not issues else None
            # A complete posted ledger sale is not subtracted again as finance.
            if not issues:
                row['expected']=start+q['incoming']-q['outgoing']-q['sales_since']
                row['delta_rapida']=row['rapida']-row['expected'] if row['rapida'] is not None else None
                row['delta_kaspi']=row['kaspi']-row['expected'] if row['kaspi'] is not None else None
                if row['delta_rapida'] not in (None,0) or row['delta_kaspi'] not in (None,0):
                    row['status']='different';row['reason']+=' · не совпадает с расчётом от контрольной точки'
            row['movement_note']=' '.join(dict.fromkeys(issues)) or 'Начало + проведённые приходы − проведённые выбытия − новые покупки.'
            if issues:row['needs_review']=True
    for code,source in opening.items():
        if code in represented:continue
        q=quantities[code]
        start=source.quantity*factors.get(code,1) if source.quantity is not None else None
        expected=start+q['incoming']-q['outgoing']-q['sales_since'] if start is not None and not q['issues'] else None
        analysis['comparisons'].append(dict(article=source.sku,code=source.sku,rapida_code=source.sku,kaspi_code='',
            rapida_name=source.name,kaspi_name='',brand='',rapida=None,kaspi=None,difference=None,
            reason='Нет строки в текущих файлах; есть исходный остаток.',status='review',needs_review=True,ok=False,
            opening=start,incoming=q['incoming'],outgoing=q['outgoing'],sales_since=q['sales_since'],
            returns_review=q['returns_review'],expected=expected,delta_rapida=None,delta_kaspi=None,
            sold=q['sold'] if sales_ready and not q['issues'] else None,movement_note=' '.join(q['issues'])))
    analysis['quantity_mismatch']=sum(r['status']=='different' for r in analysis['comparisons'])
    analysis['rollforward']={'through':through,'new_events':new_events,'unmatched_sales':len(unmatched),
        'unmapped_moves':unmapped_moves,'baseline_events':len(baseline.sales_events),
        'sales_ready':sales_ready,'sales_as_of':sales.as_of if sales else None,
        'sold_total':sum(q['sold'] for q in quantities.values()) if sales_ready and not unmatched and not any(q['issues'] for q in quantities.values()) else None}
    analysis['sales_note']='Покупки после контрольной точки уменьшают только расчётный остаток. Возврат денег без приёмки не увеличивает физический остаток.'
    add_previous_columns(analysis,baseline)
    from .operational_evidence import attach_evidence
    attach_evidence(analysis, baseline)
    if sales:
        from .financial_review import attach_financial_review
        def resolve_event(event):
            code=match_codes(product_codes(event['product']))
            named=titles.get(event['product'].strip().casefold(),set())
            return code or (next(iter(named)) if len(named)==1 else None)
        attach_financial_review(analysis,baseline,resolve_event,row_code)
    return analysis


def add_previous_columns(analysis,baseline):
    """Frozen comparison values stay separate from the current files and sales interval."""
    from .check_workspace import analyze
    previous=baseline.comparison_rows
    if not previous:
        previous=analyze(['pp2','stock'],batches={'pp2':baseline.rapida_batch,'stock':baseline.kaspi_batch})['comparisons']
        previous=[dict(r,sold=0) for r in previous]
    by_rapida=defaultdict(list);by_kaspi=defaultdict(list)
    for n,r in enumerate(previous):
        if r.get('rapida_code'):by_rapida[_article_code(r['rapida_code'])].append(n)
        if r.get('kaspi_code'):by_kaspi[r['kaspi_code']].append(n)
    used=set()
    for row in analysis['comparisons']:
        candidates=by_rapida.get(_article_code(row['rapida_code']),[]) or by_kaspi.get(row['kaspi_code'],[])
        old=previous[candidates[0]] if len(candidates)==1 else {}
        if old:used.add(candidates[0])
        row.update(previous_rapida=old.get('rapida'),previous_kaspi=old.get('kaspi'),previous_sold=old.get('sold'))
    for n,old in enumerate(previous):
        if n in used:continue
        analysis['comparisons'].append(dict(old,rapida=None,kaspi=None,sold=None,expected=None,
            previous_rapida=old.get('rapida'),previous_kaspi=old.get('kaspi'),previous_sold=old.get('sold'),
            difference=None,status='review',needs_review=True,ok=False,
            reason='Позиция из предыдущей сверки отсутствует в новых файлах.'))
    ready=analysis['rollforward']['sales_ready']
    for row in analysis['comparisons']:
        if not ready:
            row['check_label']='Нет отчёта продаж'
            row.update(expected=None,delta_rapida=None,delta_kaspi=None)
        elif row.get('rapida') is None or row.get('kaspi') is None or row.get('sold') is None:
            row['check_label']='Требует проверки'
        elif row['difference'] not in (0,None) or row.get('delta_rapida') not in (0,None) or row.get('delta_kaspi') not in (0,None):
            row['check_label']='Есть расхождение'
        elif row['needs_review']:row['check_label']='Требует проверки'
        else:row['check_label']='Совпадает'
