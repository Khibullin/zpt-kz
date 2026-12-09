"""One read-only buying list: saved exact-SKU prices plus sourced alternatives.

Rank lightweight money/identity entries across both sources before pagination.
Only expand the visible page; never copy an alternative price into an Offer or
admit it to the permanent buying register.
"""
from decimal import Decimal
from urllib.parse import urlencode
import re

from django.core.paginator import Paginator
from django.db.models import Q
from django.urls import reverse

from .analysis import stock_status
from .buying_history_display import request_buying_history, product_key
from .buying_visible import filtered_offer_ids
from .models import Favorite, KaspiPresenceReview
from .presence_comparison import card_facts, source_numbers
from .presence_economics import preliminary_economics

COMPARISONS = (('all', 'Все'), ('same', 'Тот же товар'),
               ('analogue', 'Аналог'), ('no_price', 'Без цены Kaspi'))
CALCULATIONS = (('interesting', 'Проходят пороги'), ('all', 'Все товары'),
                ('below', 'Ниже порогов'), ('no_price', 'Нужна цена'),
                ('settings', 'Нужны настройки расчёта'))


def _normal(value):
    return re.sub(r'[\s-]+', '', str(value or '')).casefold()


def _code(cost, price, profit, roi, minimum, stock):
    if price is None or price <= 0:
        return 'no_price'
    if profit is None or roi is None:
        return 'settings'
    return ('interesting' if cost >= 1000 and profit >= minimum and roi >= 50
            and stock_status(str(stock or '')) == 'in_stock' else 'below')


def _presence_entry(item, preferences, minimum):
    research = item.research or {}
    economics = preliminary_economics(item.cost_snapshot, research,
        preferences.commission, preferences.expenses, minimum)
    card = next((card_facts(c) for c in research.get('cards', [])
                 if c.get('url') == economics.get('url')), {})
    same = bool(card.get('brand') and card.get('article')
                and _normal(card['brand']) == _normal(item.offer.brand)
                and _normal(card['article']) == _normal(item.offer.article))
    # A saved manager decision is independent of later research imports.
    if item.status == 'found' and item.price is not None and item.card_url:
        same = True
        price = item.price
        profit = roi = None
        if preferences.commission is not None and preferences.expenses is not None:
            profit = price * (1 - preferences.commission / 100) - item.cost_snapshot - max(Decimal(250), preferences.expenses)
            if item.cost_snapshot > 0:
                roi = profit * 100 / item.cost_snapshot
        card = next((card_facts(c) for c in research.get('cards', []) if c.get('url') == item.card_url),
                    dict(url=item.card_url, title=f'{item.offer.brand} {item.offer.article}'))
        economics.update(price=price, profit=profit, roi=roi, url=item.card_url)
    price, profit, roi = (economics.get(k) for k in ('price', 'profit', 'roi'))
    code = _code(item.cost_snapshot, price, profit, roi, minimum, item.stock_snapshot)
    if item.status == 'not_interested' and code == 'interesting':
        code = 'below'
    kind = 'no_price' if price is None else 'same' if same else 'analogue'
    return dict(offer_id=item.offer_id, origin='presence', item=item, card=card,
        cost=item.cost_snapshot, price=price, profit=profit, roi=roi,
        code=code, kind=kind, brand=item.offer.brand, article=item.offer.article)


def unified_buying_rows(request, preferences, filters):
    from .permanent_buying_visible import visible_permanent_buying_rows
    from .upload_buying_visible import visible_upload_rows
    minimum = max(Decimal(1000), preferences.best_min_profit)
    scoped = getattr(request, 'buying_upload_sources', None) is not None
    reader = visible_upload_rows if scoped else visible_permanent_buying_rows
    kwargs = {} if scoped else dict(unified=True)
    index = reader(request, preferences, filters, index_only=True, **kwargs)
    entries = {}
    for row in index:
        cost = row.get('_latest_cost') if row.get('_latest_cost') is not None else row['cost_snapshot']
        price = row.get('min_price') if scoped else row.get('_latest_price')
        if not scoped and price is None:
            price = row['kaspi_price_snapshot']
        profit = row.get('profit') if scoped else row.get('_latest_profit')
        roi = row.get('roi') if scoped else row.get('_latest_roi')
        if not scoped:
            profit = profit if profit is not None else row['profit_snapshot']
            roi = roi if roi is not None else row['roi_snapshot']
        stock = row.get('_supplier_stock') if row.get('_supplier_stock') is not None else row['offer__stock']
        entries[row['offer_id']] = dict(offer_id=row['offer_id'], origin='main', cost=cost,
            price=price, profit=profit, roi=roi, kind='same' if price is not None else 'no_price',
            code=_code(cost, price, profit, roi, minimum, stock),
            brand=row['offer__brand'], article=row['offer__article'])
    # Keep the original staff-only visibility of research and alternatives.
    if request.procurement_role in ('sales', 'admin'):
        reviews = KaspiPresenceReview.objects.select_related('offer', 'offer__supplier').only(
            'id', 'offer_id', 'cost_snapshot', 'stock_snapshot', 'status', 'price', 'card_url', 'research',
            'offer__id', 'offer__supplier', 'offer__brand', 'offer__article', 'offer__name',
            'offer__category', 'offer__photo_url', 'offer__applicability', 'offer__supplier__name')
        if scoped or request.GET.get('batch') or request.GET.get('apify_source'):
            reviews = reviews.filter(offer_id__in=entries)
        if scoped or request.GET.get('apify_source'):
            sources = request.buying_upload_sources if scoped else [request.GET['apify_source']]
            reviews = reviews.filter(source_file__in=sources)
        if filters.get('supplier'):
            reviews = reviews.filter(offer__supplier=filters['supplier'])
        scope = filtered_offer_ids(filters)
        if scope is not None:
            reviews = reviews.filter(offer_id__in=scope)
        if filters.get('brand'):
            reviews = reviews.filter(offer__brand__icontains=filters['brand'])
        if filters.get('category'):
            reviews = reviews.filter(offer__category=filters['category'])
        for token in (filters.get('q') or '').split():
            reviews = reviews.filter(Q(offer__article__icontains=token) | Q(offer__brand__icontains=token)
                                     | Q(offer__name__icontains=token) | Q(offer__applicability__icontains=token))
        if filters.get('max_cost') is not None:
            reviews = reviews.filter(cost_snapshot__lte=filters['max_cost'])
        if filters.get('favorites'):
            reviews = reviews.filter(offer_id__in=Favorite.objects.filter(user=request.user).values('offer_id'))
        for item in reviews:
            # A saved exact-SKU price takes precedence; never duplicate one SKU.
            if item.offer_id in entries and entries[item.offer_id]['price'] is not None:
                continue
            entry = _presence_entry(item, preferences, minimum)
            if filters.get('availability') and stock_status(item.stock_snapshot) != filters['availability']:
                continue
            if any(filters.get(key) is not None and (entry[field] is None or entry[field] < filters[key])
                   for key, field in (('min_profit', 'profit'), ('min_markup', 'roi'))):
                continue
            if filters.get('seller_bounds'):
                # Unknown seller coverage cannot satisfy a numeric seller filter.
                continue
            entries[item.offer_id] = entry
    history, stock, choices = request_buying_history(request)
    request.buying_order_choices = choices
    purchased, own = request.GET.get('purchased'), request.GET.get('own_stock')
    order = next((c['value'] for c in choices if c['value'] == purchased), None)
    for pk, entry in list(entries.items()):
        key = product_key(entry['brand'], entry['article'])
        bought, balance = history.get(key, []), stock.get(key)
        if ((order and not any(f"order:{x['pk']}" == order for x in bought))
            or (purchased == 'yes' and not bought) or (purchased == 'no' and bought)
            or (own == 'yes' and (balance is None or balance <= 0)) or (own == 'no' and balance != 0)):
            entries.pop(pk)
    comparison = request.GET.get('comparison', 'all')
    if comparison not in dict(COMPARISONS): comparison = 'all'
    calculation = request.GET.get('calculation', 'no_price' if comparison == 'no_price' else 'interesting') or 'all'
    if calculation not in dict(CALCULATIONS): calculation = 'interesting'
    counts = {key: sum(e['kind'] == key for e in entries.values()) for key, _ in COMPARISONS if key != 'all'}
    counts['all'] = len(entries)
    chosen = [e for e in entries.values() if comparison == 'all' or e['kind'] == comparison]
    calculations = {key: sum(e['code'] == key for e in chosen) for key, _ in CALCULATIONS if key != 'all'}
    calculations['all'] = len(chosen)
    chosen = [e for e in chosen if calculation == 'all' or e['code'] == calculation]
    sort = request.GET.get('sort', 'roi')
    if sort == 'article':
        chosen.sort(key=lambda e: (e['brand'].casefold(), e['article'].casefold(), e['offer_id']))
    else:
        first, second = ('profit', 'roi') if sort == 'profit' else ('roi', 'profit')
        chosen.sort(key=lambda e: (e[first] is None, -(e[first] or 0),
                                   e[second] is None, -(e[second] or 0), e['offer_id']))
    paginator = Paginator(chosen, max(len(chosen), 1) if request.GET.get('download') in ('csv', 'apify') else 40)
    page = paginator.get_page(request.GET.get('page'))
    ids = [e['offer_id'] for e in page.object_list if e['origin'] == 'main']
    full_rows = reader(request, preferences, filters, offer_ids=ids, **kwargs) if ids else []
    full_map = {row['offer'].pk: row for row in full_rows}
    rows = []
    for entry in page.object_list:
        if entry['origin'] == 'main':
            row = full_map[entry['offer_id']]
        else:
            item, card = entry['item'], entry['card']
            research = item.research or {}
            row = dict(offer=item.offer, presence_id=item.pk, is_presence=True,
                display_cost=entry['cost'], kaspi_price=entry['price'], profit=entry['profit'], markup=entry['roi'],
                display_photo_url=research.get('photo_url') or item.offer.photo_url,
                upload_application=research.get('applicability') or item.offer.applicability,
                source_fitment_only=True, candidate=card or None, alternative=card,
                oem=source_numbers(research), display_stock=item.stock_snapshot,
                search_url='https://kaspi.kz/shop/search/?' + urlencode({'text':item.offer.article}),
                best_status='Аналог · предварительный расчёт' if entry['kind'] == 'analogue' else 'Сравнение Kaspi',
                purchase_ready=False, financial_eligible=False,
                commission_rate=preferences.commission,
                commission_amount=None, kaspi_after_commission=None, difference=None,
                expenses=max(Decimal(250), preferences.expenses) if preferences.expenses is not None else None,
                signal='', display_kaspi_date=research.get('checked_on'),
                comparison_url=reverse('procurement:presence_detail', args=[item.pk]))
            if entry['price'] is not None and preferences.commission is not None:
                row['commission_amount'] = entry['price'] * preferences.commission / 100
                row['kaspi_after_commission'] = entry['price'] - row['commission_amount']
                row['difference'] = row['kaspi_after_commission'] - entry['cost']
        key = product_key(entry['brand'], entry['article'])
        row.update(comparison_kind=entry['kind'], is_analogue=entry['kind'] == 'analogue',
            calculation_code=entry['code'], purchase_history=history.get(key, []), own_stock=stock.get(key))
        if entry['code'] != 'interesting':
            row['financial_eligible'] = False
            row['financial_status'] = row.get('financial_status') or dict(CALCULATIONS).get(entry['code'], 'Нужна проверка')
        rows.append(row)
    page.object_list = rows
    request.catalog_page, request.catalog_total = page, paginator.count
    request.unified_buying = dict(comparison=comparison, calculation=calculation,
        comparison_choices=COMPARISONS, calculation_choices=CALCULATIONS,
        comparison_counts=counts, calculation_counts=calculations)
    return rows
