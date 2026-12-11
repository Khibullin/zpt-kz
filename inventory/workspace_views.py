"""Practical document, item and data workspace using the established ledger."""
import hashlib
import uuid
from collections import defaultdict
from decimal import Decimal
from io import BytesIO
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum, Prefetch, Case, When, Value, BooleanField
from django.forms import formset_factory
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from .permissions import accounting_access
from .models import (GoodsDocument, DocumentAttachment, StockDocument, StockEntry,
    StockEvent, Item, ImportBatch, StockSnapshot, KaspiOperation, SaleReconciliation)
from .bundles import describe, document_identity, attach, post_bundle, receive_bundle, existing_document
from .tools_views import xlsx_response
from .labels import ASIA_SUPPLIER, supplier_name
from .warehouses import warehouse_choices

WAREHOUSES = [('', 'Все склады'), ('PP1', 'PP1 · Азия Грейт'), ('PP2', 'PP2 · Rapida')]


class JournalFilter(forms.Form):
    q = forms.CharField(label='Накладная, поставщик, товар, артикул, заказ', required=False)
    warehouse = forms.ChoiceField(label='Склад', choices=WAREHOUSES, required=False)
    start = forms.DateField(label='С даты', required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(label='По дату', required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    state = forms.ChoiceField(label='Состояние', required=False, choices=[('', 'Все'), ('draft', 'Черновики'), ('posted', 'Проведённые / принятые'), ('transit', 'В пути / частичная приёмка'), ('cancelled', 'Отменённые')])
    supplier = forms.ChoiceField(label='Поставщик',required=False)
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['warehouse'].choices = [('', 'Все склады')] + warehouse_choices()
        names=sorted({supplier_name(v) for v in GoodsDocument.objects.exclude(counterparty='').values_list('counterparty',flat=True)})
        self.fields['supplier'].choices=[('','Все поставщики')]+[(name,name) for name in names]
    def clean(self):
        data = super().clean()
        if data.get('start') and data.get('end') and data['start'] > data['end']:
            self.add_error('end', 'Конечная дата раньше начальной.')
        return data


def filtered_bundles(request, kind=None):
    from procurement.staff_access import permitted_kinds
    rows = GoodsDocument.objects.filter(kind__in=permitted_kinds(request.user, 'export' if request.GET.get('export') else 'view')).select_related('purchase_order__supplier').prefetch_related('lines__item', Prefetch('attachments',queryset=DocumentAttachment.objects.defer('data'))).order_by('-date', '-pk')
    if kind=='receipt':
        rows=rows.filter(kind__in=['receipt','transfer'])
    elif kind:
        rows = rows.filter(kind=kind)
    form = JournalFilter(request.GET)
    if not form.is_valid():
        return rows.none(), form
    f = form.cleaned_data
    if f['q']:
        q = f['q']; search = Q(number__icontains=q) | Q(counterparty__icontains=q) | Q(note__icontains=q) | Q(lines__item__name__icontains=q) | Q(lines__item__article__icontains=q) | Q(lines__item__code__icontains=q)
        num = q.upper().replace('ЗК-', '')
        if num.isdigit():
            search |= Q(purchase_order_id=int(num))
        rows = rows.filter(search).distinct()
    if f['warehouse']:
        rows = rows.filter(Q(warehouse=f['warehouse']) | Q(destination=f['warehouse']))
    if f['start']: rows = rows.filter(date__gte=f['start'])
    if f['end']: rows = rows.filter(date__lte=f['end'])
    if f['supplier']:
        values=[v for v in GoodsDocument.objects.values_list('counterparty',flat=True).distinct() if supplier_name(v)==f['supplier']]
        rows=rows.filter(counterparty__in=values)
    return rows, form


@never_cache
@accounting_access
def journal(request, kind=None):
    from procurement.staff_access import allowed
    rows, form = filtered_bundles(request, kind)
    warehouse_labels = dict(warehouse_choices())
    result = [describe(b, warehouse_labels) for b in rows]
    state = form.cleaned_data.get('state') if form.is_valid() else ''
    if state == 'draft': result = [b for b in result if b.can_post]
    if state == 'posted': result = [b for b in result if b.state in ['Проведён', 'Принято полностью']]
    if state == 'transit': result = [b for b in result if b.state in ['В пути', 'Принято частично']]
    if state == 'cancelled': result = [b for b in result if b.state == 'Отменён']
    total = sum((b.amount for b in result if b.amount is not None), Decimal(0))
    if request.GET.get('export') == 'xlsx':
        return xlsx_response('goods-documents', ['Документ', 'Дата', 'Приёмка', 'Операция', 'Поставщик', 'Склад', 'Получатель', 'Позиций', 'Сумма, ₸', 'Статус'],
            ([b.number, b.date, b.accepted_on, b.get_kind_display(), supplier_name(b.counterparty), b.warehouse, b.destination, b.position_count, b.amount, b.state] for b in result))
    query = request.GET.copy(); query.pop('page', None)
    return render(request, 'inventory/journal.html', {'title': {'receipt': 'Приходы и накладные', 'transfer': 'Перемещения', 'sale': 'Продажи и возвраты'}.get(kind, 'Все складские документы'), 'kind': kind or '', 'form': form, 'can_add_warehouse': allowed(request.user, 'transfers', 'add'),
        'page': Paginator(result, 40).get_page(request.GET.get('page')), 'query': query.urlencode(), 'count': len(result), 'total': total,
        'receipt_count':sum(b.kind=='receipt' for b in result),'transfer_count':sum(b.kind=='transfer' for b in result),'unknown': sum(b.amount is None for b in result), 'acceptance_count': sum(b.acceptance_count for b in result), 'draft_count': sum(b.can_post for b in result)})


@never_cache
@accounting_access
def receipts_redirect(request):
    from django.http import HttpResponseNotAllowed
    if request.method not in ('GET', 'HEAD'):
        return HttpResponseNotAllowed(['GET', 'HEAD'])
    query = request.GET.copy()
    query['tab'] = 'receipts'
    return redirect(reverse('inventory:purchases') + '?' + query.urlencode())


class BundleForm(forms.Form):
    key = forms.UUIDField(widget=forms.HiddenInput)
    version = forms.IntegerField(widget=forms.HiddenInput,required=False)
    number = forms.CharField(label='Номер накладной / документа', max_length=120, required=False)
    buyer = forms.CharField(label='Покупатель', max_length=250, required=False)
    source_kind = forms.ChoiceField(label='Документ-основание', choices=GoodsDocument._meta.get_field('source_kind').choices, initial='waybill', required=False)
    source_number = forms.CharField(label='Номер документа поставщика (если отличается)', max_length=120, required=False)
    date = forms.DateField(label='Дата документа', initial=timezone.localdate, widget=forms.DateInput(format='%Y-%m-%d',attrs={'type': 'date'}))
    accepted_on = forms.DateField(label='Дата фактической приёмки / отправки', initial=timezone.localdate, widget=forms.DateInput(format='%Y-%m-%d',attrs={'type': 'date'}))
    warehouse = forms.ChoiceField(label='Склад', choices=WAREHOUSES[1:], initial='PP2')
    destination = forms.ChoiceField(label='Склад получения', choices=WAREHOUSES[1:], required=False)
    counterparty = forms.CharField(label='Поставщик / основание', max_length=250, required=False)
    note = forms.CharField(label='Комментарий', widget=forms.Textarea, required=False)
    file = forms.FileField(label='Оригинал накладной / акт / фото', required=False)
    def __init__(self, *args, kind='receipt', **kwargs):
        self.kind = kind
        super().__init__(*args, **kwargs)
        self.fields['warehouse'].choices = warehouse_choices()
        self.fields['destination'].choices = warehouse_choices()
        if kind != 'transfer': self.fields.pop('destination')
        else: self.fields['destination'].required = True
        if kind == 'receipt': self.fields['counterparty'].required = True; self.fields['number'].required = True
        if kind == 'sale': self.fields['number'].label = 'Номер заказа Kaspi'; self.fields['number'].required = True
    def clean(self):
        d = super().clean()
        d['source_kind'] = d.get('source_kind') or 'waybill'
        if d.get('accepted_on') and d['accepted_on'] > timezone.localdate(): self.add_error('accepted_on', 'Фактическая операция не может быть в будущем.')
        if self.kind == 'transfer' and d.get('warehouse') == d.get('destination'): self.add_error('destination', 'Выберите другой склад.')
        if self.kind in ['writeoff', 'adjustment'] and not d.get('note'): self.add_error('note', 'Укажите причину корректировки.')
        return d


class BundleLine(forms.Form):
    item = forms.ModelChoiceField(label='Товар из каталога', queryset=Item.objects.order_by('article', 'brand'), required=False)
    article = forms.CharField(label='Артикул нового товара', max_length=120, required=False)
    brand = forms.CharField(label='Бренд', max_length=120, required=False)
    name = forms.CharField(label='Название нового товара', max_length=300, required=False)
    unit = forms.ChoiceField(label='Единица учёта', choices=[('', 'Выберите'), ('piece', 'Штука'), ('set', 'Комплект')], required=False)
    packages = forms.IntegerField(label='Количество по документу', min_value=1, max_value=10000000)
    multiplier = forms.IntegerField(label='Единиц учёта в упаковке', min_value=1, max_value=100000, initial=1)
    cost = forms.DecimalField(label='Цена за упаковку / единицу документа, ₸', max_digits=14, decimal_places=2, min_value=0, required=False)
    related_sale = forms.ModelChoiceField(label='Исходная отгрузка', queryset=StockDocument.objects.filter(kind='sale', status='posted'), required=False)
    return_condition = forms.ChoiceField(label='Состояние возврата', choices=[('good', 'Годен к продаже'), ('damaged', 'Брак')], required=False)
    sale_amount = forms.DecimalField(label='Сумма продажи / возврата строки, ₸', max_digits=14, decimal_places=2, min_value=0, required=False)
    selling_costs = forms.DecimalField(label='Расходы продажи / возвращённые расходы строки, ₸', max_digits=14, decimal_places=2, min_value=0, required=False)
    def __init__(self, *args, kind='receipt', **kwargs):
        self.kind = kind
        super().__init__(*args, **kwargs)
        if kind != 'receipt':
            for key in ['article', 'brand', 'name', 'unit']: self.fields.pop(key)
            self.fields['item'].required = True
        if kind not in ['sale', 'return']:
            self.fields.pop('sale_amount'); self.fields.pop('selling_costs')
        if kind != 'return': self.fields.pop('related_sale'); self.fields.pop('return_condition')
        if kind not in ['receipt', 'opening', 'adjustment']: self.fields.pop('cost')
        if kind == 'receipt': self.fields['cost'].required = True
        if kind == 'return': self.fields['related_sale'].required = True; self.fields['return_condition'].required = True
    def clean(self):
        d = super().clean()
        if self.kind == 'receipt' and not d.get('item'):
            for key, label in [('article', 'артикул'), ('brand', 'бренд'), ('name', 'название'), ('unit', 'единицу учёта')]:
                if not d.get(key):
                    self.add_error(key, 'Укажите ' + label + '.')
        if d.get('item') and d['item'].unit == 'pending': self.add_error('item', 'Сначала подтвердите единицу товара в его карточке.')
        if d.get('packages') and d.get('multiplier') and d['packages'] * d['multiplier'] > 100000000:
            self.add_error('packages', 'Слишком большое количество.')
        if d.get('cost') is not None and d.get('multiplier') and d['cost'] / d['multiplier'] != (d['cost'] / d['multiplier']).quantize(Decimal('.01')):
            self.add_error('cost', 'Цена в пересчёте на единицу должна быть точной до тиына. Укажите количество и цену в единицах учёта.')
        return d


@never_cache
@accounting_access
def new_document(request, kind, pk=None):
    if kind not in ['receipt', 'transfer', 'sale', 'return', 'writeoff', 'opening', 'adjustment']: raise Http404
    editing=get_object_or_404(GoodsDocument,pk=pk,kind=kind,evidence_only=False) if pk else None
    if kind == 'receipt' and request.method == 'POST' and request.POST.get('action') == 'parse_excel':
        from django.http import JsonResponse
        from .receipt_excel import parse_receipt
        uploaded = request.FILES.get('file')
        if not uploaded:
            return JsonResponse({'error':'Выберите Excel-файл.'}, status=400)
        try:
            preview = parse_receipt(uploaded)
            rows = preview['rows']
        except ValidationError as exc:
            return JsonResponse({'error':'; '.join(exc.messages)}, status=400)
        for row in rows:
            if not row['article'] or not row['brand']:
                continue
            matches = list(Item.objects.filter(article__iexact=row['article'], brand__iexact=row['brand'])[:2])
            if len(matches) == 1 and matches[0].unit in ('piece','set'):
                size = row.get('package_size')
                if (row['unit'] == 'set' and matches[0].unit == 'piece' and size
                        and 1 <= size <= 100000 and isinstance(row['cost'], Decimal)
                        and row['cost'] / size == (row['cost'] / size).quantize(Decimal('.01'))):
                    row.update(item=matches[0].pk, unit='piece', multiplier=size,
                               unit_basis=f'Упаковка {size} шт.; учёт в штуках по существующей карточке. Цена за упаковку.')
                elif row['unit'] and row['unit'] != matches[0].unit:
                    row['errors'].append('Комплектность накладной отличается от единицы существующего товара. Проверьте пересчёт.')
                    row['unit'] = ''
                else:
                    row.update(item=matches[0].pk, unit=matches[0].unit)
                    row['errors'] = [error for error in row['errors'] if error != row['unit_basis']]
                    row['unit_basis'] = 'Единица из существующей карточки точного бренда и артикула.'
        return JsonResponse(preview)
    initial={'key':uuid.uuid4()};initial_lines=[]
    if editing:
        active=list(editing.lines.exclude(status='cancelled').order_by('pk'))
        if not active or any(d.status!='draft' for d in active):
            messages.error(request,'Изменить можно только непроведённый черновик.');return redirect('inventory:goods_detail',pk=pk)
        initial={k:getattr(editing,k) for k in ['number','date','accepted_on','warehouse','destination','counterparty','note','buyer','source_kind','source_number']}
        initial.update(key=editing.request_key,version=max(d.pk for d in active))
        initial_lines=[{'item':d.item_id,'packages':d.quantity,'multiplier':1,'cost':d.unit_cost,'related_sale':d.related_sale_id,'return_condition':d.return_condition,'sale_amount':d.sale_amount,'selling_costs':d.selling_costs} for d in active]
    form = BundleForm(request.POST or None, request.FILES or None, kind=kind, initial=initial)
    Lines = formset_factory(BundleLine, extra=0 if editing else 1, can_delete=True, max_num=300, absolute_max=300, validate_max=True)
    lines = Lines(request.POST or None, prefix='lines', form_kwargs={'kind': kind},initial=initial_lines)
    if request.method == 'POST' and form.is_valid() and lines.is_valid():
        try:
            with transaction.atomic():
                d = form.cleaned_data
                existing = GoodsDocument.objects.filter(request_key=d['key']).first() if not editing else None
                if existing: return redirect('inventory:goods_detail', pk=existing.pk)
                identity = document_identity(kind, d['number'], d['date'], d['counterparty'], d['warehouse'], d.get('destination', ''))
                if existing_document(kind,d['number'],d['date'],d['counterparty'],d['warehouse'],d.get('destination',''),exclude_pk=pk):
                    raise ValidationError('Документ с такими реквизитами уже существует. Найдите его в журнале; повторный приход не создан.')
                if editing:
                    bundle=GoodsDocument.objects.select_for_update().get(pk=pk)
                    old=list(bundle.lines.select_for_update().exclude(status='cancelled'))
                    if d['key']!=bundle.request_key or not old or any(line.status!='draft' for line in old) or max(line.pk for line in old)!=d['version']:
                        raise ValidationError('Черновик уже изменён или проведён. Откройте его заново.')
                    for old_line in old:
                        old_line.status='cancelled';old_line.save(update_fields=['status'])
                        StockEvent.objects.create(document=old_line,action='Заменена строка черновика',quantity=old_line.quantity,user=request.user)
                    for key in ['number','date','accepted_on','warehouse','counterparty','note','buyer','source_kind','source_number']:setattr(bundle,key,d[key])
                    bundle.destination=d.get('destination','');bundle.identity=identity;bundle.save()
                else:
                    bundle = GoodsDocument.objects.create(kind=kind, number=d['number'], date=d['date'], accepted_on=d['accepted_on'], warehouse=d['warehouse'], destination=d.get('destination', ''), counterparty=d['counterparty'], note=d['note'], buyer=d['buyer'],source_kind=d['source_kind'],source_number=d['source_number'],request_key=d['key'], identity=identity, created_by=request.user)
                usable = [f.cleaned_data for f in lines if f.cleaned_data and not f.cleaned_data.get('DELETE')]
                if not usable: raise ValidationError('Добавьте хотя бы один товар.')
                seen = set()
                for f in usable:
                    item = f.get('item')
                    if not item:
                        # Exact identity only. Existing ambiguous cards are never guessed.
                        matches = Item.objects.filter(article=f['article'], brand=f['brand'])
                        if matches.count() > 1: raise ValidationError('Найдено несколько товаров этого бренда и артикула. Выберите карточку явно.')
                        item = matches.first()
                        if item and item.unit != f['unit']: raise ValidationError('Единица отличается от существующего товара.')
                        if not item: item = Item.objects.create(code='ART-' + uuid.uuid4().hex[:20], article=f['article'], brand=f['brand'], name=f['name'], unit=f['unit'])
                    if item.pk in seen: raise ValidationError('Один товар указан дважды. Объедините количество в одну строку.')
                    seen.add(item.pk)
                    note = f"По документу: {f['packages']} × {f['multiplier']} единиц учёта."
                    StockDocument.objects.create(bundle=bundle, kind=kind, item=item, quantity=f['packages'] * f['multiplier'], unit_cost=f['cost'] / f['multiplier'] if f.get('cost') is not None else None,
                        warehouse=d['warehouse'], destination=d.get('destination', ''), counterparty=d['counterparty'], external_number=d['number'], date=d['accepted_on'], note=note,
                        related_sale=f.get('related_sale'), return_condition=f.get('return_condition') or '', sale_amount=f.get('sale_amount'), selling_costs=f.get('selling_costs'), created_by=request.user,
                        receipt_key=d['key'] if kind == 'receipt' else None)
                if d.get('file'): attach(bundle, d['file'], request.user)
            messages.success(request, 'Черновик сохранён. Проверьте состав и проведите документ отдельной кнопкой.')
            return redirect('inventory:goods_detail', pk=bundle.pk)
        except (ValidationError, IntegrityError) as exc:
            form.add_error(None, '; '.join(exc.messages) if isinstance(exc, ValidationError) else 'Документ или товар уже создан другим действием. Проверьте журнал.')
    return render(request, 'inventory/goods_form.html', {'form': form, 'lines': lines, 'kind': kind, 'title': dict(StockDocument.Kind.choices)[kind]})


class AttachmentForm(forms.Form):
    file = forms.FileField(label='Прикрепить оригинал или акт (до 15 МБ)')


@never_cache
@accounting_access
def goods_detail(request, pk):
    bundle = get_object_or_404(GoodsDocument.objects.select_related('purchase_order'), pk=pk)
    form = AttachmentForm()
    if request.method == 'POST':
        try:
            action = request.POST.get('action')
            if action == 'rename_archive':
                from procurement.staff_access import allowed
                if not allowed(request.user, 'transfers', 'change'):
                    from django.http import HttpResponseForbidden
                    return HttpResponseForbidden()
                name = forms.CharField(max_length=120).clean(request.POST.get('number', ''))
                with transaction.atomic():
                    locked = GoodsDocument.objects.select_for_update().get(pk=pk)
                    if not locked.evidence_only or locked.kind != 'transfer' or locked.lines.exists():
                        raise ValidationError('Переименовать можно только архивную передачу без складских движений.')
                    if locked.number != name:
                        previous = locked.number
                        locked.number = name
                        # Retain the original import identity so uploading the original
                        # invoice after renaming still finds this same archive.
                        audit = f'{timezone.localtime().isoformat(timespec="seconds")} · {request.user.get_username()} · Название изменено: «{previous}» → «{name}».'
                        locked.note = (locked.note + '\n' + audit).strip()
                        locked.save(update_fields=['number', 'note'])
                messages.success(request, 'Название архивной передачи изменено. Остатки не изменены.')
            elif action == 'post': post_bundle(pk, request.user); messages.success(request, 'Документ проведён. Все строки отражены в учёте.')
            elif action == 'receive':
                receive_bundle(pk, {str(d.pk): request.POST.get('received_' + str(d.pk), '0') for d in bundle.lines.all()}, request.user)
                messages.success(request, 'Приёмка сохранена; непринятый товар остаётся в пути.')
            elif action == 'attach':
                form = AttachmentForm(request.POST, request.FILES)
                if form.is_valid(): attach(bundle, form.cleaned_data['file'], request.user); messages.success(request, 'Оригинал прикреплён. Количества не изменены.')
                else: return render_detail(request, bundle, form)
            elif action == 'cancel':
                with transaction.atomic():
                    locked = GoodsDocument.objects.select_for_update().get(pk=pk)
                    docs = list(locked.lines.select_for_update().exclude(status='cancelled'))
                    if any(d.status != 'draft' for d in docs): raise ValidationError('Отменить можно только целый черновик. Проведённые операции сохраняются.')
                    for doc in docs:
                        doc.status = 'cancelled'; doc.save(update_fields=['status'])
                        StockEvent.objects.create(document=doc, action='Отменён черновик', quantity=doc.quantity, user=request.user)
                messages.success(request, 'Черновик отменён. Документ сохранён в истории.')
            else: raise ValidationError('Неизвестное действие.')
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, '; '.join(exc.messages) if isinstance(exc, ValidationError) else 'Операция уже существует. Повторное проведение не выполнено.')
        return redirect('inventory:goods_detail', pk=pk)
    return render_detail(request, bundle, form)


def render_detail(request, bundle, form):
    docs = list(bundle.lines.select_related('item', 'related_sale').prefetch_related('events__user').order_by('pk'))
    for d in docs:
        d.remaining = d.quantity - d.received_quantity
        d.amount = d.quantity * d.unit_cost if d.unit_cost is not None else None
        d.open_lots = []
        d.display_note = d.note.replace(bundle.note,'').strip() if bundle.note else d.note
    from procurement.staff_access import allowed
    from .supplier_statements import visible_statements
    statements=visible_statements(request.user).filter(lines__goods_document=bundle).distinct()
    return render(request, 'inventory/goods_detail.html', {'supplier_statements':statements,'can_rename_archive': bundle.evidence_only and bundle.kind == 'transfer' and allowed(request.user, 'transfers', 'change'), 'document': describe(bundle), 'lines': docs, 'attachment_form': form, 'attachments': bundle.attachments.defer('data')})


@never_cache
@accounting_access
def attachment(request, pk):
    obj = get_object_or_404(DocumentAttachment, pk=pk)
    response = FileResponse(BytesIO(bytes(obj.data)), as_attachment=True, filename=obj.name)
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@never_cache
@accounting_access
def item_detail(request, pk):
    from .stock_reporting import stock_rows
    from .costing import available_lots
    item = get_object_or_404(Item.objects.prefetch_related('aliases', 'supplier_links__supplier'), pk=pk)
    row = stock_rows([item])[0]
    movements = StockEntry.objects.filter(document__item=item).select_related('document__bundle', 'created_by').order_by('-pk')
    warehouse_labels = dict(warehouse_choices()) | {'TRANSIT': 'В пути', 'DAMAGED': 'Брак'}
    lots = []; lot_error = ''
    try:
        for warehouse, entries in available_lots(item, include_transit=True).items():
            for lot in entries:
                origin = StockDocument.objects.select_related('bundle').get(pk=lot['origin'])
                lots.append({**lot, 'warehouse': warehouse_labels.get(warehouse, warehouse), 'document': origin})
    except ValidationError as exc:
        lot_error = '; '.join(exc.messages)
    sources = StockDocument.objects.filter(item=item).select_related('bundle', 'purchase_order').order_by('-date', '-pk')
    archives = [b for b in GoodsDocument.objects.filter(evidence_only=True,source_lines__icontains=item.article).order_by('-date') if item.article and any(r.get('article')==item.article for r in b.source_lines)]
    if request.GET.get('export') == 'xlsx': return xlsx_response('item-movements', ['Дата', 'Документ', 'Операция', 'Склад', 'Изменение'], ([m.effective_on, m.document.external_number, m.document.get_kind_display(), m.warehouse, m.quantity] for m in movements))
    balances = {r['warehouse']: r['quantity'] for r in StockEntry.objects.filter(document__item=item).values('warehouse').annotate(quantity=Sum('quantity'))}
    additional_balances = [{'label': label, 'quantity': balances.get(code)} for code, label in warehouse_labels.items() if code not in ('PP1', 'PP2', 'TRANSIT', 'DAMAGED')]
    movement_count = movements.count()
    movements = list(movements[:300])
    for movement in movements:
        movement.warehouse_label = warehouse_labels.get(movement.warehouse, movement.warehouse)
    return render(request, 'inventory/item_detail.html', {'additional_balances': additional_balances, 'item': row, 'movements': movements, 'movement_count': movement_count, 'lots': lots, 'lot_error': lot_error, 'sources': sources[:300], 'archives':archives})


@never_cache
@accounting_access
def hub(request, section):
    if section not in ['reports', 'data', 'money', 'sales']: raise Http404
    return render(request, 'inventory/hub.html', {'section': section, 'batches': ImportBatch.objects.defer('original_data').annotate(has_original=Case(When(original_data__isnull=False,then=Value(True)),default=Value(False),output_field=BooleanField())).order_by('-pk')[:100], 'unlinked': KaspiOperation.objects.filter(reconciliation__isnull=True).count(),
        'document_count': GoodsDocument.objects.count(), 'sale_count': StockDocument.objects.filter(kind='sale', status='posted').count()})


@never_cache
@accounting_access
def batch_file(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    if not batch.original_data: raise Http404('Оригинал старой загрузки не сохранён. Загрузите тот же файл повторно, чтобы прикрепить оригинал без повторных операций.')
    return FileResponse(BytesIO(bytes(batch.original_data)), as_attachment=True, filename=batch.filename)


class SaleLinkForm(forms.Form):
    document = forms.ModelChoiceField(label='Проведённая отгрузка / возврат', queryset=StockDocument.objects.none())
    checked = forms.BooleanField(label='Проверены номер заказа, товар, количество и тип операции. Эта связь не создаёт повторного списания.')
    def __init__(self, *args, operation, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['document'].queryset = StockDocument.objects.filter(kind__in=['sale', 'return'], status='posted', external_number=operation.order_id).select_related('item')


@never_cache
@accounting_access
def sale_link(request, pk):
    operation = get_object_or_404(KaspiOperation, pk=pk)
    form = SaleLinkForm(request.POST or None, operation=operation)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            locked = KaspiOperation.objects.select_for_update().get(pk=pk)
            existing, created = SaleReconciliation.objects.get_or_create(operation=locked, defaults={'document': form.cleaned_data['document'], 'confirmed_by': request.user})
            if not created and existing.document_id != form.cleaned_data['document'].pk: form.add_error(None, 'Строка уже связана с другой отгрузкой.')
            else:
                messages.success(request, 'Связь сохранена. Складской остаток не изменён; финансовые суммы не перенесены повторно.')
                return redirect('inventory:sales')
    return render(request, 'inventory/form.html', {'form': form, 'title': f'Сопоставить Kaspi {operation.order_id} · {operation.product}'})


@never_cache
@accounting_access
def overview(request):
    from .stock_reporting import stock_rows
    from procurement.models import PurchaseOrder
    from .purchasing import order_summary
    items = stock_rows()
    receipts = list(GoodsDocument.objects.filter(kind='receipt').prefetch_related('lines__item').order_by('-pk')[:10])
    # The dashboard shows at most eight recent purchases. Never load all
    # historical orders and run order_summary() once for every old order.
    orders = list(PurchaseOrder.objects.filter(
        user=request.user, archived=False
    ).select_related('supplier').order_by('-created_at', '-pk')[:8])
    for o in orders:
        o.workflow = order_summary(o)
    warehouses = []
    for code, label in WAREHOUSES[1:]:
        field = code.lower(); groups = defaultdict(int)
        for item in items:
            if getattr(item, field) is not None: groups[item.get_unit_display()] += getattr(item, field)
        warehouses.append({'code': code, 'label': label, 'groups': dict(groups), 'ledger_count': sum(getattr(i, field + '_posted', False) for i in items), 'snapshot_count': sum(not getattr(i, field + '_posted', False) and getattr(i, field) is not None for i in items)})
    return render(request, 'inventory/overview.html', {'warehouses': warehouses, 'item_count': len(items), 'receipts': [describe(b) for b in receipts], 'receipt_count': GoodsDocument.objects.filter(kind='receipt').count(), 'draft_count': StockDocument.objects.filter(status='draft').count(),
        'transit_count': GoodsDocument.objects.filter(kind='transfer', lines__status__in=['sent', 'partial']).distinct().count(), 'pending_units': Item.objects.filter(unit='pending').count(),
        'unlinked_sales': KaspiOperation.objects.filter(reconciliation__isnull=True).count(), 'orders': orders[:8], 'batches': ImportBatch.objects.defer('original_data').order_by('-pk')[:5]})


class BalanceDateForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['warehouse'].choices = [('', 'Все склады')] + warehouse_choices()

    date = forms.DateField(label='Остатки на конец дня', initial=timezone.localdate, widget=forms.DateInput(attrs={'type':'date'}))
    warehouse = forms.ChoiceField(label='Склад', choices=WAREHOUSES, required=False)
    q = forms.CharField(label='Товар, артикул', required=False)


@never_cache
@accounting_access
def balances_at(request):
    form = BalanceDateForm(request.GET if request.GET else {'date':timezone.localdate().isoformat()})
    rows = []
    if form.is_valid():
        f = form.cleaned_data
        entries = StockEntry.objects.filter(effective_on__lte=f['date'])
        if f['warehouse']: entries = entries.filter(warehouse=f['warehouse'])
        if f['q']: entries = entries.filter(Q(document__item__article__icontains=f['q'])|Q(document__item__name__icontains=f['q']))
        rows = list(entries.values('document__item_id','document__item__article','document__item__brand','document__item__name','document__item__unit','warehouse').annotate(quantity=Sum('quantity')).order_by('document__item__article','warehouse'))
        labels = dict(Item._meta.get_field('unit').choices)
        for row in rows: row['unit'] = labels.get(row['document__item__unit'])
        if request.GET.get('export') == 'xlsx':
            return xlsx_response('balances-at', ['Артикул','Бренд','Товар','Склад','Количество','Единица','На дату'], ([r['document__item__article'],r['document__item__brand'],r['document__item__name'],r['warehouse'],r['quantity'],r['unit'],f['date']] for r in rows))
    return render(request,'inventory/balances_at.html',{'form':form,'rows':rows})


class RestoreOrderForm(forms.Form):
    from procurement.models import Supplier
    number = forms.IntegerField(label='Номер отсутствующего заказа ЗК', min_value=1, max_value=999999)
    supplier = forms.ModelChoiceField(label='Поставщик',queryset=Supplier.objects.all())
    date = forms.DateField(label='Дата исходного заказа',widget=forms.DateInput(attrs={'type':'date'}))
    warehouse = forms.ChoiceField(label='Склад поставки',choices=WAREHOUSES[1:],initial='PP2')
    total = forms.DecimalField(label='Контрольная сумма заказа, ₸',max_digits=16,decimal_places=2,min_value=0)
    composition = forms.CharField(required=False,widget=forms.HiddenInput)
    source = forms.FileField(label='Исходный закупочный заказ XLSX')
    reason = forms.CharField(label='Основание восстановления',widget=forms.Textarea)
    def clean_composition(self):
        import json
        raw = self.cleaned_data['composition']
        if not raw:return []
        if len(raw)>200000: raise forms.ValidationError('Слишком большой состав.')
        try:
            rows=json.loads(raw)
            if not isinstance(rows,list) or not 1<=len(rows)<=300: raise ValueError()
            seen=set()
            for r in rows:
                if not all(isinstance(r.get(k),str) and r[k].strip() for k in ['article','brand','name']): raise ValueError()
                if not isinstance(r.get('quantity'),int) or isinstance(r['quantity'],bool) or not 1<=r['quantity']<=1000000: raise ValueError()
                cost=Decimal(str(r.get('cost')))
                if not cost.is_finite() or cost<0 or cost!=cost.quantize(Decimal('.01')): raise ValueError()
                r['cost']=str(cost)
                key=(r['article'],r['brand'])
                if key in seen: raise ValueError()
                seen.add(key)
            return rows
        except Exception:
            raise forms.ValidationError('Проверьте JSON, точные бренд/артикул, целое положительное количество и цену.')

    def clean(self):
        d=super().clean()
        source=d.get('source')
        if not source:return d
        try:
            if source.size>15*1024*1024 or not source.name.lower().endswith('.xlsx'):raise ValueError('Нужен исходный закупочный заказ XLSX, до 15 МБ.')
            from openpyxl import load_workbook
            from zipfile import ZipFile
            from itertools import islice
            raw=source.read();source.seek(0)
            with ZipFile(BytesIO(raw)) as z:
                if sum(i.file_size for i in z.infolist())>50*1024*1024:raise ValueError('Слишком большой распакованный файл.')
            book=load_workbook(BytesIO(raw),data_only=True,read_only=True)
            try:rows=list(islice(book.worksheets[0].values,20001))
            finally:book.close()
            if len(rows)>20000:raise ValueError('Слишком много строк.')
            header=next((i for i,r in enumerate(rows) if 'Артикул' in r and 'Бренд' in r and 'Количество, шт.' in r and 'Цена, ₸' in r),None)
            if header is None:raise ValueError('Не найдены колонки закупочного заказа: артикул, бренд, наименование, количество и цена.')
            columns={v:i for i,v in enumerate(rows[header]) if v};items=[];seen=set()
            for row in rows[header+1:]:
                if not row or not isinstance(row[0],int):continue
                article=str(row[columns['Артикул']] or '').strip();brand=str(row[columns['Бренд']] or '').strip();name=str(row[columns['Наименование']] or '').strip()
                quantity=row[columns['Количество, шт.']];cost=Decimal(str(row[columns['Цена, ₸']]))
                if not article or not brand or not name or not isinstance(quantity,(int,float)) or int(quantity)!=quantity or not 1<=quantity<=1000000 or not cost.is_finite() or cost<0 or cost!=cost.quantize(Decimal('.01')):raise ValueError('Некорректный артикул, бренд, количество или цена в исходном заказе.')
                if (article,brand) in seen:raise ValueError('Повтор товара в исходном заказе.')
                seen.add((article,brand));items.append(dict(article=article,brand=brand,name=name,quantity=int(quantity),cost=str(cost)))
            if not 1<=len(items)<=300:raise ValueError('Нужно от 1 до 300 позиций.')
            if d.get('composition') and d['composition']!=items:raise ValueError('Состав не совпадает с исходным файлом.')
            d['composition']=items
        except Exception as exc:
            self.add_error('source',str(exc) if isinstance(exc,ValueError) else 'Файл не удалось прочитать как закупочный заказ XLSX.')
        return d


@never_cache
@accounting_access
def restore_order(request):
    from procurement.models import PurchaseOrder, PurchaseDocument, Activity
    from procurement.permissions import workspace_role
    if workspace_role(request.user) != 'admin':
        return render(request,'procurement/access_denied.html',status=403)
    form=RestoreOrderForm(request.POST or None,request.FILES or None)
    if request.method=='POST' and form.is_valid():
        try:
            with transaction.atomic():
                d=form.cleaned_data
                # The supplier lock also serializes concurrent restores of its missing order.
                type(d['supplier']).objects.select_for_update().get(pk=d['supplier'].pk)
                if PurchaseOrder.objects.filter(pk=d['number']).exists(): raise ValidationError('Номер заказа уже занят. Существующий заказ не изменён.')
                total=sum((Decimal(r['cost'])*r['quantity'] for r in d['composition']),Decimal(0))
                if total!=d['total']: raise ValidationError('Контрольная сумма не совпадает с составом.')
                if d['date']>timezone.localdate(): raise ValidationError('Дата исходного заказа не может быть в будущем.')
                file=d['source']
                if file.size>15*1024*1024: raise ValidationError('Оригинал не более 15 МБ.')
                if not file.name.lower().endswith('.xlsx'): raise ValidationError('Прикрепите исходный закупочный заказ XLSX.')
                order=PurchaseOrder.objects.create(pk=d['number'],user=request.user,supplier=d['supplier'],request_key=uuid.uuid4(),items=d['composition'],original_items=d['composition'],estimated_total=total,destination=d['warehouse'],status='confirmed',delivery_stage='waiting',comment='Восстановлено по исходному документу. '+d['reason'])
                PurchaseOrder.objects.filter(pk=order.pk).update(created_at=timezone.make_aware(__import__('datetime').datetime.combine(d['date'],__import__('datetime').time(12))))
                PurchaseDocument.objects.create(order=order,kind='waybill',name=file.name[:255],data=file.read())
                # Explicit restored PK must not leave the PostgreSQL sequence behind.
                from django.db import connection
                from django.core.management.color import no_style
                for sql in connection.ops.sequence_reset_sql(no_style(),[PurchaseOrder]):
                    with connection.cursor() as cursor: cursor.execute(sql)
                Activity.objects.create(user=request.user,action='purchase_restored',details={'purchase':order.pk,'reason':d['reason']})
            messages.success(request,'Заказ восстановлен. Фактическая приёмка оформляется отдельно; остатки пока не изменены.')
            return redirect('procurement:purchase_detail',pk=order.pk)
        except (ValidationError,IntegrityError) as exc:
            form.add_error(None,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Номер уже занят; повторное восстановление не выполнено.')
    return render(request,'inventory/form.html',{'form':form,'title':'Восстановить отсутствующий заказ по оригиналу','multipart':True})


@never_cache
@accounting_access
def search(request):
    from procurement.models import PurchaseOrder
    q=request.GET.get('q','').strip()[:250]
    items=Item.objects.none();documents=GoodsDocument.objects.none();orders=PurchaseOrder.objects.none()
    if q:
        items=Item.objects.filter(Q(article__icontains=q)|Q(name__icontains=q)|Q(code__icontains=q)|Q(aliases__code__icontains=q)).distinct()[:100]
        from procurement.staff_access import permitted_kinds, allowed, profile
        documents=GoodsDocument.objects.filter(kind__in=permitted_kinds(request.user)).filter(Q(number__icontains=q)|Q(counterparty__icontains=q)|Q(note__icontains=q)|Q(source_lines__icontains=q)).order_by('-date')[:100]
        orders=PurchaseOrder.objects.filter(user=request.user).filter(Q(supplier__name__icontains=q)|Q(title__icontains=q)|Q(waybill_number__icontains=q))
        number=q.upper().replace('ЗК-','')
        if number.isdigit():orders=PurchaseOrder.objects.filter(user=request.user).filter(Q(pk=int(number))|Q(supplier_order_number__icontains=q))
        if profile(request.user) is not None and not allowed(request.user,'purchases'): orders=PurchaseOrder.objects.none()
        orders=orders[:100]
    return render(request,'inventory/search.html',{'q':q,'items':items,'documents':documents,'orders':orders})


class ArchiveTransferForm(forms.Form):
    warehouse = forms.ChoiceField(label='Склад отправления', choices=WAREHOUSES[1:], initial='PP1')
    destination = forms.ChoiceField(label='Склад получения', choices=WAREHOUSES[1:], initial='PP2')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['warehouse'].choices = warehouse_choices()
        self.fields['destination'].choices = warehouse_choices()

    def clean(self):
        data = super().clean()
        if data.get('warehouse') == data.get('destination'):
            self.add_error('destination', 'Выберите другой склад.')
        return data

    number=forms.CharField(label='Название / номер передачи',max_length=120)
    date=forms.DateField(label='Дата документа передачи',widget=forms.DateInput(attrs={'type':'date'}))
    plan=forms.FileField(label='Накладная перемещения XLSX / DOCX', help_text='Excel: колонки «Артикул», «Количество». Word: каждая позиция отдельной строкой, например «4801012010 — 40 штук».', widget=forms.ClearableFileInput(attrs={'accept': '.xlsx,.docx'}))
    act=forms.FileField(label='Акт фактической приёмки Rapida XLSX',required=False)
    calculation=forms.FileField(label='Расчёт перемещения XLSX',required=False)
    balance=forms.FileField(label='Остатки после перемещения XLSX',required=False)
    note=forms.CharField(label='Основание и пояснение дат',widget=forms.Textarea)


@never_cache
@accounting_access
def archive_transfer(request):
    form=ArchiveTransferForm(request.POST or None,request.FILES or None)
    if request.method=='POST' and form.is_valid():
        try:
            from .archive_import import parse_archive_plan
            from .importing import parse_file
            d=form.cleaned_data;file=d['plan']
            if file.size>10*1024*1024:raise ValidationError('Накладная — не более 10 МБ.')
            lines=parse_archive_plan(file.read(), file.name)
            file.seek(0)
            act_rows=[]
            if d.get('act'):
                act_rows=parse_file(d['act'].read(),'rapida');d['act'].seek(0)
                by_article={r['article']:r for r in act_rows}
                for line in lines:
                    fact=by_article.get(line['article'])
                    if fact:line.update(accepted=fact['accepted'],barcode=fact['barcode'],act_planned=fact['planned'])
            identity=document_identity('transfer',d['number'],d['date'],ASIA_SUPPLIER,d['warehouse'],d['destination'])
            with transaction.atomic():
                doc,created=GoodsDocument.objects.get_or_create(identity=identity,defaults={'kind':'transfer','number':d['number'],'date':d['date'],'warehouse':d['warehouse'],'destination':d['destination'],'counterparty':ASIA_SUPPLIER,'note':d['note'],'evidence_only':True,'source_lines':lines,'created_by':request.user})
                if not doc.evidence_only or doc.source_lines!=lines:raise ValidationError('Документ с такими реквизитами уже есть с другим составом. Проверьте архив.')
                for key in ['plan','act','calculation','balance']:
                    if d.get(key):attach(doc,d[key],request.user)
            messages.success(request,'Историческое перемещение и оригиналы сохранены. Текущие остатки не пересчитаны повторно.')
            return redirect('inventory:goods_detail',pk=doc.pk)
        except (ValidationError,ValueError,KeyError,IndexError,OSError,IntegrityError,__import__('zipfile').BadZipFile,__import__('openpyxl').utils.exceptions.InvalidFileException) as exc:
            form.add_error(None,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Проверьте формат исходных файлов и уникальность документа.')
    return render(request,'inventory/form.html',{'form':form,'title':'Добавить историческое перемещение', 'notice':'Архивный документ сохраняет историю отправки и не изменяет остатки. Для изменения остатков оформите и проведите обычное перемещение.'})


@never_cache
@accounting_access
def edit_goods(request,pk):
    bundle=get_object_or_404(GoodsDocument,pk=pk)
    return new_document(request,bundle.kind,pk=pk)


class WarehouseForm(forms.ModelForm):
    class Meta:
        from .models import Warehouse
        model = Warehouse
        fields = ['name']

    def clean_name(self):
        import unicodedata
        name = ' '.join(unicodedata.normalize('NFKC', self.cleaned_data['name']).split())
        existing = [label for _, label in warehouse_choices()] + ['PP1', 'PP2', 'Asia Grade', 'Азия Грейт', 'Rapida', 'В пути', 'Брак']
        if any(name.casefold() == value.casefold() for value in existing):
            raise forms.ValidationError('Склад с таким названием уже существует.')
        return name


@never_cache
@accounting_access
def warehouse_new(request):
    from django.http import HttpResponseForbidden
    from procurement.staff_access import allowed
    if not allowed(request.user, 'transfers', 'add'):
        return HttpResponseForbidden()
    form = WarehouseForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        warehouse = form.save(commit=False)
        warehouse.created_by = request.user
        try:
            with transaction.atomic():
                warehouse.save()
        except IntegrityError:
            form.add_error('name', 'Склад с таким названием уже существует.')
        else:
            messages.success(request, f'Склад «{warehouse.name}» добавлен.')
            return redirect('inventory:transfers')
    return render(request, 'inventory/warehouse_form.html', {'form': form})
