"""Retire office screens without deleting historical accounting evidence."""
from django.http import HttpResponseGone

RETIRED_KINDS = {'sale', 'return'}
RETIRED_ROUTES = {
    'selling', 'sales', 'finance', 'sale_link', 'money', 'cash',
    'transfer_money', 'cancel_cash', 'settlements', 'bank_check',
    'financial_details', 'operating_report', 'data',
}


def retired_request(request, kwargs):
    match = request.resolver_match
    if match.namespace != 'inventory':
        return False
    name = match.url_name
    if name in RETIRED_ROUTES:
        return True
    if name == 'purchase_action' and kwargs.get('action') == 'payment':
        return True
    if name in {'goods_new', 'create', 'edit'}:
        if kwargs.get('kind') in RETIRED_KINDS | {'cash', 'account'}:
            return True
        if kwargs.get('kind') == 'document' and request.POST.get('kind') in RETIRED_KINDS:
            return True
    if name in {'documents', 'journal'} and request.GET.get('kind') in RETIRED_KINDS:
        return True
    if name in {'goods_detail', 'goods_edit', 'attachment', 'document_action', 'cancel_document', 'edit'}:
        from .models import GoodsDocument, StockDocument, DocumentAttachment
        if name in {'goods_detail', 'goods_edit'}:
            kind = GoodsDocument.objects.filter(pk=kwargs.get('pk')).values_list('kind', flat=True).first()
        elif name == 'attachment':
            kind = DocumentAttachment.objects.filter(pk=kwargs.get('pk')).values_list('document__kind', flat=True).first()
        elif name == 'edit' and kwargs.get('kind') != 'document':
            return False
        else:
            kind = StockDocument.objects.filter(pk=kwargs.get('pk')).values_list('kind', flat=True).first()
        return kind in RETIRED_KINDS
    return False


def removed_response():
    response = HttpResponseGone('Раздел удалён из рабочего кабинета. Исторические записи сохранены.', content_type='text/plain; charset=utf-8')
    response['Cache-Control'] = 'private, no-store'
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response
