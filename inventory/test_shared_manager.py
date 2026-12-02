from importlib import import_module
from types import SimpleNamespace
from decimal import Decimal
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase,RequestFactory
from django.http import HttpResponse
from django.urls import reverse
from procurement.models import Preferences,Membership,Activity
from inventory.permissions import can_access_accounting
from repricer.permissions import can_manage_repricing,repricer_access


class SharedManagerTests(TestCase):
    def setUp(self):
        self.owner=get_user_model().objects.create_superuser(username='admin',password='test-owner-only')
        Preferences.objects.create(user=self.owner,commission=Decimal('10.90'),expenses=Decimal('200'))
        self.migration=import_module('inventory.migrations.0019_shared_manager_account')

    def create(self):
        self.migration.create_shared_manager(apps,SimpleNamespace(connection=connection))
        return get_user_model().objects.get(username='zpt_managers')

    def test_new_account_is_scoped_and_cannot_login_before_private_password_setup(self):
        user=self.create()
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.is_staff);self.assertFalse(user.is_superuser)
        self.assertTrue(can_access_accounting(user));self.assertTrue(can_manage_repricing(user))
        self.assertEqual(user.membership.role,'sales')
        self.assertEqual(user.preferences.commission,Decimal('10.90'))
        self.assertEqual(set(user.get_all_permissions()),{'inventory.manage_accounting','repricer.manage_repricing'})
        self.client.force_login(user)
        for path in [reverse('inventory:updates'),reverse('inventory:overview'),'/office/repricer/']:
            self.assertEqual(self.client.get(path).status_code,200)
        self.assertEqual(self.client.get('/admin/').status_code,302)

    def test_idempotence_does_not_reset_password_or_existing_account_data(self):
        user=self.create();user.set_password('test-private-setup-only');user.save()
        password=user.password
        again=self.create()
        self.assertEqual(user.pk,again.pk);self.assertEqual(again.password,password)
        self.assertEqual(Activity.objects.filter(action=self.migration.SOURCE).count(),1)

    def test_username_collision_does_not_change_existing_user(self):
        user=get_user_model().objects.create_user('zpt_managers',password='existing-secret-only')
        with self.assertRaises(RuntimeError):self.create()
        user.refresh_from_db();self.assertTrue(user.check_password('existing-secret-only'))
        self.assertFalse(user.user_permissions.exists());self.assertFalse(Membership.objects.filter(user=user).exists())

    def test_repricing_permission_requires_active_sales_role_and_is_revocable(self):
        user=self.create()
        permission=user.user_permissions.get(codename='manage_repricing')
        user.user_permissions.remove(permission)
        self.assertFalse(can_manage_repricing(get_user_model().objects.get(pk=user.pk)))
        user.user_permissions.add(permission)
        for active,role in [(False,'sales'),(True,'user')]:
            Membership.objects.filter(user=user).update(active=active,role=role)
            self.assertFalse(can_manage_repricing(get_user_model().objects.get(pk=user.pk)))
        Membership.objects.filter(user=user).update(active=True,role='sales')
        user.is_active=False;user.save()
        self.assertFalse(can_manage_repricing(get_user_model().objects.get(pk=user.pk)))

    def test_other_users_do_not_gain_permissions_and_owner_stays_staff(self):
        other=get_user_model().objects.create_user('other-manager')
        Membership.objects.create(user=other,role='sales')
        self.create()
        self.assertFalse(can_manage_repricing(other));self.assertFalse(can_access_accounting(other))
        self.assertTrue(can_manage_repricing(self.owner))
        self.assertEqual(repricer_access(lambda request:HttpResponse('ok'))(self._request(other)).status_code,403)

    def _request(self,user):
        request=RequestFactory().get('/office/repricer/');request.user=user
        return request

    def test_rollback_deactivates_shared_login_without_deleting_records(self):
        user=self.create()
        self.migration.deactivate_shared_manager(apps,SimpleNamespace(connection=connection))
        user.refresh_from_db();self.assertFalse(user.is_active)
        self.assertTrue(Activity.objects.filter(user=user).exists())
