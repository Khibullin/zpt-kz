from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from repricer.models import KaspiWorkReport
from repricer.price_upload import price_plan
from repricer.tests import test_price_upload as legacy


class MonitoringStatusTests(TestCase):
    setUp = legacy.KaspiPriceUploadTests.setUp
    ready = legacy.KaspiPriceUploadTests.ready
    verified = legacy.KaspiPriceUploadTests.verified
    file = legacy.KaspiPriceUploadTests.file
    page = legacy.KaspiPriceUploadTests.page

    def payload(self, state='blocked'):
        return {'batch_id': self.batch.pk, 'source_sha256': self.batch.file_sha256,
                'rows': [], 'monitoring': {'status': state,
                'note': 'Нет доступа к предложениям Kaspi.',
                'checked_at': timezone.now().isoformat()}}

    def post(self, payload):
        return self.client.post(reverse('repricer:work_report'), payload,
                                content_type='application/json')

    def test_unchecked_rows_are_not_empty_market_and_filter_returns_to_same_row(self):
        page = self.page()
        self.assertEqual(page.context['manager_counts']['unverified'], 2)
        self.assertEqual(page.context['manager_counts']['no_competitors'], 0)
        self.assertContains(page, 'Не проверено · 2')
        self.assertContains(page, 'Без конкурентов · 0')
        self.assertEqual(page.context['plan'][0]['decision_label'], 'Не проверено')
        detail = self.client.get(reverse('repricer:comparison', args=[self.active.pk]) + '?review=unverified')
        self.assertContains(detail, '?review=unverified#row-')
        self.assertContains(detail, 'Мониторинг не выполнен')

    def test_access_failure_is_bound_to_source_and_preserves_saved_rows_and_percent(self):
        saved = {'status': 'unconfirmed', 'offers': [], 'note': 'Previous evidence'}
        report = KaspiWorkReport.objects.create(batch=self.batch, discount_percent=Decimal('2.5'),
                                               rows={str(self.active.pk): saved})
        payload = self.payload()
        wrong = deepcopy(payload); wrong['source_sha256'] = 'wrong'
        self.assertEqual(self.post(wrong).status_code, 400)
        self.assertEqual(self.post(payload).status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.rows, {str(self.active.pk): saved})
        self.assertEqual(report.discount_percent, Decimal('2.5'))
        self.assertEqual(report.monitoring['status'], 'blocked')
        page = self.page()
        self.assertContains(page, 'Мониторинг не выполнен: Нет доступа к предложениям Kaspi.')
        self.assertFalse(page.context['eligible'])
        self.active.refresh_from_db()
        self.assertEqual((self.active.price, self.active.quantity), (2700, 5))

    def test_cannot_mark_incomplete_monitoring_completed(self):
        self.assertEqual(self.post(self.payload('completed')).status_code, 400)
        self.assertFalse(KaspiWorkReport.objects.filter(batch=self.batch).exists())

    def test_empty_market_requires_dated_observation_and_differs_from_not_found(self):
        payload = {'batch_id': self.batch.pk, 'source_sha256': self.batch.file_sha256,
                   'rows': [{'row_id': self.active.pk, 'status': 'no_competitors',
                             'offers': [], 'note': 'Проверен список продавцов: только наш магазин.'}]}
        self.assertEqual(self.post(payload).status_code, 400)
        payload['rows'][0]['checked_at'] = timezone.now().isoformat()
        self.assertEqual(self.post(payload).status_code, 200)
        self.assertEqual(price_plan(self.batch, self.staff)[0]['decision_label'], 'Без конкурентов')
        payload['rows'][0]['status'] = 'not_found'
        self.assertEqual(self.post(payload).status_code, 200)
        item = price_plan(self.batch, self.staff)[0]
        self.assertEqual(item['decision_label'], 'Не найдено')
        self.assertFalse(item['filter_no_competitors'])
        payload['rows'][0]['checked_at'] = (timezone.now() - timedelta(days=10)).isoformat()
        self.assertEqual(self.post(payload).status_code, 200)
        self.assertEqual(price_plan(self.batch, self.staff)[0]['decision_label'], 'Не проверено')

    def test_monitoring_state_validates_time_and_never_rolls_back_to_old_failure(self):
        payload = self.payload('running')
        self.assertEqual(self.post(payload).status_code, 200)
        payload['monitoring']['status'] = 'blocked'
        payload['monitoring']['checked_at'] = (timezone.now() - timedelta(days=1)).isoformat()
        self.assertEqual(self.post(payload).status_code, 400)
        payload['monitoring']['checked_at'] = (timezone.now() + timedelta(days=1)).isoformat()
        self.assertEqual(self.post(payload).status_code, 400)
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).monitoring['status'], 'running')

    def test_original_download_never_claims_repricing_file_is_ready(self):
        page = self.ready()
        response = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': page.context['plan_token'], 'action': 'download_source'})
        self.assertEqual(response['X-Kaspi-Changed'], '0')
        page = self.page()
        self.assertContains(page, 'Скачан исходный ACTIVE без изменения цен.')
        self.assertNotContains(page, 'Файл подготовлен:')
