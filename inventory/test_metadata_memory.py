"""Accounting reads must not repeatedly materialize archived spreadsheet bytes."""
from datetime import date

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .matching import reconciliation_rows
from .models import ImportBatch, StockSnapshot


class ImportMetadataMemoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser('metadata-audit', password='test')
        cls.batch = ImportBatch.objects.create(kind='pp2', digest='a'*64,
            filename='saved.xlsx', as_of=date(2026, 11, 30),
            created_by=cls.user, original_data=b'archived-original'*65536)
        StockSnapshot.objects.bulk_create([
            StockSnapshot(batch=cls.batch, warehouse='PP2', sku=f'PART-{n}',
                name=f'Test part {n}', quantity=2, price=1000)
            for n in range(50)
        ])

    def test_overview_and_raw_stock_read_metadata_without_original_bytes(self):
        self.client.force_login(self.user)
        for route, params in [('overview', {}), ('stock', {'raw': '1'}), ('reconciliation', {})]:
            with self.subTest(route=route), CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse('inventory:'+route), params)
            self.assertEqual(response.status_code, 200)
            selected_originals = [q['sql'] for q in queries
                if q['sql'].lstrip().upper().startswith('SELECT')
                and '"original_data"' in q['sql']]
            self.assertEqual(selected_originals, [])
        self.assertEqual(bytes(ImportBatch.objects.get(pk=self.batch.pk).original_data),
                         b'archived-original'*65536)

    def test_reconciliation_query_count_does_not_grow_with_snapshot_rows(self):
        with CaptureQueriesContext(connection) as queries:
            rows = reconciliation_rows()
            self.assertEqual({row['snapshot'].batch.kind for row in rows}, {'pp2'})
        self.assertEqual(len(rows), 50)
        self.assertLess(len(queries), 10)
        self.assertFalse(any('"original_data"' in q['sql'] for q in queries))
