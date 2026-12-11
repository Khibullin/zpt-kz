"""Owner-approved document metadata and supplier evidence; never repost stock.

The 141546 and 129447.02 purchases are preserved. Final invoices are referenced
only as evidence from the attached statement, not fabricated invoice originals.
"""
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from django.db import migrations


def apply_statement(apps, schema_editor):
    Order = apps.get_model('procurement', 'PurchaseOrder')
    Goods = apps.get_model('inventory', 'GoodsDocument')
    Stock = apps.get_model('inventory', 'StockDocument')
    Statement = apps.get_model('inventory', 'SupplierStatement')
    Line = apps.get_model('inventory', 'SupplierStatementLine')
    Activity = apps.get_model('procurement', 'Activity')
    alias = schema_editor.connection.alias
    first = Order.objects.using(alias).filter(pk=2, supplier__name__iexact='Omega', user_id=104).first()
    if first is None:
        return  # Production-specific evidence, never seed a new installation.
    second = Order.objects.using(alias).get(pk=4, supplier_id=first.supplier_id, supplier_order_number='00ТК-031583')
    receipts = [Goods.objects.using(alias).get(pk=pk, kind='receipt', counterparty__iexact='Omega', number=number)
                for pk, number in [(1, '00ТК-029813'), (3, '00ТК-031583'), (4, '3/251126')]]
    for order, expected in [(first, '141546.00'), (second, '129447.02')]:
        total = sum((Decimal(str(row['cost'])) * row['quantity'] for row in order.items), Decimal(0))
        if total != Decimal(expected):
            raise RuntimeError('Omega order changed; inspect before applying statement metadata')
    for receipt, expected in zip(receipts, ['141546.00', '129447.02', '169751.04']):
        rows = Stock.objects.using(alias).filter(bundle_id=receipt.pk, kind='receipt', status='posted')
        if any(row.unit_cost is None for row in rows) or sum((row.quantity*row.unit_cost for row in rows), Decimal(0)) != Decimal(expected):
            raise RuntimeError('Omega receipt changed; no stock correction is authorized')
    raw = (Path(__file__).resolve().parent.parent / 'data' / 'omega_statement_TK1497_20261211.xls').read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != 'a4d5f26d6a6779ce6d59e50426756a9196bff2d96d7c22a95e1423e9b618cc97':
        raise RuntimeError('Statement original checksum differs from approved evidence')
    if Statement.objects.using(alias).filter(digest=digest).exists():
        return
    buyer = 'Хайбуллин Ринат'
    for order, name, number, ordered_on in [(first, 'ИП «КВАНТ»', '00ТК-029813', date(2026,11,4)),
                                            (second, buyer, '00ТК-031583', date(2026,11,23))]:
        Order.objects.using(alias).filter(pk=order.pk).update(buyer=name, supplier_order_number=number, supplier_order_date=ordered_on, version=order.version+1)
        Activity.objects.using(alias).create(user_id=first.user_id, action='purchase_evidence_updated', details={
            'purchase':order.pk, 'reason':'Уточнены покупатель и реквизиты заказа по оригиналам; состав, цены и движения сохранены.',
            'before':{'buyer':order.buyer,'supplier_order_number':order.supplier_order_number,'supplier_order_date':str(order.supplier_order_date) if order.supplier_order_date else None},
            'buyer':name,'supplier_order_date':ordered_on.isoformat()})
    for receipt, name, number in zip(receipts, ['ИП «КВАНТ»', buyer, buyer], ['00ТК-029813','00ТК-031583','00ТК-032352']):
        Goods.objects.using(alias).filter(pk=receipt.pk).update(buyer=name,source_kind='order',source_number=number,
            note=receipt.note+'\n11.12.2026: основание — заказ поставщика, не оригинал накладной. Покупатель: '+name+'. Реквизиты уточнены без изменения приёмки, состава и стоимости.')
    statement, created = Statement.objects.using(alias).get_or_create(digest=digest, defaults={
        'supplier_id':first.supplier_id,'buyer':buyer,'number':'ТК-1497',
        'period_start':date(2026,1,1),'as_of':date(2026,12,11),'opening_advance':0,'closing_advance':Decimal('205486.00'),
        'filename':'Акт_сверки_ТК-1497_11.12.2026.xls','data':raw,'created_by_id':first.user_id})
    entries = [('payment',date(2026,11,23),'26642','500000.00',None,None),
               ('invoice',date(2026,11,24),'31981','124763.00',second.pk,receipts[1].pk),
               ('invoice',date(2026,11,26),'32224','169751.00',None,receipts[2].pk)]
    for kind, when, reference, amount, order_id, document_id in entries:
        line, added = Line.objects.using(alias).get_or_create(statement_id=statement.pk,kind=kind,reference=reference,
            defaults={'date':when,'amount':Decimal(amount),'purchase_order_id':order_id,'goods_document_id':document_id})
        if (line.date,line.amount,line.purchase_order_id,line.goods_document_id) != (when,Decimal(amount),order_id,document_id):
            raise RuntimeError('Statement evidence conflicts with an existing line')
    if created:
        Activity.objects.using(alias).create(user_id=first.user_id,action='supplier_statement_recorded',details={
            'statement':statement.pk,'number':statement.number,'buyer':buyer,'payment':'500000.00','advance':'205486.00',
            'reason':'По акту сверки. Банковский счёт неизвестен; списание из кассы/банка и повторные складские движения не создавались.'})


class Migration(migrations.Migration):
    dependencies = [('inventory','0027_goodsdocument_buyer_goodsdocument_source_kind_and_more')]
    operations = [migrations.RunPython(apply_statement, migrations.RunPython.noop)]
