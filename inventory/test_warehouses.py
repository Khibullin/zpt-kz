from datetime import date
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from .models import Warehouse, GoodsDocument, StockDocument, StockEntry, Item
from .workspace_views import BundleForm, JournalFilter, ArchiveTransferForm
from .bundles import post_bundle, receive_bundle
from .services import balance, post_document
from .costing import available_lots


class WarehouseTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('warehouse-owner', password='test')
        self.client.force_login(self.user)

    def test_create_warehouse_does_not_change_stock_and_is_available_in_forms(self):
        self.assertContains(self.client.get(reverse('inventory:transfers')), 'Добавить склад')
        response = self.client.post(reverse('inventory:warehouse_new'), {'name': '  Астана  '})
        self.assertRedirects(response, reverse('inventory:transfers'))
        warehouse = Warehouse.objects.get(name='Астана')
        self.assertEqual(warehouse.created_by, self.user)
        self.assertFalse(StockEntry.objects.exists())
        for form, field in [(BundleForm(kind='transfer'), 'warehouse'), (BundleForm(kind='transfer'), 'destination'), (JournalFilter(), 'warehouse'), (ArchiveTransferForm(), 'destination')]:
            self.assertIn((warehouse.code, 'Астана'), list(form.fields[field].choices))
        self.client.post(reverse('inventory:warehouse_new'), {'name': 'АСТАНА'})
        self.assertEqual(Warehouse.objects.count(), 1)

    def test_outbound_and_partial_return_conserve_stock_and_cost(self):
        warehouse = Warehouse.objects.create(name='Астана', created_by=self.user)
        item = Item.objects.create(code='FILTER', article='4801012010', name='Фильтр', unit='piece')
        opening = StockDocument.objects.create(kind='opening', item=item, warehouse='PP1', quantity=100, unit_cost=500, date=date.today(), created_by=self.user)
        post_document(opening.pk, self.user)
        for source, destination, quantity in [('PP1', warehouse.code, 80), (warehouse.code, 'PP1', 40)]:
            bundle = GoodsDocument.objects.create(kind='transfer', warehouse=source, destination=destination, date=date.today(), created_by=self.user)
            line = StockDocument.objects.create(bundle=bundle, kind='transfer', item=item, warehouse=source, destination=destination, quantity=quantity, date=date.today(), created_by=self.user)
            post_bundle(bundle.pk, self.user)
            receive_bundle(bundle.pk, {str(line.pk): str(quantity)}, self.user)
            with self.assertRaises(ValidationError):
                post_bundle(bundle.pk, self.user)
        self.assertEqual((balance(item, 'PP1'), balance(item, warehouse.code), balance(item, 'TRANSIT')), (60, 40, 0))
        lots = available_lots(item)
        self.assertEqual(sum(lot['quantity'] for lot in lots[warehouse.code]), 40)
        self.assertTrue(all(lot['origin'] == opening.pk for lot in lots[warehouse.code]))
        response = self.client.get(reverse('inventory:item_detail', args=[item.pk]))
        self.assertContains(response, 'Астана')
        self.assertContains(response, '>40</strong>', html=False)
        response = self.client.get(reverse('inventory:transfers'), {'warehouse': warehouse.code})
        self.assertEqual(response.context['count'], 2)
        self.assertContains(response, 'Астана')

    def test_invalid_or_same_warehouse_is_rejected(self):
        form = BundleForm({'key':'00000000-0000-0000-0000-000000000001', 'date':date.today(), 'accepted_on':date.today(), 'warehouse':'PP1', 'destination':'missing'}, kind='transfer')
        self.assertFalse(form.is_valid())
        self.assertIn('destination', form.errors)
        item = Item.objects.create(code='X', name='X', unit='piece')
        doc = StockDocument.objects.create(kind='transfer', item=item, warehouse='PP1', destination='missing', quantity=1, date=date.today(), created_by=self.user)
        with self.assertRaises(ValidationError):
            post_document(doc.pk, self.user)
        self.assertFalse(StockEntry.objects.exists())

    def test_create_warehouse_requires_transfer_add_permission(self):
        from procurement.models import EmployeeAccess
        user = get_user_model().objects.create_user('warehouse-viewer', password='test')
        EmployeeAccess.objects.create(user=user, email_verified=True, enabled=True, grants={'transfers':['view']})
        self.client.force_login(user)
        self.assertNotContains(self.client.get(reverse('inventory:transfers')), 'Добавить склад')
        for method in (self.client.get, self.client.post):
            self.assertEqual(method(reverse('inventory:warehouse_new'), {'name':'Астана'}).status_code, 403)
        self.assertFalse(Warehouse.objects.exists())

    def test_historical_transfer_uses_selected_warehouses_without_posting_twice(self):
        from io import BytesIO
        from openpyxl import Workbook
        from django.core.files.uploadedfile import SimpleUploadedFile
        warehouse = Warehouse.objects.create(name='Астана', created_by=self.user)
        book = Workbook()
        book.active.append(['№', 'Артикул', 'Ед. изм.', 'Количество'])
        book.active.append([1, '4801012010', 'шт.', 80])
        stream = BytesIO()
        book.save(stream)
        for _ in range(2):
            response = self.client.post(reverse('inventory:archive_transfer'), {
                'warehouse':'PP1', 'destination':warehouse.code, 'number':'Отправка в Астану',
                'date':date.today(), 'note':'По исходному документу, без повторного списания',
                'plan':SimpleUploadedFile('transfer.xlsx', stream.getvalue()),
            })
            self.assertEqual(response.status_code, 302)
        document = GoodsDocument.objects.get()
        self.assertEqual((document.warehouse, document.destination), ('PP1', warehouse.code))
        self.assertTrue(document.evidence_only)
        self.assertFalse(StockEntry.objects.exists())
        self.assertFalse(StockDocument.objects.exists())
