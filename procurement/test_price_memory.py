from datetime import date

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from .models import PriceUpdate, Supplier
from .price_source import encode_price_rows, iter_price_rows


class PriceMemoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('price-memory')
        cls.supplier = Supplier.objects.create(name='Phaeton')
        cls.rows = [dict(brand='TEST', article=str(n), name='Part ' + str(n),
                         cost='1000', stock='2', min_order=1) for n in range(1200)]

    def batch(self, compressed):
        return PriceUpdate.objects.create(supplier=self.supplier, user=self.user,
            filename='source.csv', checked_on=date.today(), sha256='test',
            rows=encode_price_rows(self.rows) if compressed else self.rows,
            row_count=len(self.rows), status='done')

    def test_compressed_slice_reads_only_intersecting_chunks(self):
        batch = self.batch(True)
        with CaptureQueriesContext(connection) as queries:
            result = list(iter_price_rows(batch.pk, start=499, stop=701))
        self.assertEqual(result, self.rows[499:701])
        self.assertFalse(any('SELECT "procurement_priceupdate"."rows" ' in q['sql'] for q in queries))
        self.assertEqual(len(queries), 4)  # Format, count, two encoded chunks.
        batch.refresh_from_db()
        self.assertEqual(list(iter_price_rows(batch.pk)), self.rows)

    def test_legacy_and_compressed_sources_have_identical_slices(self):
        for compressed in (False, True):
            batch = self.batch(compressed)
            for start, stop in [(0, 1), (499, 701), (1199, 1500), (1200, 1300), (0, 0)]:
                with self.subTest(compressed=compressed, start=start, stop=stop):
                    self.assertEqual(list(iter_price_rows(batch.pk, start=start, stop=stop)), self.rows[start:stop])
            self.assertEqual(list(iter_price_rows(batch.pk, fields=('article',), start=498, stop=502)),
                             [{'article': str(n)} for n in range(498, 502)])
