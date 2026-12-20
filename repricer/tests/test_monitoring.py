from copy import deepcopy
from django.urls import reverse
from django.utils import timezone
from repricer.models import KaspiWorkReport
from repricer.price_upload import price_plan
from repricer.tests.test_price_upload import KaspiPriceUploadTests
from procurement.models import Activity
from django.test import TestCase


class MonitoringTests(TestCase):
    setUp = KaspiPriceUploadTests.setUp
    ready = KaspiPriceUploadTests.ready
    verified = KaspiPriceUploadTests.verified
    page = KaspiPriceUploadTests.page
    file = KaspiPriceUploadTests.file

    def payload(self):
        now = timezone.now().isoformat()
        url = 'https://kaspi.kz/shop/p/filter-123456789/'
        rows = [self.active, self.unknown]
        offers = []
        for mid, sku, price, preorder in [
                ('30363568', self.active.master_sku, 2700, 0),
                ('other', 'other-sku', 2000, 14)]:
            offers.append(dict(card_id='123456789', card_url=url,
                merchant_id=mid, merchant_name=mid, merchant_sku=sku,
                seller_title='Filter', price_kzt=price, city_id='750000000',
                checked_at=now, preorder=preorder, delivery_days=preorder,
                offers_complete=True, is_own=False))
        return dict(batch_id=self.batch.pk, source_sha256=self.batch.file_sha256,
            monitoring_snapshot=dict(summary=dict(source_archive_sha256='a'*64),
                products=[dict(sku=r.master_sku, candidate_card_ids=['123456789']) for r in rows],
                cards=[dict(card_id='123456789', url=url, seller_count=2,
                            checked_at=now, offers_complete=True)], offers=offers))

    def send(self, payload):
        return self.client.post(reverse('repricer:work_report'), payload, content_type='application/json')

    def test_readonly_complete_and_idempotent(self):
        before_rows = list(self.batch.repricer_active_rows.values())
        before_product = (self.product.price, self.product.stock_qty)
        before_listing = (self.listing.last_known_our_price, self.listing.last_known_kaspi_qty)
        baseline = price_plan(self.batch, self.staff)
        payload = self.payload()
        response = self.send(payload)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['saved'], 2)
        report = KaspiWorkReport.objects.get(batch=self.batch)
        snap = report.rows[str(self.active.pk)]['monitoring']
        self.assertTrue(snap['own_sku_found'])
        self.assertFalse(report.rows[str(self.unknown.pk)]['monitoring']['own_sku_found'])
        self.assertEqual([o['preorder'] for o in snap['offers']], [0, 14])
        self.assertTrue(snap['offers'][0]['is_own'])
        self.assertTrue(all(not o['identity_confirmed'] for o in snap['offers']))
        self.assertEqual(self.send(payload).json()['changed'], False)
        self.assertEqual(Activity.objects.filter(action='repricer_monitoring_import').count(), 1)
        self.product.refresh_from_db(); self.listing.refresh_from_db()
        self.assertEqual(list(self.batch.repricer_active_rows.values()), before_rows)
        self.assertEqual((self.product.price, self.product.stock_qty), before_product)
        self.assertEqual((self.listing.last_known_our_price, self.listing.last_known_kaspi_qty), before_listing)
        after = price_plan(self.batch, self.staff)
        for old, new in zip(baseline, after):
            for key in ('minimum', 'new', 'final', 'reason', 'offers', 'filter_confirmed'):
                self.assertEqual(old[key], new[key], key)
        page = self.page()
        self.assertFalse(page.context['eligible'])
        self.assertEqual(page.context['monitoring']['offers'], 2)

        for text in ('Наблюдение · требует проверки', 'На нашей карточке',
                     'Требует проверки комплектности и исполнения', 'Проверить исполнение и комплектность'):
            self.assertNotContains(page, text)
        self.assertContains(page, 'Проверить нашу карточку')
        detail = self.client.get(reverse('repricer:comparison', args=[self.active.pk]))
        self.assertContains(detail, 'Предзаказ, дней')
        self.assertNotContains(detail, 'На нашей карточке')

    def test_reject_wrong_source_sku_city_or_incomplete_counts_atomically(self):
        base = self.payload()
        cases = []
        p=deepcopy(base); p['source_sha256']='b'*64; cases.append(p)
        p=deepcopy(base); p['monitoring_snapshot']['products'].pop(); cases.append(p)
        p=deepcopy(base); p['monitoring_snapshot']['products'][0]['sku']='other'; cases.append(p)
        p=deepcopy(base); p['monitoring_snapshot']['offers'][0]['city_id']='123'; cases.append(p)
        p=deepcopy(base); p['monitoring_snapshot']['cards'][0]['seller_count']=3; cases.append(p)
        p=deepcopy(base); p['monitoring_snapshot']['offers'].append(p['monitoring_snapshot']['offers'][0]); cases.append(p)
        for payload in cases:
            self.assertEqual(self.send(payload).status_code, 400)
        self.assertFalse(KaspiWorkReport.objects.exists())

    def test_preserves_existing_decisions_and_export_plan(self):
        self.ready()
        before = price_plan(self.batch, self.staff)
        response = self.send(self.payload())
        self.assertEqual(response.status_code, 200, response.content)
        after = price_plan(self.batch, self.staff)
        for old, new in zip(before, after):
            for key in ('minimum', 'new', 'final', 'reason', 'offers', 'manager_decision', 'filter_confirmed'):
                self.assertEqual(old[key], new[key], key)

    def test_access_is_private(self):
        self.client.logout()
        self.assertEqual(self.send(self.payload()).status_code, 302)

    def test_file_upload_and_later_work_report_preserve_snapshot(self):
        import json
        from django.core.files.uploadedfile import SimpleUploadedFile
        payload = self.payload()
        response = self.client.post(reverse('repricer:work_report'), {
            'monitoring_file': SimpleUploadedFile('monitoring.json', json.dumps(payload).encode(),
                                                  content_type='application/json')})
        self.assertEqual(response.status_code, 302)
        snapshot = KaspiWorkReport.objects.get(batch=self.batch).rows[str(self.active.pk)]['monitoring']
        from repricer.tests.test_work_report import WorkReportTests
        work = WorkReportTests.payload(self)
        work['rows'][0]['status'] = 'unconfirmed'
        response = self.send(work)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).rows[str(self.active.pk)]['monitoring'], snapshot)
