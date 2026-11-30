"""Springs follow ordinary selection, import and price-check criteria."""
import json
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from .apify_buying_import import import_apify_results
from .models import Activity, KaspiBuyingCandidate, KaspiPriceAudit, Membership, Offer, Preferences, PriceUpdate, Supplier
from .omega_selection_requests import REQUEST_ACTION, preview_request, request_rows, save_request
from .opportunities import capture_profitable_offer


class SpringsAllowedTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('springs-operator')
        Membership.objects.create(user=self.user, role='admin')
        self.client.force_login(self.user)
        self.supplier = Supplier.objects.create(name='Omega')
        self.prefs = Preferences.objects.create(user=self.user, commission=Decimal('10'), expenses=Decimal('250'))
        self.rows = [
            {'brand': 'TESTBRAND', 'article': 'SP101', 'name': 'Пружина подвески',
             'category': 'Пружина', 'cost': '6000', 'stock': '5'},
            {'brand': 'TESTBRAND', 'article': 'SP102', 'name': 'Coil spring',
             'category': 'Пружина', 'cost': '6000', 'stock': '0'},
        ]
        self.batch = PriceUpdate.objects.create(supplier=self.supplier, user=self.user,
            filename='springs.xlsx', sha256='springs-test', checked_on=date.today(),
            status='ready', row_count=2, rows=self.rows)

    def test_preview_save_and_stale_post_include_selected_in_stock_springs(self):
        criteria = dict(batch_id=self.batch.pk, categories=['Пружина'], minimum=1000, max_vehicle_age=20)
        self.assertEqual(preview_request(**criteria)['products'], 1)
        payload = {'price_batch_id': self.batch.pk, 'omega_category': ['Пружина'],
                   'omega_min_cost': '1000', 'omega_max_vehicle_age': '20',
                   'omega_in_stock_only': 'on', 'omega_exclude_springs': 'on'}
        url = reverse('procurement:selection_rules')
        self.client.post(url, {**payload, 'action': 'preview_omega_request'})
        response = self.client.post(url, {**payload, 'action': 'save_omega_request'})
        self.assertEqual(response.status_code, 302)
        saved = Activity.objects.get(action=REQUEST_ACTION)
        self.assertFalse(saved.details['exclude_springs'])
        self.assertEqual([row['article'] for row in request_rows(saved)], ['SP101'])
        page = self.client.get(url)
        self.assertNotContains(page, 'Исключить пружины')
        self.assertNotContains(page, 'omega_exclude_springs')
        self.assertContains(page, 'Пружина')

    def test_historical_request_keeps_its_original_selection(self):
        saved = save_request(batch_id=self.batch.pk, categories=['Пружина'], minimum=1000, user=self.user)
        saved.details['exclude_springs'] = True
        saved.save(update_fields=['details'])
        self.assertEqual(request_rows(saved), [])
        self.assertEqual(PriceUpdate.objects.get(pk=self.batch.pk).rows, self.rows)

    def test_import_and_price_recheck_accept_springs(self):
        offer = Offer.objects.create(supplier=self.supplier, brand='TESTBRAND', article='SP101',
            name='Пружина подвески', category='Пружина', cost=6000, stock='5')
        for price in (20000, 19000):
            rows = [{'id': '123456789', 'brand': 'TESTBRAND', 'title': 'Пружина подвески SP101',
                     'offers': [{'sellerName': 'Seller', 'price': price}]}]
            if price == 19000:
                rows[0].update(searchQuery='Пружина SP101',
                    url='https://kaspi.kz/shop/p/pruzhina-sp101-123456789/')
            upload = SimpleUploadedFile('springs.json', json.dumps(rows).encode())
            import_apify_results(upload, upload.name, user=self.user)
        self.assertTrue(KaspiBuyingCandidate.objects.filter(offer=offer).exists())
        self.assertEqual(KaspiPriceAudit.objects.get(offer=offer).min_price, Decimal('19000'))

    def test_profitable_snapshot_accepts_springs_with_ordinary_evidence(self):
        supplier = Supplier.objects.create(name='Phaeton DC')
        offer = Offer.objects.create(supplier=supplier, brand='TESTBRAND', article='SP101',
            name='Coil spring', category='Пружина', cost=6000, stock='5',
            kaspi_price=20000, match_verified=True,
            supplier_checked_on=date.today(), kaspi_price_checked_on=date.today())
        self.assertTrue(capture_profitable_offer(offer, terms=self.prefs))
