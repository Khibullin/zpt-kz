from datetime import date
import importlib
import json
from types import SimpleNamespace

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, SimpleTestCase
from django.urls import reverse

from catalog.models import ProductFitment, Product, Brand, CarModel, Country
from catalog.vehicle_fitment import _product_model_years, _model_engine_codes, ELECTRIC_ENGINE, BODY_FITMENT


class AuditDataTests(SimpleTestCase):
    def test_frozen_data_contains_all_articles_and_exact_dangerous_boundaries(self):
        module=importlib.import_module('catalog.migrations.0073_apply_fitment_audit_20261012')
        data=json.loads(module.DATA_FILE.read_text())
        self.assertEqual(len(data['products']),67)
        by={p['article']:p for p in data['products']}
        self.assertEqual(set(by['F081109111HD']['engine_compatibility'].splitlines()),{'SQRF4J16A','SQRF4J16C','SQRF4J16','SQRF4J20'})
        self.assertEqual({r['model'] for r in by['F081109111HD']['rows']},{'Dashing','X70 Plus','X90 Plus'})
        self.assertTrue(all(r['year_to']<=2014 for r in by['HU71151X']['rows']))
        self.assertTrue(all(r['status']=='needs_check' for r in by['F4J161012030']['rows'] if r['model']=='Tiggo 8 Pro'))
        self.assertNotIn('JLE-3G15TD',by['1056022300']['engine_compatibility'])
        for a in ('1109110XP6EXACHS','1109130U1510','FAE1109160','RF059ZKR','X0390000206'):
            self.assertEqual(by[a]['rows'],[])
        for p in data['products']:
            for row in p['rows']:
                self.assertTrue(row['source_url'],p['article'])
                self.assertTrue(row['verified_on'],p['article'])
                if row['year_to'] is not None:
                    self.assertLessEqual(row['year_from'],row['year_to'])


class AuditMigrationTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from catalog.models import SellerProfile
        self.module=importlib.import_module('catalog.migrations.0073_apply_fitment_audit_20261012')
        self.entry=next(p for p in json.loads(self.module.DATA_FILE.read_text())['products'] if p['article']=='X01-90000014')
        self.seller=SellerProfile.objects.create(user=get_user_model().objects.create_user(username='audit-owner'),name='AG Parts',slug='ag-parts')
        country=Country.objects.create(name='Китай')
        brand=Brand.objects.create(id=self.entry['expected']['brand_id'],name='Li Auto',country=country)
        self.product=Product.objects.create(id=self.entry['id'],article=self.entry['article'],title='Keep title',slug='keep-slug',seller_profile=self.seller,brand=brand,compatibility=self.entry['expected']['compatibility'],engine_compatibility=self.entry['expected']['engine_compatibility'],price=777,stock_qty=3,status='hidden')

    def apply(self):
        self.module.forwards(apps,SimpleNamespace(connection=connection))

    def test_exact_migration_is_idempotent_and_preserves_commercial_fields(self):
        self.apply();self.apply();self.product.refresh_from_db()
        self.assertEqual(self.product.fitments.count(),4)
        self.assertEqual(set(self.product.selected_models.values_list('name',flat=True)),{'L6','L7','L8','L9'})
        self.assertEqual((self.product.price,self.product.stock_qty,self.product.status,self.product.title,self.product.slug),(777,3,'hidden','Keep title','keep-slug'))

    def test_conflicting_seller_edit_aborts_before_mutation(self):
        self.product.compatibility='New owner evidence'
        self.product.save(update_fields=['compatibility'])
        with self.assertRaisesRegex(RuntimeError,'Fitment audit conflict'):
            self.apply()
        self.assertEqual(ProductFitment.objects.count(),0)
        self.product.refresh_from_db()
        self.assertIsNone(self.product.fitment_reviewed_on)
