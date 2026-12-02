"""ACTIVE navigation must not build the legacy table it replaces."""
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse


class DashboardNavigationTests(TestCase):
    def setUp(self):
        from .test_apify_output import ApifyOutputTests
        ApifyOutputTests.setUp(self)

    def test_active_table_does_not_calculate_discarded_legacy_rows(self):
        with patch('repricer.views._filtered_listings', side_effect=AssertionError('discarded legacy table')):
            response = self.client.get(reverse('repricer:dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['active_batch'], self.batch)
        self.assertEqual(response.context['summary']['total'], 2)
        self.assertEqual(response.context['summary']['unmatched'], 1)
        self.assertEqual(response.context['summary']['drafted'], 0)
        self.assertEqual(response.context['summary']['found'], 0)
        self.assertEqual(len(response.context['monitored']), 2)
