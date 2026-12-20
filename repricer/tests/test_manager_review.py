"""Manager decisions, identity refreshes and price-only XLSX export."""
from copy import deepcopy
from datetime import timedelta
from io import BytesIO
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from procurement.models import Activity
from repricer.models import KaspiWorkReport
from repricer.price_upload import price_plan
from repricer.tests import test_work_report as work_tests
from repricer.tests import test_price_upload as price_tests


class ManagerReviewTests(TestCase):
    setUp = price_tests.KaspiPriceUploadTests.setUp
    verified = price_tests.KaspiPriceUploadTests.verified
    ready = price_tests.KaspiPriceUploadTests.ready
    file = price_tests.KaspiPriceUploadTests.file
    page = price_tests.KaspiPriceUploadTests.page
    download = price_tests.KaspiPriceUploadTests.download
    payload = work_tests.WorkReportTests.payload

    def observe(self, payload=None):
        self.ready()
        Activity.objects.filter(action='repricer_manager_review').delete()
        payload = payload or self.payload()
        payload['source_sha256'] = self.batch.file_sha256
        result = self.client.post(reverse('repricer:work_report'), payload, content_type='application/json')
        self.assertEqual(result.status_code, 200, result.content)
        return payload

    def decide(self, action='review_confirm', offer=None, **values):
        page = self.page()
        item = next(i for i in page.context['plan'] if i['id'] == self.active.pk)
        data = {'plan_token': page.context['plan_token'], 'action': action, 'row_id': self.active.pk,
                'offer_' + str(self.active.pk): offer or item['selected_offer_key'],
                'manual_' + str(self.active.pk): '',
                'our_pack_' + str(self.active.pk): '1', 'competitor_pack_' + str(self.active.pk): '1'}
        data.update(values)
        return self.client.post(reverse('repricer:prepare_prices'), data, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def item(self):
        return next(i for i in price_plan(self.batch, self.staff) if i['id'] == self.active.pk)

    def test_work_verification_does_not_imply_manager_approval(self):
        self.observe()
        self.assertTrue(self.item()['reason'])
        self.assertFalse(self.page().context['eligible'])
        output = self.download(self.page())
        self.assertIn('Content-Disposition', output)  # Explicit checkbox selection is sufficient.
        self.assertFalse(Activity.objects.filter(action='repricer_manager_review').exists())

    def test_confirm_then_export_preserves_every_other_cell(self):
        self.observe()
        response = self.decide()
        self.assertEqual(response.status_code, 200, response.content)
        item = self.item()
        self.assertTrue(item['manager_confirmed'])
        self.assertEqual(item['final'], 2134)
        event = Activity.objects.get(action='repricer_manager_review')
        self.assertEqual(event.user, self.staff)
        self.assertEqual(event.details['offer']['seller'], 'Other shop')
        output = self.download(self.page())
        self.assertEqual(output.status_code, 200)
        original, changed = load_workbook(self.file()), load_workbook(BytesIO(output.content))
        for before, after in zip(original, changed):
            for row in before:
                for cell in row:
                    expected = 2134 if before == original.active and cell.coordinate == 'D2' else cell.value
                    self.assertEqual(after[cell.coordinate].value, expected)
        self.active.refresh_from_db()
        self.assertEqual(self.active.price, 2700)

    def test_price_refresh_keeps_approval_but_card_or_facts_change_invalidates(self):
        payload = self.observe()
        self.decide()
        report = KaspiWorkReport.objects.get(batch=self.batch)
        row = report.rows[str(self.active.pk)]
        row['offers'][0]['price'] = 2000
        report.save()
        self.assertTrue(self.item()['manager_confirmed'])
        self.assertEqual(self.item()['final'], 1940)
        row['offers'][0]['title'] = 'Другое исполнение'
        report.save()
        self.assertFalse(self.item()['manager_confirmed'])
        self.assertTrue(self.item()['reason'])

    def test_changed_seller_cannot_inherit_approval(self):
        self.observe(); self.decide()
        report = KaspiWorkReport.objects.get(batch=self.batch)
        report.rows[str(self.active.pk)]['offers'][0]['seller_id'] = 'new-shop'
        report.save()
        self.assertFalse(self.item()['manager_confirmed'])

    def test_choose_nonminimum_offer_and_reject_wrong_product(self):
        payload = self.payload()
        payload['rows'][0]['offers'].append({**payload['rows'][0]['offers'][0],
            'seller': 'Cheaper wrong part', 'seller_id': 'wrong', 'price': 1000,
            'url': 'https://kaspi.kz/shop/p/wrong-123456780/'})
        self.observe(payload)
        wrong = next(o for o in self.item()['offers'] if o['seller_id'] == 'wrong')
        self.assertEqual(self.decide('review_reject', wrong['key']).status_code, 200)
        self.assertEqual(self.item()['minimum'], 2201)
        self.assertFalse(self.page().context['eligible'])
        self.assertEqual(self.decide().status_code, 200)
        self.assertEqual(self.item()['final'], 2134)

    def test_keep_clears_manual_and_persists(self):
        self.observe()
        self.decide('review_manual', **{'manual_' + str(self.active.pk): '2000'})
        self.assertEqual(self.item()['final'], 2000)
        self.assertEqual(self.decide('review_keep').status_code, 200)
        self.assertEqual(self.item()['final'], 2700)
        self.assertIsNone(self.item()['manual_price'])
        self.assertEqual(self.item()['decision_label'], 'Наша цена сохранена')

    def test_manual_without_competitor_and_safety_floors(self):
        self.observe()
        report = KaspiWorkReport.objects.get(batch=self.batch)
        report.rows[str(self.active.pk)]['status'] = 'not_found'
        report.rows[str(self.active.pk)]['offers'] = []
        report.save()
        self.assertEqual(self.decide('review_manual', **{'manual_' + str(self.active.pk): '2000'}).status_code, 200)
        self.assertEqual(self.item()['final'], 2000)
        self.decide('review_manual', **{'manual_' + str(self.active.pk): '1000'})
        self.assertEqual(self.item()['final'], 2700)
        self.assertTrue(self.item()['reason'])
        self.decide('review_manual', **{'manual_' + str(self.active.pk): '3000'})
        self.assertEqual(self.item()['final'], 2700)

    def test_stale_offer_rejected_and_missing_manual_does_not_write(self):
        self.observe()
        before = Activity.objects.count()
        self.assertEqual(self.decide('review_manual').status_code, 400)
        self.assertEqual(Activity.objects.count(), before)
        report = KaspiWorkReport.objects.get(batch=self.batch)
        report.rows[str(self.active.pk)]['offers'][0]['checked_at'] = (timezone.now() - timedelta(days=7)).isoformat()
        report.save()
        self.assertEqual(self.decide().status_code, 400)

    def test_full_card_facts_are_separate_and_safe(self):
        payload = self.payload()
        payload['rows'][0]['own_card'] = {'url': 'https://kaspi.kz/shop/p/own-123456781/', 'title': 'Наш товар', 'pack': '1 шт.'}
        payload['rows'][0]['offers'][0].update({'title': 'Карточка конкурента', 'manufacturer': 'OtherBrand', 'article': 'DIFFERENT', 'pack': '4 шт.'})
        self.observe(payload)
        page = self.page()
        page = self.client.get(reverse('repricer:comparison', args=[self.active.pk]))
        self.assertContains(page, 'Карточка конкурента')
        self.assertContains(page, 'OtherBrand')
        self.assertEqual(self.item()['own_card']['pack'], '1 шт.')
        self.assertEqual(self.item()['offers'][0]['pack'], '4 шт.')
        payload['rows'][0]['own_card']['photo'] = 'javascript:alert(1)'
        response = self.client.post(reverse('repricer:work_report'), payload, content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_price_only_import_preserves_card_facts_and_manager_decision(self):
        payload = self.payload()
        payload['rows'][0]['own_card'] = {'url': 'https://kaspi.kz/shop/p/own-123456781/', 'title': 'Наш товар'}
        payload['rows'][0]['offers'][0]['title'] = 'Точное исполнение'
        self.observe(payload)
        self.assertEqual(self.decide().status_code, 200)
        new = self.payload(2100)
        new['source_sha256'] = self.batch.file_sha256
        result = self.client.post(reverse('repricer:work_report'), new, content_type='application/json')
        self.assertEqual(result.status_code, 200)
        self.assertTrue(self.item()['manager_confirmed'])
        self.assertEqual(self.item()['offers'][0]['title'], 'Точное исполнение')
        self.assertEqual(self.item()['final'], 2037)
