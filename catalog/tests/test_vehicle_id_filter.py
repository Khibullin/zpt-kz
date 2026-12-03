from unittest.mock import patch

from django.db import connection
from django.test import TestCase

from catalog.models import Product
from catalog.storefront import filter_product_ids, VEHICLE_PATHS
from django.db.models import F


class VehicleIdFilterTests(TestCase):
    def test_membership_empty_and_existing_scope_are_preserved(self):
        first = Product.objects.create(title='First', price=100)
        second = Product.objects.create(title='Second', price=200)
        scope = Product.objects.filter(price=100)
        self.assertEqual(list(filter_product_ids(scope, {first.pk, second.pk})), [first])
        self.assertFalse(filter_product_ids(scope, set()).exists())

    def test_large_postgres_facet_union_uses_one_array_per_branch(self):
        ids = list(range(1, 50001))
        with patch.object(connection, 'vendor', 'postgresql'):
            scope = filter_product_ids(Product.objects.all(), ids)
            sources = [scope.order_by().annotate(facet_value=F(path+'__pk'))
                       .values('pk', 'facet_value') for path in VEHICLE_PATHS['country']]
            sql, params = sources[0].union(*sources[1:], all=True).query.sql_with_params()
        self.assertEqual(sql.count('SELECT unnest(%s::bigint[])'), len(sources))
        self.assertEqual(len(params), len(sources))
        self.assertTrue(all(value == ids for value in params))
        self.assertLess(len(sql), 6000)
