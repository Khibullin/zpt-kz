from copy import deepcopy
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from repricer.models import KaspiCardEvidence, KaspiWorkReport
from repricer.tests import test_pc_collector as pc


class CardEvidenceTests(TestCase):
    setUp=pc.PCCollectorTests.setUp
    post=pc.PCCollectorTests.post

    def evidence_payload(self):
        return {'batch_id':self.batch.pk,'source_sha256':self.batch.file_sha256,
                'status':'card_evidence','cards':[{
                    'card_id':'123456789','source_url':'https://kaspi.kz/shop/p/filter-123456789/',
                    'body_sha256':'b'*64,'checked_at':timezone.now().isoformat(),
                    'text':'Артикул производителя: test. Количество в комплекте: 2.',
                    'city_id':'750000000','http_status':200}]}

    def test_append_idempotent_no_observation_price_or_stock_writes(self):
        before=list(self.batch.repricer_active_rows.values())
        report=deepcopy(KaspiWorkReport.objects.get(batch=self.batch).rows)
        product_before=(self.product.price,self.product.stock_qty)
        listing_before=(self.listing.last_known_our_price,self.listing.last_known_kaspi_qty)
        payload=self.evidence_payload()
        result=self.post(payload)
        self.assertEqual(result.status_code,200,result.content)
        self.assertEqual(result.json()['saved_cards'],1)
        self.assertEqual(result.json()['created'],1)
        self.assertEqual(self.post(payload).json()['created'],0)
        self.assertEqual(KaspiCardEvidence.objects.count(),1)
        self.assertEqual(list(self.batch.repricer_active_rows.values()),before)
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).rows,report)
        self.product.refresh_from_db();self.listing.refresh_from_db()
        self.assertEqual((self.product.price,self.product.stock_qty),product_before)
        self.assertEqual((self.listing.last_known_our_price,self.listing.last_known_kaspi_qty),listing_before)

    def test_reject_scope_source_time_city_and_no_partial_write(self):
        base=self.evidence_payload()
        cases=[]
        p=deepcopy(base);p['cards'][0]['card_id']='999';cases.append(p)
        p=deepcopy(base);p['cards'][0]['source_url']='https://example.com/123456789/';cases.append(p)
        p=deepcopy(base);p['cards'][0]['checked_at']=(timezone.now()-timedelta(hours=7)).isoformat();cases.append(p)
        p=deepcopy(base);p['cards'][0]['body_sha256']='bad';cases.append(p)
        p=deepcopy(base);p['cards'][0]['city_id']='710000000';cases.append(p)
        p=deepcopy(base);p['cards'][0]['http_status']=403;cases.append(p)
        p=deepcopy(base);p['cards'].append(dict(p['cards'][0],card_id='999'));cases.append(p)
        for payload in cases:
            self.assertEqual(self.post(payload).status_code,400)
        self.assertEqual(KaspiCardEvidence.objects.count(),0)
