from datetime import date
from io import BytesIO
from importlib import import_module
import base64
import hashlib
import json
import os
from unittest.mock import patch
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from .baselines import create_baseline, add_rollforward, goods_events
from .check_workspace import analyze
from .importing import import_file
from .models import ImportBatch, StockSnapshot, KaspiOperation, ReconciliationBaseline, Item, StockDocument, StockEntry


HEADERS=['#','Номер заказа (ID/RRN)','Дата операции','Тип операции','Детали покупки','Сумма операции (т)',
    'Комиссия за операции (т)','Комиссия Kaspi Pay (т)','Стоимость услуги за Kaspi Доставку',
    'Оплата услуг за акцию Бонусы на товар','Оплата услуг за акцию Бонусы за отзыв',
    'Комиссия за операции по карте (т)','Комиссия за обеспечение платежа (т)','Комиссия Kaspi Travel (т)']


def report(rows):
    book=Workbook();sheet=book.active;sheet.append(HEADERS)
    for n,r in enumerate(rows,1):sheet.append([n,*r,*([0]*8)])
    output=BytesIO();book.save(output);return output.getvalue()


class BaselineTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser(username='admin',password='test')
        self.client.force_login(self.user)
        self.rapida=self.stock('pp2',10,date(2026,12,3))
        self.kaspi=self.stock('stock',10,date(2026,12,3))
        self.raw=report([('old','03.12.2026','Покупка','Фильтр ABC12345, 1 шт.',100)])
        self.sales,_=import_file(self.raw,'sales','sales.xlsx',date(2026,12,3),self.user)
        self.point=create_baseline(date(2026,12,3),self.rapida,self.kaspi,self.sales,self.user)

    def stock(self,kind,qty,day):
        b=ImportBatch.objects.create(kind=kind,as_of=day,digest=f'{kind}-{day}',filename=kind+'.xlsx',created_by=self.user)
        StockSnapshot.objects.create(batch=b,warehouse='PP2',sku='ABC12345' if kind=='pp2' else 'kaspi-sku',
            name='Фильтр ABC12345',quantity=qty)
        return b

    def sale(self,order='new',quantity=2,day=date(2026,12,4),operation='Покупка',suffix=''):
        coverage,_=ImportBatch.objects.get_or_create(kind='sales',digest=f'coverage-{day}',
            defaults={'as_of':day,'filename':'sales.xlsx','created_by':self.user})
        return KaspiOperation.objects.create(batch=coverage,fingerprint=order+suffix+operation,order_id=order,
            occurred_on=day,operation=operation,product=f'Фильтр ABC12345, {quantity} шт.',revenue=100)

    def result(self):
        return add_rollforward(analyze(['pp2','stock','sales']),self.point)

    def latest(self,qty=8):
        self.stock('pp2',qty,date(2026,12,4));self.stock('stock',qty,date(2026,12,4))

    def test_checkpoint_is_idempotent_keeps_sources_and_never_posts_stock(self):
        again=create_baseline(date(2026,12,3),self.rapida,self.kaspi,self.sales,self.user)
        self.assertEqual(again.pk,self.point.pk)
        self.assertEqual(ReconciliationBaseline.objects.count(),1)
        self.assertEqual(StockEntry.objects.count(),0)
        self.assertFalse(again.kaspi_confirmed)
        self.assertEqual(self.sales.source_rows,1)
        self.assertEqual(self.sales.period_start,date(2026,12,3))
        self.assertEqual(self.result()['comparisons'][0]['expected'],10)
        with self.assertRaises(ValueError):create_baseline(date(2026,12,4),self.rapida,self.kaspi,self.sales,self.user)

    def test_overlapping_reports_and_split_payments_do_not_repeat_goods(self):
        raw=report([('old','03.12.2026','Покупка','Фильтр ABC12345, 1 шт.',100),
                    ('new','04.12.2026','Покупка','Фильтр ABC12345, 2 шт.',60),
                    ('new','04.12.2026','Покупка','Фильтр ABC12345, 2 шт.',40)])
        for _ in range(2):import_file(raw,'sales','overlap.xlsx',date(2026,12,4),self.user)
        self.latest()
        row=self.result()['comparisons'][0]
        self.assertEqual((row['opening'],row['sales_since'],row['expected']),(10,2,8))
        self.assertEqual((row['delta_rapida'],row['delta_kaspi']),(0,0))
        self.assertEqual(StockEntry.objects.count(),0)

    def test_new_event_on_checkpoint_day_is_counted_but_original_event_is_not(self):
        self.sale(day=date(2026,12,3),quantity=1)
        row=self.result()['comparisons'][0]
        self.assertEqual(row['sales_since'],1)
        self.assertEqual(row['expected'],9)

    def test_later_payment_date_does_not_turn_old_purchase_into_new_goods(self):
        self.latest(qty=10)
        self.sale(order='old',quantity=1,suffix='later-payment')
        row=self.result()['comparisons'][0]
        self.assertEqual(row['sales_since'],0)
        self.assertEqual(row['expected'],10)

    def test_changed_quantity_of_old_purchase_is_reviewed_without_recounting(self):
        self.latest(qty=10)
        self.sale(order='old',quantity=2,suffix='corrected')
        row=self.result()['comparisons'][0]
        self.assertIsNone(row['expected'])
        self.assertEqual(row['sales_since'],0)
        self.assertIn('ранее учтённой',row['movement_note'])

    def test_returns_need_physical_receipt_and_changed_old_quantities_need_review(self):
        self.latest()
        self.sale(operation='Возврат')
        row=self.result()['comparisons'][0]
        self.assertEqual(row['returns_review'],2)
        self.assertIsNone(row['expected'])
        self.assertIn('без подтверждённого',row['movement_note'])
        self.assertTrue(row['needs_review'])

    def entry(self,kind,qty,order=''):
        item,_=Item.objects.get_or_create(code='ABC12345',defaults={'article':'ABC12345','name':'Фильтр'})
        d=StockDocument.objects.create(kind=kind,item=item,warehouse='PP2',quantity=abs(qty),
            external_number=order,date=date(2026,12,4),created_by=self.user,status='posted')
        StockEntry.objects.create(document=d,warehouse='PP2',quantity=qty,effective_on=date(2026,12,4),created_by=self.user)

    def test_receipts_transfers_and_posted_sale_are_counted_once(self):
        self.latest(qty=12)
        self.entry('receipt',5)
        self.entry('transfer',-1)
        self.entry('sale',-2,'new')
        self.sale()
        row=self.result()['comparisons'][0]
        self.assertEqual((row['incoming'],row['outgoing'],row['sales_since'],row['expected']),(5,3,0,12))
        self.assertEqual(row['sold'],2)

    def test_stale_report_is_unknown_not_zero(self):
        self.latest()
        row=self.result()['comparisons'][0]
        self.assertEqual((row['previous_rapida'],row['previous_kaspi'],row['previous_sold']),(10,10,0))
        self.assertIsNone(row['sold'])
        self.assertIsNone(row['expected'])
        self.assertEqual(row['check_label'],'Нет отчёта продаж')
        response=self.client.get(reverse('inventory:updates'),{'analyze':'1'})
        self.assertContains(response,'Продажи за новый период не загружены')
        self.assertFalse(response.context['analysis']['can_fix'])
        response=self.client.post(reverse('inventory:updates'),{'action':'baseline','as_of':'2026-12-04',
            'rapida':ImportBatch.objects.get(kind='pp2',as_of=date(2026,12,4)).pk,
            'kaspi':ImportBatch.objects.get(kind='stock',as_of=date(2026,12,4)).pk,'sales':self.sales.pk})
        self.assertEqual(response.status_code,200)
        self.assertEqual(ReconciliationBaseline.objects.count(),1)

    def test_two_periods_keep_frozen_columns_and_do_not_repeat_sales(self):
        day4=date(2026,12,4);day5=date(2026,12,5)
        raw=report([('old','03.12.2026','Покупка','Фильтр ABC12345, 1 шт.',100),
                    ('new','04.12.2026','Покупка','Фильтр ABC12345, 2 шт.',200)])
        sales,_=import_file(raw,'sales','day4.xlsx',day4,self.user)
        rapida=self.stock('pp2',8,day4);kaspi=self.stock('stock',8,day4)
        row=self.result()['comparisons'][0]
        self.assertEqual((row['previous_rapida'],row['previous_kaspi'],row['previous_sold'],row['sold']),(10,10,0,2))
        response=self.client.post(reverse('inventory:updates'),{'action':'baseline','as_of':'2026-12-04',
            'rapida':rapida.pk,'kaspi':kaspi.pk,'sales':sales.pk})
        self.assertEqual(response.status_code,302)
        point=ReconciliationBaseline.objects.latest('pk')
        self.assertEqual(point.comparison_rows[0]['sold'],2)
        self.assertEqual(create_baseline(day4,rapida,kaspi,sales,self.user).pk,point.pk)
        raw=report([('old','03.12.2026','Покупка','Фильтр ABC12345, 1 шт.',100),
                    ('new','04.12.2026','Покупка','Фильтр ABC12345, 2 шт.',200),
                    ('next','05.12.2026','Покупка','Фильтр ABC12345, 1 шт.',100)])
        import_file(raw,'sales','day5.xlsx',day5,self.user)
        self.stock('pp2',7,day5);self.stock('stock',7,day5)
        row=add_rollforward(analyze(['pp2','stock','sales']),point)['comparisons'][0]
        self.assertEqual((row['previous_rapida'],row['previous_kaspi'],row['previous_sold']),(8,8,2))
        self.assertEqual((row['rapida'],row['kaspi'],row['sold'],row['expected']),(7,7,1,7))
        self.assertEqual(StockEntry.objects.count(),0)

    def test_absent_current_rows_are_not_lost_and_unknown_opening_is_not_zero(self):
        StockSnapshot.objects.filter(batch=self.rapida).update(quantity=None)
        row=self.result()['comparisons'][0]
        self.assertIsNone(row['expected'])
        self.latest()
        StockSnapshot.objects.filter(batch__as_of=date(2026,12,4)).delete()
        rows=self.result()['comparisons']
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['status'],'review')
        self.assertIsNone(rows[0]['rapida'])

    def test_excel_and_page_expose_the_same_checkpoint_and_rollforward(self):
        self.latest();self.sale()
        response=self.client.get(reverse('inventory:updates'),{'analyze':'1','export':'xlsx'})
        self.assertEqual(response.status_code,200)
        values=list(load_workbook(BytesIO(response.content)).active.values)
        header=next(i for i,r in enumerate(values) if r[0]=='Код Rapida')
        self.assertIn('Начальный остаток',values[header])
        self.assertEqual(values[header+1][10:15],(10,0,0,2,8))
        response=self.client.get(reverse('inventory:updates'),{'analyze':'1'})
        self.assertContains(response,'Контрольная точка')
        self.assertContains(response,'Обновление остатков в Kaspi пока не подтверждено')
        self.assertEqual(response.context['analysis']['comparisons'][0]['expected'],8)
        self.assertContains(response,'id_sales_file')

    def test_private_bootstrap_imports_file_and_creates_checkpoint_without_stock_writes(self):
        point_data={'operation':'record_reconciliation_sources','as_of':'2026-12-03',
            'rapida_digest':self.rapida.digest,'kaspi_digest':self.kaspi.digest,
            'sales_file':base64.b64encode(self.raw).decode(),'sales_digest':hashlib.sha256(self.raw).hexdigest(),
            'sales_filename':'sales.xlsx'}
        encoded=base64.b64encode(json.dumps(point_data).encode()).decode()
        module=import_module('inventory.migrations.0021_authorized_reconciliation_checkpoint')
        with patch.dict(os.environ,{'ZPT_RECON_IMPORT_PARTS':'1','ZPT_RECON_IMPORT_0':encoded}):
            module.record_checkpoint(apps,None)
        self.assertEqual(ReconciliationBaseline.objects.count(),1)
        self.assertEqual(StockEntry.objects.count(),0)

    def test_reconciliation_employee_without_financial_access_cannot_read_sales_or_set_point(self):
        from procurement.models import EmployeeAccess
        user=get_user_model().objects.create_user(username='limited',password='test')
        EmployeeAccess.objects.create(user=user,email_verified=True,enabled=True,grants={'reconciliation':['view','change']})
        self.client.force_login(user)
        response=self.client.get(reverse('inventory:updates'))
        self.assertEqual(response.status_code,200)
        self.assertNotContains(response,'id_sales_file')
        self.assertNotContains(response,'sales.xlsx')
        response=self.client.post(reverse('inventory:updates'),{'action':'baseline'})
        self.assertEqual(response.status_code,403)


class GoodsEventTests(TestCase):
    def test_split_payment_missing_amount_and_multiple_articles_preserve_goods(self):
        def r(order,title):return {'order_id':order,'occurred_on':date(2026,12,3),'operation':'Покупка','product':title}
        events=goods_events([r('A','Фильтр ABC12345, 2 шт.'),r('A','Фильтр ABC12345, 2 шт.'),
            r('A','Фильтр DEF12345, 12 шт.'),r('B','Фильтр ABC12345')])
        self.assertEqual(len(events),3)
        self.assertEqual(sum(e['quantity'] for e in events.values() if e['quantity'] is not None),14)
        self.assertEqual(sum(e['quantity'] is None for e in events.values()),1)
