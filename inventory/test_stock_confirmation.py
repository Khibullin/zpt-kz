from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse

from .models import (ImportBatch, Item, ItemAlias, ReconciliationStockChange,
                     StockDocument, StockEntry)
from .services import balance, post_document
from .stock_confirmation import source_batches, stock_plan, review_token, confirm_stock, SALT
from .test_baselines import report
from .importing import import_file


class StockConfirmationTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser(username='stock-confirm-admin',password='test')
        self.client.force_login(self.user)
        self.item=Item.objects.create(code='i1',article='ABC12345',name='Фильтр',unit='piece',source_supplier='Омега')
        self.doc=self.post(self.item,'opening',10,date(2026,12,1),Decimal('100'))
        self.rapida=self.stock('pp2',8)
        self.kaspi=self.stock('stock',9)

    def stock(self,kind,qty,day=date(2026,12,11),code='ABC12345'):
        from .models import StockSnapshot
        b=ImportBatch.objects.create(kind=kind,as_of=day,digest=f'{kind}-{ImportBatch.objects.count()}',filename=kind+'.xlsx',created_by=self.user)
        StockSnapshot.objects.create(batch=b,warehouse='PP2',sku=code,name='Фильтр',quantity=qty)
        return b

    def post(self,item,kind,qty,day,cost=None):
        d=StockDocument.objects.create(item=item,kind=kind,warehouse='PP2',quantity=qty,
            date=day,unit_cost=cost,created_by=self.user,note='Тест движения')
        post_document(d.pk,self.user)
        return d

    def token(self,sales=None):
        return review_token(stock_plan(self.rapida,self.kaspi,sales),self.user)

    def test_preview_never_posts_and_confirmation_updates_main_screen_and_fifo(self):
        before=StockEntry.objects.count()
        r=self.client.post(reverse('inventory:updates'),{'action':'stock_review','rapida':self.rapida.pk,'kaspi':self.kaspi.pk})
        self.assertContains(r,'Подтвердить сверку и обновить учёт')
        self.assertEqual(StockEntry.objects.count(),before)
        plan=r.context['stock_review']
        self.assertEqual((plan['rows'][0]['before'],plan['rows'][0]['target'],plan['rows'][0]['delta']),(10,8,-2))
        r=self.client.post(reverse('inventory:updates'),{'action':'stock_confirm','stock_token':plan['token']})
        self.assertRedirects(r,reverse('inventory:items'))
        self.assertEqual(balance(self.item,'PP2'),8)
        change=ReconciliationStockChange.objects.get()
        self.assertEqual(change.document.kind,'writeoff')
        self.assertEqual(change.document.total_cost,Decimal('200'))
        self.assertFalse(StockDocument.objects.filter(kind='sale').exists())
        r=self.client.get(reverse('inventory:items'),{'warehouse':'PP2'})
        self.assertEqual(r.context['page'][0].filtered_stock,8)
        self.assertEqual(r.context['balance_summary']['known_value'],800)

    def test_sales_in_fresh_rapida_are_not_subtracted_again_and_checkpoint_is_advanced(self):
        raw=report([('order1','11.12.2026','Покупка','Фильтр ABC12345, 2 шт.',100)])
        sales,_=import_file(raw,'sales','sales.xlsx',date(2026,12,11),self.user)
        r=self.client.post(reverse('inventory:updates'),{'action':'stock_confirm','stock_token':self.token(sales),'sales':sales.pk})
        self.assertEqual(r.status_code,302)
        self.assertEqual(balance(self.item,'PP2'),8)
        self.assertEqual(ReconciliationStockChange.objects.count(),1)
        from .baselines import current_baseline,add_rollforward
        from .check_workspace import analyze
        point=current_baseline()
        self.assertEqual(point.ledger_cursor,StockEntry.objects.order_by('-pk').first().pk)
        row=add_rollforward(analyze(['pp2','stock','sales']),point)['comparisons'][0]
        self.assertEqual(row['expected'],8)

    def test_repeat_after_later_sale_cannot_restore_stock(self):
        token=self.token()
        confirm_stock(token,self.user)
        self.post(self.item,'writeoff',1,date(2026,12,12))
        with self.assertRaisesMessage(ValueError,'изменились'):
            confirm_stock(token,self.user)
        self.assertEqual(balance(self.item,'PP2'),7)
        plan=stock_plan(self.rapida,self.kaspi)
        self.assertEqual((plan['eligible'],plan['already']),(0,1))
        self.assertEqual(ReconciliationStockChange.objects.count(),1)

    def test_unchanged_balance_is_recorded_without_another_stock_document(self):
        self.rapida.stocksnapshot_set.update(quantity=10)
        plan,changed=confirm_stock(self.token(),self.user)
        self.assertEqual((changed,plan['unchanged']),(0,1))
        self.assertIsNone(ReconciliationStockChange.objects.get().document)
        self.assertEqual(StockDocument.objects.count(),1)

    def test_existing_checkpoint_does_not_count_its_own_later_correction_as_sale(self):
        from .baselines import create_baseline,add_rollforward
        from .check_workspace import analyze
        raw=report([('order1','11.12.2026','Покупка','Фильтр ABC12345, 2 шт.',100)])
        sales,_=import_file(raw,'sales','sales.xlsx',date(2026,12,11),self.user)
        point=create_baseline(date(2026,12,11),self.rapida,self.kaspi,sales,self.user)
        confirm_stock(self.token(sales),self.user)
        row=add_rollforward(analyze(['pp2','stock','sales']),point)['comparisons'][0]
        self.assertEqual(row['outgoing'],0)
        self.assertEqual(row['expected'],8)

    def test_new_snapshot_applies_only_remaining_difference(self):
        confirm_stock(self.token(),self.user)
        self.post(self.item,'writeoff',1,date(2026,12,12))
        self.rapida=self.stock('pp2',6,date(2026,12,13))
        self.kaspi=self.stock('stock',6,date(2026,12,13))
        confirm_stock(self.token(),self.user)
        self.assertEqual(balance(self.item,'PP2'),6)
        self.assertEqual(ReconciliationStockChange.objects.latest('pk').document.quantity,1)

    def test_zero_is_applied_but_missing_row_does_not_zero_other_items(self):
        other=Item.objects.create(code='other',article='NOT-IN-FILE',name='Другой')
        self.post(other,'opening',5,date(2026,12,1))
        self.rapida.stocksnapshot_set.update(quantity=0)
        confirm_stock(self.token(),self.user)
        self.assertEqual(balance(self.item,'PP2'),0)
        self.assertEqual(balance(other,'PP2'),5)

    def test_unknown_quantity_pending_unit_duplicate_mapping_and_sets_are_skipped(self):
        self.rapida.stocksnapshot_set.update(quantity=None)
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)
        self.rapida.stocksnapshot_set.update(quantity=8)
        for unit in ('pending','set'):
            self.item.unit=unit;self.item.save()
            self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)
        self.item.unit='piece';self.item.save()
        Item.objects.create(code='duplicate',article=self.item.article,name='Дубликат')
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)
        self.assertEqual(balance(self.item,'PP2'),10)

    def test_confirmed_alias_conversion_and_multiple_source_rows_not_summed(self):
        self.rapida.stocksnapshot_set.update(sku='barcode',quantity=4)
        ItemAlias.objects.create(item=self.item,source='rapida',code='barcode',multiplier=2,confirmed_by=self.user)
        plan=stock_plan(self.rapida,self.kaspi)
        self.assertEqual(plan['rows'][0]['target'],8)
        from .models import StockSnapshot
        StockSnapshot.objects.create(batch=self.rapida,warehouse='PP2',sku=self.item.article,name='Тот же',quantity=8)
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],2)

    def test_opening_and_increase_have_unknown_cost_not_kaspi_sale_price(self):
        self.rapida.stocksnapshot_set.update(quantity=12,price=9999)
        confirm_stock(self.token(),self.user)
        doc=ReconciliationStockChange.objects.get().document
        self.assertEqual((doc.kind,doc.quantity,doc.unit_cost),('adjustment',2,None))
        self.assertEqual(balance(self.item,'PP2'),12)

    def test_skipped_item_can_be_applied_later_without_reapplying_confirmed_items(self):
        pending=Item.objects.create(code='pending',article='PENDING1',name='Проверить',unit='pending')
        from .models import StockSnapshot
        StockSnapshot.objects.create(batch=self.rapida,warehouse='PP2',sku=pending.article,name='Проверить',quantity=3)
        confirm_stock(self.token(),self.user)
        pending.unit='piece';pending.save()
        plan=stock_plan(self.rapida,self.kaspi)
        self.assertEqual((plan['eligible'],plan['already']),(1,1))
        confirm_stock(review_token(plan,self.user),self.user)
        self.assertEqual(balance(pending,'PP2'),3)
        self.assertEqual(balance(self.item,'PP2'),8)

    def test_stale_cursor_even_with_unchanged_balance_and_changed_alias_rejected(self):
        token=self.token()
        self.post(self.item,'adjustment',1,date(2026,12,10))
        self.post(self.item,'writeoff',1,date(2026,12,10))
        with self.assertRaises(ValueError):confirm_stock(token,self.user)
        token=self.token()
        ItemAlias.objects.create(item=self.item,source='rapida',code=self.item.article,multiplier=2,confirmed_by=self.user)
        with self.assertRaises(ValueError):confirm_stock(token,self.user)
        self.assertEqual(ReconciliationStockChange.objects.count(),0)

    def test_newer_source_and_future_movements_prevent_stale_application(self):
        token=self.token()
        self.stock('pp2',8,date(2026,12,12))
        with self.assertRaisesMessage(ValueError,'более свежий'):confirm_stock(token,self.user)
        self.post(self.item,'writeoff',1,date(2026,12,12))
        self.assertEqual(stock_plan(self.rapida,self.kaspi)['skipped'],1)

    def test_token_bound_to_user_expiry_and_change_permissions(self):
        other=get_user_model().objects.create_superuser(username='other',password='test')
        with self.assertRaises(ValueError):confirm_stock(self.token(),other)
        expired=signing.dumps({'user':self.user.pk},salt=SALT)
        with patch('django.core.signing.time.time',return_value=10**12):
            with self.assertRaisesMessage(ValueError,'истёк'):confirm_stock(expired,self.user)
        with patch('procurement.staff_access.allowed',return_value=False):
            r=self.client.post(reverse('inventory:updates'),{'action':'stock_review','rapida':self.rapida.pk,'kaspi':self.kaspi.pk})
            self.assertEqual(r.status_code,403)
            with self.assertRaises(PermissionDenied):confirm_stock(self.token(),self.user)

    def test_all_changes_roll_back_if_posting_fails(self):
        with patch('inventory.stock_confirmation.post_document',side_effect=ValueError('posting failed')):
            with self.assertRaisesMessage(ValueError,'posting failed'):confirm_stock(self.token(),self.user)
        self.assertEqual(balance(self.item,'PP2'),10)
        self.assertEqual(ReconciliationStockChange.objects.count(),0)
        self.assertEqual(StockDocument.objects.count(),1)
