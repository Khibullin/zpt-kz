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

    def test_brand_facts_follow_selected_card_without_borrowing_warranty(self):
        self.item.research={'cards':[
            dict(title='SRR опора BJ-53047',url='https://kaspi.kz/shop/p/srr-123/',offers=[dict(price=5000)]),
            dict(title='Неизвестная опора',url='https://kaspi.kz/shop/p/other-456/') ]}
        self.item.save()
        response=self.client.get(self.url,{'card':'0'})
        self.assertContains(response,'class="brand-fact"',count=4)
        rows=response.context['brand_rows']
        self.assertIn('Solid Prof Group',rows[1]['supplier'])
        self.assertIn('Xinjiang Situo',rows[1]['kaspi'])
        self.assertIn('1 год',rows[3]['supplier'])
        self.assertEqual(rows[3]['kaspi'],'Нет данных')
        other=self.client.get(self.url,{'card':'1'})
        self.assertTrue(all(row['kaspi']=='Нет данных' for row in other.context['brand_rows']))
        self.assertNotContains(other,'Xinjiang Situo')
        self.offer.refresh_from_db();self.assertEqual(self.offer.kaspi_price,99999)
        self.item.refresh_from_db();self.assertEqual(self.item.status,'pending')

    def test_main_comparison_uses_its_own_saved_brands(self):
        from .models import BuyingComparisonMaterial
        PermanentBuyingItem.objects.create(offer=self.offer,source='apify',title='Рычаг',
            cost_snapshot=2100,kaspi_price_snapshot=7000,commission_snapshot=12.5,
            expenses_snapshot=250,profit_snapshot=3775,roi_snapshot=179)
        BuyingComparisonMaterial.objects.create(offer=self.offer,source_filename='',kaspi_product_id='',
            supplier_data={'brand':'SRR OE'},kaspi_data={'brand':'FORGA'})
        response=self.client.get(reverse('procurement:comparison',args=[self.offer.pk]))
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'class="brand-fact"',count=4)
        rows=response.context['brand_rows']
        self.assertIn('Xinjiang Situo',rows[1]['supplier'])
        self.assertIn('Solid Prof Group',rows[1]['kaspi'])
        self.assertEqual(rows[3]['supplier'],'Нет данных')
        self.assertIn('1 год',rows[3]['kaspi'])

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
        self.assertContains(response,'Kaspi — аналог')
        self.assertContains(response,'Предв. прибыль')
        self.assertEqual(self.client.get(url,{'mode':'best','presence':'review','calculation':'below'}).context['total'],0)
        self.item.refresh_from_db();self.assertIsNone(self.item.price)
        self.assertEqual(self.item.status,'pending')
        self.assertFalse(PermanentBuyingItem.objects.exists())

    def test_comparison_selects_priced_alternative_and_keeps_facts_separate(self):
        self.item.research={'source_text':'Рычаг передний','applicability':'Audi A6',
            'aliases':[dict(article='OEM-OMEGA',kind='OEM')], 'cards':[
            dict(title='A рычаг A1',url='https://kaspi.kz/shop/p/a-1/',specifications='Артикул производителя\nA1\nНомер OEM\nOEM-A\nМодель автомобиля\nA6',offers=[dict(seller='A',price=9000)]),
            dict(title='B рычаг B2',url='https://kaspi.kz/shop/p/b-2/',specifications='Артикул производителя\nB2\nНомер OEM\nOEM-B\nМодель автомобиля\nA4',offers=[dict(seller='B',price=7000)])]}
        self.item.save()
        back='/office/procurement/?mode=best&presence=review&calculation=interesting&page=2'
        response=self.client.get(self.url,{'next':back})
        self.assertEqual(response.context['selected']['article'],'B2')
        self.assertEqual(response.context['return_url'],back)
        self.assertEqual(response.context['selected_economics']['price'],7000)
        other=self.client.get(self.url,{'card':'0','next':'https://example.com'})
        self.assertEqual(other.context['selected']['oem'],'OEM-A')
        self.assertEqual(other.context['selected_economics']['price'],9000)
        self.assertTrue(other.context['return_url'].startswith('/office/'))
        invalid=self.client.get(self.url,{'card':'999'})
        self.assertEqual(invalid.context['selected']['article'],'B2')
        listing=self.client.get(reverse('procurement:dashboard'),{'mode':'best','presence':'review'})
        self.assertContains(listing,'OEM-B');self.assertContains(listing,'OEM-OMEGA')
        self.assertContains(listing,'Доходность, %')
        self.assertNotContains(listing,'Ожидает проверки')
        self.assertNotContains(listing,'Источники проверены')
        self.item.refresh_from_db();self.assertIsNone(self.item.price)

    def test_main_list_uses_latest_scoped_audit_and_does_not_fetch_screenshots(self):
        from .models import KaspiPriceAudit, BuyingComparisonMaterial
        from .permanent_buying_visible import price_audits_for_display
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        PermanentBuyingItem.objects.create(offer=self.offer,source='apify',title='Рычаг',
            cost_snapshot=2100,kaspi_price_snapshot=7000,commission_snapshot=12.5,
            expenses_snapshot=250,profit_snapshot=3775,roi_snapshot=179)
        def audit(source,price):
            return KaspiPriceAudit.objects.create(offer=self.offer,source_filename=source,
                min_price=price,product_id='123',cost_snapshot=2100,commission_snapshot=12.5,
                expenses_snapshot=250,profit=3775,roi=179)
        old=audit('old.json',7000);latest=audit('new.json',8000)
        self.assertEqual(price_audits_for_display([self.offer.pk])[0][self.offer.pk].pk,latest.pk)
        self.assertEqual(price_audits_for_display([self.offer.pk],source='old.json')[0][self.offer.pk].pk,old.pk)
        BuyingComparisonMaterial.objects.create(offer=self.offer,source_filename='new.json',kaspi_product_id='123',
            kaspi_data={'price_applied':True,'screenshot_price':'8000','screenshots':['large-image'*1000]})
        with CaptureQueriesContext(connection) as captured:
            response=self.client.get(reverse('procurement:dashboard'),{'mode':'best'})
        self.assertEqual(response.status_code,200)
        self.assertNotContains(response,'aria-haspopup="dialog">Просмотр')
        material_queries=[q['sql'] for q in captured if 'FROM "procurement_buyingcomparisonmaterial"' in q['sql']]
        self.assertTrue(material_queries)
        for sql in material_queries:
            self.assertNotRegex(sql, r', \"procurement_buyingcomparisonmaterial\"\.\"kaspi_data\"(?:,| FROM)')
            self.assertNotRegex(sql, r', \"procurement_buyingcomparisonmaterial\"\.\"supplier_data\"(?:,| FROM)')
