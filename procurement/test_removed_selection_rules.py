"""Owner-approved removal of category tiers, demand gates and repeat-check reuse."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .analysis import evaluate
from .models import Membership, Offer, Supplier, Preferences, KaspiSellerSnapshot, KaspiReviewTask
from .price_updates import stage_update, advance_update
from .kaspi_refresh import refresh_task


class RemovedSelectionRulesTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('removed-rules-admin')
        Membership.objects.create(user=self.user, role='admin')
        self.supplier = Supplier.objects.create(name='Omega')
        self.today = timezone.localdate()
        self.prefs = Preferences.objects.create(user=self.user, commission=Decimal('10'), expenses=250)
        self.offer = Offer.objects.create(supplier=self.supplier, brand='WXQP', article='BALL-1',
            name='Шаровая опора', category='Шаровая опора', cost=2000, stock='5',
            kaspi_price=6000, kaspi_url='https://kaspi.kz/shop/p/ball-1-123/',
            supplier_checked_on=self.today, kaspi_price_checked_on=self.today,
            match_verified=True)

    def test_demand_does_not_gate_but_finances_and_fresh_prices_still_do(self):
        for sales, reviews, evidence_date in ((None, None, None), (0, 0, self.today),
                                             (10, 2, self.today-timedelta(days=30))):
            self.offer.sales_30, self.offer.recent_reviews, self.offer.evidence_date = sales, reviews, evidence_date
            result = evaluate(self.offer, self.prefs)
            self.assertTrue(result['qualified'])
            self.assertFalse(any('Данные спроса устарели' in x for x in result['reasons']))
        self.offer.kaspi_price = 2100
        self.assertFalse(evaluate(self.offer, self.prefs)['qualified'])
        self.offer.kaspi_price = 6000
        self.offer.kaspi_price_checked_on = self.today-timedelta(days=8)
        self.assertFalse(evaluate(self.offer, self.prefs)['qualified'])

    def test_unchanged_new_price_reopens_check_and_does_not_reuse_todays_snapshot(self):
        snapshot = KaspiSellerSnapshot.objects.create(offer=self.offer, source_url=self.offer.kaspi_url,
            checked_on=self.today, city='750000000', complete=True, sellers=[{'merchant_id':'old', 'name':'Old seller', 'price':6000}])
        KaspiReviewTask.objects.create(offer=self.offer, status='done', reason='Проверено сегодня')
        upload = SimpleUploadedFile('new-price.csv', 'brand;article;name;category;cost;stock\nWXQP;BALL-1;Шаровая опора;Шаровая опора;2000;5\n'.encode())
        batch = advance_update(stage_update(upload, self.supplier, self.user, self.today).pk)
        task = KaspiReviewTask.objects.get(offer=self.offer)
        self.assertEqual(task.status, 'pending')
        self.assertEqual(task.batch_id, batch.pk)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.kaspi_price, 6000)
        reader = Mock(return_value=[{'merchant_id':'new', 'name':'New seller', 'price':5500, 'url':'https://kaspi.kz/shop/m/new/'}])
        self.assertTrue(refresh_task(task.pk, reader=reader))
        reader.assert_called_once_with(self.offer.kaspi_url)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.kaspi_price, 5500)
        self.assertEqual(self.offer.cost, 2000)

    def test_four_rule_items_are_removed_from_page(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse('procurement:selection_rules'))
        self.assertEqual(page.status_code, 200)
        for text in ('<strong>Первая очередь:', '<strong>Следующая очередь:',
                     '<strong>Спрос:', 'исключаются уже подтверждённые проверки не старше 7 дней'):
            self.assertNotContains(page, text)
        self.assertContains(page, 'Каждый новый прайс требует новой проверки Kaspi')
        self.assertContains(page, 'Спрос оценивает менеджер')
