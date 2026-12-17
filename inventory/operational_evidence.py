"""Read-only fulfilment evidence, separate from physical warehouse postings."""
from django.utils import timezone
from .models import OperationalEvidence, ImportBatch, Item
from .matching import normalized
from .evidence_import import SHIPPED

FULFILLED = {'completed','delivered','fulfilled','выдан','выдан заказ','доставлен','завершён','завершен'}
POSTED = {'posted','completed','fulfilled','shipped','received','проведён','проведен','исполнен','отгружен','принят'}
CANCELLED = {'cancelled','canceled','отменён','отменен','отмена'}


def current_events(through):
    # Preserve every uploaded version; use the latest observation per source line.
    rows=OperationalEvidence.objects.filter(batch__as_of__lte=through,occurred_at__date__lte=through).select_related('batch').defer('batch__original_data').order_by('batch__as_of','batch_id','pk')
    latest={}
    for row in rows:
        latest[row.batch.kind,row.external_id,row.line_id or row.sku]=row
    return list(latest.values())


def article_resolver():
    from .kaspi_links import catalog_links
    from .models import ItemAlias
    from .matching import candidate_articles
    links=catalog_links()
    items={i.pk:i.article for i in Item.objects.exclude(article='')}
    aliases={(a.source,a.code):items.get(a.item_id) for a in ItemAlias.objects.all()}
    def resolve(event):
        source='kaspi' if event.batch.kind=='orders' else 'rapida'
        article=aliases.get((source,event.sku)) or (items.get(links.get(event.sku)) if source=='kaspi' else None)
        if article:return normalized(article)
        candidates=candidate_articles(event.sku,event.name,items.values())
        return normalized(candidates[0]) if len(candidates)==1 else None
    return resolve


def confirmed_order_quantities(through, cutoff=None):
    resolve=article_resolver(); groups={}
    for event in current_events(through):
        if cutoff and event.occurred_at>cutoff:continue
        if event.batch.kind!='orders' or event.status.casefold() not in SHIPPED:continue
        article=resolve(event)
        if article:
            key=(event.order_id,article)
            groups[key]=groups.get(key,0)+event.quantity
    return groups


def attach_evidence(analysis, baseline):
    through=analysis['rollforward']['through']
    cutoff=min((s['batch'].observed_at for k,s in analysis['sources'].items() if k in ('pp2','stock') and s.get('batch') and s['batch'].observed_at),default=None)
    events=[e for e in current_events(through) if not cutoff or e.occurred_at<=cutoff]
    resolve=article_resolver()
    latest={k:ImportBatch.objects.filter(kind=k,as_of__lte=through).defer('original_data').order_by('-as_of','-pk').first()
            for k in ('orders','rapida_events')}
    analysis['evidence_sources']=latest
    analysis['source_time_note']='Время формирования источников не указано; события внутри дня требуют проверки.' if any(s.get('batch') and not s['batch'].observed_at for k,s in analysis['sources'].items() if k in ('pp2','stock')) else ''
    indexed={}
    for event in events:
        article=resolve(event)
        if article:indexed.setdefault(article,[]).append(event)
    for row in analysis['comparisons']:
        code=normalized(row.get('article') or row.get('rapida_code') or '')
        evidence=indexed.get(code,[])
        row['evidence']=[f'{dict(shipment="Отгрузка",receipt="Приход",reserve="Резерв",release="Снятие резерва",order="Заказ",**{"return":"Возврат"}).get(e.kind,e.kind)}: {e.quantity}; {e.status}; {timezone.localtime(e.occurred_at):%d.%m.%Y %H:%M}; №{e.external_id}' for e in evidence]
        # Prefer Rapida reserve evidence; orders and Rapida may describe the same reservation.
        reserve_source='rapida_events' if latest['rapida_events'] else 'orders'
        reserves=sum(e.quantity for e in evidence if e.batch.kind==reserve_source and e.kind=='reserve' and e.status.casefold() not in CANCELLED)
        row['reserved']=reserves if latest['orders'] or latest['rapida_events'] else None
        row['handover']=sum(e.quantity for e in evidence if e.batch.kind=='orders' and e.kind=='reserve' and e.status.casefold() not in CANCELLED)
        shipping=[e for e in evidence if e.batch.kind=='orders' and e.kind=='shipment' and e.status.casefold() in SHIPPED]
        row['in_transit']=sum(e.quantity for e in shipping)
        row['review_hold']=''
        if row.get('rapida') is None:continue
        issues=[]
        if row.get('kaspi_group_pending'):issues.append('Схема остатка нескольких карточек не подтверждена')
        # Financial totals can explain a hypothesis only with explicit quantity.
        if 'Количество продажи не подтверждено' in row.get('movement_note',''):
            issues.append('Количество продажи не подтверждено')
        expected=row.get('expected')
        # Financial/ledger sales and their delivery status are one order. Only
        # shipments not already included there can explain an additional change.
        order_delta=sum(e.quantity for e in shipping if timezone.localdate(e.occurred_at)>baseline.as_of
                        and e.order_id not in row.get('sale_order_ids',set()))
        if expected is not None and order_delta:
            expected-=order_delta
            row['expected']=expected
            row['delta_rapida']=row['rapida']-expected
            row['delta_kaspi']=row['kaspi']-expected if row.get('kaspi') is not None else None
        proof_delta=0
        for e in evidence:
            if e.batch.kind!='rapida_events' or e.occurred_at.date()<=baseline.as_of or e.status.casefold() not in POSTED:continue
            if e.kind in ('receipt','return'):proof_delta+=e.quantity
            elif e.kind=='shipment':proof_delta-=e.quantity
        # A change requires a posted movement, explicit sales quantity or fulfilment document.
        start=row.get('opening')
        if start is not None:
            physical_expected=start+(row.get('incoming') or 0)-(row.get('outgoing') or 0)
            evidenced=physical_expected+proof_delta if not row.get('incoming') and not row.get('outgoing') else physical_expected
            supported={expected if expected is not None else physical_expected}
            if proof_delta and not row.get('incoming') and not row.get('outgoing'):supported.add(evidenced)
            if row['rapida'] not in supported:
                reference=expected if expected is not None else physical_expected
                label=('Уменьшение остатка — причина не подтверждена' if row['rapida']<reference
                       else 'Увеличение остатка — причина не подтверждена')
                issues.append(label)
                row['change_kind']=label
                if row.get('handover') and reference-row['rapida']==row['handover']:
                    row['change_kind']='Уменьшение совпадает с резервом — на проверке'
        difference=row.get('difference')
        if difference not in (None,0):
            row['availability_note']='Разница доступного и физического остатка'
            if difference!=reserves or not latest[reserve_source] or latest[reserve_source].as_of!=through:
                issues.append('Разница доступного и физического остатка не объяснена резервом')
        if issues:
            row['review_hold']='; '.join(dict.fromkeys(issues))
            row['needs_review']=True
        elif order_delta and row.get('difference')==0 and row.get('delta_rapida')==0:
            # Roll-forward marked this as different before delivery evidence was
            # attached. Keep filters consistent with the corrected expectation.
            row['status']='matched'
            row['reason']=row.get('reason','').replace(' · не совпадает с расчётом от контрольной точки','')
        row['movement_note']=' '.join(filter(None,[row.get('movement_note',''),row['review_hold'],*row['evidence']]))
    analysis['unexplained_count']=sum(bool(r.get('review_hold')) for r in analysis['comparisons'])
    analysis['quantity_mismatch']=sum(r['status']=='different' for r in analysis['comparisons'])
