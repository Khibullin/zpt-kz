from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from .models import Membership, Offer, PriceUpdate, Supplier, WholesaleSelectionRule, KaspiPriceAudit
from .omega_selection_requests import price_categories, save_request
from .catalog_paging import buying_cost_query
from .upload_history import financial_reasons


class MinimumPurchaseCostTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('cost-owner', 'owner@example.test', 'test')
        self.client.force_login(self.user)
        self.supplier = Supplier.objects.create(name='Phaeton DC')
        self.batch = PriceUpdate.objects.create(supplier=self.supplier, user=self.user,
            filename='costs.xlsx', sha256='cost-boundaries', checked_on=date.today(), status='ready',
            row_count=4, rows=[{'brand':'CTR', 'article':str(cost), 'name':'Стойка стабилизатора',
                'category':'Стойка', 'cost':str(cost), 'stock':'5'} for cost in (999, 1000, 1500, 2000)])

    def test_default_category_selection_and_history_keep_their_own_threshold(self):
        self.assertEqual(price_categories(self.batch)[0]['eligible'], 3)
        old = save_request(batch_id=self.batch.pk, categories=['Стойка'], minimum=2000, user=self.user)
        new = save_request(batch_id=self.batch.pk, categories=['Стойка'], minimum=1000, user=self.user)
        old.refresh_from_db()
        self.assertEqual(old.details['min_cost'], '2000')
        self.assertEqual(new.details['min_cost'], '1000')
        page = self.client.get(reverse('procurement:selection_rules'), {'supplier': self.supplier.pk})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="omega_min_cost" value="1000"')
        self.assertContains(page, 'по умолчанию от 1 000 ₸')
        self.assertEqual(WholesaleSelectionRule.objects.get().min_cost, Decimal(1000))

    def test_thousand_is_inclusive_but_profit_and_roi_are_still_required(self):
        offers = [Offer.objects.create(supplier=self.supplier, brand='CTR', article=str(cost),
            name='Стойка', cost=cost, stock='5') for cost in (999, 1000, 1500)]
        self.assertEqual(set(Offer.objects.filter(buying_cost_query()).values_list('cost', flat=True)),
            {Decimal(1000), Decimal(1500)})
        audit = KaspiPriceAudit(offer=offers[1], cost_snapshot=1000, min_price=3000,
            profit=1375, roi=Decimal('137.5'), price_evidence={'supplier_stock':'5'})
        self.assertEqual(financial_reasons(audit), [])
        audit.cost_snapshot = 999
        self.assertIn('Закупка ниже 1 000 ₸', financial_reasons(audit))
        audit.cost_snapshot, audit.profit, audit.roi = 1000, 999, 49
        self.assertEqual(financial_reasons(audit), ['Прибыль ниже 1 000 ₸', 'Доходность ниже 50%'])
