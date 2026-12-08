"""Human decisions and sourced alternatives, independent of financial admission."""
from decimal import Decimal, InvalidOperation
from time import perf_counter
from urllib.parse import urlencode, urlsplit
from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, prefetch_related_objects
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods
from .models import Activity, KaspiPresenceReview, Preferences, Supplier, VehicleFitment
from .views import access, context
from .staff_access import allowed
from .catalog_paging import net_buying_profit


def search_url(article):
    return 'https://kaspi.kz/shop/search/?' + urlencode({'text':article})


def card_url(value):
    parsed = urlsplit(value)
    return parsed.scheme == 'https' and parsed.hostname == 'kaspi.kz' and parsed.path.startswith('/shop/p/')


class ReviewForm(forms.ModelForm):
    version = forms.IntegerField(widget=forms.HiddenInput)
    class Meta:
        model = KaspiPresenceReview
        fields = ['status', 'card_url', 'price', 'notes']
        labels = {'status':'Результат менеджера', 'card_url':'Карточка Kaspi',
                  'price':'Подтверждённая цена, ₸', 'notes':'Примечание менеджера'}
        widgets = {'notes':forms.Textarea(attrs={'rows':3})}

    def clean(self):
        data = super().clean()
        status, url, price = data.get('status'), data.get('card_url'), data.get('price')
        if url and not card_url(url):
            self.add_error('card_url','Нужна ссылка https://kaspi.kz/shop/p/ на карточку товара.')
        if status in ('found','analogue','no_sellers') and not url:
            self.add_error('card_url','Сохраните ссылку на найденную карточку.')
        if price is not None and (status != 'found' or price <= 0):
            self.add_error('price','Положительная цена допустима только для результата «Найден тот же товар».')
        return data


def decorate(item, preferences):
    item.search_url = search_url(item.offer.article)
    item.aliases = [dict(a, search_url=search_url(a['article'])) for a in item.research.get('aliases', [])]
    item.profit = item.roi = None
    if item.status == 'found' and item.price is not None:
        item.profit = net_buying_profit(item.price, item.cost_snapshot, preferences.commission, preferences.expenses)
        if item.profit is not None and item.cost_snapshot > 0:
            item.roi = item.profit * Decimal(100) / item.cost_snapshot
    from .presence_economics import preliminary_economics, contradiction
    if not hasattr(item, 'preliminary'):
        item.preliminary = preliminary_economics(item.cost_snapshot, item.research, preferences.commission, preferences.expenses, preferences.best_min_profit)
    for card in item.research.get('cards', []):
        card['preliminary_exclusion'] = contradiction(item.research.get('source_text',''), card)
    item.photo_url = item.research.get('photo_url') or item.offer.photo_url
    item.applicability = item.research.get('applicability') or item.offer.applicability
    if not item.applicability:
        item.applicability = '; '.join(f'{f.make} {f.model}' for f in item.offer.fitments.all() if f.verified) or 'Применимость не установлена'
    from .presence_comparison import source_numbers, card_facts
    item.oem = source_numbers(item.research)
    item.alternative = card_facts(next((c for c in item.research.get('cards', []) if c.get('url') == item.preliminary.get('url')), {}))
    return item


@access('sales', 'admin')
@require_http_methods(['GET'])
def presence_list(request):
    started = perf_counter()
    # Do not load the original offer's unrelated monitoring/characteristics fields.
    query = KaspiPresenceReview.objects.select_related('offer','offer__supplier').only(
        'id','offer_id','cost_snapshot','stock_snapshot','status','price','research',
        'offer__id','offer__supplier','offer__brand','offer__article','offer__name',
        'offer__photo_url','offer__applicability','offer__supplier__name')
    supplier = request.GET.get('supplier','')
    if supplier.isdecimal(): query = query.filter(offer__supplier_id=int(supplier))
    term = request.GET.get('q','').strip()[:120]
    if term: query = query.filter(Q(offer__brand__icontains=term)|Q(offer__article__icontains=term)|Q(offer__name__icontains=term))
    status = request.GET.get('review_status','')
    if status in dict(KaspiPresenceReview.STATUS_CHOICES): query = query.filter(status=status)
    else: status = ''
    preferences, _ = Preferences.objects.get_or_create(user=request.user)
    items = list(query.order_by('offer__brand','offer__article','pk'))
    from .presence_economics import preliminary_economics
    for item in items:
        item.preliminary = preliminary_economics(item.cost_snapshot, item.research, preferences.commission, preferences.expenses, preferences.best_min_profit)
    calculation_counts = {code:sum(item.preliminary['code'] == code for item in items) for code in ('interesting','below','no_price','settings')}
    calculation_total = len(items)
    calc_filter = request.GET.get('calculation','')
    if calc_filter in calculation_counts:
        items = [item for item in items if item.preliminary['code'] == calc_filter]
    else: calc_filter = ''
    sort = request.GET.get('sort','roi')
    if sort in ('roi','profit'):
        items.sort(key=lambda item:(item.preliminary[sort] is not None, item.preliminary[sort] or Decimal(0)), reverse=True)
    else: sort = 'article'
    page = Paginator(items,40).get_page(request.GET.get('page'))
    # Expand aliases, fitments and comparison fields for this page only.
    visible = list(page.object_list)
    prefetch_related_objects([i for i in visible if not (i.research.get('applicability') or i.offer.applicability)], 'offer__fitments')
    from .buying_history_display import buying_history, product_key
    history, stock, _ = buying_history(request.user)
    for item in visible:
        decorate(item, preferences)
        key = product_key(item.offer.brand, item.offer.article)
        item.purchase_history = history.get(key, [])
        item.own_stock = stock.get(key)
    page.object_list = visible
    data_finished = perf_counter()
    response = render(request,'procurement/presence_list.html',context(request,page=page,total=page.paginator.count,
        suppliers=Supplier.objects.filter(pk__in=KaspiPresenceReview.objects.values('offer__supplier_id')),
        presence_statuses=KaspiPresenceReview.STATUS_CHOICES,review_status=status,q=term,
        calculation_counts=calculation_counts,calculation_total=calculation_total,calculation=calc_filter,sort=sort,preferences=preferences,
        supplier_id=supplier, can_edit_presence=allowed(request.user,'profitable','change')))
    response['Server-Timing'] = f'data;dur={(data_finished-started)*1000:.1f}, render;dur={(perf_counter()-data_finished)*1000:.1f}'
    return response


@access('sales', 'admin')
@require_http_methods(['GET','POST'])
def presence_detail(request, pk):
    item = get_object_or_404(KaspiPresenceReview.objects.select_related('offer','offer__supplier').prefetch_related('offer__fitments'), pk=pk)
    return_url = request.GET.get('next', '')
    if not (return_url.startswith('/office/procurement/') and url_has_allowed_host_and_scheme(return_url, allowed_hosts=set(), require_https=True)):
        return_url = reverse('procurement:dashboard') + '?mode=best&presence=review'
    can_edit = allowed(request.user,'profitable','change')
    if request.method == 'POST' and not can_edit:
        return HttpResponse('Нет права изменять результат проверки.', status=403)
    form = ReviewForm(request.POST or None, instance=item, initial={'version':item.version})
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            saved = KaspiPresenceReview.objects.select_for_update().get(pk=pk)
            if form.cleaned_data['version'] != saved.version:
                form.add_error(None,'Результат уже обновлён. Обновите страницу перед сохранением.')
            else:
                before = {k:str(getattr(saved,k) or '') for k in form.Meta.fields}
                for field in form.Meta.fields: setattr(saved, field, form.cleaned_data[field])
                saved.version += 1
                saved.reviewed_by = request.user
                saved.save()
                Activity.objects.create(user=request.user,action='kaspi_presence_reviewed',details={
                    'review_id':pk,'offer_id':saved.offer_id,'before':before,
                    'after':{k:str(getattr(saved,k) or '') for k in form.Meta.fields}})
                messages.success(request,'Результат проверки сохранён.')
                return redirect(request.path + '?' + urlencode({'next':return_url, 'card':request.GET.get('card','')}))
    preferences, _ = Preferences.objects.get_or_create(user=request.user)
    decorate(item,preferences)
    from .presence_comparison import comparison_context
    comparison = comparison_context(item, request.GET.get('card', ''), preferences)
    return render(request,'procurement/presence_detail.html',context(request,item=item,offer=item.offer,
        form=form,can_edit_presence=can_edit,return_url=return_url,**comparison),status=400 if request.method == 'POST' else 200)


def import_presence_research(data):
    """Merge source observations only; never overwrite a manager decision."""
    if data.get('job') != 'kaspi_presence_research': return
    for record in data['records']:
        item = KaspiPresenceReview.objects.select_for_update().get(offer__supplier_id=data['supplier_id'],
            offer__brand__iexact=record['brand'],offer__article__iexact=record['article'])
        try:
            cost = Decimal(str(record['cost']))
        except InvalidOperation as error:
            raise ValueError('Неверная закупочная цена.') from error
        if not cost.is_finite() or cost != item.cost_snapshot:
            raise ValueError('Закупка не совпадает со снимком проверки.')
        research = record['research']
        if not isinstance(research, dict): raise ValueError('Неверный состав наблюдений.')
        for search in research.get('searches', []):
            if not search.get('url','').startswith('https://kaspi.kz/shop/search/?'):
                raise ValueError('Неверная ссылка поиска Kaspi.')
        for key in ('supplier_url','photo_url'):
            if research.get(key) and urlsplit(research[key]).scheme != 'https': raise ValueError('Неверная ссылка источника.')
        for alias in research.get('aliases',[]):
            if not alias.get('article') or urlsplit(alias.get('source_url','')).scheme != 'https':
                raise ValueError('Для альтернативного артикула нужен источник.')
        for card in research.get('cards',[]):
            if not card_url(card.get('url','')): raise ValueError('Неверная карточка Kaspi.')
        item.research = research
        item.version += 1
        item.save(update_fields=['research','version','updated_at'])
