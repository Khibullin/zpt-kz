"""Retiring monitoring prevents external requests, including old saved links."""
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from repricer import apify_client as api
from repricer.models import KaspiApifyRun
from . import test_apify_output as fixtures


@override_settings(APIFY_ENABLED=False, APIFY_API_TOKEN='unused-test-token')
class DisabledApifyClientTests(SimpleTestCase):
    def test_token_cannot_reenable_external_requests(self):
        self.assertFalse(api.configured())
        with patch.object(api.requests, 'request') as send:
            for method in ('GET', 'POST'):
                with self.assertRaisesMessage(api.ApifyError, 'Apify отключён'):
                    api.request(method, 'acts/example/runs')
            send.assert_not_called()


@override_settings(APIFY_ENABLED=False, APIFY_API_TOKEN='unused-test-token')
class DisabledApifyDashboardTests(TestCase):
    setUp = fixtures.ApifyOutputTests.setUp

    def test_old_start_link_does_not_create_run_or_contact_provider(self):
        with patch.object(api, 'start_run') as start:
            response = self.client.post(reverse('repricer:apify_start'), {
                'authorize_charge': 'yes', 'max_charge_usd': '1', 'scope': 'all',
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('repricer:dashboard'))
        start.assert_not_called()
        self.assertFalse(KaspiApifyRun.objects.exists())

    def test_dashboard_skips_input_preparation_and_keeps_results(self):
        from repricer.apify_output import import_apify_result
        import_apify_result([{
            'id': '141407587', 'url': self.listing.public_url,
            'title': self.product.title, 'city': 'Almaty',
            'offers': [{'sellerId': 'competitor', 'sellerName': 'Other', 'price': 2200}],
        }], self.batch, filename='manual.json', captured_at=timezone.now())
        with patch('repricer.apify_json.export_units') as export:
            response = self.client.get(reverse('repricer:dashboard'))
        self.assertEqual(response.status_code, 200)
        export.assert_not_called()
        self.assertContains(response, 'Work')
        self.assertContains(response, 'name="kaspi_file"')
        self.assertNotContains(response, 'name="apify_output"')
        self.assertNotContains(response, 'Открыть Apify')
        self.assertEqual(sum(p['minimum'] is not None for p in response.context['kaspi_price_panel']['plan']), 1)
        self.assertEqual(len(response.context['kaspi_price_panel']['plan']), 2)
        self.active.refresh_from_db()
        self.assertEqual(self.active.competitor_min_price, 2200)
        self.assertEqual(self.active.price, 2700)
