from io import BytesIO
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect
from django.views.decorators.http import require_POST, require_GET
from .permissions import accounting_access


@accounting_access
@require_POST
def review_group(request):
    from procurement.staff_access import allowed
    if not allowed(request.user,'reconciliation','change'):
        return HttpResponseForbidden('Нет права подтверждать привязки товаров.')
    from .kaspi_links import confirm_group
    try:
        if request.POST.get('identity_checked')!='yes':
            raise ValidationError('Подтвердите проверку бренда, типа товара и комплектности.')
        confirm_group(int(request.POST.get('item','')),request.POST.get('mode',''),
            request.POST.get('fingerprint',''),request.POST.get('note',''),request.user)
        messages.success(request,'Связи SKU и схема остатка сохранены. Складских проводок не создано.')
    except (ValidationError,ValueError) as exc:
        messages.error(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Неверный товар.')
    return redirect('inventory:updates')


@accounting_access
@require_GET
def evidence_template(request, kind):
    from openpyxl import Workbook
    if kind not in ('orders','rapida_events'):
        return HttpResponse(status=404)
    book=Workbook();sheet=book.active;sheet.title='Заказы' if kind=='orders' else 'Движения Rapida'
    sheet.append(['Номер заказа','ID строки','SKU','Наименование','Количество','Статус','Дата и время']
        if kind=='orders' else ['ID события','ID строки','Номер заказа','Артикул','Наименование','Тип движения','Количество','Статус','Дата и время'])
    sheet.freeze_panes='A2'
    for column in sheet.columns:sheet.column_dimensions[column[0].column_letter].width=25
    out=BytesIO();book.save(out)
    response=HttpResponse(out.getvalue(),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition']=f'attachment; filename="{kind}_template.xlsx"'
    return response
