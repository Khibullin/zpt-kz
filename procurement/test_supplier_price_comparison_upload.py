"""Omega version comparisons replace the retired cross-supplier workspace."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, SimpleTestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from .models import OmegaPriceList, Supplier, Offer, EmployeeAccess, Membership, PermanentBuyingItem
from .omega_price_comparison import compare_rows, parse_file


def price_file(rows):
    book = Workbook(); sheet = book.active
    sheet.append(['Бренд','Артикул','Наименование','Цена','Остаток'])
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value,str): cell.data_type = 's'
    out = BytesIO(); book.save(out)
    return SimpleUploadedFile('omega.xlsx', out.getvalue())


def row(article, cost='100', stock='2', brand='NGK'):
    return dict(brand=brand, article=article, name='Свеча', cost=cost, stock=stock)


class ComparisonMathTests(SimpleTestCase):
    def test_prices_stock_new_removed_and_unknown(self):
        old = [row('A'), row('B', stock='0'), row('C'), row('D'), row('E', cost='0'), row('F')]
        new = [row('A','90', '0'), row('B','110','20>'), row('C',stock=''), row('E','10'), row('G')]
        result = {r['article']:r for r in compare_rows(old,new)}
        self.assertEqual(result['A']['percent'], Decimal('-10'))
        self.assertEqual(result['A']['tags'], ['cheaper','unavailable'])
        self.assertEqual(result['B']['tags'], ['dearer','available'])
        self.assertNotIn('unavailable', result['C']['tags'])
        self.assertEqual(result['D']['tags'], ['removed'])
        self.assertEqual(result['G']['tags'], ['new'])
        self.assertIsNone(result['E']['percent'])
        self.assertIsNone(result['D']['new_price'])

    def test_full_article_and_brand_are_required_for_match(self):
        result=compare_rows([row('A-1'),row('A1',brand='CTR')],[row('A1')])
        self.assertEqual(len(result),3)

    def test_duplicate_does_not_choose_cheapest_or_block_upload(self):
        parsed=parse_file(price_file([['NGK','A','Свеча',100,2],['NGK','A','Свеча',90,3]]))
        self.assertEqual(len(parsed),2)
        comparison=compare_rows([row('A')],parsed)[0]
        self.assertEqual(comparison['tags'],['conflict'])
        self.assertIsNone(comparison['delta'])
        self.assertEqual(comparison['new_price_text'],'100 / 90')


class OmegaWorkspaceTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('omega-admin','omega@example.com','test-password')
        self.client.force_login(self.user)
        self.url=reverse('procurement:supplier_price_comparison')
        self.supplier=Supplier.objects.create(name='Omega')
        self.offer=Offer.objects.create(supplier=self.supplier,brand='NGK',article='A',name='Свеча',cost=123,stock='5')

    def upload(self, lines, checked='2026-12-01', **extra):
        return self.client.post(self.url, dict(file=price_file(lines),checked_on=checked,**extra),follow=True)

    def test_upload_history_is_immutable_and_operational_prices_unchanged(self):
        self.upload([['NGK','A','Свеча',100,2]])
        response=self.upload([['NGK','A','Свеча',90,3]],'2026-12-04')
        self.assertEqual(OmegaPriceList.objects.count(),2)
        self.assertEqual(self.client.get(self.url, {'mode':'cheaper'}).context['total'],1)
        self.assertContains(response,'Прайсы Omega')
        self.assertNotContains(response,'ZakaZAuto')
        self.assertNotContains(response,'Phaeton')
        self.offer.refresh_from_db(); self.assertEqual(self.offer.cost,123)
        oldest=OmegaPriceList.objects.order_by('pk').first()
        self.assertEqual(oldest.rows[0]['cost'],'100')
        self.assertTrue(oldest.original)

    def test_repeat_file_and_same_date_distinct_versions(self):
        file=price_file([['NGK','A','Свеча',100,2]]); original=file.read()
        for _ in range(2):
            self.client.post(self.url,{'file':SimpleUploadedFile('omega.xlsx',original),'checked_on':'2026-12-01'})
        self.assertEqual(OmegaPriceList.objects.count(),1)
        self.upload([['NGK','A','Свеча',90,2]])
        self.assertEqual(OmegaPriceList.objects.count(),2)

    def test_reject_other_supplier_and_invalid_file(self):
        self.upload([['NGK','A','Свеча',100,2]],supplier='Phaeton')
        self.upload([['','A','Свеча',100,2]])
        self.assertFalse(OmegaPriceList.objects.exists())

    def test_export_all_filtered_rows_and_literal_formula_text(self):
        self.upload([['NGK',f'A{i}', '=2+2',100,2] for i in range(61)])
        self.upload([['NGK',f'A{i}', '=2+2',90,3] for i in range(61)],'2026-12-04')
        response=self.client.get(self.url,{'mode':'cheaper','export':'1'})
        book=load_workbook(BytesIO(response.content)); sheet=book.active
        self.assertEqual(sheet.max_row,66)
        self.assertEqual(sheet['C6'].value,'=2+2')
        self.assertEqual(sheet['C6'].data_type,'s')

    def test_pair_validation_and_retained_original(self):
        self.upload([['NGK','A','Свеча',100,2]])
        batch=OmegaPriceList.objects.get()
        response=self.client.get(self.url,{'old':batch.pk,'new':batch.pk})
        self.assertFalse(response.context['valid_pair'])
        download=self.client.get(self.url,{'download':batch.pk})
        self.assertEqual(download.content,bytes(batch.original))
        self.assertEqual(self.client.get(self.url,{'download':'invalid'}).status_code,404)

    def test_profitable_filter(self):
        PermanentBuyingItem.objects.create(offer=self.offer, title='Свеча', cost_snapshot=100, kaspi_price_snapshot=500, commission_snapshot=10, expenses_snapshot=50, profit_snapshot=300, roi_snapshot=300)
        self.upload([['NGK','A','Свеча',100,2],['CTR','B','Деталь',200,2]])
        self.upload([['NGK','A','Свеча',90,2],['CTR','B','Деталь',190,2]],'2026-12-04')
        response=self.client.get(self.url,{'profitable':'1','mode':'cheaper'})
        self.assertEqual(response.context['total'],1)

    def test_employee_upload_and_export_require_distinct_grants(self):
        user=get_user_model().objects.create_user('viewer')
        Membership.objects.create(user=user,role='sales')
        EmployeeAccess.objects.create(user=user,email='viewer@example.com',enabled=True,email_verified=True,grants={'suppliers':['view']})
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code,200)
        self.assertEqual(self.upload([['NGK','A','Свеча',100,2]]).status_code,403)
        self.assertEqual(self.client.get(self.url,{'export':'1'}).status_code,403)
        self.assertEqual(self.client.get(self.url,{'download':'1'}).status_code,403)

    def test_uploading_old_after_new_still_compares_chronologically(self):
        self.upload([['NGK','A','Свеча',90,2]],'2026-12-04')
        response=self.upload([['NGK','A','Свеча',100,2]],'2026-12-01')
        self.assertTrue(response.context['valid_pair'])
        self.assertEqual(self.client.get(self.url, {'mode':'cheaper'}).context['total'],1)

    def test_primary_tabs_default_new_and_preserve_pair_search_and_paging(self):
        self.upload([['NGK','A','Свеча',100,2], ['NGK','B','Свеча',100,0]])
        self.upload([['NGK','A','Свеча',90,3], ['NGK','B','Свеча',100,2]] +
                    [['NGK',f'NEW{i}','Свеча',150,0] for i in range(60)], '2026-12-04')
        response=self.client.get(self.url)
        self.assertEqual(response.context['mode'],'new')
        self.assertEqual(response.context['total'],60)
        self.assertContains(response,'Новые товары · 60')
        self.assertContains(response,'Подешевели · 1')
        self.assertNotContains(response,'<th>Старая цена, ₸</th>',html=True)
        self.assertEqual(len(response.context['page']),50)
        params={'old':response.context['old'].pk, 'new':response.context['new'].pk, 'q':'Свеча'}
        response=self.client.get(self.url,params)
        cheaper_url='?' + response.context['tabs'][1]['query']
        response=self.client.get(self.url+cheaper_url)
        self.assertEqual(response.context['total'],1)
        self.assertEqual(response.context['q'],'Свеча')
        self.assertEqual(response.context['page'][0]['reduction'],Decimal('10'))
        self.assertContains(response,'<th>Снижение, %</th>',html=True)
        self.assertContains(response,'Из «Выгодных к закупке»')
        response=self.client.get(self.url,{**params,'mode':'new','page':2})
        self.assertEqual(len(response.context['page']),10)
        self.assertEqual(response.context['mode'],'new')

    def test_exports_use_selected_table_columns_and_positive_reduction(self):
        self.upload([['NGK','A','Свеча',100,2]])
        self.upload([['NGK','A','Свеча',90,3], ['NGK','NEW','Новинка',250,5]], '2026-12-04')
        response=self.client.get(self.url,{'mode':'new','export':'1'})
        sheet=load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet.max_column,5)
        self.assertEqual(sheet['B6'].value,'NEW')
        self.assertEqual(sheet['D6'].value,250)
        response=self.client.get(self.url,{'mode':'cheaper','export':'1'})
        sheet=load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet.max_column,8)
        self.assertEqual(sheet['B6'].value,'A')
        self.assertEqual(sheet['F6'].value,10)
        self.assertEqual(sheet['G6'].value,10)
        self.assertEqual(sheet['H6'].value,'3')


    def publish_monitoring(self, rows):
        from .models import Activity
        old, new = list(OmegaPriceList.objects.order_by('checked_on', 'id'))
        return Activity.objects.create(user=self.user, action='manual_monitoring_checkpoint', details={
            'job':'omega_price_monitoring_report', 'supplier_id':self.supplier.pk, 'kind':'search',
            'records':[{'pricelist_sha256':new.sha256, 'old_pricelist_sha256':old.sha256,
                        'checked_on':'08.12.2026', 'scope':'Проверено по артикулу', 'rows':rows}]})

    def test_published_results_filter_and_export_keep_all_matching_rows(self):
        self.upload([['NGK','OLD','Свеча',100,2]])
        self.upload([['NGK',f'N{i}','Новинка',150,5] for i in range(61)],'2026-12-04')
        self.publish_monitoring([dict(brand='NGK',article=f'N{i}',cost='150',code='not_found',
            reason='Нет точного артикула') for i in range(61)])
        response=self.client.get(self.url,{'result':'not_found','page':2})
        self.assertEqual(response.context['total'],61)
        self.assertEqual(len(response.context['page']),11)
        self.assertContains(response,'Нет точного артикула')
        self.assertContains(response,'Не найдено точное совпадение артикула:')
        self.assertIn('result=not_found',response.context['page_query'])
        sheet=load_workbook(BytesIO(self.client.get(self.url,{'result':'not_found','export':'1'}).content)).active
        self.assertEqual(sheet.max_row,66)
        self.assertEqual(sheet['F6'].value,'Не найдено точное совпадение артикула')
        self.assertEqual(sheet['J6'].value,'Нет точного артикула')
        response=self.client.get(self.url,{'result':'eligible'})
        self.assertEqual(response.context['total'],0)

    def test_report_is_scoped_to_exact_file_pair_and_cost(self):
        self.upload([['NGK','OLD','Свеча',100,2]])
        self.upload([['NGK','NEW','Новинка',150,5]],'2026-12-04')
        event=self.publish_monitoring([dict(brand='NGK',article='NEW',cost='151',code='eligible',reason='Подходит')])
        response=self.client.get(self.url)
        self.assertEqual(response.context['page'][0]['monitoring']['code'],'unchecked')
        event.details['records'][0]['pricelist_sha256']='other-file'
        event.save()
        self.assertIsNone(self.client.get(self.url).context['monitoring'])
        self.assertIsNone(self.client.get(self.url,{'mode':'cheaper'}).context['monitoring'])
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.cost,123)
        self.assertFalse(PermanentBuyingItem.objects.exists())


from importlib import import_module
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import TransactionTestCase


class OmegaArchiveMigrationTests(TransactionTestCase):
    def test_preserves_omega_before_removing_comparison_table(self):
        state = MigrationLoader(connection).project_state([('procurement','0161_omega_price_history')])
        Legacy = state.apps.get_model('procurement','SupplierComparisonPriceList')
        Update = state.apps.get_model('procurement','PriceUpdate')
        user=get_user_model().objects.create_user('migration-user')
        supplier=Supplier.objects.create(name='Omega')
        offer=Offer.objects.create(supplier=supplier,brand='NGK',article='A',name='Свеча',cost=123,stock='5')
        Update.objects.create(supplier_id=supplier.pk,user_id=user.pk,filename='old.xlsx',sha256='old',checked_on='2026-12-01',status='done',full_catalog=True,rows=[row('A')],row_count=1)
        Update.objects.create(supplier_id=supplier.pk,user_id=user.pk,filename='partial.xlsx',sha256='partial',checked_on='2026-12-02',status='done',full_catalog=False,rows=[row('B')],row_count=1)
        with connection.schema_editor() as editor: editor.create_model(Legacy)
        try:
            Legacy.objects.create(supplier_code='Omega',filename='new.xlsx',checked_on='2026-12-04',uploaded_by_id=user.pk,rows=[row('A','90')])
            Legacy.objects.create(supplier_code='Phaeton',filename='other.xlsx',checked_on='2026-12-04',uploaded_by_id=user.pk,rows=[row('Z')])
            with connection.schema_editor() as editor:
                import_module('procurement.migrations.0162_archive_omega_remove_supplier_comparison').archive_omega(state.apps,editor)
            self.assertEqual(set(OmegaPriceList.objects.values_list('filename',flat=True)),{'old.xlsx','new.xlsx'})
            offer.refresh_from_db(); self.assertEqual(offer.cost,123)
        finally:
            with connection.schema_editor() as editor: editor.delete_model(Legacy)
