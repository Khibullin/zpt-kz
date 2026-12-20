"""The repricer uses the same list and comparison presentation as procurement."""
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from .permissions import repricer_access

FILTERS = ('all', 'review', 'confirmed', 'no_competitors', 'changes')


def selected_filter(request):
    value = request.POST.get('list_filter', request.GET.get('review', 'all'))
    return value if value in FILTERS else 'all'


def cheaper_first(request):
    return request.POST.get('list_cheaper_first', request.GET.get('cheaper_first')) == '1'


def price_filter(request):
    value = request.POST.get('list_price_view', request.GET.get('price_view', 'all'))
    return value if value in ('all', 'cheaper', 'ours_cheaper', 'equal', 'missing') else 'all'


def comparison_context(request, panel, row_id):
    item = next((r for r in panel['plan'] if str(r['id']) == str(row_id)), None)
    if item is None:
        raise Http404('Товар не относится к текущему ACTIVE.')
    own = {'title': item['title'], 'manufacturer': item['brand'], 'article': item['article'],
           'pack': item['own_card'].get('pack', ''),
           'characteristics': item['own_card'].get('characteristics', '')}
    fields = [('Наименование товара', 'title'), ('Производитель / бренд', 'manufacturer'),
              ('Артикул', 'article'), ('Комплектность', 'pack'),
              ('Технические характеристики', 'characteristics')]
    active_filter = selected_filter(request)
    order_query = '&cheaper_first=1' if cheaper_first(request) else ''
    if price_filter(request) != 'all':
        order_query += '&price_view=' + price_filter(request)
    return {'item': item, 'kaspi_price_panel': panel, 'active_filter': active_filter,
            'list_url': reverse('repricer:dashboard') + '?review=' + active_filter + order_query + '#row-' + str(item['id']),
            'comparison_rows': [{'label': label, 'own': own[key],
                'values': [{'key': o['key'], 'value': o.get(key, '')} for o in item['offers']]}
                for label, key in fields]}


@repricer_access
@never_cache
@require_GET
def comparison(request, row_id):
    from .price_upload import price_panel
    from .views import _latest_active_batch
    return render(request, 'repricer/comparison.html',
                  comparison_context(request, price_panel(request, _latest_active_batch()), row_id))
