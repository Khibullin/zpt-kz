from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.urls import reverse
from .models import ImportBatch, StockSnapshot, StockEntry
from .update_views import batch_metrics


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
        self.assertNotContains(response,'id_sales_file')
        sql=' '.join(q['sql'] for q in queries)
        self.assertNotIn('"original_data"',sql)
        self.assertNotIn('inventory_kaspioperation',sql)
        self.assertEqual(response.context['selected_sources'],['pp2','stock'])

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
