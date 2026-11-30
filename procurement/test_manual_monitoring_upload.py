import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from .models import Activity, KaspiPriceAudit, Offer, Preferences, Supplier
from .manual_monitoring_upload import import_manual_monitoring_upload


class ManualMonitoringTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('monitor', '', 'test')
        self.client.force_login(self.user)
        Preferences.objects.create(user=self.user, commission=Decimal('12.5'), expenses=250)
        self.supplier = Supplier.objects.create(name='Omega')
        self.payload = json.loads((Path(__file__).parent/'data/manual_omega_stabilizers_20261130.json').read_text())
        for row in self.payload['rows']:
            Offer.objects.create(pk=row['offer_id'], supplier=self.supplier, brand=row['brand'],
                article=row['article'], name=row['name'], description='OLD DESCRIPTION', applicability='OLD FITMENT', cost=9999, stock='99')

    def test_actual_batch_preserves_prices_and_shows_all_outcomes_with_exact_links(self):
        event = import_manual_monitoring_upload(self.payload, self.user)
        self.assertEqual(import_manual_monitoring_upload(self.payload, self.user).pk, event.pk)
        self.assertEqual(KaspiPriceAudit.objects.count(), 19)
        self.assertEqual(event.details['eligible'], 3)
        self.assertEqual(event.details['unconfirmed'], 13)
        self.assertEqual(event.details['fitment_review_count'], 8)
        self.assertFalse(Offer.objects.exclude(cost=9999, stock='99').exists())
        response = self.client.get(reverse('procurement:dashboard'), {'mode':'best', 'upload':event.pk, 'supplier':self.supplier.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total'],32)
        self.assertEqual(response.context['upload_summary']['total'],32)
        self.assertEqual(response.context['upload_summary']['eligible'],3)
        self.assertContains(response,'Не подтверждена',count=13)
        self.assertNotContains(response,'OLD FITMENT')
        self.assertContains(response,'>Просмотр</button>',count=32)
        self.assertEqual(len(response.context['upload_summary']['fitment_review']),8)
        for row in self.payload['rows']:
            response = self.client.get(reverse('procurement:comparison',args=[row['offer_id']]), {'apify_source':self.payload['source']})
            self.assertEqual(response.status_code,200, row['article'])
            self.assertNotContains(response,'OLD DESCRIPTION')
            self.assertNotContains(response,'OLD FITMENT')
            if row['status']!='observed':
                self.assertIsNone(response.context['kaspi_price'])
                self.assertContains(response,row['reason'])
            else:
                self.assertEqual(response.context['kaspi_price'],Decimal(row['price']))
                self.assertEqual(response.context['omega_price'],Decimal(row['cost']))
        for row in self.payload['rows']:
            if row['status'] in ('brand_review', 'observed'):
                response=self.client.get(reverse('procurement:detail',args=[row['offer_id']]), {'apify_source':self.payload['source']})
                self.assertEqual(response.status_code,200)
                self.assertNotContains(response,'OLD DESCRIPTION')
                self.assertNotContains(response,'OLD FITMENT')
                self.assertEqual(response.context['kaspi_price'], Decimal(row['price']) if row['status']=='observed' else None)

    def test_rejects_higher_price_wrong_brand_and_wrong_offer_atomically(self):
        for mutation in ('price','brand','offer_id'):
            payload=deepcopy(self.payload)
            row=payload['rows'][0]
            if mutation=='price':row['price']+=1
            if mutation=='brand':next(c for c in row['candidate_cards'] if c['comparable'])['brand']='OTHER'
            if mutation=='offer_id':row['offer_id']=999999
            with self.assertRaises(ValidationError):import_manual_monitoring_upload(payload,self.user)
            self.assertEqual(KaspiPriceAudit.objects.count(),0)
            self.assertEqual(Activity.objects.count(),0)

    def test_pending_only_history_and_no_old_price_borrowing(self):
        original=import_manual_monitoring_upload(self.payload,self.user)
        row=deepcopy(next(r for r in self.payload['rows'] if r['status']=='observed'))
        row.update(status='not_found',reason='Нет подтверждённой цены',price=None)
        payload={**self.payload,'source':'later_pending.json','rows':[row]}
        event=import_manual_monitoring_upload(payload,self.user)
        response=self.client.get(reverse('procurement:dashboard'), {'mode':'best','upload':event.pk})
        self.assertEqual(response.context['total'],1)
        self.assertIsNone(response.context['page'][0]['kaspi_price'])
        response=self.client.get(reverse('procurement:comparison',args=[row['offer_id']]), {'apify_source':payload['source']})
        self.assertEqual(response.status_code,200)
        self.assertIsNone(response.context['kaspi_price'])
        self.assertEqual(KaspiPriceAudit.objects.count(),19)
