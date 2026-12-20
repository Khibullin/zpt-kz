from copy import deepcopy
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from repricer.models import KaspiMonitoringSnapshot
from repricer.tests.test_monitoring import MonitoringTests


class MonitoringHistoryTests(TestCase):
    setUp = MonitoringTests.setUp
    payload = MonitoringTests.payload
    send = MonitoringTests.send
    page = MonitoringTests.page

    def at_time(self, payload, when, competitor_price):
        result = deepcopy(payload)
        for card in result['monitoring_snapshot']['cards']:
            card['checked_at'] = when.isoformat()
        for offer in result['monitoring_snapshot']['offers']:
            offer['checked_at'] = when.isoformat()
            if offer['merchant_id'] == 'other':
                offer['price_kzt'] = competitor_price
        return result

    def test_two_runs_keep_dates_prices_and_original_stock(self):
        baseline = list(self.batch.repricer_active_rows.values())
        first = self.at_time(self.payload(), timezone.now() - timedelta(hours=2), 2000)
        self.assertEqual(self.send(first).status_code, 200)
        self.assertEqual(self.send(first).json()['changed'], False)
        self.assertEqual(KaspiMonitoringSnapshot.objects.count(), 1)
        panel = self.page().context
        self.assertIsNone(panel['history']['previous_at'])
        second = self.at_time(first, timezone.now() - timedelta(minutes=10), 2800)
        self.assertEqual(self.send(second).status_code, 200)
        panel = self.page().context
        item = next(i for i in panel['plan'] if i['id'] == self.active.pk)
        self.assertEqual(item['previous_monitoring']['best']['price'], 2000)
        self.assertEqual(item['new_monitoring']['best']['price'], 2800)
        self.assertEqual(item['previous_monitoring']['own_price'], 2700)
        self.assertEqual(item['price_relation'], 'ours_cheaper')
        self.assertEqual(item['comparison_difference'], 100)
        self.assertLess(panel['history']['previous_at'], panel['history']['current_at'])
        self.assertEqual(KaspiMonitoringSnapshot.objects.count(), 2)
        self.assertEqual(list(self.batch.repricer_active_rows.values()), baseline)
        self.assertEqual(self.send(first).status_code, 400)
        self.assertEqual(KaspiMonitoringSnapshot.objects.count(), 2)

    def test_raw_cheaper_filter_does_not_confirm_or_enable_export(self):
        self.assertEqual(self.send(self.payload()).status_code, 200)
        page = self.page()
        item = next(i for i in page.context['plan'] if i['id'] == self.active.pk)
        self.assertEqual(item['price_relation'], 'cheaper')
        self.assertTrue(item['comparison_unconfirmed'])
        self.assertFalse(item['competitor_cheaper'])
        self.assertTrue(item['display_cheaper'])
        self.assertEqual(item['new_monitoring']['best']['preorder'], 14)
        self.assertFalse(page.context['eligible'])
        self.assertGreater(page.context['cheaper_count'], 0)
        self.assertContains(page, 'Предзаказ 14 дн.')
        detail = self.client.get(reverse('repricer:comparison', args=[self.active.pk]),
                                 {'price_view': 'cheaper', 'review': 'review', 'cheaper_first': '1'})
        self.assertIn('price_view=cheaper', detail.context['list_url'])
        self.assertContains(detail, 'name="list_price_view" value="cheaper"', html=False)

    def test_equal_and_no_offer_are_distinct(self):
        payload = self.payload()
        payload['monitoring_snapshot']['offers'][1]['price_kzt'] = 2700
        self.assertEqual(self.send(payload).status_code, 200)
        panel = self.page().context
        item = next(i for i in panel['plan'] if i['id'] == self.active.pk)
        self.assertEqual(item['price_relation'], 'equal')
        self.assertEqual(item['comparison_difference'], 0)
        self.assertEqual(sum(panel['history']['counts'].values()), len(panel['plan']))
