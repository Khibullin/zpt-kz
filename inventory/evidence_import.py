"""Explicit order quantities and warehouse events, imported without postings."""
from datetime import datetime
from decimal import Decimal
from django.utils import timezone

ALIASES = {'Номер заказа':'order_id','№ заказа':'order_id','Номер заказа Kaspi':'order_id','Order ID':'order_id',
    'SKU':'sku','Артикул':'sku','Продукт':'sku','Наименование':'name','Название':'name',
    'Количество':'quantity','Кол-во':'quantity','Статус':'status',
    'Дата и время':'occurred_at','Дата события':'occurred_at',
    'ID события':'external_id','ID строки':'line_id','Тип движения':'kind'}
ALIASES.update({'Дата изменения статуса':'occurred_at','Название в системе продавца':'name',
                'Название товара в Kaspi Магазине':'name'})
SHIPPED = {'передан курьеру','переданы на доставку','shipped','completed','delivered','fulfilled',
           'выдан','выдан заказ','доставлен','завершён','завершен'}
RESERVED = {'ожидает передачи курьеру','reserved','new','accepted','processing',
            'новый','принят','в обработке','резерв'}
KINDS = {'Отгрузка':'shipment','Приход':'receipt','Возврат':'return','Резерв':'reserve',
         'Снятие резерва':'release','shipment':'shipment','receipt':'receipt','return':'return',
         'reserve':'reserve','release':'release'}


def parse_evidence(rows, kind):
    required={'order_id','sku','quantity','status','occurred_at'} if kind=='orders' else {
        'external_id','sku','kind','quantity','status','occurred_at'}
    header=next((n for n,r in enumerate(rows) if required <= {ALIASES.get(str(v).strip()) for v in r}),None)
    if header is None:
        raise ValueError('Не найдены обязательные колонки: '+('Номер заказа, SKU, Количество, Статус, Дата и время' if kind=='orders' else 'ID события, Артикул, Тип движения, Количество, Статус, Дата и время'))
    columns={ALIASES[str(v).strip()]:n for n,v in enumerate(rows[header]) if str(v).strip() in ALIASES}
    native=kind=='orders' and 'Дата изменения статуса' in rows[header]
    result=[];seen=set()
    for row in rows[header+1:]:
        if not any(v is not None for v in row):continue
        values={key:(row[n] if n<len(row) else None) for key,n in columns.items()}
        for key in required:
            if values.get(key) in (None,''):raise ValueError(f'Не заполнено поле {key}')
        q=Decimal(str(values['quantity']))
        if not q.is_finite() or q<=0 or q!=q.to_integral_value():raise ValueError('Количество должно быть целым и больше нуля')
        when=values['occurred_at']
        if not isinstance(when,datetime):
            try:when=datetime.fromisoformat(str(when))
            except ValueError:
                try:when=datetime.strptime(str(when),'%d.%m.%Y %H:%M:%S')
                except ValueError:
                    if native:when=datetime.strptime(str(when),'%d.%m.%Y')
                    else:raise ValueError('Укажите дату и время события: ДД.ММ.ГГГГ ЧЧ:ММ:СС')
        if timezone.is_naive(when):when=timezone.make_aware(when)
        status=str(values['status']).strip()
        event_kind=KINDS.get(str(values.get('kind','')).strip()) if kind=='rapida_events' else 'order'
        if not event_kind:raise ValueError('Неизвестный тип движения Rapida')
        if kind=='orders' and status.casefold() in RESERVED:event_kind='reserve'
        if kind=='orders' and status.casefold() in SHIPPED:event_kind='shipment'
        data={k:str(values.get(k) or '').strip() for k in ('order_id','sku','name','external_id','line_id')}
        if kind=='orders':data['external_id']=data['order_id']
        identity=(data['external_id'],data['line_id'],data['sku'])
        if identity in seen:raise ValueError('Повтор строки события: укажите уникальный ID строки для каждой позиции')
        seen.add(identity)
        result.append(dict(**data,quantity=int(q),status=status,kind=event_kind,occurred_at=when))
    return result
