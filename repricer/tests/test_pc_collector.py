from copy import deepcopy
from datetime import timedelta
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from procurement.models import Activity
from repricer.models import KaspiActiveExportRow, KaspiWorkReport
from repricer.tests import test_monitoring as monitoring
from repricer.pc_collector import ISSUE, REVOKE


class PCCollectorTests(TestCase):
    def setUp(self):
        monitoring.MonitoringTests.setUp(self)
        for i in range(105):
            KaspiActiveExportRow.objects.create(batch=self.batch,row_number=i+4,
                master_sku='SYNTHETIC-'+str(i), product_name='Synthetic filter',
                price=5000,quantity=3,status='MISSING_LISTING')
        self.payload = monitoring.MonitoringTests.payload(self)
        self.payload['monitoring_snapshot']['products'] = [
            {'sku':r.master_sku, 'candidate_card_ids':['123456789']}
            for r in self.batch.repricer_active_rows.all()]
        initial=self.client.post(reverse('repricer:work_report'),self.payload,content_type='application/json')
        self.assertEqual(initial.status_code,200,initial.content)
        page=self.client.post(reverse('repricer:pc_settings'),{'action':'create'})
        self.token=page.context['token']
        self.headers={'HTTP_AUTHORIZATION':'Bearer '+self.token}
        self.machine=Client()

    def post(self,payload):
        return self.machine.post(reverse('repricer:pc_ingest'), payload,
            content_type='application/json',**self.headers)

    def test_scoped_auth_and_manifest(self):
        path=reverse('repricer:pc_manifest')
        self.assertEqual(self.machine.get(path).status_code,401)
        self.assertEqual(self.client.get(path).status_code,401)  # no session fallback
        manifest=self.machine.get(path,**self.headers)
        self.assertEqual(manifest.status_code,200)
        self.assertEqual(len(manifest.json()['products']),107)
        self.assertEqual(manifest.json()['city_id'],'750000000')
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post(reverse('repricer:pc_ingest'), self.payload,
            content_type='application/json', **self.headers).status_code, 200)
        # Collector key cannot log in or access ordinary price-changing views.
        self.assertEqual(self.machine.post(reverse('repricer:prepare_prices'),{},**self.headers).status_code,302)
        key=Activity.objects.get(action=ISSUE)
        self.assertNotIn(self.token, str(key.details))
        self.assertIn('no-store',manifest.headers['Cache-Control'])

    def test_full_snapshot_is_readonly_and_failed_pass_preserves_it(self):
        before=list(self.batch.repricer_active_rows.values())
        product_before=(self.product.price,self.product.stock_qty)
        listing_before=(self.listing.last_known_our_price,self.listing.last_known_kaspi_qty)
        payload=deepcopy(self.payload)
        payload['monitoring_snapshot']['offers'][1]['price_kzt']=1800
        result=self.post(payload)
        self.assertEqual(result.status_code,200,result.content)
        self.assertEqual(result.json()['saved'],107)
        self.assertIs(result.json()['prices_changed'],False)
        self.assertIs(result.json()['stocks_changed'],False)
        self.assertIs(self.post(payload).json()['changed'],False)
        saved=deepcopy(KaspiWorkReport.objects.get(batch=self.batch).rows)
        status={'batch_id':self.batch.pk,'source_sha256':self.batch.file_sha256,
                'status':'failed','complete_cards':12,'note':'Network unavailable'}
        self.assertEqual(self.post(status).status_code,200)
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).rows,saved)
        self.assertEqual(list(self.batch.repricer_active_rows.values()),before)
        self.product.refresh_from_db();self.listing.refresh_from_db()
        self.assertEqual((self.product.price,self.product.stock_qty),product_before)
        self.assertEqual((self.listing.last_known_our_price,self.listing.last_known_kaspi_qty),listing_before)

    def test_revocation_and_expired_key(self):
        key=Activity.objects.get(action=ISSUE)
        Activity.objects.filter(pk=key.pk).update(created_at=timezone.now()-timedelta(days=366))
        self.assertEqual(self.machine.get(reverse('repricer:pc_manifest'),**self.headers).status_code,401)
        Activity.objects.filter(pk=key.pk).update(created_at=timezone.now())
        self.client.post(reverse('repricer:pc_settings'),{'action':'revoke','key_id':key.pk})
        self.assertEqual(self.machine.get(reverse('repricer:pc_manifest'),**self.headers).status_code,401)

    def test_reject_old_incomplete_changed_source_and_malformed(self):
        saved=deepcopy(KaspiWorkReport.objects.get(batch=self.batch).rows)
        p=deepcopy(self.payload);p['source_sha256']='wrong'
        self.assertEqual(self.post(p).status_code,409)
        p=deepcopy(self.payload);p['monitoring_snapshot']['products'].pop()
        self.assertEqual(self.post(p).status_code,400)
        p=deepcopy(self.payload)
        for offer in p['monitoring_snapshot']['offers']:
            offer['checked_at']=(timezone.now()-timedelta(hours=7)).isoformat()
        self.assertEqual(self.post(p).status_code,400)
        self.assertEqual(self.post([]).status_code,400)
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).rows,saved)

    def test_key_creation_requires_csrf_and_private_access(self):
        client=Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(client.post(reverse('repricer:pc_settings'),{'action':'create'}).status_code,403)
        self.assertEqual(self.machine.get(reverse('repricer:pc_settings')).status_code,302)
