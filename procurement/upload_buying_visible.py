"""Review a recorded upload in the ordinary buying table, including failed gates.

This read path does not create PermanentBuyingItem records or change admission.
"""
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import OuterRef, Q, Subquery

from .analysis import evaluate, stock_status
from .buying_history_display import request_buying_history, product_key
from .buying_visible import filtered_offer_ids
from .models import Favorite, KaspiPreparedCard, KaspiPriceAudit
from .request_snapshot_import import supplier_snapshot_date
from .upload_history import financial_reasons


def audit_display_row(audit, preferences):
    offer = audit.offer
    row = evaluate(offer, preferences)
    commission = audit.min_price * audit.commission_snapshot / Decimal('100')
    reasons = financial_reasons(audit)
    manual = (audit.price_evidence or {}).get('source_type') == 'manual_browser'
    cities = ', '.join((audit.price_evidence or {}).get('cities_checked_names') or ['Алматы'])
    notes = (audit.price_evidence or {}).get('monitoring_notes') or []
    if isinstance(notes, str):
        notes = [notes]
    row.update({
        'offer': offer, 'display_cost': audit.cost_snapshot,
        'kaspi_price': audit.min_price, 'profit': audit.profit, 'markup': audit.roi,
        'commission_rate': audit.commission_snapshot, 'commission_amount': commission,
        'kaspi_after_commission': audit.min_price - commission,
        'difference': audit.min_price - commission - audit.cost_snapshot,
        'expenses': audit.expenses_snapshot,
        'candidate': {'id': audit.product_id, 'title': audit.card_title,
                      'url': audit.card_url, 'match_status': 'candidate', 'seller_count': None},
        'audit_file': audit.source_filename, 'audit_observed_at': audit.observed_at,
        'upload_application': (audit.price_evidence or {}).get('application', ''),
        'display_supplier_date': supplier_snapshot_date(audit, offer.supplier_checked_on),
        'display_kaspi_date': None, 'display_photo_url': offer.photo_url,
        'review_identity_status': audit.identity_status, 'purchase_ready': False,
        'financial_eligible': not reasons, 'financial_status': '; '.join(reasons),
        'qualified': False, 'reasons': reasons,
        'source_fitment_only': 'candidate_cards' in (audit.price_evidence or {}),
        'monitoring_note': '; '.join(notes),
        'best_status': 'Ручная проверка Kaspi · ' + cities if manual else 'Проверка загруженных цен Kaspi',
        'price_evidence_status': ('Минимум среди просмотренных предложений; полный охват не подтверждён'
                                  if manual else 'Цена из загрузки · исполнение требует проверки'),
    })
    if audit.identity_status == 'verified':
        row['best_status'] = 'Совпадение подтверждено'
        row['monitoring_note'] = 'Ручное решение сохранено; повторная проверка этих расхождений не требуется.'
        row['price_evidence_status'] = 'Данные сохранены после ручного подтверждения. Цена из сохранённого источника.'
        row['candidate']['match_status'] = 'verified'
    return row


def visible_upload_rows(request, preferences, filters, *, index_only=False, offer_ids=None):
    sources = request.buying_upload_sources
    audits = KaspiPriceAudit.objects.filter(source_filename__in=sources)
    # For "today", show the newest observation of each product WITHIN this scope.
    latest = KaspiPriceAudit.objects.filter(
        offer_id=OuterRef('offer_id'), source_filename__in=sources
    ).order_by('-observed_at', '-pk')
    audits = audits.filter(pk=Subquery(latest.values('pk')[:1])).select_related('offer', 'offer__supplier')
    from .manual_monitoring_upload import pending_upload_entries
    pending_latest = {}
    for line in pending_upload_entries(sources, filters.get('supplier')):
        if line['status'] != 'fitment_review':
            pending_latest.setdefault(line['offer_id'], line)
    # A newer inconclusive check must never inherit an older, profitable price.
    overridden = []
    for offer_id, observed_at in audits.filter(offer_id__in=pending_latest).values_list('offer_id', 'observed_at'):
        if pending_latest[offer_id]['uploaded_at'] >= observed_at:
            overridden.append(offer_id)
        else:
            pending_latest.pop(offer_id, None)
    audits = audits.exclude(offer_id__in=overridden)
    if filters.get('supplier'):
        audits = audits.filter(offer__supplier=filters['supplier'])
    scope = filtered_offer_ids(filters)
    if scope is not None:
        audits = audits.filter(offer_id__in=scope)
    if filters.get('brand'):
        audits = audits.filter(offer__brand__icontains=filters['brand'])
    if filters.get('category'):
        audits = audits.filter(offer__category=filters['category'])
    for token in (filters.get('q') or '').split():
        audits = audits.filter(Q(offer__brand__icontains=token) |
            Q(offer__article__icontains=token) | Q(offer__name__icontains=token) |
            Q(card_title__icontains=token) | Q(offer__applicability__icontains=token))
    for name, field in [('max_cost', 'cost_snapshot__lte'), ('min_profit', 'profit__gte'),
                        ('min_markup', 'roi__gte')]:
        if filters.get(name) is not None:
            audits = audits.filter(**{field: filters[name]})
    if filters.get('favorites'):
        audits = audits.filter(offer_id__in=Favorite.objects.filter(user=request.user).values('offer_id'))
    if filters.get('availability'):
        audits = audits.filter(pk__in=[a.pk for a in audits.iterator(chunk_size=500)
            if stock_status(str((a.price_evidence or {}).get('supplier_stock', a.offer.stock))) == filters['availability']])
    history, stock, choices = request_buying_history(request)
    request.buying_order_choices = choices
    purchased, own = request.GET.get('purchased'), request.GET.get('own_stock')
    order = next((c['value'] for c in choices if c['value'] == purchased), None)
    if order or purchased in ('yes', 'no') or own in ('yes', 'no'):
        matching = []
        for pk, brand, article in audits.values_list('pk', 'offer__brand', 'offer__article').iterator(chunk_size=1000):
            key = product_key(brand, article)
            bought, balance = history.get(key, []), stock.get(key)
            if order and not any(f"order:{x['pk']}" == order for x in bought):
                continue
            if (purchased == 'yes' and not bought) or (purchased == 'no' and bought):
                continue
            if (own == 'yes' and (balance is None or balance <= 0)) or (own == 'no' and balance != 0):
                continue
            matching.append(pk)
        audits = audits.filter(pk__in=matching)
    ordering = ('-profit', '-roi', 'pk') if request.GET.get('sort') == 'profit' else ('-roi', '-profit', 'pk')
    audits = audits.order_by(*ordering)
    pending = pending_display_rows(request, preferences, filters, list(pending_latest.values()), history, stock, choices)
    if offer_ids is not None:
        audits = audits.filter(offer_id__in=offer_ids)
        pending = [row for row in pending if row['offer'].pk in offer_ids]
    if index_only:
        from django.db.models.fields.json import KeyTextTransform
        result = list(audits.annotate(_supplier_stock=KeyTextTransform('supplier_stock', 'price_evidence')).values(
            'offer_id', 'offer__brand', 'offer__article', 'offer__stock', '_supplier_stock',
            'cost_snapshot', 'profit', 'roi', 'min_price'))
        for row in pending:
            result.append(dict(offer_id=row['offer'].pk, offer__brand=row['offer'].brand,
                offer__article=row['offer'].article, offer__stock=row['offer'].stock,
                cost_snapshot=row['display_cost'], profit=None, roi=None, min_price=None))
        return result
    count = audits.count()
    total = count + len(pending)
    paginator = Paginator(range(total), max(total, 1) if request.GET.get('download') in ('csv', 'apify') else 40)
    page = paginator.get_page(request.GET.get('page'))
    start = (page.number - 1) * paginator.per_page
    end = start + paginator.per_page
    items = list(audits[start:min(end, count)]) if start < count else []
    pending_page = pending[max(0, start-count):max(0, end-count)]
    ids = [a.offer_id for a in items] + [r['offer'].pk for r in pending_page]
    photos = dict(KaspiPreparedCard.objects.filter(offer_id__in=ids).exclude(photo_url='').values_list('offer_id', 'photo_url'))
    favorites = set(Favorite.objects.filter(user=request.user, offer_id__in=ids).values_list('offer_id', flat=True))
    result = []
    for audit in items:
        row = audit_display_row(audit, preferences)
        key = product_key(audit.offer.brand, audit.offer.article)
        row.update(purchase_history=history.get(key, []), own_stock=stock.get(key),
                   favorite=audit.offer_id in favorites,
                   display_photo_url=row['display_photo_url'] or photos.get(audit.offer_id, ''))
        result.append(row)
    for row in pending_page:
        row['display_photo_url'] = row['display_photo_url'] or photos.get(row['offer'].pk, '')
    result.extend(pending_page)
    page.object_list = result
    request.catalog_page, request.catalog_total = page, paginator.count
    return result


def pending_display_rows(request, preferences, filters, entries, history, stock, choices):
    """No audit/price is created for a non-match; its saved supplier row is reviewable."""
    from .models import Offer
    offers = Offer.objects.filter(pk__in=[r['offer_id'] for r in entries]).select_related('supplier')
    scope = filtered_offer_ids(filters)
    if scope is not None:
        offers = offers.filter(pk__in=scope)
    offer_map = {o.pk: o for o in offers}
    favorites = set(Favorite.objects.filter(user=request.user, offer_id__in=offer_map).values_list('offer_id', flat=True))
    purchased, own = request.GET.get('purchased'), request.GET.get('own_stock')
    order = next((c['value'] for c in choices if c['value'] == purchased), None)
    rows = []
    for line in entries:
        offer = offer_map.get(line['offer_id'])
        if not offer or (filters.get('supplier') and offer.supplier_id != filters['supplier'].pk):
            continue
        if filters.get('brand') and filters['brand'].casefold() not in offer.brand.casefold():
            continue
        if filters.get('category') and filters['category'] != offer.category:
            continue
        text = ' '.join(str(line.get(k) or '') for k in ('brand', 'article', 'name', 'application')).casefold()
        if any(token.casefold() not in text for token in (filters.get('q') or '').split()):
            continue
        cost = Decimal(str(line['cost']))
        if filters.get('max_cost') is not None and cost > filters['max_cost']:
            continue
        if filters.get('min_profit') is not None or filters.get('min_markup') is not None:
            continue
        if filters.get('favorites') and offer.pk not in favorites:
            continue
        if filters.get('availability') and stock_status(str(line['stock'])) != filters['availability']:
            continue
        key = product_key(offer.brand, offer.article)
        bought, balance = history.get(key, []), stock.get(key)
        if order and not any(f"order:{x['pk']}" == order for x in bought):
            continue
        if (purchased == 'yes' and not bought) or (purchased == 'no' and bought):
            continue
        if (own == 'yes' and (balance is None or balance <= 0)) or (own == 'no' and balance != 0):
            continue
        row = evaluate(offer, preferences)
        row.update(offer=offer, display_cost=cost, kaspi_price=None, profit=None, markup=None,
            difference=None, commission_amount=None, kaspi_after_commission=None, qualified=False,
            source_fitment_only=True, financial_eligible=False, financial_status=line['reason'], monitoring_pending=True,
            candidate=None, audit_file=line['audit_file'], uploaded_at=line['uploaded_at'],
            display_photo_url=offer.photo_url, purchase_ready=False,
            upload_application=line.get('application', ''), purchase_history=bought, own_stock=balance,
            best_status='Ручная проверка Kaspi · совпадение не подтверждено', favorite=offer.pk in favorites)
        rows.append(row)
    return sorted(rows, key=lambda r: (r['offer'].brand.casefold(), r['offer'].article))
