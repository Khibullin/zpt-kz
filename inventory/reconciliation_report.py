"""Filters and XLSX use the same complete reconciliation selection."""
from io import BytesIO
from django.http import HttpResponse
from django.utils import timezone

STATUSES = (
    ('all', 'Все позиции'),
    ('missing_kaspi', 'Нет в файле Kaspi'),
    ('missing_rapida', 'Нет в файле Rapida'),
    ('different', 'Разное количество'),
    ('matched', 'Количество совпадает'),
    ('review', 'Требуют сопоставления'),
)
SORTS = (
    ('code', 'Код: по возрастанию'), ('-code', 'Код: по убыванию'),
    ('rapida', 'Остаток Rapida: по возрастанию'), ('-rapida', 'Остаток Rapida: по убыванию'),
    ('kaspi', 'Остаток Kaspi: по возрастанию'), ('-kaspi', 'Остаток Kaspi: по убыванию'),
    ('difference', 'Расхождение: сначала небольшие'), ('-difference', 'Расхождение: сначала большие'),
)


def row_note(row, sales_ready=None):
    """Short display note, with only exceptional evidence behind a disclosure."""
    reason=row.get('reason','')
    ambiguous=(any(',' in row.get(k,'') for k in ('rapida_code','kaspi_code')) and not row.get('group_confirmed')) or 'Неоднозначное' in reason
    difference=row.get('difference')
    deviations=[row.get(k) for k in ('delta_rapida','delta_kaspi') if row.get(k) not in (None,0)]
    status=row.get('status')
    listings=row.get('kaspi_rows',[])
    group_pending=row.get('kaspi_group_pending',False)
    allocation_only=group_pending and reason.startswith('Несколько строк / карточек') and ',' not in row.get('rapida_code','')
    if row.get('review_hold'):summary=row.get('change_kind') or row['review_hold'].split(';')[0]
    elif status=='missing_rapida':summary='Нет в Rapida'
    elif status=='missing_kaspi':summary='Нет в Kaspi'
    elif allocation_only:summary=f'{len(listings)} карточки Kaspi · проверить схему остатка'
    elif ambiguous:summary='Неоднозначное сопоставление'
    elif row.get('rapida') is None or row.get('kaspi') is None:
        missing_both=row.get('rapida') is None and row.get('kaspi') is None and ('отсутствует' in reason or 'Нет строки' in reason)
        summary='Нет в новых файлах' if missing_both else 'Нет количества'
    elif sales_ready is False:summary='Нет отчёта продаж'
    elif difference not in (None,0):summary=f'Расхождение: {abs(difference)} шт.'
    elif deviations:summary=f'Отклонение от расчёта: {max(abs(n) for n in deviations)} шт.'
    elif row.get('returns_review'):summary='Возврат без приёмки'
    elif sales_ready and row.get('sold') is None:
        summary='Нет исходного остатка' if row.get('opening') is None else 'Нет данных о количестве продаж'
    else:summary='Совпадает'
    if row.get('pending_receipt_note'):
        summary='Поставка ожидает учёта Rapida; Kaspi загружен частично'
    details=[]
    for key,label in (('handover','В передаче, шт.'),('in_transit','В доставке, шт.')):
        if row.get(key):details.append((label,row[key]))
    for key,label in (('incoming','Приходы / возвраты / перемещения +'),
                      ('outgoing','Выбытия / перемещения −'),('returns_review','Возврат денег без приёмки')):
        if row.get(key) not in (None,0):details.append((label,row[key]))
    if deviations and row.get('expected') is not None:
        details.append(('Ожидаемый остаток',row['expected']))
    if ambiguous:
        details.extend((label,row.get(key) or '—') for key,label in
            (('rapida_code','Коды Rapida'),('kaspi_code','SKU Kaspi'),
             ('rapida_name','Название Rapida'),('kaspi_name','Название Kaspi')))
        details.append(('Причина',reason))
    if len(listings)>1:
        for listing in listings:
            quantity=listing['qty'] if listing['qty'] is not None else 'не указано'
            details.append((f"SKU {listing['code']}",f"{quantity} · {listing['name']}"))
        details.append(('Сумма по карточкам',row.get('kaspi_listed_total') if row.get('kaspi_listed_total') is not None else 'Не определена'))
        details.append(('Схема остатка','Требует подтверждения' if group_pending else
                        'Распределён между SKU' if row.get('kaspi_stock_mode')=='allocated' else 'Общий запас · учитывается один раз'))
    note=row.get('movement_note','')
    routine=('Начало + проведённые приходы − проведённые выбытия − новые покупки.',
             'Нет исходного остатка Rapida.','Нет отчёта продаж на дату новых остатков.',
             'Есть возврат денег без подтверждённого физического возврата.')
    if note and note not in routine:
        details.append(('Пояснение',note))
    details.extend(row.get('financial_details',[]))
    if row.get('pending_receipt_note'):
        details.append(('Поставка',row['pending_receipt_note']))
    return summary,details


def has_status(row, status):
    return status=='all' or (row['needs_review'] if status=='review' else row['status']==status)


def selection(rows, params):
    status=params.get('status','all')
    if status not in dict(STATUSES):status='all'
    sort=params.get('sort','code')
    if sort not in dict(SORTS):sort='code'
    query=params.get('q','').strip()
    terms=query.casefold().split()
    searched=[r for r in rows if all(t in ' '.join(str(r.get(k,'')) for k in
        ('article','code','rapida_code','kaspi_code','rapida_name','kaspi_name','brand')).casefold() for t in terms)]
    counts=[{'value':k,'label':label,'count':sum(has_status(r,k) for r in searched)} for k,label in STATUSES]
    selected=[r for r in searched if has_status(r,status)]
    key=sort.lstrip('-')
    known=[r for r in selected if r.get(key) is not None]
    unknown=[r for r in selected if r.get(key) is None]
    def value(row):
        v=row[key]
        return abs(v) if key=='difference' else v.casefold() if isinstance(v,str) else v
    known.sort(key=lambda r:r['code'])
    known.sort(key=value,reverse=sort.startswith('-'))
    return known+unknown, {'status':status,'sort':sort,'q':query,'status_options':counts,'sort_options':SORTS}


def export_xlsx(rows, analysis, filters):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    book=Workbook();sheet=book.active;sheet.title='Сверка остатков'
    def append(values):
        sheet.append(values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value,str):cell.data_type='s'
    append(['Сверка остатков Rapida PP2 и Kaspi PP2'])
    append(['Сформировано',timezone.localtime().strftime('%d.%m.%Y %H:%M')])
    for kind in ('pp2','stock','sales'):
        batch=analysis['sources'].get(kind,{}).get('batch')
        if kind=='sales' and kind not in analysis['sources']:continue
        append([{'pp2':'Rapida PP2','stock':'Kaspi PP2','sales':'Продажи Kaspi'}[kind],batch.filename if batch else 'Файл не загружен',batch.as_of.isoformat() if batch else None,batch.observed_at.isoformat() if batch and batch.observed_at else 'Время не указано'])
    point=analysis.get('baseline')
    rolling=bool(analysis.get('rollforward'))
    if point:
        append(['Контрольная точка',point.pk,point.as_of.isoformat()])
        append(['Источники точки',point.rapida_batch.filename,point.kaspi_batch.filename,point.sales_batch.filename])
        append(['Обновление Kaspi подтверждено', 'Да' if point.kaspi_confirmed else 'Нет; требуется ACTIVE после обновления'])
    append(['Фильтр',dict(STATUSES)[filters['status']],'Поиск',filters['q']])
    append(['Сортировка',dict(SORTS)[filters['sort']],'Позиций',len(rows)])
    append(['Нет строки в файле — не подтверждение нулевого остатка. Предварительная связь требует проверки.'])
    for doc in analysis.get('pending_receipts', []):
        append(['Поставка ожидает учёта Rapida', doc.number, doc.date.isoformat(),
                'Kaspi загружен частично; отсутствие в файлах не является недостачей'])
        for line in doc.source_lines:
            append(['По документу поставщика', line.get('brand'), line.get('article'),
                    line.get('name'), line.get('planned'), line.get('amount')])
    if analysis['warning']:append([analysis['warning']])
    if analysis.get('sales_period_note'):append([analysis['sales_period_note']])
    headings=['Код Rapida','SKU Kaspi','Наименование Rapida','Наименование Kaspi','Бренд','Rapida, шт.','Kaspi, шт.','Разница Rapida − Kaspi','Причина','Требует сопоставления']
    if rolling:headings+=['Начальный остаток','Проведённые приходы / возвраты / перемещения +','Проведённые выбытия / перемещения −','Новые продажи','Расчётный остаток','Rapida − расчёт','Kaspi − расчёт','Возвраты денег без приёмки','Примечание к движениям']
    if rolling:
        old=point.as_of.strftime('%d.%m.%Y')
        current=analysis['rollforward']['through'].strftime('%d.%m.%Y')
        rapida_date=analysis['sources']['pp2']['batch'].as_of.strftime('%d.%m.%Y')
        kaspi_date=analysis['sources']['stock']['batch'].as_of.strftime('%d.%m.%Y')
        headings += [f'Предыдущая Rapida · {old}',f'Предыдущая Kaspi · {old}',f'Предыдущие продажи · {old}',
                     f'Новая Rapida · {rapida_date}',f'Новая Kaspi · {kaspi_date}',f'Продано · {old} — {current}','Проверка']
    headings+=['Причина проверки','Резерв','В передаче, шт.','В доставке, шт.','Документы заказов / движений','Покупки и возвраты (без складских проводок)',
               'Сумма количеств по карточкам Kaspi (справочно)','Карточки Kaspi: SKU — количество','Схема остатка Kaspi']
    append(headings)
    header=sheet.max_row
    for r in rows:
        values=[r['rapida_code'],r['kaspi_code'],r['rapida_name'],r['kaspi_name'],r['brand'],r['rapida'],r['kaspi'],r['difference'],r['reason'],'Да' if r['needs_review'] else 'Нет']
        if rolling:values+=[r.get(k) for k in ('opening','incoming','outgoing','sales_since','expected','delta_rapida','delta_kaspi','returns_review','movement_note')]
        if rolling:values += [r.get(k) for k in ('previous_rapida','previous_kaspi','previous_sold','rapida','kaspi','sold','check_label')]
        values += [r.get('review_hold',''),r.get('reserved'),r.get('handover'),r.get('in_transit'),' | '.join(r.get('evidence',[])),
                   ' | '.join(f'{label}: {value}' for label,value in r.get('financial_details',[]))]
        listings=r.get('kaspi_rows',[])
        values += [r.get('kaspi_listed_total') if len(listings)>1 else None,
                   ' | '.join(f"{s['code']} — {s['qty'] if s['qty'] is not None else 'Не указано'}" for s in listings) if len(listings)>1 else '',
                   'Требует подтверждения' if r.get('kaspi_group_pending') else
                   'Распределён между SKU' if r.get('kaspi_stock_mode')=='allocated' else
                   'Общий запас · учитывается один раз' if r.get('kaspi_stock_mode')=='shared' else '']
        append(values)
    for cell in sheet[header]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='167F89')
    sheet.freeze_panes=f'F{header+1}';sheet.auto_filter.ref=f'A{header}:{get_column_letter(len(headings))}{sheet.max_row}'
    for i,width in enumerate([24,27,45,45,24,18,18,24,55,26],1):sheet.column_dimensions[get_column_letter(i)].width=width
    output=BytesIO();book.save(output)
    response=HttpResponse(output.getvalue(),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition']='attachment; filename="stock_reconciliation_'+timezone.localdate().isoformat()+'.xlsx"'
    return response
