"""Price floors must not add SQL for each row of the ACTIVE file."""
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from catalog.models import ProductKaspiListing
from procurement.models import Activity, Preferences
from repricer.models import KaspiActiveExportRow, KaspiRepricerRule
from repricer.price_upload import price_plan
from .test_apify_output import ApifyOutputTests


class PricePlanQueryTests(TestCase):
    setUp = ApifyOutputTests.setUp

    def test_many_rows_keep_fixed_queries_and_protected_floors(self):
        Preferences.objects.create(user=self.staff, commission=10, expenses=100)
        # Known cost 800 + expenses 100, divided by 90%, gives a floor of 1000.
        KaspiRepricerRule.objects.create(listing=self.listing, min_price=1200)
        rows = []
        for i in range(50):
            listing = ProductKaspiListing.objects.create(product=self.product, master_sku=f'QUERY-{i}')
            if i % 2 == 0:
                KaspiRepricerRule.objects.create(listing=listing, min_price=1500, is_enabled=(i != 0))
            rows.append(KaspiActiveExportRow(batch=self.batch, listing=listing,
                row_number=10+i, master_sku=f'QUERY-{i}', price=2700, quantity=1))
        KaspiActiveExportRow.objects.bulk_create(rows)
        Activity.objects.create(user=self.staff, action='repricer_price_floor',
            details={'batch_id': self.batch.pk, 'row_id': self.active.pk, 'price': 1600})
        with CaptureQueriesContext(connection) as queries:
            plan = price_plan(self.batch, self.staff)
        self.assertLessEqual(len(queries), 14)
        self.assertEqual(len(plan), 52)
        floors = {row['sku']: row['floor'] for row in plan}
        self.assertEqual(floors[self.active.master_sku], 1600)
        self.assertEqual(floors['QUERY-0'], 1000)  # Disabled rule is ignored.
        self.assertEqual(floors['QUERY-1'], 1000)  # Missing rule is not fetched per row.
        self.assertEqual(floors['QUERY-2'], 1500)
        self.assertIsNone(floors[self.unknown.master_sku])
        self.active.refresh_from_db()
        self.assertEqual(self.active.price, 2700)
        self.assertIsNone(self.active.competitor_min_price)

    def test_missing_preferences_do_not_invent_a_floor(self):
        with CaptureQueriesContext(connection) as queries:
            plan = price_plan(self.batch, self.staff)
        self.assertIsNone(next(row for row in plan if row['id'] == self.active.pk)['floor'])
        self.assertLessEqual(len(queries), 14)
