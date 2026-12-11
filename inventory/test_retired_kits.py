from datetime import date
from importlib import import_module
from io import BytesIO

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from openpyxl import Workbook

from catalog.retired_maintenance_kits import retired_kit
from .importing import import_file, parse_file
from .models import ImportBatch, StockSnapshot, Item, ReconciliationBaseline
from .stock_confirmation import stock_plan


@override_settings(PUBLIC_SITE_ENABLED=True, DOMAIN_BOUNDARY_ENABLED=False)
class RetiredKitTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='kit-removal', password='test')

    def workbook(self, rows):
        book = Workbook()
        for row in rows:
            book.active.append(row)
        output = BytesIO()
        book.save(output)
        return output.getvalue()

    def test_old_rapida_reimport_excludes_virtual_kit_and_keeps_supplier_sets(self):
        raw = self.workbook([
            ['Кол-во', 'Продукт'], [39, 'Комплект TO-004/2'],
            [12, 'F4J163707010'], [25, '1017110XED95'],
        ])
        batch, count = import_file(raw, 'pp2', 'old.xlsx', date(2026, 12, 11), self.user)
        self.assertEqual(count, 2)
        self.assertEqual(set(batch.stocksnapshot_set.values_list('sku', flat=True)), {'F4J163707010', '1017110XED95'})
        self.assertEqual(import_file(raw, 'pp2', 'old.xlsx', batch.as_of, self.user), (batch, 0))
        self.assertEqual(bytes(batch.original_data), raw)

    def test_kaspi_excludes_kit_by_name_even_with_numeric_sku(self):
        raw = self.workbook([
            ['SKU', 'model', 'brand', 'price', 'PP1', 'PP2'],
            ['123', 'Комплект ТО-004/2', 'AG', 100, 0, 39],
            ['456', 'Комплект свечей F4J163707010', 'AG', 100, 0, 12],
        ])
        self.assertEqual([r['sku'] for r in parse_file(raw, 'stock')], ['456'])

    def test_legacy_pages_and_cart_actions_are_gone(self):
        for url in ['/maintenance-kits/', '/maintenance-kits/no-car/',
                    '/maintenance-kits/old-kit/', '/maintenance-kits/old-kit/add-to-cart/', '/sitemap-kits.xml']:
            self.assertEqual(self.client.get(url).status_code, 410, url)
        self.assertEqual(self.client.post('/maintenance-kits/old-kit/add-to-cart/').status_code, 410)
        self.assertFalse('cart' in self.client.session)
        for model in ['MaintenanceKit', 'MaintenanceKitItem', 'MaintenanceKitCarRequest']:
            with self.assertRaises(LookupError):
                apps.get_model('catalog', model)

    def test_cleanup_and_preview_keep_standalone_products_and_supplier_sets(self):
        rapida = ImportBatch.objects.create(kind='pp2', digest='rapida', filename='old', as_of=date(2026,12,11), created_by=self.user)
        kaspi = ImportBatch.objects.create(kind='stock', digest='kaspi', filename='kaspi', as_of=rapida.as_of, created_by=self.user)
        for batch in (rapida, kaspi):
            for sku, qty in [('Комплект TO-004/2',39), ('F4J163707010',12), ('1017110XED95',25)]:
                StockSnapshot.objects.create(batch=batch, warehouse='PP2', sku=sku, name=sku, quantity=qty)
        for sku, unit in [('F4J163707010','set'), ('1017110XED95','piece')]:
            Item.objects.create(code=sku, article=sku, name=sku, unit=unit)
        # Supplier packs require their explicit Rapida alias, preserved by removal.
        from .models import ItemAlias
        ItemAlias.objects.create(item=Item.objects.get(unit='set'), source='rapida', code='F4J163707010', multiplier=1, confirmed_by=self.user)
        before = stock_plan(rapida, kaspi)
        self.assertEqual((before['eligible'], before['skipped']), (2,0))
        migration = import_module('inventory.migrations.0026_remove_retired_assembled_goods')
        class Editor:
            pass
        editor = Editor()
        editor.connection = connection
        migration.remove_retired(apps, editor)
        self.assertEqual(StockSnapshot.objects.count(),4)
        self.assertEqual(Item.objects.count(),2)
        self.assertEqual(stock_plan(rapida, kaspi)['eligible'],2)
        self.assertFalse(retired_kit('Комплект свечей F4J163707010', 'Диски, 2 шт.'))
        self.assertTrue(retired_kit('Комплект TO-004/2'))
