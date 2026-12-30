"""Read-only guide routing, permissions and shared content without production data."""
import ast
import json
from html.parser import HTMLParser
from pathlib import Path
import sys
from types import SimpleNamespace, ModuleType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from django.conf import settings
if not settings.configured:
    settings.configure(SECRET_KEY='isolated-rule-page-tests', ROOT_URLCONF=__name__,
        ALLOWED_HOSTS=['testserver'], INSTALLED_APPS=['django.contrib.auth','django.contrib.contenttypes'],
        TEMPLATES=[{'BACKEND':'django.template.backends.django.DjangoTemplates','DIRS':[str(ROOT/'templates')],
          'OPTIONS':{'loaders':[('django.template.loaders.locmem.Loader',{
            'inventory/base.html':'{% block content %}{% endblock %}',
            'procurement/base.html':'{% block content %}{% endblock %}',
            'procurement/access_denied.html':'Access denied'}),'django.template.loaders.filesystem.Loader']}}])
import django
django.setup()
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import path
from core import interface_rules as views

urlpatterns = [path('office/login/',lambda request:HttpResponse('Login'),name='office_login')]


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.details, self.links, self.text, self.depth = [], [], [], 0
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=='details':
            self.details.append(attrs)
            self.depth+=1
        if tag=='a':self.links.append(attrs.get('href'))
    def handle_endtag(self,tag):
        if tag=='details':self.depth-=1
    def handle_data(self,text):
        if not self.depth:self.text.append(text)


class InterfaceRuleTests(unittest.TestCase):
    def request(self,method='get', *, owner=True, referer=''):
        request=getattr(RequestFactory(),method)('/office/accounting/updates/rules/',HTTP_REFERER=referer)
        request.user=SimpleNamespace(is_authenticated=True,is_active=True,is_superuser=owner)
        return request

    def test_every_guide_has_one_closed_service_section_and_one_back_link(self):
        for key in views.SECTIONS:
            with self.subTest(key=key):
                response=views.guide_page(self.request(),key)
                self.assertEqual(response.status_code,200)
                page=Page(response.content.decode())
                self.assertEqual(len(page.details),1)
                self.assertNotIn('open',page.details[0])
                self.assertEqual(page.links,[views.load_guides()['guides'][key]['back_url']])
                visible=' '.join(page.text)
                self.assertNotRegex(visible,r'(?:ZPT|COMMON|KB)-\d{3}|registry\.json|source_sha256|internal_notes')
                self.assertIn('no-store',response['Cache-Control'])
                self.assertIn('noindex',response['X-Robots-Tag'])

    def test_reconciliation_explains_four_files_difference_and_separate_confirmation(self):
        text=' '.join(Page(views.reconciliation_rules(self.request()).content.decode()).text)
        for term in ('Rapida · PP2','Kaspi · PP2','Kaspi · продажи','Заказы в передаче и доставке',
                     'Проверить и сохранить','Провести сверку','разница в штуках',
                     'Подтвердить и обновить остатки PP2','не меняют складской журнал'):
            self.assertIn(term,text)

    def test_both_entry_points_show_identical_text_and_safe_contextual_return(self):
        native=Page(views.reconciliation_rules(self.request()).content.decode())
        registry=Page(views.reconciliation_rules(self.request(referer='https://asiagreat.kz/')).content.decode())
        self.assertEqual(native.text,registry.text)
        self.assertEqual(registry.links,[views.REGISTRY_URL])
        malicious=Page(views.reconciliation_rules(self.request(referer='https://asiagreat.kz.evil.example/')).content.decode())
        self.assertEqual(malicious.links,native.links)

    def test_reading_cannot_submit_or_mutate(self):
        with patch.object(views,'load_guides') as loader:
            response=views.reconciliation_rules(self.request('post'))
        self.assertEqual(response.status_code,405)
        loader.assert_not_called()

    def test_login_and_existing_section_permission_required(self):
        request=self.request()
        request.user.is_authenticated=False
        self.assertEqual(views.reconciliation_rules(request).status_code,302)
        request=self.request(owner=False)
        request.user.is_active=False
        self.assertEqual(views.reconciliation_rules(request).status_code,403)
        for key in views.SECTIONS:
            with patch.object(views,'may_read',return_value=False):
                self.assertEqual(views.guide_page(self.request(owner=False),key).status_code,403)

    def test_managed_staff_use_only_their_existing_view_permission(self):
        module=ModuleType('procurement.staff_access')
        module.profile=lambda user:object()
        user=self.request(owner=False).user
        for key,section in views.SECTIONS.items():
            if key == 'salary':
                self.assertFalse(views.may_read(user, key))
                continue
            with patch.dict(sys.modules,{'procurement.staff_access':module}):
                with patch.object(module,'allowed',lambda user,s,action:s==section and action=='view',create=True):
                    self.assertTrue(views.may_read(user,key))
                with patch.object(module,'allowed',lambda *args:False,create=True):
                    self.assertFalse(views.may_read(user,key))

    def test_middleware_classifies_the_new_routes_as_reading_the_same_section(self):
        source=(ROOT/'procurement/staff_access.py').read_text()
        function=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=='requirements')
        namespace=dict(allowed=lambda *args:False,KIND_SECTION={})
        exec(compile(ast.Module(body=[function],type_ignores=[]),'<production permissions>','exec'),namespace)
        models=ModuleType('inventory.models')
        for name in ('GoodsDocument','StockDocument','ImportBatch','DocumentAttachment','ImportPreview'):
            setattr(models,name,object())
        with patch.dict(sys.modules,{'inventory.models':models}):
            for ns,name,section in [('inventory','updates_rules','reconciliation'),
                                    ('repricer','guide_rules','repricing'),('procurement','dashboard_rules','profitable')]:
                request=self.request(owner=False)
                request.resolver_match=SimpleNamespace(namespace=ns,url_name=name)
                self.assertEqual(set(namespace['requirements'](request,{})),{(section,'view')})


if __name__=='__main__':unittest.main()
