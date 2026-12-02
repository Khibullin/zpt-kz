from io import BytesIO
from openpyxl import load_workbook
from django.urls import reverse
from django.test import TestCase
from . import test_stock_reconciliation as stock_tests
from .models import Item,ItemAlias,StockEntry


class ReconciliationFilterTests(TestCase):
    batch=stock_tests.StockReconciliationTests.batch
    row=stock_tests.StockReconciliationTests.row
    def setUp(self):
        stock_tests.StockReconciliationTests.setUp(self)
        self.rapida=self.batch('pp2');self.kaspi=self.batch('stock')
        for code,left,right in [('same',3,3),('diff',5,2),('zero',0,0),('unknown',None,2)]:
            self.row(self.rapida,code,left);self.row(self.kaspi,code,right)
        self.row(self.rapida,'rapida-only',8)
        self.row(self.kaspi,'kaspi-only',6)
        self.row(self.rapida,'duplicate',2);self.row(self.rapida,'duplicate-2',3);self.row(self.kaspi,'duplicate',5)
        duplicated=Item.objects.create(code='DUP',article='DUP',name='Duplicate')
        for source,code in [('rapida','duplicate'),('rapida','duplicate-2'),('kaspi','duplicate')]:
            ItemAlias.objects.create(source=source,code=code,item=duplicated,multiplier=1,confirmed_by=self.user)
        item=Item.objects.create(code='MASTER',article='ARTICLE-7',name='Linked',brand='WXQP')
        ItemAlias.objects.create(source='rapida',code='R-007',item=item,multiplier=2,confirmed_by=self.user)
        ItemAlias.objects.create(source='kaspi',code='K-007',item=item,multiplier=1,confirmed_by=self.user)
        self.row(self.rapida,'R-007',2);r=self.row(self.kaspi,'K-007',4)
        r.brand='WXQP';r.save()

    def response(self,**params):
        return self.client.get(reverse('inventory:updates'),{'analyze':'1',**params})

    def test_filter_membership_and_separate_source_codes(self):
        expected={'missing_kaspi':{'rapida-only'},'missing_rapida':{'kaspi-only'},
                  'different':{'diff'},'matched':{'same','zero','R-007'}}
        for status,codes in expected.items():
            with self.subTest(status=status):
                response=self.response(status=status)
                self.assertEqual({r['code'] for r in response.context['result_page']},codes)
        response=self.response(q='ARTICLE-7')
        row=response.context['result_page'][0]
        self.assertEqual((row['rapida_code'],row['kaspi_code']),('R-007','K-007'))
        self.assertEqual(row['difference'],0)
        self.assertEqual(self.response(q='WXQP').context['result_filters']['count'],1)
        review=self.response(status='review')
        rows={r['code']:r for r in review.context['result_page']}
        self.assertIn('unknown',rows);self.assertIn('duplicate',rows)
        self.assertNotIn('R-007',rows)
        self.assertIsNone(rows['duplicate']['difference'])
        self.assertEqual(StockEntry.objects.count(),0)

    def test_empty_selection_and_validated_parameters(self):
        response=self.response(q='absent text',status='missing_kaspi')
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'По выбранным фильтрам позиций нет')
        response=self.response(status='invalid',sort='invalid')
        self.assertEqual(response.context['result_filters']['status'],'all')
        self.assertEqual(response.context['result_filters']['sort'],'code')

    def test_search_counts_and_sort_keep_unknowns_last_both_directions(self):
        response=self.response(q='only')
        counts={x['value']:x['count'] for x in response.context['result_filters']['status_options']}
        self.assertEqual(counts['all'],2)
        self.assertEqual(counts['missing_kaspi'],1)
        for sort in ['rapida','-rapida','kaspi','-kaspi','difference','-difference']:
            rows=list(self.response(sort=sort).context['result_page'])
            key=sort.lstrip('-');values=[r[key] for r in rows]
            known=[v for v in values if v is not None]
            expected=sorted(known,key=abs if key=='difference' else None,reverse=sort.startswith('-'))
            self.assertEqual(known,expected)
            self.assertEqual(values[:len(known)],known)

    def test_export_full_selection_retains_codes_and_safe_text_and_metadata(self):
        for n in range(65):self.row(self.rapida,f'000{n:03}',n)
        snap=self.row(self.rapida,'000formula',None)
        snap.name='=HYPERLINK("external")';snap.save()
        response=self.response(status='missing_kaspi',q='000',sort='-rapida',page='2',export='xlsx')
        self.assertEqual(response.status_code,200)
        self.assertIn('attachment',response['Content-Disposition'])
        sheet=load_workbook(BytesIO(response.content)).active
        header=next(i for i,row in enumerate(sheet.values,1) if row[0]=='Код Rapida')
        rows=list(sheet.values)[header:]
        self.assertEqual(len(rows),66)
        self.assertEqual(rows[0][0],'000064')
        self.assertEqual(rows[-1][2],'=HYPERLINK("external")')
        self.assertIsNone(rows[-1][5]);self.assertIsNone(rows[-1][6])
        self.assertEqual(sheet.cell(sheet.max_row,3).data_type,'s')
        self.assertIn('pp2.xlsx',str(list(sheet.values)[:header]))
        self.assertIn('2026-12-02',str(list(sheet.values)[:header]))
        page=self.response(status='missing_kaspi',q='000',sort='-rapida')
        self.assertEqual(page.context['result_page'].paginator.count,66)
        self.assertIn('q=000',page.context['result_filters']['querystring'])
        self.assertIn('sort=-rapida',page.context['result_filters']['querystring'])
