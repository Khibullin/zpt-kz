"""Explicit human saves must survive readback and subsequent automated work."""
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase, RequestFactory
from django.utils import timezone

from .models import Supplier, Offer, KaspiPriceAudit, BuyingComparisonMaterial, Activity
from .comparison_clipboard import _save_screenshot_fields
from .comparison_screenshot_ai import manual_confirmation_applies


class ManualConfirmationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username='manual-reviewer')
        supplier = Supplier.objects.create(name='Phaeton DC')
        self.offer = Offer.objects.create(supplier=supplier, brand='PARTS-MALL',
            article='PXCLA-075', name='Стойка стабилизатора', cost=Decimal('1953'), stock='10')
        self.audit = KaspiPriceAudit.objects.create(offer=self.offer, source_filename='manual.json',
            product_id='179444867', card_url='https://kaspi.kz/shop/p/part-179444867/',
            min_price=Decimal('6701'), cost_snapshot=Decimal('1953'),
            commission_snapshot=Decimal('12.5'), expenses_snapshot=Decimal('250'),
            profit=Decimal('3660.38'), roi=Decimal('187.4234'),
            minimum_review_status='confirmed', minimum_reviewed_at=timezone.now(),
            minimum_review_evidence={'scope': 'kazakhstan'},
            price_evidence={'supplier_pricelist': 'price.xlsx', 'application': 'Не подтверждена'})
        self.material = BuyingComparisonMaterial.objects.create(offer=self.offer,
            source_filename='manual.json', kaspi_product_id='179444867',
            kaspi_data={'manual_screenshots': ['data:image/jpeg;base64,test']})
        self.payload = {'name': 'Стойка стабилизатора PMC PARTS MALL PXCLA-075',
            'brand': 'PMC PARTS MALL', 'article': 'PXCLA-075',
            'screenshot_price': '6701 ₸', 'screenshot_product_id': '179444867'}
        self.request = RequestFactory().post('/confirm/')
        self.request.user = self.user

    def save(self, **kwargs):
        return _save_screenshot_fields(self.request, self.offer, self.material, self.payload, **kwargs)

    def test_explicit_alias_confirmation_persists_identity_fields_and_price(self):
        self.assertEqual(self.save().status_code, 200)
        self.audit.refresh_from_db(); self.material.refresh_from_db(); self.offer.refresh_from_db()
        self.assertEqual(self.audit.identity_status, 'verified')
        self.assertEqual(self.material.kaspi_data['brand'], 'PMC PARTS MALL')
        self.assertEqual(self.material.kaspi_data['manual_confirmed_by'], self.user.pk)
        self.assertEqual(self.material.kaspi_status, 'manual_verified')
        self.assertEqual(self.audit.min_price, Decimal('6701'))
        self.assertEqual(self.audit.profit, Decimal('3660.38'))
        self.assertEqual(self.offer.brand, 'PARTS-MALL')
        self.assertEqual(self.offer.cost, Decimal('1953'))
        self.assertEqual(self.audit.price_evidence['application'], 'Не подтверждена')
        self.assertEqual(self.audit.minimum_review_status, 'confirmed')
        self.assertTrue(manual_confirmation_applies(self.material, self.audit))

    def test_automatic_brand_mismatch_still_does_not_save(self):
        self.assertEqual(self.save(automatic=True).status_code, 400)
        self.audit.refresh_from_db()
        self.assertEqual(self.audit.identity_status, 'needs_review')

    def test_automatic_ocr_cannot_replace_existing_manual_decision(self):
        self.save(); self.material.refresh_from_db(); self.audit.refresh_from_db()
        previous = self.material.kaspi_data.copy()
        self.payload.update(brand='Different OCR', article='WRONG', screenshot_price='2000')
        self.assertEqual(self.save(automatic=True).status_code, 200)
        self.material.refresh_from_db(); self.audit.refresh_from_db()
        self.assertEqual(self.material.kaspi_data, previous)
        self.assertEqual(self.audit.min_price, Decimal('6701'))
        self.assertEqual(self.audit.identity_status, 'verified')

    def test_reviewed_article_difference_is_recorded_only_for_this_card(self):
        other = KaspiPriceAudit.objects.create(offer=self.offer, source_filename='other.json',
            product_id='999999999', min_price=Decimal('6000'), cost_snapshot=Decimal('1953'),
            commission_snapshot=Decimal('12.5'), expenses_snapshot=Decimal('250'),
            profit=Decimal('3047'), roi=Decimal('156'))
        self.payload['article'] = 'PXCLA-075 / SECOND-NUMBER'
        self.assertEqual(self.save().status_code, 200)
        self.material.refresh_from_db(); other.refresh_from_db()
        self.assertEqual(self.material.kaspi_data['article'], self.payload['article'])
        self.assertEqual(other.identity_status, 'needs_review')
        self.assertFalse(manual_confirmation_applies(self.material, other))

    def test_confirmation_without_new_price_is_still_saved(self):
        self.payload['screenshot_price'] = ''
        self.assertEqual(self.save().status_code, 200)
        self.audit.refresh_from_db()
        self.assertEqual(self.audit.identity_status, 'verified')
        self.assertEqual(self.audit.min_price, Decimal('6701'))

    def test_new_price_recalculates_but_does_not_claim_national_minimum(self):
        self.payload['screenshot_price'] = '6500'
        self.assertEqual(self.save().status_code, 200)
        self.audit.refresh_from_db()
        self.assertEqual(self.audit.profit, Decimal('3484.50'))
        self.assertEqual(self.audit.identity_status, 'verified')
        self.assertEqual(self.audit.minimum_review_status, 'needs_review')
        self.assertIsNone(self.audit.minimum_reviewed_at)

    def test_invalid_price_cannot_partially_save_identity(self):
        self.payload['screenshot_price'] = '0'
        self.assertEqual(self.save().status_code, 400)
        self.audit.refresh_from_db(); self.material.refresh_from_db()
        self.assertEqual(self.audit.identity_status, 'needs_review')
        self.assertNotIn('manual_confirmed_at', self.material.kaspi_data)

    def test_restore_old_saved_confirmations_is_idempotent_and_keeps_price_date(self):
        self.save(); self.audit.refresh_from_db()
        KaspiPriceAudit.objects.filter(pk=self.audit.pk).update(identity_status='needs_review')
        observed_at = self.audit.observed_at
        restore = import_module('procurement.migrations.0157_restore_manual_identity_confirmation').restore_confirmations
        editor = SimpleNamespace(connection=SimpleNamespace(alias='default'))
        restore(apps, editor); restore(apps, editor)
        self.audit.refresh_from_db()
        self.assertEqual(self.audit.identity_status, 'verified')
        self.assertEqual(self.audit.observed_at, observed_at)
        self.assertEqual(Activity.objects.filter(action='kaspi_manual_confirmation_restored').count(), 1)

    def test_restore_respects_a_later_deliberate_reopening(self):
        self.save()
        KaspiPriceAudit.objects.filter(pk=self.audit.pk).update(identity_status='needs_review')
        Activity.objects.create(user=self.user, action='kaspi_identity_review', details={
            'offer': self.offer.pk, 'source': 'manual.json', 'product_id': '179444867',
            'status': 'needs_review'})
        restore = import_module('procurement.migrations.0157_restore_manual_identity_confirmation').restore_confirmations
        restore(apps, SimpleNamespace(connection=SimpleNamespace(alias='default')))
        self.audit.refresh_from_db()
        self.assertEqual(self.audit.identity_status, 'needs_review')
