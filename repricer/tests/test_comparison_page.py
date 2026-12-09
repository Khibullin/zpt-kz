"""Separate comparison pages preserve the list and its export safety rules."""
from django.test import TestCase
from django.urls import reverse
from procurement.models import Activity
from . import test_price_upload as fixtures


class RepricerComparisonPageTests(TestCase):
    setUp = fixtures.KaspiPriceUploadTests.setUp
    verified = fixtures.KaspiPriceUploadTests.verified
    ready = fixtures.KaspiPriceUploadTests.ready
    page = fixtures.KaspiPriceUploadTests.page
    file = fixtures.KaspiPriceUploadTests.file

    def test_detail_is_separate_and_returns_to_filter_and_product(self):
        self.ready()
        url = reverse('repricer:comparison', args=[self.active.pk])
        listing = self.client.get(reverse('repricer:dashboard') + '?review=review')
        self.assertContains(listing, url + '?review=review')
        self.assertNotRegex(listing.content.decode(), r'<form[^>]*data-review-form=')
        detail = self.client.get(url + '?review=review')
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, '<th>Параметр</th>', html=True)
        self.assertContains(detail, '<th>Наш товар</th>', html=True)
        self.assertContains(detail, '<th>Конкурент Kaspi</th>', html=True)
        self.assertIn('?review=review#row-' + str(self.active.pk), detail.context['list_url'])

    def test_save_stays_on_comparison_and_does_not_change_original_price(self):
        self.ready()
        detail = self.client.get(reverse('repricer:comparison', args=[self.active.pk]))
        response = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': detail.context['kaspi_price_panel']['plan_token'],
            'action': 'review_manual', 'row_id': self.active.pk, 'detail_row': self.active.pk,
            'list_filter': 'review', 'manual_' + str(self.active.pk): '2000'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 200)
        panel = response.json()['panel']
        self.assertIn('class="eep-fields"', panel)
        self.assertIn('Ручная цена сохранена', panel)
        self.assertNotIn('class="repricer-table"', panel)
        self.active.refresh_from_db()
        self.assertEqual(self.active.price, 2700)
        self.assertTrue(Activity.objects.filter(action='repricer_manager_review', user=self.staff).exists())

    def test_invalid_manual_keeps_detail_and_does_not_save_decision(self):
        self.ready()
        detail = self.client.get(reverse('repricer:comparison', args=[self.active.pk]))
        before = Activity.objects.count()
        result = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': detail.context['kaspi_price_panel']['plan_token'],
            'action': 'review_manual', 'row_id': self.active.pk, 'detail_row': self.active.pk,
            'manual_' + str(self.active.pk): ''}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(result.status_code, 400)
        self.assertIn('class="eep-fields"', result.json()['panel'])
        self.assertEqual(Activity.objects.count(), before)

    def test_unknown_row_and_unauthenticated_access(self):
        self.ready()
        self.assertEqual(self.client.get(reverse('repricer:comparison', args=[9999999])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('repricer:comparison', args=[self.active.pk])).status_code, 302)
