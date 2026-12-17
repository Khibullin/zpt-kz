from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.urls import reverse
from .models import ImportBatch, StockSnapshot, StockEntry
from .update_views import batch_metrics
from .check_workspace import analyze
from .models import Item, ItemAlias


class StockReconciliationTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser(username='stock-check',password='test')
        self.client.force_login(self.user)

    def batch(self,kind,as_of=date(2026,12,2),digest=None):
        return ImportBatch.objects.create(kind=kind,as_of=as_of,digest=digest or kind,
            filename=kind+'.xlsx',created_by=self.user,original_data=b'private original')

    def row(self,batch,code,qty,price=None):
        return StockSnapshot.objects.create(batch=batch,warehouse='PP2',sku=code,name=code,quantity=qty,price=price)

    def test_default_page_only_reads_stock_sources_and_not_originals(self):
        rapida=self.batch('pp2');kaspi=self.batch('stock');self.batch('sales')
        self.row(rapida,'A',3);self.row(kaspi,'A',2)
        with CaptureQueriesContext(connection) as queries:
            response=self.client.get(reverse('inventory:updates'))
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'<h1>Сверка остатков</h1>',html=True)
        self.assertContains(response,'>Сверка остатков</a>')
        self.assertContains(response,'id_sales_file')
        self.assertContains(response,'id="stock-results"')
        self.assertEqual(response.context['analysis']['comparisons'][0]['difference'],1)
        reopened=self.client.get(reverse('inventory:updates'))
        self.assertContains(reopened,'id="stock-results"')
        self.assertEqual(reopened.context['analysis']['comparisons'][0]['difference'],1)
        sql=' '.join(q['sql'] for q in queries)
        self.assertNotIn('"original_data"',sql)
        self.assertEqual(response.context['selected_sources'],['pp2','stock','sales'])

    def test_stock_comparison_preserves_unknowns_and_does_not_post_stock(self):
        rapida=self.batch('pp2');kaspi=self.batch('stock')
        for batch,code,qty in [(rapida,'same',2),(kaspi,'same',2),
                               (rapida,'delta',5),(kaspi,'delta',3),
                               (rapida,'unknown',None),(kaspi,'unknown',4),
                               (kaspi,'kaspi-only',1)]:self.row(batch,code,qty)
        response=self.client.get(reverse('inventory:updates'),{'analyze':'1'})
        self.assertEqual(response.status_code,200)
        result=response.context['analysis']
        rows={r['code']:r for r in result['comparisons']}
        self.assertEqual(result['quantity_mismatch'],1)
        self.assertEqual(rows['delta']['difference'],2)
        self.assertIsNone(rows['unknown']['difference'])
        self.assertIsNone(rows['kaspi-only']['rapida'])
        self.assertEqual(StockEntry.objects.count(),0)

    def test_display_and_analysis_select_same_latest_source_date(self):
        latest=self.batch('pp2');self.row(latest,'A',5)
        self.batch('pp2',date(2026,11,1),'older-uploaded-later')
        response=self.client.get(reverse('inventory:updates'),{'analyze':'1'})
        block=next(b for b in response.context['blocks'] if b['kind']=='pp2')
        self.assertEqual(block['latest'],latest)
        self.assertEqual(response.context['analysis']['sources']['pp2']['batch'],latest)

    def test_metrics_aggregate_once_and_keep_incomplete_amount_unknown(self):
        batch=self.batch('stock')
        self.row(batch,'A',3,Decimal('10.50'))
        with self.assertNumQueries(1):stats=batch_metrics('stock',batch)
        self.assertEqual(stats['total_amount'],Decimal('31.50'))
        self.row(batch,'B',None,Decimal('20'))
        stats=batch_metrics('stock',batch)
        self.assertIsNone(stats['quantity']);self.assertIsNone(stats['total_amount'])

    def test_sales_upload_remains_available_separately(self):
        response=self.client.get(reverse('inventory:updates'),{'section':'sales'})
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'id_sales_file')


class ArticleReconciliationTests(TestCase):
    batch = StockReconciliationTests.batch
    row = StockReconciliationTests.row

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='article-check', password='test')
        self.client.force_login(self.user)
        self.rapida = self.batch('pp2')
        self.kaspi = self.batch('stock')

    def listing(self, sku, name, qty):
        row = self.row(self.kaspi, sku, qty)
        row.name = name
        row.save()
        return row

    def test_article_in_title_matches_different_sku_and_exports_same_pair(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.row(self.rapida, 'S3010140903', 6)
        self.listing('643307545', 'Воздушный фильтр S3010140903', 6)
        with CaptureQueriesContext(connection) as queries:
            result = analyze(['pp2', 'stock'])
        self.assertFalse(any(q['sql'].lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')) for q in queries))
        self.assertNotIn('"original_data"', ' '.join(q['sql'] for q in queries))
        self.assertEqual(len(result['comparisons']), 1)
        row = result['comparisons'][0]
        self.assertEqual((row['rapida_code'], row['kaspi_code']), ('S3010140903', '643307545'))
        self.assertEqual((row['rapida'], row['kaspi'], row['difference']), (6, 6, 0))
        self.assertEqual(row['status'], 'matched')
        self.assertTrue(row['needs_review'])
        response = self.client.get(reverse('inventory:updates'), {'analyze': '1', 'status': 'matched', 'export': 'xlsx'})
        values = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertEqual(values[-1][:2], ('S3010140903', '643307545'))
        self.assertEqual(values[-1][5:8], (6, 6, 0))
        self.assertEqual(ItemAlias.objects.count(), 0)
        self.assertEqual(StockEntry.objects.count(), 0)

    def test_case_and_formatting_match_without_matching_partial_article_or_alphabet(self):
        self.row(self.rapida, 'SA2E-8121211E-E1', 59)
        self.listing('correct', 'Фильтр sa2e8121211ee1', 58)
        self.listing('longer', 'Фильтр SA2E-8121211E-E10', 59)
        self.listing('suffix', 'Фильтр SA2E-8121211E-E1-SET', 59)
        self.listing('cyrillic', 'Фильтр SА2E-8121211E-E1', 59)  # Cyrillic А
        rows = {r['code']: r for r in analyze(['pp2', 'stock'])['comparisons']}
        self.assertEqual(rows['SA2E-8121211E-E1']['kaspi_code'], 'correct')
        self.assertEqual(rows['SA2E-8121211E-E1']['difference'], 1)
        for key in ('longer', 'suffix', 'cyrillic'):
            self.assertEqual(rows[key]['status'], 'missing_rapida')

    def test_two_listings_including_exact_sku_are_reviewed_without_summing(self):
        self.row(self.rapida, 'EM2E-8121211E', 46)
        self.listing('EM2E8121211E', 'Салонный воздушный фильтр BYD', 24)
        self.listing('482719437', 'Салонный фильтр EM2E-8121211E', 22)
        result = analyze(['pp2', 'stock'])
        self.assertEqual(len(result['comparisons']), 1)
        row = result['comparisons'][0]
        self.assertEqual(row['status'], 'review')
        self.assertIn('482719437', row['kaspi_code'])
        self.assertIn('EM2E8121211E', row['kaspi_code'])
        self.assertIsNone(row['kaspi'])
        self.assertIsNone(row['difference'])
        self.assertEqual(result['quantity_mismatch'], 0)

    def test_multiple_kaspi_cards_show_quantities_and_sum_without_confirming_stock(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.row(self.rapida, '1056022300', 40)
        self.listing('784189420', 'AG Parts масляный фильтр 1056022300', 20)
        self.listing('123554287_737968474', 'Масляный фильтр 1056022300', 20)
        response = self.client.get(reverse('inventory:updates'))
        row = response.context['analysis']['comparisons'][0]
        self.assertEqual(row['kaspi_listed_total'], 40)
        self.assertTrue(row['kaspi_group_pending'])
        self.assertEqual([s['qty'] for s in row['kaspi_rows']], [20, 20])
        self.assertIsNone(row['kaspi'])
        self.assertIsNone(row['difference'])
        self.assertEqual(row['status'], 'review')
        self.assertContains(response, '2 карточки Kaspi · проверить схему остатка')
        self.assertContains(response, 'сумма SKU')
        self.assertContains(response, 'SKU 784189420')
        self.assertContains(response, 'SKU 123554287_737968474')
        self.assertContains(response, '20 · AG Parts масляный фильтр 1056022300')
        response = self.client.get(reverse('inventory:updates'), {'export': 'xlsx'})
        sheet = load_workbook(BytesIO(response.content)).active
        values = list(sheet.values)
        header = next(r for r in values if r[0] == 'Код Rapida')
        exported = dict(zip(header, values[-1]))
        self.assertIsNone(exported['Kaspi, шт.'])
        self.assertEqual(exported['Сумма количеств по карточкам Kaspi (справочно)'], 40)
        self.assertIn('784189420 — 20', exported['Карточки Kaspi: SKU — количество'])
        self.assertEqual(exported['Схема остатка Kaspi'], 'Требует подтверждения')
        self.assertFalse(ItemAlias.objects.exists())
        self.assertFalse(StockEntry.objects.exists())

    def test_missing_quantity_in_one_card_keeps_sum_unknown(self):
        self.row(self.rapida, '1056022300', 40)
        self.listing('784189420', 'Фильтр 1056022300', 20)
        self.listing('other', 'Фильтр 1056022300', None)
        response = self.client.get(reverse('inventory:updates'))
        row = response.context['analysis']['comparisons'][0]
        self.assertIsNone(row['kaspi_listed_total'])
        self.assertIsNone(row['kaspi'])
        self.assertContains(response, 'не указано · Фильтр 1056022300')
        self.assertNotContains(response, 'сумма SKU')

    def test_two_possible_articles_do_not_choose_first_or_report_missing(self):
        self.row(self.rapida, 'ABC12345', 2)
        self.row(self.rapida, 'DEF12345', 3)
        self.listing('unknown', 'Фильтр ABC12345 / DEF12345', 5)
        rows = analyze(['pp2', 'stock'])['comparisons']
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r['status'] == 'review' for r in rows))
        self.assertTrue(all(r['difference'] is None for r in rows))

    def test_period_and_slash_are_part_of_article(self):
        self.row(self.rapida, 'AB12.345', 2)
        self.row(self.rapida, 'CD12/345', 3)
        self.listing('dot', 'Фильтр AB12345', 2)
        self.listing('slash', 'Фильтр CD12345', 3)
        rows = analyze(['pp2', 'stock'])['comparisons']
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(r['status'] == 'missing_kaspi' for r in rows), 2)

    def test_confirmed_alias_and_packaging_multiplier_take_precedence(self):
        item = Item.objects.create(code='MASTER', article='OTHER12345', name='Confirmed')
        self.row(self.rapida, 'R12345', 2)
        self.listing('K12345', 'Фильтр ABC12345', 4)
        self.row(self.rapida, 'ABC12345', 8)
        for source, code, factor in [('rapida', 'R12345', 2), ('kaspi', 'K12345', 1)]:
            ItemAlias.objects.create(source=source, code=code, item=item, multiplier=factor, confirmed_by=self.user)
        rows = {r['code']: r for r in analyze(['pp2', 'stock'])['comparisons']}
        self.assertEqual(rows['R12345']['difference'], 0)
        self.assertFalse(rows['R12345']['needs_review'])
        self.assertEqual(rows['ABC12345']['status'], 'missing_kaspi')
        self.assertEqual(ItemAlias.objects.count(), 2)


class UploadHistoryTests(TestCase):
    batch = StockReconciliationTests.batch
    row = StockReconciliationTests.row

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='history-check', password='test')
        self.client.force_login(self.user)

    def test_visible_history_keeps_all_imports_and_marks_current_by_data_date(self):
        current = self.batch('pp2', date(2026, 12, 3), 'current')
        older = self.batch('pp2', date(2026, 11, 30), 'older-uploaded-later')
        kaspi = self.batch('stock')
        sales=self.batch('sales')
        self.row(current, 'new', 2)
        self.row(older, 'old', 5)
        self.row(kaspi, 'new', 2)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('inventory:updates'))
        self.assertContains(response, 'История загрузок')
        self.assertContains(response, 'id="upload-history"')
        self.assertNotIn('<details', response.content.decode().split('id="upload-history"', 1)[1].split('</section>', 1)[0])
        history = list(response.context['history_page'])
        self.assertEqual([b['pk'] for b in history], [sales.pk, kaspi.pk, older.pk, current.pk])
        self.assertEqual([b['rows'] for b in history], [0, 1, 1, 1])
        self.assertEqual([b['current'] for b in history], [True, True, False, True])
        self.assertNotIn('"original_data"', ' '.join(q['sql'] for q in queries))
        self.assertContains(response, reverse('inventory:batch_file', args=[older.pk]))

    def test_history_pages_keep_result_filters_and_do_not_load_archives(self):
        for n in range(7):
            self.batch('pp2', digest=f'history-{n}')
        params = {'analyze': '1', 'status': 'missing_kaspi', 'q': 'test', 'sort': '-rapida', 'history_page': '2'}
        response = self.client.get(reverse('inventory:updates'), params)
        page = response.context['history_page']
        self.assertEqual(page.paginator.count, 7)
        self.assertEqual(len(page), 2)
        qs = response.context['history_querystring']
        for value in ('analyze=1', 'status=missing_kaspi', 'q=test', 'sort=-rapida'):
            self.assertIn(value, qs)
        self.assertNotIn('history_page', qs)
        response = self.client.get(reverse('inventory:updates'), {'history_page': 'bad'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['history_page'].number, 1)

    def test_upload_is_immediately_visible_and_repeat_reports_existing_file(self):
        from io import BytesIO
        from openpyxl import Workbook
        from django.core.files.uploadedfile import SimpleUploadedFile
        book = Workbook()
        book.active.append(['Продукт', 'Кол-во'])
        book.active.append(['S3010140903', 6])
        raw = BytesIO()
        book.save(raw)
        url = reverse('inventory:updates')
        for attempt in range(2):
            response = self.client.post(url, {'action': 'quick', 'pp2_date': '2026-12-03',
                'pp2_file': SimpleUploadedFile('rapida_today.xlsx', raw.getvalue())}, follow=True)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'rapida_today.xlsx')
            self.assertEqual(response.context['history_page'].paginator.count, 1)
            self.assertEqual(response.context['history_page'][0]['rows'], 1)
            self.assertContains(response, 'уже загружен, без дублей' if attempt else 'сохранено 1 строк')
        self.assertEqual(StockSnapshot.objects.count(), 1)
        self.assertEqual(StockEntry.objects.count(), 0)

    def test_history_is_protected_by_existing_accounting_access(self):
        self.batch('pp2')
        self.client.logout()
        response = self.client.get(reverse('inventory:updates'))
        self.assertEqual(response.status_code, 302)
        self.assertNotContains(response, 'pp2.xlsx', status_code=302)
