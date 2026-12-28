"""Owner-approved Omega records, with Rapida acceptance explicitly pending.

No stock, cash, catalogue, listings, or old invoice costs are changed.
"""
import csv
import io
import json
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from django.db import migrations


SOURCE_URL = 'https://omega-auto-parts.kz/shop/balans'
SOURCE_HASHES = {
    'Omega_invoice_33979_20261212.csv': 'ecb57e92e812cbfc63d5603768b66e5e19451c026abaed1227de411ab45f9fc2',
    'Omega_invoices_20261228.csv': '800330aca560416ab1f6bbb6c9d93f633d9b9002435864c34c47ec07894acd1a',
    'Omega_payments_20261228.csv': '5f5b0ab058843b903bb66f3e7ce0aaf1987e62fca02a39d3bb593034353998fb',
}
NOTE = ('28.12.2026, указание владельца: Рапида ещё не оприходовала поставку; '
        'в Kaspi загружены не все товары. Статус каждой позиции в Kaspi не подтверждён. '
        'Отсутствие в файлах не является недостачей. Складских движений не создано. '
        'Накладная Омеги 00ТК-033979 от 12.12.2026; заказ 00ТК-034126 от 11.12.2026. '
        'Количество, цена и сумма строки сохранены по поставщику; штуки/пары/комплекты '
        'уточняются при приёмке. Источник: ' + SOURCE_URL)


def source_files():
    root = Path(__file__).resolve().parent.parent / 'data' / 'omega_20261228'
    sources = {}
    for name, digest in SOURCE_HASHES.items():
        raw = (root / name).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise RuntimeError('Omega source checksum mismatch: ' + name)
        sources[name] = raw
    return sources


def table(raw):
    return list(csv.reader(io.StringIO(raw.decode('utf-8-sig')), delimiter=';'))


def amount(value):
    return Decimal(value.replace(',', '.'))


def apply_delivery(apps, schema_editor):
    alias = schema_editor.connection.alias
    Order = apps.get_model('procurement', 'PurchaseOrder')
    Goods = apps.get_model('inventory', 'GoodsDocument')
    Attachment = apps.get_model('inventory', 'DocumentAttachment')
    Statement = apps.get_model('inventory', 'SupplierStatement')
    Line = apps.get_model('inventory', 'SupplierStatementLine')
    Activity = apps.get_model('procurement', 'Activity')
    first = Order.objects.using(alias).filter(pk=2, supplier__name__iexact='Omega', user_id=104).first()
    if first is None:
        return  # Production-specific documents; never seed unrelated installations.
    previous = Statement.objects.using(alias).get(supplier_id=first.supplier_id,
        buyer='Хайбуллин Ринат', number='ТК-1497', as_of=date(2026, 12, 11))
    if previous.closing_advance != Decimal('205486.00'):
        raise RuntimeError('Previous Omega statement changed; inspect before updating')
    sources = source_files()
    invoice_name = 'Omega_invoice_33979_20261212.csv'
    raw = sources[invoice_name]
    source_rows = table(raw)
    lines = []
    for row in source_rows:
        if len(row) == 9 and row[0].isdigit():
            lines.append(dict(brand=row[1], article=row[2], name=row[3], planned=int(row[4]),
                accepted=None, unit='ед. по документу', price=row[5],
                discounted_price=str(amount(row[6])), discount_percent=row[7], amount=str(amount(row[8]))))
    if len(lines) != 10 or sum(r['planned'] for r in lines) != 15 or sum((Decimal(r['amount']) for r in lines), Decimal(0)) != Decimal('93634.00'):
        raise RuntimeError('Omega invoice composition differs from approved source')
    existing = Goods.objects.using(alias).filter(kind='receipt', number__in=['00ТК-033979', '33979']).first()
    if existing and (not existing.evidence_only or existing.source_lines != lines or existing.created_by_id != first.user_id):
        raise RuntimeError('Omega invoice already exists with conflicting acceptance or composition')
    goods, created = Goods.objects.using(alias).get_or_create(kind='receipt', number='00ТК-033979',
        date=date(2026, 12, 12), counterparty=first.supplier.name, warehouse='PP2', defaults={
            'buyer':'Хайбуллин Ринат','source_kind':'waybill','source_number':'00ТК-033979',
            'accepted_on':None,'evidence_only':True,'source_lines':lines,'note':NOTE,'created_by_id':first.user_id})
    if goods.source_lines != lines or not goods.evidence_only or goods.accepted_on is not None:
        raise RuntimeError('Omega invoice conflicts with existing warehouse evidence')
    Attachment.objects.using(alias).get_or_create(document_id=goods.pk, digest=sha256(raw).hexdigest(),
        defaults={'name':invoice_name,'data':raw,'created_by_id':first.user_id})
    payments = [r for r in table(sources['Omega_payments_20261228.csv']) if len(r) == 6 and r[0] in ('Эквайринг', 'Оплата нал')]
    invoices = [r for r in table(sources['Omega_invoices_20261228.csv']) if len(r) == 6 and r[0] == 'Реализация']
    if len(payments) != 2 or len(invoices) != 4 or sum((amount(r[5]) for r in payments), Decimal(0)) != 642000 or sum((amount(r[5]) for r in invoices), Decimal(0)) != 529694:
        raise RuntimeError('Omega settlement source differs from verified documents')
    linked = {'00ТК-029811':1, '00ТК-031981':3, '00ТК-032224':4, '00ТК-033979':goods.pk}
    for source_buyer, buyer, closing in [('Хайбуллин Ринат', 'Хайбуллин Ринат', '111852.00'),
                                        ('КВАНТ ИП', 'ИП «КВАНТ»', '454.00')]:
        entries = [('payment', r) for r in payments if r[3] == source_buyer] + [('invoice', r) for r in invoices if r[3] == source_buyer]
        calculated = sum((amount(r[5]) if kind == 'payment' else -amount(r[5]) for kind, r in entries), Decimal(0))
        if calculated != Decimal(closing):
            raise RuntimeError('Omega balance arithmetic differs from supplier cabinet')
        snapshot = {'source':SOURCE_URL, 'as_of':'2026-12-28', 'buyer':buyer,
            'closing_advance':closing, 'warehouse_acceptance':'Рапида ещё не оприходовала поставку от 12.12.2026',
            'kaspi_listing':'Загружены не все товары; по каждой позиции статус не подтверждён',
            'original_exports':{name:data.decode('utf-8-sig') for name,data in sources.items()}}
        data = json.dumps(snapshot, ensure_ascii=False, indent=2).encode('utf-8')
        digest = sha256(data).hexdigest()
        statement, added = Statement.objects.using(alias).get_or_create(digest=digest, defaults={
            'supplier_id':first.supplier_id,'buyer':buyer,'number':'OMEGA-WEB-20261228',
            'period_start':date(2026,1,1),'as_of':date(2026,12,28),'opening_advance':0,
            'closing_advance':Decimal(closing),'source_kind':'website','source_url':SOURCE_URL,
            'filename':'Omega_balance_20261228_' + ('Rinat' if source_buyer == 'Хайбуллин Ринат' else 'KVANT') + '.json',
            'data':data,'created_by_id':first.user_id})
        if statement.closing_advance != Decimal(closing) or bytes(statement.data) != data:
            raise RuntimeError('Omega saved balance differs from source')
        for kind, row in entries:
            when = datetime.strptime(row[2], '%d.%m.%Y').date()
            document_id = linked.get(row[1]) if kind == 'invoice' else None
            line, _ = Line.objects.using(alias).get_or_create(statement_id=statement.pk, kind=kind, reference=row[1],
                defaults={'date':when,'amount':amount(row[5]),'goods_document_id':document_id})
            if (line.date, line.amount, line.goods_document_id) != (when, amount(row[5]), document_id):
                raise RuntimeError('Omega settlement line conflicts with existing data')
        if added:
            Activity.objects.using(alias).create(user_id=first.user_id, action='supplier_balance_verified', details={
                'statement':statement.pk,'buyer':buyer,'closing_advance':closing,'source':SOURCE_URL,
                'reason':'Сверено 28.12.2026 с кабинетом Омеги. Архивный акт сохранён; повторных оплат и складских движений нет.'})
    if created:
        Activity.objects.using(alias).create(user_id=first.user_id, action='supplier_delivery_recorded', details={
            'goods_document':goods.pk,'invoice':'00ТК-033979','amount':'93634.00','positions':10,'source_quantity':15,
            'rapida':'pending','kaspi':'partial_unverified','stock_posted':False,'source':SOURCE_URL})


class Migration(migrations.Migration):
    dependencies = [('inventory', '0031_supplier_statement_source')]
    operations = [migrations.RunPython(apply_delivery, migrations.RunPython.noop)]
