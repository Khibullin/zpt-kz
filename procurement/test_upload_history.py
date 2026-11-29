from copy import deepcopy
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .manual_buying_upload import import_manual_buying_upload
from .models import Activity, KaspiPriceAudit, Offer, PermanentBuyingItem, Preferences, Supplier
from .upload_history import resolve_upload_filter


class UploadHistoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('uploads-owner', 'owner@example.test', 'test')
        self.client.force_login(self.user)
        Preferences.objects.create(user=self.user, commission=Decimal('12.5'), expenses=Decimal(250))
        self.supplier = Supplier.objects.create(name='Phaeton DC')
        self.offer = Offer.objects.create(supplier=self.supplier, brand='CTR', article='CQ0300L',
            name='Рычаг передний нижний левый', cost=Decimal(15633), stock='6')
        self.payload = {'supplier': 'Phaeton DC', 'label': 'Phaeton — 10 рычагов — 29.11.2026',
            'source': 'manual_arms_20261129.json', 'checked_on': '2026-11-29',
            'supplier_pricelist': 'Phaeton.xlsx', 'supplier_pricelist_sha256': 'a' * 64,
            'rows': [{'brand': 'CTR', 'article': 'CQ0300L', 'cost': 15633, 'stock': 5,
                'source_row': 1, 'price': 19260, 'product_id': '121149084',
                'url': 'https://kaspi.kz/shop/p/ctr-rychag-podveski-cq0300l-121149084/',
                'seller': 'STELLOX'}]}

    def import_event(self, price=None, source=None):
        payload = deepcopy(self.payload)
        if price is not None:
            payload['rows'][0]['price'] = price
        if source:
            payload['source'] = source
        return import_manual_buying_upload(payload, self.user)

    def test_idempotent_import_preserves_supplier_and_records_nonqualifying_price(self):
        event = self.import_event()
        self.assertEqual(self.import_event().pk, event.pk)
        self.assertEqual(Activity.objects.filter(action='manual_buying_upload').count(), 1)
        self.assertEqual(KaspiPriceAudit.objects.count(), 1)
        self.assertFalse(PermanentBuyingItem.objects.exists())
        audit = KaspiPriceAudit.objects.get()
        self.assertEqual(audit.profit, Decimal('969.50'))
        self.assertFalse(audit.price_evidence['national_minimum_confirmed'])
        self.assertEqual(audit.identity_status, 'needs_review')
        self.offer.refresh_from_db()
        self.assertEqual((self.offer.cost, self.offer.stock, self.offer.kaspi_price), (Decimal(15633), '6', None))

    def test_failed_later_row_rolls_back_entire_batch(self):
        payload = deepcopy(self.payload)
        payload['rows'].append({**payload['rows'][0], 'article': 'MISSING'})
        with self.assertRaises(ValidationError):
            import_manual_buying_upload(payload, self.user)
        self.assertFalse(KaspiPriceAudit.objects.exists())
        self.assertFalse(Activity.objects.exists())

    def test_selected_upload_never_borrows_a_later_more_profitable_price(self):
        low = self.import_event()
        high = self.import_event(price=35000, source='other.json')
        url = reverse('procurement:dashboard')
        response = self.client.get(url, {'mode': 'best', 'supplier': self.supplier.pk, 'upload': low.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total'], 0)
        self.assertEqual(response.context['upload_summary']['total'], 1)
        self.assertContains(response, 'Доходность ниже 50%')
        response = self.client.get(url, {'mode': 'best', 'supplier': self.supplier.pk, 'upload': high.pk})
        self.assertEqual(response.context['total'], 1)
        self.assertEqual(response.context['page'][0]['kaspi_price'], Decimal(35000))
        self.assertContains(response, 'Загружено')

    def test_latest_respects_supplier_and_today_uses_kazakhstan_date(self):
        event = self.import_event()
        stamped = datetime(2026, 11, 28, 20, 30, tzinfo=dt_timezone.utc)
        Activity.objects.filter(pk=event.pk).update(created_at=stamped)
        other = Supplier.objects.create(name='Omega')
        offer = Offer.objects.create(supplier=other, brand='TEST', article='OTHER', name='Other', cost=2000)
        audit = KaspiPriceAudit.objects.get()
        audit.pk = None
        audit.offer = offer
        audit.source_filename = 'omega.json'
        audit.save()
        Activity.objects.create(user=self.user, action='manual_buying_upload', details={
            'audit_source': 'omega.json', 'label': 'Omega later'})
        factory = RequestFactory()
        with patch('procurement.upload_history.timezone.now', return_value=datetime(2026, 11, 28, 22, tzinfo=dt_timezone.utc)):
            request = factory.get('/', {'upload': 'today'})
            _, chosen = resolve_upload_filter(request, self.supplier)
            self.assertEqual([x['id'] for x in chosen], [event.pk])
            request = factory.get('/', {'upload': 'latest'})
            resolve_upload_filter(request, self.supplier)
            self.assertEqual(request.buying_upload_sources, ['manual_arms_20261129.json'])

    def test_invalid_or_other_supplier_upload_stays_empty(self):
        self.import_event(price=35000)
        response = self.client.get(reverse('procurement:dashboard'), {
            'mode': 'best', 'supplier': self.supplier.pk, 'upload': '999999'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total'], 0)
        self.assertEqual(response.context['upload_summary']['total'], 0)

    def test_admin_upload_redirects_to_the_exact_batch_and_rejects_wrong_supplier(self):
        import json
        def file():
            return SimpleUploadedFile('manual.json', json.dumps(self.payload).encode(), content_type='application/json')
        url = reverse('procurement:upload')
        self.assertContains(self.client.get(url), '<option value="manual_buying">', html=False)
        result = self.client.post(url, {'kind': 'manual_buying', 'supplier': 'Omega',
            'checked_on': '2026-11-29', 'file': file()})
        self.assertEqual(result.status_code, 400)
        self.assertFalse(KaspiPriceAudit.objects.exists())
        result = self.client.post(url, {'kind': 'manual_buying', 'supplier': 'Phaeton DC',
            'checked_on': '2026-11-29', 'file': file()})
        event = Activity.objects.get(action='manual_buying_upload')
        self.assertRedirects(result, reverse('procurement:dashboard') +
            f'?supplier={self.supplier.pk}&mode=best&upload={event.pk}')
