"""The sidebar must describe the same supplier scope as the purchase list."""
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase, RequestFactory

from .models import Offer, Selection, Supplier
from .permissions import navigation_access


class NavigationBasketTests(TestCase):
    def test_all_supported_suppliers_count_once_for_current_user(self):
        user = get_user_model().objects.create_superuser('basket-audit', password='test')
        other = get_user_model().objects.create_superuser('basket-other', password='test')
        for name in ('Omega', 'Phaeton DC', 'ZakazAuto', 'Retired supplier'):
            offer = Offer.objects.create(supplier=Supplier.objects.create(name=name),
                article=name, brand='TEST', name='Test part', cost=1000)
            Selection.objects.create(user=user, offer=offer, quantity=7)
            Selection.objects.create(user=other, offer=offer)
        request = RequestFactory().get('/office/accounting/')
        request.user = user
        request.resolver_match = SimpleNamespace(namespace='inventory', url_name='overview')
        self.assertEqual(navigation_access(request)['agparts_basket_count'], 3)
