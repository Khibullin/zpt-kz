import importlib
import re
from unittest.mock import patch
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail, signing
from django.db import connection
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse, resolve
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from procurement.models import EmployeeAccess, Membership, Activity
from procurement.staff_access import ACTIONS, SECTIONS, allowed, requirements
from core.office_accounts import throttled

PASSWORD = 'Strong-passphrase-2026!'

@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend', ALLOWED_HOSTS=['testserver'], PUBLIC_SITE_ENABLED=True)
class EmployeeAccessTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(username='admin',email='owner@example.com',password=PASSWORD)
        self.user = get_user_model().objects.create_user(username='rashid@example.com',email='rashid@example.com',password=PASSWORD)
        Membership.objects.create(user=self.user,role='sales')
        self.employee = EmployeeAccess.objects.create(user=self.user,email=self.user.email,email_verified=True,enabled=True,grants={'stock':['view']})

    def login(self, user=None): self.client.force_login(user or self.user)

    def test_owner_can_login_by_email_without_changing_admin_username(self):
        response = self.client.post(reverse('office_login'),{'username':'OWNER@EXAMPLE.COM','password':PASSWORD})
        self.assertEqual(response.status_code,302)
        self.owner.refresh_from_db();self.assertEqual(self.owner.username,'admin')

    def test_view_only_blocks_direct_write_export_and_other_sections(self):
        self.login()
        self.assertEqual(self.client.get('/office/accounting/items/').status_code,200)
        for url in ['/office/accounting/items/?export=xlsx','/office/accounting/cash/','/office/repricer/','/office/procurement/users/']:
            self.assertEqual(self.client.get(url).status_code,403,url)
        self.assertEqual(self.client.post('/office/accounting/new/item/',{'name':'Forbidden'}).status_code,403)
        self.assertEqual(self.client.post('/office/accounting/reconciliation/prepare/').status_code,403)

    def test_grant_matrix_saves_atomically_and_rejects_stale_update(self):
        self.login(self.owner)
        data={'employee':self.employee.pk,'first_name':'Рашид','last_name':'Хайбулин','enabled':'on','version':0,'grant':['stock.view','stock.export']}
        response=self.client.post(reverse('procurement:users'),data)
        self.assertEqual(response.status_code,302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.grants['stock'],['view','export'])
        self.assertEqual(self.employee.version,1)
        self.assertTrue(Activity.objects.filter(action='employee_access_changed',user=self.owner).exists())
        self.assertEqual(self.client.post(reverse('procurement:users'),data).status_code,409)
        self.login()
        self.assertEqual(self.client.get('/office/accounting/items/?export=xlsx').status_code,200)
        self.assertEqual(self.client.get('/office/accounting/cash/').status_code,403)
        self.assertEqual(self.client.post('/office/accounting/new/item/?export=xlsx',{'name':'Bypass'}).status_code,403)

    def test_clear_all_revokes_access_but_keeps_account_and_history(self):
        self.login(self.owner)
        self.client.post(reverse('procurement:users'),{'employee':self.employee.pk,'enabled':'on','version':0})
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.enabled)
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())
        self.login()
        self.assertEqual(self.client.get('/office/accounting/items/').status_code,403)
        self.assertContains(self.client.get('/office/'),'Ожидается предоставление доступа')

    def test_disable_applies_to_existing_session_and_cannot_be_reset_into_access(self):
        self.login()
        EmployeeAccess.objects.filter(pk=self.employee.pk).update(enabled=False,version=1)
        self.assertEqual(self.client.get('/office/accounting/items/').status_code,403)
        uid=urlsafe_base64_encode(force_bytes(self.user.pk));token=default_token_generator.make_token(self.user)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('office_login'),{'username':self.user.username,'password':PASSWORD}).status_code,200)
        self.assertNotIn('_auth_user_id',self.client.session)
        response=self.client.get(reverse('office_password_reset_confirm',args=[uid,token]))
        self.assertEqual(response.status_code,302)
        self.client.post(response.url,{'new_password1':'New-good-phrase-2026!','new_password2':'New-good-phrase-2026!'})
        self.employee.refresh_from_db();self.assertFalse(self.employee.enabled)

    def test_delegated_manager_cannot_expand_beyond_own_permissions(self):
        self.employee.grants={'employees':['view','change'],'stock':['view']};self.employee.save()
        other=get_user_model().objects.create_user(username='other@example.com')
        target=EmployeeAccess.objects.create(user=other,email=other.username,email_verified=True)
        self.login()
        response=self.client.post(reverse('procurement:users'),{'employee':target.pk,'version':0,'enabled':'on','grant':['money.view','money.change']})
        self.assertEqual(response.status_code,403)
        self.assertEqual(self.client.post(reverse('procurement:users'),{'employee':self.employee.pk,'version':0}).status_code,400)
        target.refresh_from_db();self.assertEqual(target.grants,{})

    def test_matrix_has_global_row_column_controls_and_no_owner_mutation(self):
        self.login(self.owner)
        response=self.client.get(reverse('procurement:users'))
        self.assertContains(response,'data-all')
        self.assertContains(response,'data-column="export"')
        self.assertContains(response,'data-row="employees"')
        self.assertContains(response,'Сохранить права')
        self.assertEqual(self.client.post(reverse('procurement:users'),{'employee':self.employee.pk,'version':0,'grant':['unknown.delete']}).status_code,400)

    def test_registration_verification_and_admin_approval_are_separate(self):
        data={'first_name':'Новый','last_name':'Сотрудник','email':'NEW@EXAMPLE.COM','password1':PASSWORD,'password2':PASSWORD}
        response=self.client.post(reverse('office_register'),data)
        self.assertEqual(response.status_code,200)
        user=get_user_model().objects.get(username='new@example.com')
        profile=user.employee_access
        self.assertFalse(user.is_staff);self.assertFalse(user.is_superuser)
        self.assertFalse(profile.email_verified);self.assertFalse(profile.enabled)
        response=self.client.post(reverse('office_login'),{'username':user.username,'password':PASSWORD})
        self.assertEqual(response.status_code,200)
        self.assertNotIn('_auth_user_id',self.client.session)
        link=re.search(r'https://zpt.kz(/office/verify/[^\s]+)',mail.outbox[0].body).group(1)
        self.assertEqual(self.client.get(link).status_code,200)
        profile.refresh_from_db();self.assertFalse(profile.email_verified) # Mail scanners cannot activate.
        self.assertEqual(self.client.post(link).status_code,200)
        self.assertEqual(self.client.post(link).status_code,400)
        self.assertEqual(self.client.post(reverse('office_login'),{'username':'NEW@EXAMPLE.COM','password':PASSWORD}).status_code,302)
        self.assertContains(self.client.get('/office/'),'Ожидается предоставление доступа')
        self.assertEqual(self.client.get('/office/accounting/items/').status_code,403)

    def test_verification_expiry_and_no_get_side_effect(self):
        self.employee.email_verified=False;self.employee.save()
        token=signing.dumps({'id':self.employee.pk,'nonce':str(self.employee.verification_nonce)},salt='office-email')
        with patch('django.core.signing.time.time',return_value=__import__('time').time()+86401):
            self.assertEqual(self.client.get(reverse('office_verify_email',args=[token])).status_code,400)

    def test_password_reset_generic_message_canonical_link_reuse_and_sessions(self):
        other_client=Client();other_client.force_login(self.user)
        for email in [self.user.email,'absent@example.com']:
            response=self.client.post(reverse('office_password_reset'),{'email':email})
            self.assertRedirects(response,reverse('office_password_reset_done'))
        self.assertEqual(len(mail.outbox),1)
        self.assertIn('https://zpt.kz/office/password/reset/',mail.outbox[0].body)
        link=re.search(r'https://zpt.kz([^\s]+)',mail.outbox[0].body).group(1)
        response=self.client.get(link);self.assertEqual(response.status_code,302)
        new='Another-strong-passphrase-2026!'
        self.assertEqual(self.client.post(response.url,{'new_password1':new,'new_password2':new}).status_code,302)
        self.user.refresh_from_db();self.assertTrue(self.user.check_password(new))
        self.assertEqual(other_client.get('/office/accounting/items/').status_code,302)
        self.assertContains(self.client.get(link),'Ссылка недействительна')

    def test_change_password_requires_current_and_preserves_own_session(self):
        url = reverse('office_password_change')
        self.assertRedirects(self.client.get(url), reverse('office_login')+'?next='+url)
        self.login()
        self.assertContains(self.client.get(reverse('office_password_change')), 'Не менее 8 символов.')
        new='Another-strong-passphrase-2026!'
        response=self.client.post(reverse('office_password_change'),{'old_password':'wrong','new_password1':new,'new_password2':new})
        self.assertEqual(response.status_code,200)
        self.user.refresh_from_db();self.assertTrue(self.user.check_password(PASSWORD))
        response=self.client.post(reverse('office_password_change'),{'old_password':PASSWORD,'new_password1':new,'new_password2':new})
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.client.get('/office/accounting/items/').status_code,200)

    def test_throttle_shared_database_and_csrf(self):
        request=RequestFactory().post('/office/login/',REMOTE_ADDR='192.0.2.1')
        self.assertFalse(throttled(request,'test','person@example.com',limit=1))
        self.assertTrue(throttled(request,'test','person@example.com',limit=1))
        client=Client(enforce_csrf_checks=True);client.force_login(self.owner)
        self.assertEqual(client.post(reverse('procurement:users'),{'employee':self.employee.pk,'version':0}).status_code,403)

    def test_migration_preserves_rashid_and_disables_shared_only(self):
        permission=__import__('django.contrib.auth.models',fromlist=['Permission']).Permission.objects.get(content_type__app_label='inventory',codename='manage_accounting')
        self.user.user_permissions.add(permission)
        self.owner.email='';self.owner.save(update_fields=['email'])
        EmployeeAccess.objects.filter(pk=self.employee.pk).delete()
        shared=get_user_model().objects.create_user(username='zpt_managers')
        Membership.objects.create(user=shared,role='sales')
        migration=importlib.import_module('procurement.migrations.0160_preserve_employee_access')
        from types import SimpleNamespace
        migration.preserve(apps,SimpleNamespace(connection=connection))
        migrated=EmployeeAccess.objects.get(user=self.user)
        self.assertTrue(migrated.enabled);self.assertIn('money',migrated.grants)
        self.assertNotIn('repricing',migrated.grants)
        shared.refresh_from_db();self.assertFalse(shared.is_active)
        self.owner.refresh_from_db();self.assertTrue(self.owner.is_superuser)
        self.assertEqual(self.owner.email,'rkhaibullin@gmail.com')

    def test_mixed_document_creation_and_financial_upload_require_correct_section(self):
        self.employee.grants={'settings':['view','add'],'reconciliation':['view','add'],'receipts':['view','change']}
        self.employee.save(); self.login()
        self.assertEqual(self.client.post('/office/accounting/new/document/',{'kind':'sale'}).status_code,403)
        self.assertEqual(self.client.post('/office/accounting/updates/?section=sales',{'action':'quick'}).status_code,403)
        self.assertEqual(self.client.get('/office/accounting/updates/?source=sales').status_code,403)

    def test_short_new_password_is_rejected_and_delivery_error_is_actionable(self):
        data={'first_name':'Test','last_name':'Person','email':'test-new@example.com','password1':'Az!6pQ8','password2':'Az!6pQ8'}
        response=self.client.post(reverse('office_register'),data)
        self.assertContains(response,'8 символов')
        self.assertFalse(get_user_model().objects.filter(email='test-new@example.com').exists())
        data.update(password1='Az!6pQ8x',password2='Az!6pQ8x')
        with patch('core.office_accounts.send_verification',side_effect=OSError('SMTP unavailable')):
            response=self.client.post(reverse('office_register'),data)
        self.assertEqual(response.status_code,503)
        self.assertContains(response,'Запросите подтверждение',status_code=503)
        self.assertFalse(EmployeeAccess.objects.get(email=data['email']).enabled)

    def test_https_recovery_form_uses_same_origin_referrer_with_real_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        url = reverse('office_password_reset')
        page = browser.get(url, secure=True)
        self.assertContains(page, 'name="referrer" content="same-origin"')
        token = browser.cookies['csrftoken'].value
        data = {'email':self.user.email, 'csrfmiddlewaretoken':token}
        self.assertEqual(browser.post(url,data,secure=True).status_code,403)
        response = browser.post(url,data,secure=True,HTTP_REFERER='https://testserver'+url)
        self.assertEqual(response.status_code,302)
        self.assertEqual(len(mail.outbox),1)
