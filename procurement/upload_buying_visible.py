"""Review a recorded upload in the ordinary buying table, including failed gates.

This read path does not create PermanentBuyingItem records or change admission.
"""
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import OuterRef, Q, Subquery

from .analysis import evaluate, stock_status
from .buying_history_display import buying_history, product_key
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
        'best_status': 'Ручная проверка Kaspi · Алматы' if manual else 'Проверка загруженных цен Kaspi',
        'price_evidence_status': ('Минимум среди просмотренных предложений; полный охват не подтверждён'
                                  if manual else 'Цена из загрузки · исполнение требует проверки'),
    })
    return row


def visible_upload_rows(request, preferences, filters):
    sources = request.buying_upload_sources
    audits = KaspiPriceAudit.objects.filter(source_filename__in=sources)
    # For "today", show the newest observation of each product WITHIN this scope.
    latest = KaspiPriceAudit.objects.filter(
        offer_id=OuterRef('offer_id'), source_filename__in=sources
    ).order_by('-observed_at', '-pk')
    audits = audits.filter(pk=Subquery(latest.values('pk')[:1])).select_related('offer', 'offer__supplier')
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
    history, stock, choices = buying_history(request.user)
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
    paginator = Paginator(audits, max(audits.count(), 1) if request.GET.get('download') in ('csv', 'apify') else 40)
    page = paginator.get_page(request.GET.get('page'))
    items = list(page.object_list)
    ids = [a.offer_id for a in items]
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
    page.object_list = result
    request.catalog_page, request.catalog_total = page, paginator.count
    return result
