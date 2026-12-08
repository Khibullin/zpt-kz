import uuid
from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from procurement.models import EmployeeAccess, Membership, PurchaseOrder, Supplier
from inventory.models import GoodsDocument, StockDocument, StockEntry, Item, CashEntry
from inventory.purchase_receiving import accept_purchase


class OfficeSimplificationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser(username='owner', password='test')
        cls.supplier = Supplier.objects.create(name='Omega')
        cls.order = PurchaseOrder.objects.create(user=cls.owner, supplier=cls.supplier,
            request_key=uuid.uuid4(), estimated_total=1000,
            items=[{'article':'001','brand':'AG','name':'Комплект','quantity':4,'cost':'250'}])

    def setUp(self):
        self.client.force_login(self.owner)

    def employee(self, grants):
        user = get_user_model().objects.create_user(username='employee')
        Membership.objects.create(user=user, role='sales')
        access = EmployeeAccess.objects.create(user=user, email='staff@example.com',
            email_verified=True, enabled=True, grants=grants)
        self.client.force_login(user)
        return user, access

    def test_one_menu_entry_and_order_receipt_documents_share_section(self):
        r = self.client.get(reverse('inventory:purchases'))
        self.assertContains(r, 'Закупки и поступления')
        links = r.context['office_links']
        self.assertEqual(sum(x['section']=='purchases' for x in links), 1)
        self.assertFalse({'reports','preparation','sales','money','settings','receipts'} & {x['section'] for x in links})
        self.assertContains(r, 'Принять товар')
        self.assertContains(r, self.order.order_number)
        self.assertFalse(StockEntry.objects.exists())
        r = self.client.get(reverse('inventory:purchase_register_detail',args=[self.order.pk]))
        self.assertContains(r, reverse('procurement:purchase_receive',args=[self.order.pk]))

    def test_old_receipts_url_preserves_filters_in_combined_screen(self):
        url = reverse('inventory:receipts')
        r = self.client.get(url, {'q':'накладная','state':'draft','warehouse':'PP2','page':2})
        from urllib.parse import parse_qs, urlparse
        self.assertEqual(r.status_code, 302)
        self.assertEqual(urlparse(r.url).path, reverse('inventory:purchases'))
        self.assertEqual(parse_qs(urlparse(r.url).query), {'tab':['receipts'],'q':['накладная'],'state':['draft'],'warehouse':['PP2'],'page':['2']})
        self.assertEqual(self.client.get(r.url).status_code, 200)
        self.assertEqual(self.client.post(url).status_code,405)

    def test_partial_receipt_updates_register_without_duplicate_posting(self):
        header = {'warehouse':'PP2','date':date.today(),'waybill':'N1','key':uuid.uuid4(),'version':1}
        line = {'quantity':2,'cost':Decimal('250'),'unit':'set'}
        self.assertTrue(accept_purchase(self.order.pk,self.owner,header,[line]))
        self.assertFalse(accept_purchase(self.order.pk,self.owner,header,[line]))
        r = self.client.get(reverse('inventory:purchases'))
        row = r.context['page'][0]
        self.assertEqual((row['quantity'],row['received'],row['awaiting']),(4,2,2))
        self.assertEqual(StockEntry.objects.get().quantity,2)
        self.assertEqual(self.client.get(reverse('inventory:purchases'),{'tab':'receipts','export':'xlsx'}).status_code,200)

    def test_receipts_only_cannot_open_orders_or_export_without_grant(self):
        user, access = self.employee({'receipts':['view']})
        url = reverse('inventory:purchases')
        r = self.client.get(url, {'tab':'receipts'})
        self.assertEqual(r.status_code,200)
        self.assertNotContains(r, 'Принять товар')
        self.assertEqual(next(x for x in r.context['office_links'] if x['section']=='purchases')['url'],url+'?tab=receipts')
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.client.get(url,{'tab':'receipts','export':'xlsx'}).status_code,403)
        self.assertEqual(self.client.get(reverse('inventory:purchase_register_detail',args=[self.order.pk])).status_code,403)

    def test_orders_only_do_not_see_standalone_receipts(self):
        doc = GoodsDocument.objects.create(kind='receipt',number='PRIVATE',date=date.today(),warehouse='PP2',counterparty='Omega',created_by=self.owner,request_key=uuid.uuid4())
        item = Item.objects.create(code='p',article='P',brand='AG',name='part',unit='piece')
        StockDocument.objects.create(kind='receipt',date=date.today(),warehouse='PP2',quantity=1,unit_cost=100,item=item,bundle=doc,status='posted',created_by=self.owner)
        user, access = self.employee({'purchases':['view']})
        r = self.client.get(reverse('inventory:purchases'))
        self.assertEqual(r.status_code,200)
        self.assertNotContains(r,'PRIVATE')
        self.assertEqual(self.client.get(reverse('inventory:purchases'),{'tab':'receipts'}).status_code,403)

    def test_retired_pages_and_mutations_gone_even_for_owner(self):
        names = ['selling','sales','finance','money','data','cash','settlements','bank_check','transfer_money','operating_report']
        names += ['sale_link','cancel_cash','financial_details']
        for name in names:
            args = [1] if name in {'sale_link','cancel_cash','financial_details'} else []
            url = reverse('inventory:'+name,args=args)
            for method in [self.client.get,self.client.post]:
                with self.subTest(name=name,method=method):
                    self.assertEqual(method(url).status_code,410)
        for kind in ['sale','return']:
            self.assertEqual(self.client.get(reverse('inventory:goods_new',args=[kind])).status_code,410)
            self.assertEqual(self.client.post(reverse('inventory:create',args=['document']),{'kind':kind}).status_code,410)
        for kind in ['cash','account']:
            self.assertEqual(self.client.post(reverse('inventory:create',args=[kind])).status_code,410)
        self.assertEqual(self.client.post(reverse('inventory:purchase_action',args=[self.order.pk,'payment'])).status_code,410)
        self.assertFalse(CashEntry.objects.exists())
        self.assertFalse(StockEntry.objects.exists())

    def test_historical_sales_records_unchanged_and_hidden_from_journal(self):
        item = Item.objects.create(code='A',brand='AG',article='A',name='part',unit='piece')
        bundle = GoodsDocument.objects.create(kind='sale',number='OLD-SALE',date=date.today(),warehouse='PP2',created_by=self.owner,request_key=uuid.uuid4())
        doc = StockDocument.objects.create(kind='sale',item=item,bundle=bundle,quantity=2,date=date.today(),warehouse='PP2',created_by=self.owner)
        for name,args in [('goods_detail',[bundle.pk]),('goods_edit',[bundle.pk]),('document_action',[doc.pk]),('cancel_document',[doc.pk])]:
            self.assertEqual(self.client.post(reverse('inventory:'+name,args=args),{'action':'post'}).status_code,410)
        r = self.client.get(reverse('inventory:journal'))
        self.assertNotContains(r,'OLD-SALE')
        doc.refresh_from_db(); self.assertEqual(doc.status,'draft')
        self.assertTrue(GoodsDocument.objects.filter(pk=bundle.pk).exists())

    def test_matrix_save_preserves_hidden_history_permissions(self):
        user, access = self.employee({'receipts':['view'], 'sales':['view','export']})
        self.client.force_login(self.owner)
        r = self.client.post(reverse('procurement:users'),{'employee':access.pk,'version':0,'first_name':'Test','last_name':'Person','enabled':'on','grant':['receipts.view']})
        self.assertEqual(r.status_code,302)
        access.refresh_from_db()
        self.assertEqual(access.grants['sales'],['view','export'])
        self.assertEqual(access.grants['receipts'],['view'])
