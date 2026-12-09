from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import (Activity, KaspiPresenceReview, KaspiPriceAudit, Offer,
                     PermanentBuyingItem, Preferences, Selection, Supplier)


class UnifiedBuyingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('unified', '', 'test')
        self.client.force_login(self.user)
        Preferences.objects.create(user=self.user, commission=Decimal('10'), expenses=250)
        self.supplier = Supplier.objects.create(name='Omega')
        self.report = Activity.objects.create(action='manual_monitoring_checkpoint', details={})
        self.url = reverse('procurement:dashboard')
        self.exact = Offer.objects.create(supplier=self.supplier, brand='FORGA', article='EXACT',
            name='Шаровая опора', cost=2000, stock='20>')
        PermanentBuyingItem.objects.create(offer=self.exact, source='apify', title='FORGA EXACT',
            cost_snapshot=2000, kaspi_price_snapshot=5000, commission_snapshot=10,
            expenses_snapshot=250, profit_snapshot=2250, roi_snapshot=Decimal('112.5'))
        KaspiPriceAudit.objects.create(offer=self.exact, source_filename='exact.json', product_id='100',
            card_title='FORGA EXACT', card_url='https://kaspi.kz/shop/p/exact-100/',
            cost_snapshot=2000, min_price=5000, commission_snapshot=10, expenses_snapshot=250,
            profit=2250, roi=Decimal('112.5'))
        self.analogue = self.review('A1', price=6000)
        self.below = self.review('B1', price=2000)
        self.unknown = self.review('N1', price=None)

    def review(self, article, price, *, stock='20>', brand='SRR', card_article='BJ-1'):
        offer = Offer.objects.create(supplier=self.supplier, brand='FORGA', article=article,
            name='Шаровая опора', category='Подвеска', cost=1000, stock=stock)
        cards = [] if price is None else [dict(title=f'{brand} шаровая опора {card_article}',
            specifications=f'Бренд\n{brand}\nАртикул производителя\n{card_article}\nНомер OEM\nG030',
            url=f'https://kaspi.kz/shop/p/test-{offer.pk}/', offers=[dict(seller='Shop', price=price)])]
        return KaspiPresenceReview.objects.create(offer=offer, source_report=self.report,
            cost_snapshot=1000, stock_snapshot=stock, research=dict(source_text='Шаровая опора', cards=cards))

    def get(self, **query):
        return self.client.get(self.url, {'mode': 'best', **query})

    def ids(self, response):
        self.assertEqual(response.status_code, 200)
        return [r['offer'].pk for r in response.context['page']]

    def test_default_merges_and_globally_ranks_without_writing_data(self):
        response = self.get()
        self.assertEqual(self.ids(response), [self.analogue.offer_id, self.exact.pk])
        self.assertContains(response, 'Аналог')
        self.assertContains(response, 'Предв.')
        self.assertContains(response, 'Сравнение с Kaspi')
        self.assertNotContains(response, 'Проверить наличие на Kaspi')
        self.assertEqual(PermanentBuyingItem.objects.count(), 1)
        self.assertFalse(Selection.objects.exists())
        self.analogue.refresh_from_db()
        self.assertEqual(self.analogue.status, 'pending')
        self.analogue.offer.refresh_from_db()
        self.assertIsNone(self.analogue.offer.kaspi_price)

    def test_comparison_and_calculation_filters_and_counts(self):
        self.assertEqual(self.ids(self.get(comparison='same')), [self.exact.pk])
        self.assertEqual(self.ids(self.get(comparison='analogue')), [self.analogue.offer_id])
        self.assertEqual(self.ids(self.get(comparison='no_price')), [self.unknown.offer_id])
        self.assertEqual(self.ids(self.get(calculation='below')), [self.below.offer_id])
        self.assertEqual(self.get(calculation='all').context['total'], 4)
        self.assertEqual(self.get().context['unified_buying']['comparison_counts']['analogue'], 2)

    def test_search_supplier_cost_and_category_apply_to_both_sources(self):
        self.assertEqual(self.ids(self.get(q='FORGA A1')), [self.analogue.offer_id])
        self.assertEqual(self.ids(self.get(max_cost=1000)), [self.analogue.offer_id])
        self.assertEqual(self.ids(self.get(category='Подвеска')), [self.analogue.offer_id])
        other = Supplier.objects.create(name='Phaeton DC')
        self.assertEqual(self.ids(self.get(supplier=other.pk)), [])

    def test_low_new_audit_not_historic_profit_drives_filter(self):
        audit = KaspiPriceAudit.objects.get(offer=self.exact)
        audit.min_price = 2300; audit.profit = -180; audit.roi = -9; audit.save()
        self.assertNotIn(self.exact.pk, self.ids(self.get()))
        self.assertIn(self.exact.pk, self.ids(self.get(calculation='below')))
        self.assertNotIn(self.exact.pk, self.ids(self.get(calculation='all', min_profit=1000)))

    def test_duplicate_prefers_saved_exact_price_and_preserves_research(self):
        KaspiPresenceReview.objects.create(offer=self.exact, source_report=self.report,
            cost_snapshot=2000, stock_snapshot='20>', research=self.analogue.research)
        response = self.get(calculation='all')
        self.assertEqual(self.ids(response).count(self.exact.pk), 1)
        row = next(r for r in response.context['page'] if r['offer'].pk == self.exact.pk)
        self.assertEqual(row['comparison_kind'], 'same')
        self.assertEqual(row['kaspi_price'], 5000)

    def test_exact_card_in_research_is_not_labelled_analogue(self):
        same = self.review('SAME', price=5000, brand='FORGA', card_article='SAME')
        self.assertIn(same.offer_id, self.ids(self.get(comparison='same')))
        self.assertNotIn(same.offer_id, self.ids(self.get(comparison='analogue')))

    def test_unknown_settings_and_unavailable_stock_are_not_profitable(self):
        zero = self.review('ZERO', price=10000, stock='0')
        self.assertNotIn(zero.offer_id, self.ids(self.get()))
        self.assertIn(zero.offer_id, self.ids(self.get(calculation='below')))
        Preferences.objects.filter(user=self.user).update(commission=None)
        response = self.get(calculation='settings')
        self.assertIn(self.analogue.offer_id, self.ids(response))
        self.assertIsNone(response.context['page'][0]['profit'])

    def test_legacy_list_redirect_and_comparison_back_link(self):
        response = self.client.get(self.url, {'mode':'best', 'presence':'review', 'q':'A1'})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('presence=', response.url)
        self.assertEqual(self.ids(self.client.get(response.url)), [self.analogue.offer_id])
        path = reverse('procurement:presence_detail', args=[self.analogue.pk])
        back = self.url + '?mode=best&comparison=analogue&calculation=all&sort=profit&page=2'
        detail = self.client.get(path, {'next':back})
        self.assertEqual(detail.context['return_url'], back)
        self.assertContains(detail, 'FORGA')
        self.assertNotContains(detail, 'Решение менеджера')

    def test_global_pagination_and_sort_have_no_missing_or_duplicate_rows(self):
        for i in range(42): self.review(f'PAGE{i:02}', price=7000+i)
        first, second = self.get(), self.get(page=2)
        self.assertEqual(len(self.ids(first)), 40)
        self.assertEqual(len(self.ids(second)), 4)
        ids = self.ids(first) + self.ids(second)
        self.assertEqual(len(ids), len(set(ids)))
        profits = [r['markup'] for r in first.context['page']] + [r['markup'] for r in second.context['page']]
        self.assertEqual(profits, sorted(profits, reverse=True))
        self.assertEqual(self.ids(self.get(sort='article'))[0], self.analogue.offer_id)

    def test_scoped_upload_does_not_borrow_unrelated_alternatives(self):
        event = Activity.objects.create(action='manual_buying_upload', details={
            'schema_version':2, 'filename':'scope.json', 'audit_source':'exact.json',
            'supplier_id':self.supplier.pk, 'rows':[]})
        response = self.get(upload=event.pk, calculation='all')
        self.assertEqual(self.ids(response), [self.exact.pk])
        self.assertEqual(response.context['page'][0]['kaspi_price'], 5000)

    def test_csv_includes_whole_selection_and_labels_analogue(self):
        response = self.get(download='csv', calculation='all')
        self.assertEqual(response.status_code, 200)
        text = response.content.decode('utf-8-sig')
        self.assertIn('A1;', text)
        self.assertIn('N1;', text)
        self.assertIn('Аналог', text)
