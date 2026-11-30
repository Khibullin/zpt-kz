from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from .vehicle_priorities import (
    VEHICLE_PRIORITY_POLICY, prioritize_rows, supplier_vehicle_priority,
)
from .omega_selection_requests import pick_rows, request_rows


class VehiclePriorityTests(SimpleTestCase):
    def test_approved_expansion_and_existing_models(self):
        for fitment in (
            'Toyota Camry 40/50 06--', 'Toyota Corolla E18 E21',
            'Toyota RAV4 XA50', 'Toyota Highlander U40', 'Toyota Prado 150',
            'Toyota Land Cruiser 200', 'Kia Rio UB', 'Kia Sportage NQ5',
            'Kia Cerato', 'Kia K5 Optima', 'Kia Sorento', "Kia Cee’d",
            'Hyundai Accent MC', 'Hyundai Solaris', 'Hyundai Elantra CN7',
            'Hyundai ix35 Tucson', 'Hyundai Santa-Fe', 'Hyundai Sonata',
            'Hyundai Creta', 'Chevrolet Cobalt', 'Ravon R4', 'Ravon R3',
            'Chevrolet Nexia', 'Lacetti Gentra', 'Chevrolet Cruze Aveo',
            'Nissan Qashqai X-Trail', 'Nissan Almera Teana',
            'Renault Logan Sandero Duster', 'Mitsubishi Lancer X',
            'Mitsubishi Outlander ASX', 'Mitsubishi Pajero Sport',
            'Lexus ES250 RX300 GX460', 'VW Polo Tiguan', 'VW Passat B6/B7/B8',
            'Skoda Octavia A5 A7', 'Lada Granta Vesta Largus Priora Kalina Niva',
        ):
            with self.subTest(fitment=fitment):
                self.assertTrue(supplier_vehicle_priority({'applicability': fitment}))

    def test_no_borrowed_generation_or_brand_and_no_substring_false_positives(self):
        for fitment in ('MMC Chariot 91-99', 'Toyota Camry 30 Audi A6 40',
                        'Toyota Corolla E120', 'VW Passat B5',
                        'Mitsubishi Lancer IX', 'Kia Sportage JE',
                        'Toyota Corolla E12 Toyota RAV4 A2'):
            with self.subTest(fitment=fitment):
                self.assertFalse(supplier_vehicle_priority({'applicability': fitment}))
        self.assertNotIn('Toyota', supplier_vehicle_priority({'applicability': 'Toyota Camry 30 Lexus ES 40'}))
        self.assertFalse(supplier_vehicle_priority({
            'brand': 'Toyota', 'name': 'Camry XV50', 'applicability': ''}))

    @patch('procurement.omega_selection_requests.iter_price_rows')
    def test_selection_prioritizes_without_dropping_other_or_unknown_models(self, iterator):
        rows = [dict(brand='WXQP', article=str(i), category='Колодки',
                     cost='1500', stock='20>', applicability=fitment)
                for i, fitment in enumerate(('', 'Audi A6', 'Chevrolet Cobalt', 'Kia Sportage QL'))]
        iterator.return_value = iter(rows)
        selected, _ = pick_rows(SimpleNamespace(pk=1), ['Колодки'], Decimal('1000'), 20)
        self.assertEqual([r['article'] for r in selected], ['2', '3', '0', '1'])
        self.assertEqual(len(selected), len(rows))
        self.assertTrue(selected[-1]['vehicle_fitment_review_required'])
        self.assertNotIn('vehicle_priority', rows[0])

    @patch('procurement.omega_selection_requests.iter_price_rows')
    def test_legacy_selection_keeps_source_order_and_fields(self, iterator):
        rows = [dict(brand='X', article=str(i), category='Колодки', cost='1500',
                     stock='2', applicability=fitment)
                for i, fitment in enumerate(('', 'Chevrolet Cobalt'))]
        iterator.return_value = iter(rows)
        selected, _ = pick_rows(SimpleNamespace(pk=1), ['Колодки'], Decimal('1000'), 20,
                                vehicle_priority_policy=None)
        self.assertEqual(selected, rows)
        self.assertNotIn('vehicle_priority', selected[0])

    @patch('procurement.omega_selection_requests.pick_rows')
    @patch('procurement.omega_selection_requests.PriceUpdate')
    def test_request_replay_uses_its_saved_policy(self, price_model, picker):
        price_model.objects.only.return_value.get.return_value.sha256 = 'original'
        picker.return_value = ([], 0)
        for policy in (None, VEHICLE_PRIORITY_POLICY):
            details = dict(price_batch_id=1, price_sha256='original', min_cost='1000', category_keys=['колодки'])
            if policy:
                details['vehicle_priority_policy'] = policy
            request_rows(SimpleNamespace(details=details))
            self.assertEqual(picker.call_args.kwargs['vehicle_priority_policy'], policy)


from datetime import date
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from .models import Membership, PriceUpdate, Supplier
from .omega_selection_requests import save_request, preview_request
from .vehicle_priorities import priority_model_groups


class VehiclePriorityWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('model-priority-admin')
        Membership.objects.create(user=cls.user, role='admin')
        cls.supplier = Supplier.objects.create(name='Omega')
        cls.price = PriceUpdate.objects.create(
            supplier=cls.supplier, user=cls.user, filename='models.xlsx',
            sha256='model-priority-source', checked_on=date.today(), status='ready',
            row_count=3, rows=[dict(brand='WXQP', article=article,
                                  name='Колодки передние', category='Колодки',
                                  cost='1500', stock='20>', applicability=fitment)
                               for article, fitment in [('A1', 'Audi A6'),
                                                        ('A2', 'Chevrolet Cobalt'),
                                                        ('A3', '')]])

    def test_saved_request_and_preview_use_same_priority_without_losing_rows(self):
        criteria = dict(batch_id=self.price.pk, categories=['Колодки'],
                        minimum='1000', max_vehicle_age=20)
        preview = preview_request(**criteria)
        saved = save_request(**criteria, user=self.user)
        self.assertEqual(preview['products'], 3)
        self.assertEqual(preview['priority_products'], 1)
        self.assertEqual(saved.details['total'], 3)
        self.assertEqual(saved.details['vehicle_priority_policy'], VEHICLE_PRIORITY_POLICY)
        self.assertEqual([r['article'] for r in request_rows(saved)], ['A2', 'A1', 'A3'])
        self.price.refresh_from_db()
        self.assertEqual([r['article'] for r in self.price.rows], ['A1', 'A2', 'A3'])

    def test_page_shows_the_same_models_as_the_system(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('procurement:selection_rules'))
        self.assertEqual(response.status_code, 200)
        from django.utils.html import escape
        for group in priority_model_groups():
            self.assertContains(response, escape(group['make']))
            self.assertContains(response, escape(group['models']))
        self.assertContains(response, 'Модель определяется по применимости в прайсе поставщика')
