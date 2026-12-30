from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, RequestFactory
from django.template.loader import render_to_string
from django.http import HttpResponse

from .payroll import summarize, may_read_payroll
from .payroll_views import rashid_salary


def row(index, group, sale, cost=None):
    return dict(row=index, order=f'order-{index}', code=f'code-{index}', group=group,
                value=sale, cost=cost, title='Тестовый товар', date='01.12.2026')


class PayrollTests(SimpleTestCase):
    def test_two_different_bases_include_losses_and_exclude_unknown_cost(self):
        totals = summarize({'rows': [row(1, 'Китай', '1000'), row(2, 'Омега', '600', '200'),
                                    row(3, 'Омега', '100', '300'), row(4, 'Не определено', '800')]})
        self.assertEqual(totals['china_bonus'], Decimal('200'))
        self.assertEqual(totals['omega_markup'], Decimal('200'))
        self.assertEqual(totals['omega_bonus'], Decimal('40'))
        self.assertEqual(totals['salary'], Decimal('100240'))
        self.assertEqual(totals['pending_sales'], Decimal('800'))

    def test_unknown_cost_cannot_be_zero_or_nonfinite(self):
        for cost in (None, '', 'NaN', 'Infinity', '-1'):
            with self.subTest(cost=cost), self.assertRaises(ValidationError):
                summarize({'rows': [row(1, 'Омега', '100', cost)]})

    def test_repeated_row_is_rejected_but_multiple_products_per_order_are_kept(self):
        first = row(1, 'Китай', '100')
        with self.assertRaises(ValidationError):
            summarize({'rows': [first, first]})
        second = row(2, 'Китай', '200')
        second['order'] = first['order']
        self.assertEqual(summarize({'rows': [first, second]})['china_sales'], Decimal('300'))

    def test_only_active_owner_may_read_and_no_post_is_allowed(self):
        for active, owner in [(True, False), (False, True)]:
            user = SimpleNamespace(is_authenticated=True, is_active=active, is_superuser=owner)
            self.assertFalse(may_read_payroll(user))
            request = RequestFactory().get('/office/accounting/rashid-salary/')
            request.user = user
            with patch('inventory.payroll_views.render', return_value=HttpResponse(status=403)) as render:
                rashid_salary(request)
                self.assertEqual(render.call_args.kwargs['status'], 403)
        request = RequestFactory().post('/office/accounting/rashid-salary/')
        request.user = SimpleNamespace(is_authenticated=True, is_active=True, is_superuser=True)
        self.assertEqual(rashid_salary(request).status_code, 405)

    def test_rendered_report_has_totals_warnings_history_and_closed_service_notes(self):
        from datetime import date, datetime, timezone
        report = SimpleNamespace(pk=1, period=date(2026,12,1), preliminary=True,
            created_at=datetime(2026,12,30,tzinfo=timezone.utc),
            payload={'coverage_note':'Неполный декабрь', 'notes':[], 'source_name':'sample.xlsx'})
        totals = summarize({'rows': [row(1,'Китай','100'),row(2,'Не определено','800')]})
        request=SimpleNamespace(user=SimpleNamespace(is_authenticated=True, username='owner', email='', get_full_name=lambda:''))
        html=render_to_string('inventory/rashid_salary.html',dict(report=report,reports=[report],totals=totals,groups=[],request=request))
        for term in ('Зарплата Рашида', '100\xa0020,00', 'Предварительный расчёт', 'История расчётов', 'Служебная информация', 'пока не начислен'):
            self.assertIn(term,html)
        self.assertNotIn('<details open',html)
