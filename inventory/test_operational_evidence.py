from datetime import date, datetime
from io import BytesIO
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook
from catalog.models import Product, ProductKaspiListing
from .models import (Item, ImportBatch, StockSnapshot, StockDocument, StockEntry,
                     OperationalEvidence, ReconciliationStockChange, KaspiOperation)
from .baselines import create_baseline, add_rollforward, goods_events
from .check_workspace import analyze
from .importing import import_file
from .services import post_document, balance
from .stock_confirmation import stock_plan, review_token, confirm_stock
from .kaspi_links import review_groups, confirm_group
from .test_baselines import report


class EvidenceTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser(username='evidence',password='test')
        self.client.force_login(self.user)
        self.item=Item.objects.create(code='F',article='FILTER12345',name='Фильтр')
        d=StockDocument.objects.create(item=self.item,kind='opening',quantity=10,warehouse='PP2',
            date=date(2026,12,1),created_by=self.user,unit_cost=100)
        post_document(d.pk,self.user)
        oldr=self.stock('pp2',10,date(2026,12,3));oldk=self.stock('stock',10,date(2026,12,3))
        olds,_=import_file(report([('old','02.12.2026','Покупка','Фильтр FILTER12345, 1 шт.',100)]),
            'sales','old.xlsx',date(2026,12,3),self.user)
        self.point=create_baseline(date(2026,12,3),oldr,oldk,olds,self.user)
        self.rapida=self.stock('pp2',9);self.kaspi=self.stock('stock',9)

    def stock(self,kind,quantity,day=date(2026,12,11),code='FILTER12345',name='Фильтр'):
        b=ImportBatch.objects.create(kind=kind,digest=f'{kind}-{ImportBatch.objects.count()}',filename=kind,as_of=day,created_by=self.user)
        StockSnapshot.objects.create(batch=b,warehouse='PP2',sku=code,name=name,quantity=quantity)
        return b

    def event(self,kind='shipment',quantity=1,source='rapida_events',status='posted',identifier='E1',order=''):
        batch=ImportBatch.objects.create(kind=source,digest=f'E{ImportBatch.objects.count()}',filename='events',as_of=date(2026,12,11),created_by=self.user)
        return OperationalEvidence.objects.create(batch=batch,external_id=identifier,sku=self.item.article,
            kind=kind,status=status,quantity=quantity,order_id=order,
            occurred_at=timezone.make_aware(datetime(2026,12,10,12)))

    def audit(self,sales=None):
        return add_rollforward(analyze(['pp2','stock']+(['sales'] if sales else []),
            batches={'pp2':self.rapida,'stock':self.kaspi,'sales':sales}),self.point)

    def test_unexplained_decrease_is_held_even_after_final_confirmation(self):
        plan=stock_plan(self.rapida,self.kaspi)
        self.assertEqual((plan['eligible'],plan['skipped']),(0,1))
        self.assertIn('Уменьшение остатка — причина не подтверждена',plan['rows'][0]['reason'])
        before=StockEntry.objects.count()
        confirm_stock(review_token(plan,self.user),self.user)
        self.assertEqual(StockEntry.objects.count(),before)
        self.assertEqual(balance(self.item,'PP2'),10)
        self.assertFalse(ReconciliationStockChange.objects.exists())

    def test_unexplained_increase_is_held(self):
        self.rapida.stocksnapshot_set.update(quantity=15);self.kaspi.stocksnapshot_set.update(quantity=15)
        self.assertIn('Увеличение остатка — причина не подтверждена',stock_plan(self.rapida,self.kaspi)['rows'][0]['reason'])

    def test_shipment_explains_decrease_but_does_not_post_until_confirmation(self):
        self.event()
        plan=stock_plan(self.rapida,self.kaspi)
        self.assertEqual(plan['eligible'],1)
        self.assertEqual(balance(self.item,'PP2'),10)
        confirm_stock(review_token(plan,self.user),self.user)
        self.assertEqual(balance(self.item,'PP2'),9)
        self.assertEqual(ReconciliationStockChange.objects.count(),1)

    def test_failed_posting_rolls_back_entire_confirmation(self):
        self.event();plan=stock_plan(self.rapida,self.kaspi)
        with patch('inventory.stock_confirmation.post_document',side_effect=ValueError('failed')):
            with self.assertRaises(ValueError):confirm_stock(review_token(plan,self.user),self.user)
        self.assertEqual(balance(self.item,'PP2'),10)
        self.assertFalse(ReconciliationStockChange.objects.exists())

    def test_draft_and_cancelled_shipments_are_not_proof(self):
        self.event(status='draft')
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)
        self.event(status='cancelled')
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)

    def test_missing_financial_quantity_is_never_one(self):
        data=[dict(order_id='new',occurred_on=date(2026,12,10),operation='Покупка',product='Фильтр FILTER12345')]
        self.assertIsNone(next(iter(goods_events(data).values()))['quantity'])
        sales,_=import_file(report([('new','10.12.2026','Покупка','Фильтр FILTER12345',100)]),'sales','new.xlsx',date(2026,12,11),self.user)
        row=self.audit(sales)['comparisons'][0]
        self.assertIsNone(row['sold'])
        self.assertIn('Количество продажи не подтверждено',row['review_hold'])

    def test_completed_order_supplies_quantity_without_double_counting_finance(self):
        sales,_=import_file(report([('new','10.12.2026','Покупка','Фильтр FILTER12345',100)]),'sales','new.xlsx',date(2026,12,11),self.user)
        self.event(source='orders',kind='order',status='completed',order='new')
        row=self.audit(sales)['comparisons'][0]
        self.assertEqual((row['sold'],row['expected'],row['review_hold']),(1,9,''))
        self.assertEqual(balance(self.item,'PP2'),10)

    def test_reserve_explains_available_difference_and_is_not_double_counted(self):
        self.rapida.stocksnapshot_set.update(quantity=10);self.kaspi.stocksnapshot_set.update(quantity=8)
        self.event(kind='reserve',quantity=2,source='orders',status='new',order='reserve')
        self.event(kind='reserve',quantity=2,status='posted',identifier='reserve')
        row=self.audit()['comparisons'][0]
        self.assertEqual(row['reserved'],2)
        self.assertEqual(row['review_hold'],'')
        self.event(kind='release',quantity=2,status='posted',identifier='reserve')
        self.assertTrue(self.audit()['comparisons'][0]['review_hold'])

    def test_new_evidence_invalidates_signed_preview(self):
        self.event();plan=stock_plan(self.rapida,self.kaspi)
        self.event(status='cancelled')
        with self.assertRaisesMessage(ValueError,'изменились'):confirm_stock(review_token(plan,self.user),self.user)

    def test_intra_day_events_after_stock_export_are_excluded(self):
        self.rapida.observed_at=timezone.make_aware(datetime(2026,12,10,10))
        # Deliberately earlier cutoff demonstrates that later fulfilment cannot explain it.
        self.rapida.save()
        self.event()
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)

    def test_import_roundtrip_preserves_time_status_quantity_and_deduplicates(self):
        book=Workbook();book.active.append(['ID события','Артикул','Тип движения','Количество','Статус','Дата и время'])
        book.active.append(['shipment1','FILTER12345','Отгрузка',1,'posted','10.12.2026 12:30:00'])
        out=BytesIO();book.save(out);raw=out.getvalue()
        observed=timezone.make_aware(datetime(2026,12,11,12))
        before=StockEntry.objects.count()
        batch,count=import_file(raw,'rapida_events','events.xlsx',date(2026,12,11),self.user,observed_at=observed)
        self.assertEqual(count,1)
        self.assertEqual(batch.observed_at,observed)
        self.assertEqual(batch.operational_rows.get().quantity,1)
        self.assertEqual(import_file(raw,'rapida_events','again.xlsx',date(2026,12,11),self.user,observed_at=observed),(batch,0))
        self.assertEqual(StockEntry.objects.count(),before)

    def test_upload_desk_and_downloadable_templates(self):
        response=self.client.get(reverse('inventory:updates'))
        for kind in ('pp2','stock','sales','orders'):
            self.assertContains(response,f'id_{kind}_file')
        self.assertContains(response,'Заказы в передаче и доставке')
        self.assertNotContains(response,'id_rapida_events_file')
        self.assertContains(response,'Время формирования')
        self.assertEqual(self.client.get(reverse('inventory:evidence_template',args=['orders'])).status_code,200)

    def test_quick_upload_orders_preserves_original_and_creates_no_movement(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        book=Workbook();book.active.append(['Номер заказа','SKU','Количество','Статус','Дата и время'])
        book.active.append(['O1','FILTER12345',1,'completed','10.12.2026 12:30:00'])
        out=BytesIO();book.save(out)
        before=StockEntry.objects.count()
        response=self.client.post(reverse('inventory:updates'),{'action':'quick','orders_date':'2026-12-11',
            'orders_time':'2026-12-11T13:00','orders_file':SimpleUploadedFile('orders.xlsx',out.getvalue())})
        self.assertEqual(response.status_code,302)
        batch=ImportBatch.objects.get(kind='orders')
        self.assertEqual(batch.operational_rows.get().quantity,1)
        self.assertIsNotNone(batch.observed_at)
        self.assertEqual(StockEntry.objects.count(),before)

    def test_no_checkpoint_advance_while_any_unexplained_row_remains(self):
        sales,_=import_file(report([('new','10.12.2026','Покупка','Фильтр FILTER12345',100)]),
            'sales','new.xlsx',date(2026,12,11),self.user)
        with self.assertRaisesMessage(ValueError,'необъяснённые'):
            create_baseline(date(2026,12,11),self.rapida,self.kaspi,sales,self.user)
        from .models import ReconciliationBaseline
        self.assertEqual(ReconciliationBaseline.objects.count(),1)

    def test_financial_details_deduplicate_payments_and_never_post_or_confirm_quantity(self):
        raw=report([('new','10.12.2026','Покупка','Фильтр FILTER12345',60),
                    ('new','10.12.2026','Покупка','Фильтр FILTER12345',40)])
        sales,_=import_file(raw,'sales','new.xlsx',date(2026,12,11),self.user)
        before=StockEntry.objects.count()
        for _ in range(2):
            row=self.audit(sales)['comparisons'][0]
            purchases=[v for k,v in row['financial_details'] if k.startswith('Покупка ·')]
            self.assertEqual(len(purchases),1)
            self.assertIn('№new; количество не указано',purchases[0])
            self.assertIn('финансовых строк: 2, один заказ',purchases[0])
            self.assertIsNone(row['sold'])
            self.assertTrue(row['review_hold'])
        self.assertEqual(StockEntry.objects.count(),before)

    def test_shipped_order_explains_stock_without_posting_and_later_finance_is_once(self):
        self.event(source='orders',kind='shipment',status='Передан курьеру',order='new')
        sales,_=import_file(report([('other','10.12.2026','Покупка','Другой товар',100)]),
                           'sales','new.xlsx',date(2026,12,11),self.user)
        before=StockEntry.objects.count()
        row=self.audit(sales)['comparisons'][0]
        self.assertEqual((row['expected'],row['in_transit'],row['review_hold']),(9,1,''))
        self.assertEqual(row['status'],'matched')
        sales,_=import_file(report([('new','10.12.2026','Покупка','Фильтр FILTER12345',100)]),
                           'sales','later.xlsx',date(2026,12,11),self.user)
        row=self.audit(sales)['comparisons'][0]
        self.assertEqual((row['expected'],row['sales_since'],row['review_hold']),(9,1,''))
        self.assertEqual(StockEntry.objects.count(),before)

    def test_pending_handover_is_not_a_sale_and_remains_on_review(self):
        self.event(source='orders',kind='reserve',status='Ожидает передачи курьеру',order='new')
        row=self.audit()['comparisons'][0]
        self.assertEqual((row['handover'],row['in_transit']),(1,0))
        self.assertTrue(row['review_hold'])
        self.assertIn('совпадает с резервом',row['change_kind'])
        self.assertEqual(balance(self.item,'PP2'),10)

    def test_native_active_orders_import_revisions_and_duplicate_files(self):
        def native(status):
            book=Workbook();book.active.append(['№ заказа','Артикул','Количество','Статус',
                'Дата изменения статуса','Название товара в Kaspi Магазине','Название в системе продавца'])
            book.active.append(['O1','FILTER12345','1',status,'10.12.2026','Фильтр','Фильтр FILTER12345'])
            out=BytesIO();book.save(out);return out.getvalue()
        raw=native('Ожидает передачи курьеру')
        batch,count=import_file(raw,'orders','ActiveOrders.xlsx',date(2026,12,11),self.user)
        self.assertEqual(count,1)
        self.assertEqual(import_file(raw,'orders','ActiveOrders (1).xlsx',date(2026,12,11),self.user),(batch,0))
        self.assertEqual(self.audit()['comparisons'][0]['handover'],1)
        import_file(native('Передан курьеру'),'orders','updated.xlsx',date(2026,12,11),self.user)
        row=self.audit()['comparisons'][0]
        self.assertEqual((row['handover'],row['in_transit']),(0,1))
        import_file(native('Отменён'),'orders','cancelled.xlsx',date(2026,12,11),self.user)
        row=self.audit()['comparisons'][0]
        self.assertEqual((row['handover'],row['in_transit']),(0,0))
        self.assertTrue(row['review_hold'])
        self.assertEqual(StockEntry.objects.count(),1)

    def test_old_return_is_history_and_does_not_explain_current_decrease(self):
        sales,_=import_file(report([('refund','01.12.2026','Возврат','Фильтр FILTER12345',-100)]),
                           'sales','return.xlsx',date(2026,12,11),self.user)
        row=self.audit(sales)['comparisons'][0]
        self.assertIn(('Ранее учтённый возврат денег','01.12.2026 · №refund'),row['financial_details'])
        self.assertEqual(row['returns_review'],0)
        self.assertTrue(row['review_hold'])

    def test_fulfilled_purchase_does_not_supply_partial_refund_quantity(self):
        sales,_=import_file(report([('new','10.12.2026','Возврат','Фильтр FILTER12345',-100)]),
                           'sales','return.xlsx',date(2026,12,11),self.user)
        self.event(source='orders',kind='order',quantity=5,status='completed',order='new')
        row=self.audit(sales)['comparisons'][0]
        self.assertEqual(row['returns_review'],0)
        self.assertIsNone(row['expected'])
        self.assertTrue(row['review_hold'])

    def test_last_operation_is_disclosed_without_inventing_missing_sales(self):
        sales,_=import_file(report([('new','10.12.2026','Покупка','Фильтр FILTER12345',100)]),
                           'sales','new.xlsx',date(2026,12,11),self.user)
        audit=self.audit(sales)
        self.assertEqual(audit['sales_last_operation'],date(2026,12,10))
        self.assertIn('10.12.2026',audit['sales_period_note'])
        self.assertTrue(audit['comparisons'][0]['review_hold'])
        self.assertEqual(StockEntry.objects.count(),1)
        response=self.client.get(reverse('inventory:updates'))
        self.assertContains(response,'Последняя операция в отчёте: 10.12.2026')
        self.assertContains(response,'Уменьшение остатка — причина не подтверждена')

    def test_financial_details_export_and_source_period_survive_overlapping_report(self):
        from .reconciliation_report import export_xlsx, row_note
        from .update_views import batch_metrics
        from openpyxl import load_workbook
        raw=report([('old','02.12.2026','Покупка','Фильтр FILTER12345, 1 шт.',100),
                    ('new','10.12.2026','Покупка','Фильтр FILTER12345',100)])
        sales,_=import_file(raw,'sales','overlap.xlsx',date(2026,12,11),self.user)
        self.assertEqual(batch_metrics('sales',sales)['period_start'],date(2026,12,2))
        audit=self.audit(sales);row=audit['comparisons'][0]
        self.assertIn('№new',str(row_note(row,True)))
        response=export_xlsx(audit['comparisons'],audit,{'status':'all','q':'','sort':'code'})
        sheet=load_workbook(BytesIO(response.content),data_only=True).active
        self.assertIn('№new',str(list(sheet.values)))
        self.assertEqual(StockEntry.objects.count(),1)


class KaspiGroupsTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser(username='group',password='test')
        self.client.force_login(self.user)
        self.product=Product.objects.create(article='FILTER12345',title='Фильтр',price=100,seller_name='AG Parts',whatsapp_number='+77000000000')
        self.item=Item.objects.create(code='F',article='FILTER12345',name='Фильтр',catalog_product=self.product)
        self.rapida=ImportBatch.objects.create(kind='pp2',digest='r',filename='r',as_of=date(2026,12,11),created_by=self.user)
        self.kaspi=ImportBatch.objects.create(kind='stock',digest='k',filename='k',as_of=self.rapida.as_of,created_by=self.user)
        StockSnapshot.objects.create(batch=self.rapida,warehouse='PP2',sku=self.item.article,name='Фильтр',quantity=40)
        for code in ('S1','S2'):
            ProductKaspiListing.objects.create(product=self.product,master_sku=code)
            StockSnapshot.objects.create(batch=self.kaspi,warehouse='PP2',sku=code,name='Фильтр FILTER12345',quantity=20)

    def confirm(self,mode):
        group=review_groups()[0]
        confirm_group(self.item.pk,mode,group['fingerprint'],'Проверен штрихкод и единица',self.user)

    def test_matching_sum_alone_does_not_confirm_distribution(self):
        row=analyze(['pp2','stock'])['comparisons'][0]
        self.assertIsNone(row['kaspi'])
        self.assertFalse(row['group_confirmed'])

    def test_allocated_quantity_is_shared_by_catalogue_and_stock_views(self):
        self.confirm('allocated')
        row=analyze(['pp2','stock'])['comparisons'][0]
        self.assertEqual((row['kaspi'],row['group_confirmed']),(40,True))
        from .stock_reporting import stock_rows
        self.assertEqual(stock_rows()[0].kaspi,40)
        self.assertEqual(self.item.aliases.filter(source='kaspi').count(),2)
        self.assertFalse(StockEntry.objects.exists())

    def test_shared_stock_is_counted_once(self):
        self.confirm('shared')
        self.assertEqual(analyze(['pp2','stock'])['comparisons'][0]['kaspi'],20)

    def test_confirmed_shared_stock_displays_twenty_with_forty_as_evidence_only(self):
        from .reconciliation_report import row_note
        self.confirm('shared')
        row=analyze(['pp2','stock'])['comparisons'][0]
        self.assertEqual(row['kaspi'],20)
        self.assertEqual(row['kaspi_listed_total'],40)
        self.assertFalse(row['kaspi_group_pending'])
        summary,details=row_note(row)
        self.assertIn(('Схема остатка','Общий запас · учитывается один раз'),details)
        self.assertIn(('Сумма по карточкам',40),details)
        response=self.client.get(reverse('inventory:updates'))
        self.assertNotContains(response,'сумма SKU')
        self.assertContains(response,'Общий запас · учитывается один раз')

    def test_confirmed_allocated_stock_matches_and_keeps_both_cards_visible(self):
        self.confirm('allocated')
        row=analyze(['pp2','stock'])['comparisons'][0]
        self.assertEqual((row['kaspi'],row['difference'],row['status']),(40,0,'matched'))
        response=self.client.get(reverse('inventory:updates'))
        self.assertContains(response,'SKU S1')
        self.assertContains(response,'SKU S2')
        self.assertContains(response,'Распределён между SKU')
        self.assertNotContains(response,'сумма SKU')
        self.assertFalse(StockEntry.objects.exists())

    def test_new_sku_invalidates_previous_group_confirmation(self):
        self.confirm('allocated')
        StockSnapshot.objects.create(batch=self.kaspi,warehouse='PP2',sku='S3',name='Фильтр FILTER12345',quantity=1)
        self.assertFalse(analyze(['pp2','stock'])['comparisons'][0]['group_confirmed'])

    def test_stale_review_and_unequal_shared_stock_are_rejected(self):
        group=review_groups()[0]
        self.kaspi.stocksnapshot_set.filter(sku='S1').update(quantity=19)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):confirm_group(self.item.pk,'allocated',group['fingerprint'],'Проверено',self.user)
        with self.assertRaises(ValidationError):self.confirm('shared')

    def test_identity_checkbox_is_required(self):
        group=review_groups()[0]
        self.client.post(reverse('inventory:kaspi_group_review'),{'item':self.item.pk,'mode':'allocated','fingerprint':group['fingerprint'],'note':'Проверено'})
        self.item.refresh_from_db()
        self.assertEqual(self.item.kaspi_stock_mode,'review')

    def test_view_only_employee_cannot_confirm_stock_groups(self):
        from procurement.models import EmployeeAccess
        employee=get_user_model().objects.create_user(username='viewer',password='test')
        EmployeeAccess.objects.create(user=employee,email_verified=True,enabled=True,grants={'reconciliation':['view']})
        self.client.force_login(employee)
        self.assertEqual(self.client.get(reverse('inventory:evidence_template',args=['orders'])).status_code,200)
        group=review_groups()[0]
        response=self.client.post(reverse('inventory:kaspi_group_review'),{'item':self.item.pk,'mode':'allocated',
            'fingerprint':group['fingerprint'],'note':'Проверено','identity_checked':'yes'})
        self.assertEqual(response.status_code,403)

    def test_owner_authorized_migration_links_identity_without_approving_allocation(self):
        from django.apps import apps
        from django.db import connection
        from importlib import import_module
        product=Product.objects.create(pk=2174,article='1056022300',title='Фильтр',price=100,
            seller_name='AG Parts',whatsapp_number='+77000000000')
        item=Item.objects.create(code='G',article=product.article,name=product.title)
        ProductKaspiListing.objects.create(product=product,master_sku='784189420')
        class Editor:
            pass
        editor=Editor();editor.connection=connection
        import_module('inventory.migrations.0030_link_reviewed_catalog_identities').link_identities(apps,editor)
        item.refresh_from_db()
        self.assertEqual(item.catalog_product_id,product.pk)
        self.assertEqual(item.kaspi_stock_mode,'review')
        self.assertEqual(product.kaspi_listings.count(),2)
        self.assertFalse(StockEntry.objects.exists())
