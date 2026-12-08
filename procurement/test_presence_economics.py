from decimal import Decimal
from django.test import SimpleTestCase
from .presence_economics import preliminary_economics, contradiction


class PreliminaryEconomicsTests(SimpleTestCase):
    def card(self,price=5000,**extra):
        return dict(title='WXQP рычаг 123',url='https://kaspi.kz/shop/p/test-123/',offers=[dict(seller='Store',price=price)],**extra)

    def test_minimum_quote_and_single_packaging_cost(self):
        result=preliminary_economics(2000,{'source_text':'Рычаг передний','cards':[self.card(6000),self.card(5000)]},Decimal('12.5'),100)
        self.assertEqual(result['price'],5000)
        self.assertEqual(result['profit'],Decimal('2125'))
        self.assertEqual(result['roi'],Decimal('106.25'))
        self.assertTrue(result['interesting'])

    def test_wrong_part_and_explicit_bundle_do_not_raise_profit(self):
        wrong=dict(title='Фильтр 123',offers=[dict(seller='Store',price=100000)])
        bundle=self.card(100000,specifications='Дополнительная информация\nЦена за комплект 2шт')
        result=preliminary_economics(2000,{'source_text':'Рычаг передний','cards':[wrong,bundle]},12.5,250)
        self.assertIsNone(result['price'])
        self.assertEqual(len(result['rejected']),2)

    def test_quantity_field_label_alone_is_not_a_bundle(self):
        card=self.card(specifications='Количество в комплекте\n1')
        self.assertFalse(contradiction('Рычаг передний',card))
        self.assertTrue(contradiction('Рычаг передний',self.card(specifications='Количество в комплекте\n2')))

    def test_explicit_execution_and_steering_word_not_mistaken_for_left(self):
        self.assertTrue(contradiction('ШРУС внутренний',dict(title='ШРУС наружный')))
        self.assertFalse(contradiction('Рулевая тяга',dict(title='Рулевая тяга справа')))
        self.assertFalse(contradiction('Тяга задняя поперечная',dict(title='Рычаг подвески задний')))

    def test_financial_thresholds_and_missing_quote_are_distinct(self):
        r=preliminary_economics(4000,{'source_text':'Рычаг','cards':[self.card()]},12.5,250)
        self.assertEqual(r['code'],'below')
        self.assertFalse(r['interesting'])
        self.assertEqual(preliminary_economics(4000,{'cards':[]},12.5,250)['code'],'no_price')
