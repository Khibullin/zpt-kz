import importlib
import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase
from django.urls import reverse
from procurement.models import PurchaseOrder, Supplier
from .models import GoodsDocument, Item, StockDocument, StockEntry, CashEntry, SupplierStatement, SupplierStatementLine


class SupplierEvidenceTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(pk=104,username='evidence-owner',password='test')
        self.supplier = Supplier.objects.create(name='Omega')
        for pk, total, number in [(2,'141546.00',''),(4,'129447.02','00ТК-031583')]:
            PurchaseOrder.objects.create(pk=pk,user=self.owner,supplier=self.supplier,request_key=uuid.uuid4(),
                supplier_order_number=number,items=[dict(article='A'+str(pk),brand='AG',name='Part',cost=total,quantity=1)],estimated_total=total)
        for pk, number, order_id, total in [(1,'00ТК-029813',2,'141546.00'),(3,'00ТК-031583',4,'129447.02'),(4,'3/251126',None,'169751.04')]:
            bundle=GoodsDocument.objects.create(pk=pk,number=number,kind='receipt',date=date(2026,11,4),accepted_on=date(2026,11,10),counterparty='Omega',warehouse='PP2',purchase_order_id=order_id,created_by=self.owner)
            item=Item.objects.create(code='part'+str(pk),name='Part',article='A'+str(pk))
            doc=StockDocument.objects.create(bundle=bundle,kind='receipt',date=bundle.accepted_on,item=item,warehouse='PP2',quantity=1,unit_cost=total,status='posted',created_by=self.owner,purchase_order_id=order_id,purchase_line=0 if order_id else None)
            StockEntry.objects.create(document=doc,warehouse='PP2',quantity=1,created_by=self.owner)
        self.apply=importlib.import_module('inventory.migrations.0028_omega_statement_20261211').apply_statement
        self.editor=SimpleNamespace(connection=SimpleNamespace(alias='default'))

    def snapshot(self):
        return (list(StockDocument.objects.values()),list(StockEntry.objects.values()),
                list(PurchaseOrder.objects.values_list('id','items','original_items','estimated_total')))

    def test_historical_evidence_preserves_stock_costs_and_payment_scope(self):
        before=self.snapshot()
        self.apply(apps,self.editor)
        self.assertEqual(before,self.snapshot())
        self.assertEqual(PurchaseOrder.objects.get(pk=2).buyer,'ИП «КВАНТ»')
        self.assertEqual(PurchaseOrder.objects.get(pk=4).total,Decimal('129447.02'))
        statement=SupplierStatement.objects.get()
        self.assertEqual(statement.calculated_advance,Decimal('205486.00'))
        payment=statement.lines.get(kind='payment')
        self.assertEqual((payment.amount,payment.date,payment.reference),(Decimal('500000.00'),date(2026,11,23),'26642'))
        self.assertIsNone(payment.purchase_order_id)
        self.assertFalse(CashEntry.objects.exists())
        self.assertFalse(statement.lines.filter(purchase_order_id=2).exists())
        self.assertEqual(statement.lines.get(reference='32224').goods_document_id,4)
        self.apply(apps,self.editor)
        self.assertEqual(SupplierStatement.objects.count(),1)
        self.assertEqual(SupplierStatementLine.objects.count(),3)
        self.assertEqual(before,self.snapshot())

    def test_changed_purchase_prevents_evidence_backfill(self):
        PurchaseOrder.objects.filter(pk=4).update(items=[dict(cost='10',quantity=1)])
        with self.assertRaises(RuntimeError), transaction.atomic():
            self.apply(apps,self.editor)
        self.assertFalse(SupplierStatement.objects.exists())
        self.assertEqual(PurchaseOrder.objects.get(pk=2).buyer,'')

    def test_register_details_and_export_show_distinct_document_evidence(self):
        self.apply(apps,self.editor)
        self.client.force_login(self.owner)
        response=self.client.get(reverse('inventory:purchases'))
        self.assertEqual(response.status_code,200)
        entries={entry['number']:entry for entry in response.context['page']}
        self.assertEqual(entries['ЗК-000002']['date'],date(2026,11,4))
        self.assertEqual(entries['ЗК-000002']['accepted_on'],date(2026,11,10))
        self.assertEqual(entries['ЗК-000004']['ordered_amount'],Decimal('129447.02'))
        self.assertEqual(entries['ЗК-000004']['received_amount'],Decimal('129447.02'))
        self.assertEqual(entries['ЗК-000004']['invoice_lines'][0].amount,Decimal('124763.00'))
        self.assertContains(response,'Остаток аванса у поставщика')
        self.assertContains(response,'оригиналы пока не приложены')
        for route,pk in [('inventory:purchase_register_detail',4),('inventory:goods_detail',4),('procurement:purchase_detail',4)]:
            detail=self.client.get(reverse(route,args=[pk]))
            self.assertEqual(detail.status_code,200)
            self.assertContains(detail,'ТК-1497')
        exported=self.client.get(reverse('inventory:purchases'),{'export':'xlsx'})
        self.assertEqual(exported.status_code,200)

    def test_statement_original_is_owner_scoped_and_downloadable(self):
        self.apply(apps,self.editor)
        statement=SupplierStatement.objects.get()
        url=reverse('inventory:supplier_statement_file',args=[statement.pk])
        other=get_user_model().objects.create_user(username='other',password='test',is_staff=True)
        self.client.force_login(other)
        self.assertNotEqual(self.client.get(url).status_code,200)
        self.client.force_login(self.owner)
        downloaded=self.client.get(url)
        self.assertEqual(downloaded.status_code,200)
        self.assertEqual(b''.join(downloaded.streaming_content),bytes(statement.data))

    def test_receiving_against_order_keeps_invoice_reference_empty(self):
        from .purchase_receiving import accept_purchase
        order=PurchaseOrder.objects.create(user=self.owner,supplier=self.supplier,request_key=uuid.uuid4(),buyer='ИП «КВАНТ»',
            supplier_order_number='ORDER-NEW',supplier_order_date=date(2026,11,4),estimated_total=10,
            items=[dict(article='NEW',brand='TEST',name='Part',cost='10',quantity=1)])
        accept_purchase(order.pk,self.owner,{'source_kind':'order','waybill':'ORDER-NEW','waybill_date':date(2026,11,4),
            'date':date(2026,11,10),'warehouse':'PP2','key':uuid.uuid4(),'version':order.version},
            [{'quantity':1,'cost':Decimal('10'),'unit':'piece'}])
        order.refresh_from_db()
        receipt=order.goods_documents.get()
        self.assertEqual((receipt.buyer,receipt.source_kind,receipt.date,receipt.accepted_on),
                         ('ИП «КВАНТ»','order',date(2026,11,4),date(2026,11,10)))
        self.assertEqual(order.waybill_number,'')
