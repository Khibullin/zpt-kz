from decimal import Decimal
from importlib import import_module
from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from .models import Activity, EmployeeAccess, KaspiPresenceReview, Membership, Offer, OmegaPriceList, PermanentBuyingItem, Preferences, Supplier
from .presence_review import import_presence_research


class PresenceReviewTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('presence','','test')
        self.client.force_login(self.user)
        self.supplier=Supplier.objects.create(name='Omega')
        self.offer=Offer.objects.create(supplier=self.supplier,brand='FORGA',article='F123',name='Рычаг',cost=2000,stock='5',kaspi_price=99999)
        self.report=Activity.objects.create(action='manual_monitoring_checkpoint',details={})
        self.item=KaspiPresenceReview.objects.create(offer=self.offer,source_report=self.report,cost_snapshot=2100,stock_snapshot='6')
        self.url=reverse('procurement:presence_detail',args=[self.item.pk])
        Preferences.objects.create(user=self.user,commission=Decimal('12.5'),expenses=250)

    def test_queue_does_not_inherit_old_price_and_search_keeps_full_article(self):
        response=self.client.get(reverse('procurement:dashboard'),{'mode':'best','presence':'review','q':'F123'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.context['total'],1)
        self.assertNotContains(response,'99999')
        self.assertContains(response,'text=F123')
        self.assertIsNone(response.context['page'][0].profit)
        self.assertFalse(PermanentBuyingItem.objects.exists())

    def test_manager_save_survives_research_and_stale_form_is_rejected(self):
        data={'status':'found','card_url':'https://kaspi.kz/shop/p/test-123/','price':'5000','notes':'Проверено','version':0}
        self.assertEqual(self.client.post(self.url,data).status_code,302)
        self.item.refresh_from_db();self.assertEqual(self.item.status,'found')
        self.assertEqual(self.item.version,1)
        self.assertEqual(self.client.post(self.url,data).status_code,400)
        import_presence_research({'job':'kaspi_presence_research','supplier_id':self.supplier.pk,'records':[{
            'brand':'FORGA','article':'F123','cost':2100,'research':{'aliases':[{'article':'OEM-1','kind':'OEM','source_url':'https://omega-auto-parts.kz/test'}]}}]})
        self.item.refresh_from_db();self.assertEqual(self.item.status,'found');self.assertEqual(self.item.price,5000)
        self.assertContains(self.client.get(self.url),'OEM-1')
        self.offer.refresh_from_db();self.assertEqual(self.offer.kaspi_price,99999)
        self.assertFalse(PermanentBuyingItem.objects.exists())

    def test_analogue_cannot_supply_original_price_and_invalid_card_is_rejected(self):
        self.assertEqual(self.client.post(self.url,{'status':'analogue','card_url':'https://kaspi.kz/shop/p/test-123/','price':'5000','version':0}).status_code,400)
        self.assertEqual(self.client.post(self.url,{'status':'found','card_url':'https://example.com/card','version':0}).status_code,400)
        self.item.refresh_from_db();self.assertEqual(self.item.status,'pending')

    def test_managed_viewer_cannot_save_direct_url(self):
        viewer=get_user_model().objects.create_user('presence-viewer')
        Membership.objects.create(user=viewer,role='sales')
        EmployeeAccess.objects.create(user=viewer,email='viewer@example.com',email_verified=True,enabled=True,grants={'profitable':['view']})
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(self.url).status_code,200)
        self.assertEqual(self.client.post(self.url,{'status':'candidate','version':0}).status_code,403)

    def test_seed_only_report_nonmatches_and_is_idempotent(self):
        other=Offer.objects.create(supplier=self.supplier,brand='FORGA',article='NEW',name='Опора',cost=2200,stock='3')
        OmegaPriceList.objects.create(filename='test.xlsx',sha256='test-sha',checked_on='2026-12-08',rows=[dict(brand='FORGA',article='NEW',cost='2200',stock='3')])
        Activity.objects.create(action='manual_monitoring_checkpoint',details={'job':'omega_price_monitoring_report','supplier_id':self.supplier.pk,'records':[{'pricelist_sha256':'test-sha','rows':[dict(brand='FORGA',article='NEW',cost='2200',code='not_found')]}]})
        for _ in range(2):import_module('procurement.migrations.0163_kaspi_presence_review').seed_reviews(apps,None)
        self.assertEqual(KaspiPresenceReview.objects.filter(offer=other).count(),1)
        self.assertFalse(PermanentBuyingItem.objects.exists())

    def test_preliminary_filter_and_sort_never_confirm_original_price(self):
        self.item.research={'source_text':'Рычаг передний','cards':[dict(title='WXQP рычаг 123',url='https://kaspi.kz/shop/p/test-123/',offers=[dict(seller='Store',price=7000)])]}
        self.item.save()
        url=reverse('procurement:dashboard')
        response=self.client.get(url,{'mode':'best','presence':'review','calculation':'interesting','sort':'profit'})
        self.assertEqual(response.context['total'],1)
        self.assertEqual(response.context['calculation_counts']['interesting'],1)
        self.assertContains(response,'Цена аналога')
        self.assertContains(response,'Предв. прибыль')
        self.assertEqual(self.client.get(url,{'mode':'best','presence':'review','calculation':'below'}).context['total'],0)
        self.item.refresh_from_db();self.assertIsNone(self.item.price)
        self.assertEqual(self.item.status,'pending')
        self.assertFalse(PermanentBuyingItem.objects.exists())
