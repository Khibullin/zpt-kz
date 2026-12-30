import copy
import hashlib
from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, Client
from django.urls import reverse
from openpyxl import Workbook

from .models import PayrollCalculation, PayrollSalesSource, Item, StockDocument, StockEntry, CashEntry, KaspiOperation
from .payroll import summarize
from .payroll_import import upload_sales


def workbook(operations, start='01.10.2026', end='30.12.2026', suffix=''):
    headers=['#', 'Номер заказа (ID/RRN)', 'Дата операции', 'Тип операции', 'Детали покупки', 'Сумма операции (т)',
             'Комиссия за операции (т)', 'Комиссия Kaspi Pay (т)', 'Стоимость услуги за Kaspi Доставку',
             'Оплата услуг за акцию Бонусы на товар', 'Оплата услуг за акцию Бонусы за отзыв',
             'Комиссия за операции по карте (т)', 'Комиссия за обеспечение платежа (т)', 'Комиссия Kaspi Travel (т)',
             '№ документа Покупки/Возврата', 'Время']
    book=Workbook();sheet=book.active
    sheet.append(['Период:',f'{start} - {end}',suffix]);sheet.append(headers)
    for i, op in enumerate(operations,1):
        order,day,title,amount,*kind=op
        sheet.append([i,order,day,kind[0] if kind else 'Покупка',title,amount,0,0,0,0,0,0,0,0,f'DOC-{i}','10:00:00'])
    output=BytesIO();book.save(output);return output.getvalue()


class PayrollUploadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner=get_user_model().objects.create_superuser(username='payroll-owner',password='local-test')
        cls.employee=get_user_model().objects.create_user(username='payroll-employee',is_staff=True)
        cls.period=date(2026,12,1)
        cls.payload=dict(rows=[dict(row=1,date='01.12.2026',order='old',title='Фильтр FILT001',code='FILT001',group='Китай',value='1000',cost=None)],
            source_name='previous.xlsx',source_digest='a'*64,source_period='01.10.2026–15.12.2026',coverage_note='Предварительный расчёт')
        cls.original=PayrollCalculation.objects.create(period=cls.period,payload=cls.payload,created_by=cls.owner)

    def upload(self,raw,period=None):
        return upload_sales(raw,'sales.xlsx',period or self.period,self.owner)

    def test_upload_replaces_month_not_adds_and_preserves_every_prior_version(self):
        raw=workbook([('oct','01.10.2026','Фильтр FILT001',99999),('old','01.12.2026','Фильтр FILT001',1000),('new','20.12.2026','Фильтр FILT001',500)])
        counts=(StockDocument.objects.count(),StockEntry.objects.count(),CashEntry.objects.count(),KaspiOperation.objects.count())
        report,created=self.upload(raw)
        self.assertTrue(created);self.assertEqual(summarize(report.payload)['salary'],Decimal('100300'))
        original=PayrollCalculation.objects.get(pk=self.original.pk)
        self.assertEqual(original.payload,self.payload)
        self.assertEqual(PayrollCalculation.objects.count(),2)
        self.assertEqual(bytes(report.sales_source.original_data),raw)
        self.assertEqual(counts,(StockDocument.objects.count(),StockEntry.objects.count(),CashEntry.objects.count(),KaspiOperation.objects.count()))

    def test_exact_file_and_equivalent_month_rows_do_not_create_duplicates(self):
        operations=[('new','20.12.2026','Фильтр FILT001',500)]
        raw=workbook(operations)
        first,_=self.upload(raw)
        second,created=self.upload(raw)
        self.assertFalse(created);self.assertEqual(second.pk,first.pk)
        repacked=workbook(operations,suffix='Пересохранённый файл')
        third,created=self.upload(repacked)
        self.assertFalse(created);self.assertEqual(third.pk,first.pk)
        self.assertEqual(PayrollCalculation.objects.count(),2)

    def test_legacy_original_reupload_retains_source_without_adding_salary(self):
        raw=workbook([('old','01.12.2026','Фильтр FILT001',1000)])
        payload=copy.deepcopy(self.payload);payload['source_digest']=hashlib.sha256(raw).hexdigest()
        legacy=PayrollCalculation.objects.create(period=date(2026,11,1),created_by=self.owner,
            payload={**payload,'rows':[dict(payload['rows'][0],date='01.11.2026')]})
        # Exact same file is only a duplicate in its own month.
        saved,_=self.upload(raw)
        self.assertNotEqual(saved.pk,legacy.pk)
        old,created=self.upload(raw)
        self.assertFalse(created);self.assertEqual(old.pk,saved.pk)

    def test_full_month_and_next_month_are_separate_salaries(self):
        with patch('inventory.payroll_import.timezone.localdate',return_value=date(2027,2,1)):
            full,_=self.upload(workbook([('dec','25.12.2026','Фильтр FILT001',500)],end='31.12.2026'))
            january,_=self.upload(workbook([('jan','02.01.2027','Фильтр FILT001',200)],start='01.01.2027',end='31.01.2027'),date(2027,1,1))
        self.assertFalse(full.preliminary);self.assertFalse(january.preliminary)
        self.assertEqual(summarize(january.payload)['salary'],Decimal('100040'))
        self.assertEqual(PayrollCalculation.objects.filter(period=self.period).count(),2)

    def test_incomplete_start_older_report_wrong_month_or_corruption_are_rejected(self):
        for raw in [workbook([('x','20.12.2026','Фильтр FILT001',1)],start='15.12.2026'),
                    workbook([('x','01.11.2026','Фильтр FILT001',1)],end='30.11.2026'),
                    workbook([('x','01.12.2026','Фильтр FILT001',1)],end='10.12.2026')]:
            with self.subTest(raw=hashlib.sha256(raw).hexdigest()),self.assertRaises(ValidationError):self.upload(raw)
        self.assertEqual(PayrollSalesSource.objects.count(),0)
        self.assertEqual(PayrollCalculation.objects.count(),1)

    def test_omega_explicit_quantities_returns_and_unknown_cost(self):
        item=Item.objects.create(code='OMEG001',article='OMEG001',name='Деталь',source_supplier='Омега',unit='piece')
        StockDocument.objects.create(kind='receipt',item=item,warehouse='PP2',quantity=10,unit_cost=200,
            counterparty='Omega',date=date(2026,11,1),status='posted',created_by=self.owner)
        raw=workbook([('one','20.12.2026','Деталь OMEG001, 2 шт.',1000),
                      ('two','21.12.2026','Деталь OMEG001',700),
                      ('return','22.12.2026','Деталь OMEG001, 1 шт.',500,'Возврат'),
                      ('china-return','22.12.2026','Фильтр FILT001',100,'Возврат')])
        saved,_=self.upload(raw);totals=summarize(saved.payload)
        self.assertEqual(totals['omega_markup'],Decimal('300'))
        self.assertEqual(totals['china_sales'],Decimal('-100'))
        self.assertEqual(totals['pending_count'],1)
        self.assertEqual(totals['salary'],Decimal('100040'))

    def test_history_deltas_old_versions_upload_errors_and_download_permissions(self):
        self.client.force_login(self.owner)
        url=reverse('inventory:rashid_salary')
        raw=workbook([('old','01.12.2026','Фильтр FILT001',1500)])
        response=self.client.post(url,{'month':'2026-12','sales_file':SimpleUploadedFile('sales.xlsx',raw)})
        self.assertEqual(response.status_code,302)
        report=PayrollCalculation.objects.first()
        page=self.client.get(url)
        self.assertEqual(page.context['versions'][0]['delta'],Decimal('100'))
        self.assertEqual(page.context['months'][0]['count'],2)
        self.assertContains(page,'Загрузить и пересчитать')
        old_page=self.client.get(url,{'version':self.original.pk})
        self.assertEqual(old_page.context['totals']['salary'],Decimal('100200'))
        download=reverse('inventory:salary_source',args=[report.pk])
        self.assertEqual(b''.join(self.client.get(download).streaming_content),raw)
        self.client.force_login(self.employee)
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.client.post(url,{'month':'2026-12','sales_file':SimpleUploadedFile('sales.xlsx',raw)}).status_code,403)
        self.assertEqual(self.client.get(download).status_code,403)
        self.client.logout();self.assertEqual(self.client.get(download).status_code,302)
        self.client.force_login(self.owner)
        bad=self.client.post(url,{'month':'2026-12','sales_file':SimpleUploadedFile('sales.xlsx',b'invalid')})
        self.assertEqual(bad.status_code,400)
        self.assertEqual(PayrollCalculation.objects.count(),2)

    def test_upload_requires_csrf(self):
        client=Client(enforce_csrf_checks=True);client.force_login(self.owner)
        response=client.post(reverse('inventory:rashid_salary'),{'month':'2026-12'})
        self.assertEqual(response.status_code,403)
