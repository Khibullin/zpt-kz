"""One upload desk with an owner-bound, expiring review before import."""
from datetime import timedelta
from decimal import Decimal
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum, Min, Max, Count, F, DecimalField, ExpressionWrapper
from django.http import Http404
from django.shortcuts import render,redirect,get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .permissions import accounting_access
from .models import ImportBatch,ImportPreview,PreviewFile,StockSnapshot,KaspiOperation,Item,ItemAlias,StockEntry,ReconciliationBaseline,OperationalEvidence
from .importing import parse_file,import_file
from .baselines import current_baseline, create_baseline, add_rollforward

SOURCES=[('pp1','Остатки PP1','Файл PP1 после перемещения: Артикул, PP1 после, шт.'),
         ('pp2','Остатки PP2 · Rapida','Артикул или Штрихкод Rapida, Количество. Можно добавить Название и Бренд.'),
         ('stock','Остатки товаров Kaspi','Выгрузка Kaspi: SKU, model, brand, price, PP1, PP2. Используется количество из PP2.'),
         ('sales','Финансовый отчёт Kaspi','Исходный отчёт Kaspi с датой операции, номером заказа, продажами и комиссиями.'),
         ('orders','Заказы в передаче и доставке','Исходный ActiveOrders.xlsx из кабинета Kaspi: № заказа, Артикул (SKU), Количество, Статус, Дата изменения статуса и название товара. Повторные заказы учитываются один раз. Загрузка не создаёт складских списаний.'),
         ('rapida_events','Движения и резервы Rapida','ID события, Артикул, Тип движения, Количество, Статус, Дата и время. Тип: Приход, Отгрузка, Возврат, Резерв, Снятие резерва. Для снятия резерва используйте тот же ID события. Дополнительно: Номер заказа, ID строки, Наименование. Дата и время: ДД.ММ.ГГГГ ЧЧ:ММ:СС.')]
LABELS={kind:label for kind,label,_ in SOURCES}


class UpdateForm(forms.Form):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        for kind,label,_ in SOURCES:
            self.fields[kind+'_file']=forms.FileField(label='Файл XLSX',required=False,widget=forms.ClearableFileInput(attrs={'accept':'.xlsx'}))
            self.fields[kind+'_time']=forms.DateTimeField(label='Время формирования файла',required=False,widget=forms.DateTimeInput(format='%Y-%m-%dT%H:%M',attrs={'type':'datetime-local'}))
            self.fields[kind+'_date']=forms.DateField(label='Дата данных в файле',required=False,initial=timezone.localdate,widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    def clean(self):
        data=super().clean();chosen=False
        for kind,_,_ in SOURCES:
            file=data.get(kind+'_file')
            if file:
                chosen=True
                if not data.get(kind+'_date'):self.add_error(kind+'_date','Укажите дату исходных данных.')
                observed=data.get(kind+'_time')
                if observed and data.get(kind+'_date') and observed.date()!=data[kind+'_date']:self.add_error(kind+'_time','Дата и время должны соответствовать дате данных.')
                if file.size>10*1024*1024:self.add_error(kind+'_file','Максимальный размер файла — 10 МБ.')
        if not chosen:raise ValidationError('Выберите хотя бы один файл.')
        return data


class BaselineForm(forms.Form):
    as_of=forms.DateField(label='Дата точки',initial=timezone.localdate,widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    rapida=forms.ModelChoiceField(label='Rapida',queryset=ImportBatch.objects.none())
    kaspi=forms.ModelChoiceField(label='ACTIVE Kaspi',queryset=ImportBatch.objects.none())
    sales=forms.ModelChoiceField(label='Отчёт продаж',queryset=ImportBatch.objects.none())
    kaspi_confirmed=forms.BooleanField(label='Этот ACTIVE скачан из Kaspi после обновления остатков',required=False)
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        for field,kind in [('rapida','pp2'),('kaspi','stock'),('sales','sales')]:
            qs=ImportBatch.objects.filter(kind=kind).defer('original_data').order_by('-as_of','-pk')
            self.fields[field].queryset=qs
            self.fields[field].initial=qs.values_list('pk',flat=True).first()


def review_metrics(kind, rows):
    if kind in ('orders','rapida_events'):
        return {'assortment':len({r['sku'] for r in rows}),'quantity':None,'orders':len({r['order_id'] for r in rows if r['order_id']})}
    if kind == 'sales':
        dates=[r['occurred_on'] for r in rows if r.get('occurred_on')]
        revenue=[r['revenue'] for r in rows if r.get('revenue') is not None]
        return {'assortment':len({r['product'] for r in rows if r.get('product')}),
                'quantity':None,'total_amount':sum(revenue,Decimal('0')) if revenue else None,
                'period_start':min(dates) if dates else None,
                'period_end':max(dates) if dates else None,
                'orders':len({r['order_id'] for r in rows if r.get('order_id')})}
    quantities=[r['quantity'] for r in rows if r.get('quantity') is not None]
    complete_qty=len(quantities)==len(rows)
    valued=[Decimal(str(r['price']))*r['quantity'] for r in rows
            if r.get('price') is not None and r.get('quantity') is not None]
    return {'assortment':len({r['sku'] for r in rows}),
            'quantity':sum(quantities) if complete_qty else None,
            'total_amount':sum(valued,Decimal('0')) if len(valued)==len(rows) else None}


def batch_metrics(kind,batch):
    if not batch:return {}
    if kind in ('orders','rapida_events'):
        rows=list(OperationalEvidence.objects.filter(batch=batch).values('sku','kind','quantity'))
        return {'assortment':len({r['sku'] for r in rows}),
                'handover':sum(r['quantity'] for r in rows if r['kind']=='reserve'),
                'in_transit':sum(r['quantity'] for r in rows if r['kind']=='shipment')}
    if kind=='sales':
        qs=KaspiOperation.objects.filter(batch=batch)
        a=qs.aggregate(total_amount=Sum('revenue'),period_start=Min('occurred_on'),period_end=Max('occurred_on'))
        # Metadata describes the full uploaded report, not just newly inserted
        # operations after overlapping reports have been de-duplicated.
        a['period_start']=batch.period_start or a['period_start']
        a['period_end']=batch.period_end or a['period_end']
        return {**a,'assortment':qs.exclude(product='').values('product').distinct().count(),
                'quantity':None,'orders':qs.values('order_id').distinct().count()}
    qs=StockSnapshot.objects.filter(batch=batch)
    amount=ExpressionWrapper(F('quantity')*F('price'),output_field=DecimalField())
    stats=qs.aggregate(assortment=Count('sku',distinct=True),total_quantity=Sum('quantity'),
                       rows=Count('pk'),known_quantity=Count('quantity'),
                       known_amount=Count(amount),total_amount=Sum(amount))
    stats['quantity']=stats.pop('total_quantity') if stats['known_quantity']==stats['rows'] else None
    if stats['known_amount']!=stats['rows']:stats['total_amount']=None
    return stats


def file_review(kind,raw):
    rows=parse_file(raw,kind)
    out={'kind':kind,'label':LABELS[kind],'count':len(rows),'rows':rows[:8], 'metrics':review_metrics(kind,rows)}
    if kind in ('orders','rapida_events'):
        out.update(new=len(rows),unchanged=0,changed=0,removed=0,conflicts=[])
        return out
    if kind=='sales':
        known=set(KaspiOperation.objects.filter(fingerprint__in=[r['fingerprint'] for r in rows]).values_list('fingerprint',flat=True))
        out.update(new=sum(r['fingerprint'] not in known for r in rows),unchanged=sum(r['fingerprint'] in known for r in rows),changed=0,removed=0,conflicts=[])
        return out
    latest=ImportBatch.objects.defer('original_data').filter(kind=kind).order_by('-as_of','-pk').first()
    old={s.sku:s for s in StockSnapshot.objects.filter(batch=latest)} if latest else {}
    out.update(new=sum(r['sku'] not in old for r in rows),unchanged=0,changed=0,removed=len(set(old)-{r['sku'] for r in rows}),conflicts=[])
    for r in rows:
        prior=old.get(r['sku'])
        if prior:
            same=(prior.quantity,prior.name,prior.brand,prior.price)==(r['quantity'],r['name'],r['brand'],r['price'])
            out['unchanged' if same else 'changed']+=1
    if kind in ['pp1','pp2']:
        warehouse='PP1' if kind=='pp1' else 'PP2'
        aliases={a.code:a for a in ItemAlias.objects.filter(source='pp1' if kind=='pp1' else 'rapida')}
        articles={}
        for item in Item.objects.all():articles.setdefault(item.article,[]).append(item.pk)
        balances={r['document__item_id']:r['total'] for r in StockEntry.objects.filter(warehouse=warehouse).values('document__item_id').annotate(total=Sum('quantity'))}
        conflicts=[];unmapped=0
        for r in rows:
            alias=aliases.get(r['sku']);ids=[alias.item_id] if alias else articles.get(r['sku'],[])
            if len(ids)!=1:unmapped+=1;continue
            qty=r['quantity']*(alias.multiplier if alias else 1) if r['quantity'] is not None else None
            if ids[0] in balances and qty!=balances[ids[0]]:conflicts.append({'sku':r['sku'],'file':qty,'ledger':balances[ids[0]]})
        out.update(conflicts=conflicts[:20],conflict_count=len(conflicts),unmapped=unmapped)
    return out


def parse_error(exc):
    return isinstance(exc,(ValueError,ArithmeticError,KeyError,IndexError)) or exc.__class__.__module__.startswith(('zipfile','openpyxl','xml'))


@never_cache
@accounting_access
@require_http_methods(['GET','POST'])
def updates(request):
    from procurement.staff_access import allowed
    can_sales=allowed(request.user,'money')
    can_set_baseline=can_sales and allowed(request.user,'reconciliation','change')
    can_apply_stock=allowed(request.user,'reconciliation','change') and allowed(request.user,'stock','change')
    from .rapida_excel import download, latest, verify
    if request.method == 'GET' and request.GET.get('export') == 'pp2':
        batch = latest('pp2')
        if not batch or str(batch.pk) != request.GET.get('batch'):
            raise Http404('Обновите страницу сверки и скачайте текущий файл PP2.')
        return download(batch)
    baseline_post=request.method=='POST' and request.POST.get('action')=='baseline'
    stock_action=request.POST.get('action') if request.method=='POST' else ''
    stock_review=None
    form=UpdateForm(None if baseline_post or stock_action in ('stock_review','stock_confirm') else request.POST or None,None if stock_action in ('stock_review','stock_confirm') else request.FILES or None)
    baseline_form=BaselineForm(request.POST if baseline_post else None) if can_sales else None
    if stock_action in ('stock_review','stock_confirm'):
        if not can_apply_stock or (request.POST.get('sales') and not can_sales):
            from django.http import HttpResponseForbidden
            return HttpResponseForbidden('Нет права подтверждать изменения складских остатков.')
        from .stock_confirmation import source_batches, stock_plan, review_token, confirm_stock
        try:
            if stock_action=='stock_review':
                source = ''
                if request.POST.get('pp2_mode') == 'excel':
                    r, k = latest('pp2'), latest('stock')
                    if not r or not k:
                        raise ValueError('Нужны файлы Rapida и Kaspi PP2 на одну дату.')
                    s = latest('sales') if can_sales else None
                    rapida, kaspi, sales = source_batches(r.pk, k.pk, s.pk if s and s.as_of == r.as_of else None)
                    source = verify(request.FILES.get('pp2_excel'), rapida)
                else:
                    rapida,kaspi,sales=source_batches(request.POST.get('rapida'),request.POST.get('kaspi'),request.POST.get('sales'))
                    if request.POST.get('pp2_mode') == 'direct':
                        source = 'Rapida'
                stock_review=stock_plan(rapida,kaspi,sales,source=source)
                stock_review['token']=review_token(stock_review,request.user)
            else:
                with transaction.atomic():
                    plan,changed=confirm_stock(request.POST.get('stock_token',''),request.user)
                    if plan['sales'] and not plan['skipped'] and not plan['source']:
                        rapida,kaspi,sales=source_batches(plan['rapida'],plan['kaspi'],plan['sales'])
                        create_baseline(rapida.as_of,rapida,kaspi,sales,request.user)
                messages.success(request,f'Сверка подтверждена. Остатки PP2 обновлены: {changed} товаров. '
                    f'Без изменения: {plan["eligible"]-changed}. Осталось на проверке: {plan["skipped"]}. '
                    'Продажи повторно не списывались. Результат доступен в «Товары и остатки».')
                if plan['source']:
                    return redirect(reverse('inventory:items') + '?warehouse=PP2&rapida=' + str(plan['rapida']))
                return redirect('inventory:items')
        except (ValueError,ValidationError) as exc:
            messages.error(request,' '.join(exc.messages) if isinstance(exc,ValidationError) else str(exc))
    if baseline_post:
        if not can_set_baseline:
            from django.http import HttpResponseForbidden
            return HttpResponseForbidden('Нет права фиксировать контрольную точку.')
        if baseline_form.is_valid():
            try:
                point=create_baseline(user=request.user,**baseline_form.cleaned_data)
            except ValueError as exc:baseline_form.add_error(None,str(exc))
            else:
                messages.success(request,f'Контрольная точка №{point.pk} на {point.as_of:%d.%m.%Y} сохранена. Складские остатки не изменены.')
                return redirect(reverse('inventory:updates')+'?analyze=1')
    preview=None;reviews=[];expired=False
    token=request.POST.get('preview_id') or request.GET.get('preview')
    if token:
        try:preview=get_object_or_404(ImportPreview,user=request.user,pk=token)
        except (ValueError,ValidationError):raise Http404
        expired=preview.created_at<timezone.now()-timedelta(hours=1) and not preview.committed_at
    if request.method=='POST' and request.POST.get('action')=='confirm' and preview and not expired:
        with transaction.atomic():
            preview=ImportPreview.objects.select_for_update().get(pk=preview.pk,user=request.user)
            if not preview.committed_at:
                files=list(preview.files.all())
                # Validate the entire selection again before any imports are committed.
                for f in files:parse_file(bytes(f.data),f.kind)
                for f in files:
                    batch,count=import_file(bytes(f.data),f.kind,f.filename,f.as_of,request.user,observed_at=f.observed_at)
                    f.result=f'Загрузка №{batch.pk}: новых строк {count}.' if count else f'Файл уже загружен. Новых строк нет (загрузка №{batch.pk}).'
                    f.data=b'';f.save(update_fields=['result','data'])
                preview.committed_at=timezone.now();preview.save(update_fields=['committed_at'])
                messages.success(request,'Выбранные файлы загружены. Складские движения и банковские выплаты автоматически не создавались.')
            else:messages.info(request,'Эта загрузка уже сохранена. Повторных строк не добавлено.')
        return redirect(reverse('inventory:updates')+'?preview='+str(preview.pk))
    # One click: validate all chosen files before committing any source.
    if request.method=='POST' and request.POST.get('action')=='quick' and form.is_valid():
        selected=[]
        for kind,_,_ in SOURCES:
            uploaded=form.cleaned_data.get(kind+'_file')
            if uploaded is None:continue
            raw=uploaded.read()
            try:
                parse_file(raw,kind)
            except Exception as exc:
                if not parse_error(exc):raise
                form.add_error(kind+'_file',f'Файл не принят: {exc}')
                continue
            selected.append((kind,uploaded.name,form.cleaned_data[kind+'_date'],raw))
        if not form.errors and selected:
            with transaction.atomic():
                totals=[]
                for kind,name,as_of,raw in selected:
                    batch,count=import_file(raw,kind,name,as_of,request.user,observed_at=form.cleaned_data.get(kind+'_time'))
                    result=f'сохранено {count} строк' if count else 'уже загружен, без дублей'
                    totals.append(f'{LABELS[kind]} — {batch.filename} (№{batch.pk}): {result}')
            messages.success(request,'Проверено и сохранено. '+', '.join(totals)+'. Повторные файлы не дублируются.')
            return redirect('inventory:updates')
    if request.method=='POST' and request.POST.get('action')=='preview' and form.is_valid():
        selected=[]
        for kind,_,_ in SOURCES:
            uploaded=form.cleaned_data.get(kind+'_file')
            if not uploaded:continue
            raw=uploaded.read()
            try:review=file_review(kind,raw)
            except Exception as exc:
                if not parse_error(exc):raise
                form.add_error(kind+'_file',f'Файл не принят: {exc}');continue
            selected.append((kind,uploaded.name,form.cleaned_data[kind+'_date'],raw))
        if not form.errors:
            with transaction.atomic():
                ImportPreview.objects.filter(created_at__lt=timezone.now()-timedelta(days=1)).delete()
                preview=ImportPreview.objects.create(user=request.user)
                for kind,name,as_of,raw in selected:PreviewFile.objects.create(preview=preview,kind=kind,filename=name[:255],as_of=as_of,data=raw,observed_at=form.cleaned_data.get(kind+'_time'))
            return redirect(reverse('inventory:updates')+'?preview='+str(preview.pk))
    if preview and not expired:
        for f in preview.files.all():
            review={'kind':f.kind,'label':LABELS[f.kind]} if preview.committed_at else file_review(f.kind,bytes(f.data))
            review.update(filename=f.filename,as_of=f.as_of,result=f.result)
            latest=ImportBatch.objects.defer('original_data').filter(kind=f.kind).order_by('-as_of','-pk').first()
            review['older']=bool(latest and latest.as_of>f.as_of)
            if preview.committed_at:review['metrics']=batch_metrics(f.kind,ImportBatch.objects.defer('original_data').filter(kind=f.kind,digest=__import__('hashlib').sha256(bytes(f.data)).hexdigest()).first()) if f.data else batch_metrics(f.kind,latest)
            reviews.append(review)
    sales_mode=can_sales
    blocks=[]
    for kind,label,hint in SOURCES:
        if kind not in ('pp2','stock','sales','orders') or (kind in ('sales','orders') and not sales_mode):continue
        latest=ImportBatch.objects.defer('original_data').filter(kind=kind).order_by('-as_of','-pk').first()
        count=(KaspiOperation.objects.filter(batch=latest).count() if kind=='sales' else OperationalEvidence.objects.filter(batch=latest).count() if kind in ('orders','rapida_events') else StockSnapshot.objects.filter(batch=latest).count()) if latest else 0
        if latest and latest.source_rows is not None:count=latest.source_rows
        blocks.append({'kind':kind,'label':label,'hint':hint,'file':form[kind+'_file'],'date':form[kind+'_date'],'time':form[kind+'_time'],'latest':latest,'count':count,'focus':request.GET.get('section')==kind,'metrics':batch_metrics(kind,latest)})
    from .check_workspace import analyze
    from django.core.paginator import Paginator
    chosen=request.GET.getlist('source')
    if not chosen:chosen=['pp2','stock']+(['sales'] if can_sales else [])
    if not can_sales:chosen=[k for k in chosen if k!='sales']
    # The section's plain navigation URL must show saved-source results too.
    analysis=analyze(chosen)
    baseline=current_baseline() if can_sales else None
    if analysis and baseline:add_rollforward(analysis,baseline)
    from .pending_receipts import pending_documents, add_pending_notes
    pending = list(pending_documents(request.user))
    add_pending_notes(analysis, pending)
    if analysis:analysis['pending_receipts']=pending
    if analysis:
        from .reconciliation_report import row_note
        for row in analysis['comparisons']:
            for key in ('previous_rapida','previous_kaspi','previous_sold','sold','expected'):
                row.setdefault(key,None)
            row.setdefault('check_label','Требует проверки')
            row['note_summary'],row['note_details']=row_note(row,analysis.get('rollforward',{}).get('sales_ready'))
        rapida=analysis['sources'].get('pp2',{}).get('batch')
        kaspi=analysis['sources'].get('stock',{}).get('batch')
        sales=analysis['sources'].get('sales',{}).get('batch')
        analysis['comparison_dates']={'rapida':rapida.as_of if rapida else None,'kaspi':kaspi.as_of if kaspi else None}
        analysis['can_fix']=bool(can_set_baseline and rapida and kaspi and sales and
            rapida.as_of==kaspi.as_of==sales.as_of and analysis.get('rollforward',{}).get('sales_ready'))
    from .reconciliation_report import selection, export_xlsx
    selected,filters=selection(analysis['comparisons'] if analysis else [],request.GET)
    if request.GET.get('export')=='xlsx':return export_xlsx(selected,analysis,filters)
    result_page=Paginator(selected,60).get_page(request.GET.get('page')) if analysis else None
    params=request.GET.copy()
    for key in ('page','export'):params.pop(key,None)
    params['analyze']='1'
    params['q']=filters['q'];params['sort']=filters['sort'];params['status']=filters['status']
    for option in filters['status_options']:
        link=params.copy();link['status']=option['value']
        option['url']='?'+link.urlencode()+'#stock-results'
    reset=params.copy()
    for key in ('q','sort','status'):reset.pop(key,None)
    filters.update(querystring=params.urlencode(),reset_url='?'+reset.urlencode()+'#stock-results',count=len(selected))
    # Visible, paginated import history. Never fetch archived XLSX bytes here.
    history_kinds=[b['kind'] for b in blocks]
    history=ImportBatch.objects.filter(kind__in=history_kinds).values(
        'pk','kind','filename','as_of','observed_at','created_at','source_rows','period_start','period_end').order_by('-created_at','-pk')
    history_page=Paginator(history,5).get_page(request.GET.get('history_page'))
    history_ids=[b['pk'] for b in history_page]
    stock_counts=dict(StockSnapshot.objects.filter(batch_id__in=history_ids).values_list(
        'batch_id').annotate(total=Count('pk')))
    sales_counts=dict(KaspiOperation.objects.filter(batch_id__in=history_ids).values_list(
        'batch_id').annotate(total=Count('pk'))) if sales_mode else {}
    current_ids={b['latest'].pk for b in blocks if b['latest']}
    for b in history_page:
        b['label']=LABELS[b['kind']]
        b['rows']=b['source_rows'] if b['source_rows'] is not None else (sales_counts if b['kind']=='sales' else stock_counts).get(b['pk'],0)
        b['current']=b['pk'] in current_ids
    history_params=request.GET.copy()
    for key in ('history_page','export'):history_params.pop(key,None)
    from .kaspi_links import review_groups
    return render(request,'inventory/updates.html',{'pending_receipts':pending,'kaspi_groups':review_groups(),'form':form,'blocks':blocks,'preview':preview,
        'reviews':reviews,'expired':expired,'analysis':analysis,'result_page':result_page,
        'selected_sources':chosen,'sales_mode':sales_mode,'result_filters':filters,
        'history_page':history_page,'history_querystring':history_params.urlencode(),
        'checkpoint_history':ReconciliationBaseline.objects.values('pk','as_of','created_at').order_by('-as_of','-pk')[:5] if can_sales else [],
        'baseline':baseline,'baseline_form':baseline_form,'can_set_baseline':can_set_baseline,
        'stock_review':stock_review,'can_apply_stock':can_apply_stock})


@never_cache
@accounting_access
@require_http_methods(['POST'])
def delete_original(request, pk):
    """Delete only stored XLSX bytes; preserve imported rows, snapshots and audit metadata."""
    batch=get_object_or_404(ImportBatch,pk=pk)
    if request.POST.get('confirm') != 'delete_original':
        messages.error(request,'Удаление оригинала не подтверждено.')
        return redirect('inventory:updates')
    if batch.original_data:
        batch.original_data=None
        batch.save(update_fields=['original_data'])
        messages.success(request,f'Оригинал файла «{batch.filename}» удалён. Остатки, операции и история загрузки сохранены.')
    else:
        messages.info(request,'Оригинал уже удалён или не сохранялся.')
    return redirect('inventory:updates')
