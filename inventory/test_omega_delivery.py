import importlib
from datetime import date
from decimal import Decimal
from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from .test_supplier_statements import SupplierEvidenceTests
from .models import GoodsDocument, SupplierStatement, StockDocument, StockEntry, CashEntry, ImportBatch, Item, StockSnapshot
from .supplier_statements import visible_statements, balance_totals


class OmegaDeliveryTests(TestCase):
    snapshot = SupplierEvidenceTests.snapshot

    def setUp(self):
        SupplierEvidenceTests.setUp(self)
        self.apply(apps, self.editor)
        self.record = importlib.import_module('inventory.migrations.0032_omega_delivery_and_balance_20261228').apply_delivery

    def test_record_is_idempotent_and_preserves_stock_cash_and_old_act(self):
        before = self.snapshot()
        original = SupplierStatement.objects.get()
        original_bytes = bytes(original.data)
        self.record(apps, self.editor)
        self.record(apps, self.editor)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(CashEntry.objects.exists())
        self.assertEqual(GoodsDocument.objects.filter(number='00ТК-033979').count(), 1)
        doc = GoodsDocument.objects.get(number='00ТК-033979')
        self.assertTrue(doc.evidence_only)
        self.assertIsNone(doc.accepted_on)
        self.assertFalse(doc.lines.exists())
        self.assertEqual(doc.attachments.count(), 1)
        self.assertEqual(len(doc.source_lines), 10)
        self.assertEqual(sum(r['planned'] for r in doc.source_lines), 15)
        self.assertEqual(sum(Decimal(r['amount']) for r in doc.source_lines), Decimal('93634.00'))
        self.assertEqual(doc.source_lines[1]['planned'], 2)
        self.assertEqual(doc.source_lines[1]['amount'], '9410.01')
        original.refresh_from_db()
        self.assertEqual(bytes(original.data), original_bytes)
        self.assertEqual(original.closing_advance, Decimal('205486.00'))
        current = list(visible_statements(self.owner).filter(is_current=True))
        self.assertEqual(sorted(s.closing_advance for s in current), [Decimal('454.00'), Decimal('111852.00')])
        self.assertTrue(all(s.calculated_advance == s.closing_advance for s in current))
        self.assertEqual(balance_totals(visible_statements(self.owner))[0]['amount'], Decimal('112306.00'))

    def test_register_and_reconciliation_display_pending_invoice_without_acceptance(self):
        self.record(apps, self.editor)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('inventory:purchases'))
        self.assertContains(response, '112')
        entry = next(e for e in response.context['page'] if e['number'] == '00ТК-033979')
        self.assertEqual((entry['received'], entry['awaiting'], entry['amount']), (0, 15, Decimal('93634.00')))
        self.assertFalse(entry['stock_known'])
        old_entry = next(e for e in response.context['page'] if e['number'] == 'ЗК-000004')
        self.assertEqual(len(old_entry['invoice_lines']), 1)
        self.assertEqual(old_entry['invoice_lines'][0].amount, Decimal('124763.00'))
        self.assertContains(response, 'Рапида ещё не оприходовала')
        doc = GoodsDocument.objects.get(number='00ТК-033979')
        detail = self.client.get(reverse('inventory:goods_detail', args=[doc.pk]))
        self.assertContains(detail, '720361')
        self.assertNotContains(detail, 'Провести документ')
        self.assertNotContains(detail, 'Историческое перемещение')
        reconciliation = self.client.get(reverse('inventory:updates'))
        self.assertContains(reconciliation, 'В Kaspi загружены не все товары')
        self.assertContains(reconciliation, 'не является недостачей')
        self.assertEqual(len(reconciliation.context['pending_receipts']), 1)

    def test_pending_invoice_prevents_stock_adjustment_even_with_explicit_source(self):
        self.record(apps, self.editor)
        item = Item.objects.create(code='WXQP720361', article='720361', brand='WXQP', name='Диск')
        rapida = ImportBatch.objects.create(kind='pp2',digest='rapida',filename='rapida.xlsx',as_of=date(2026,12,28),created_by=self.owner)
        kaspi = ImportBatch.objects.create(kind='stock',digest='kaspi',filename='ACTIVE.xlsx',as_of=rapida.as_of,created_by=self.owner)
        StockSnapshot.objects.create(batch=rapida,warehouse='PP2',sku='720361',name='Диск',brand='WXQP',quantity=0)
        StockSnapshot.objects.create(batch=kaspi,warehouse='PP2',sku='720361',name='Диск',brand='WXQP',quantity=2)
        from .stock_confirmation import stock_plan
        plan = stock_plan(rapida,kaspi,source='Rapida')
        self.assertEqual(plan['eligible'], 0)
        self.assertIn('ещё не оприходовала', plan['rows'][0]['reason'])

    def test_note_matching_never_changes_source_quantities_or_other_brand(self):
        self.record(apps, self.editor)
        from .pending_receipts import pending_documents, add_pending_notes
        from .reconciliation_report import row_note
        analysis={'comparisons':[
            dict(code='720361', article='720361', brand='WXQP', rapida=None, kaspi=2, status='missing_rapida'),
            dict(code='720361', article='720361', brand='OTHER', rapida=0, kaspi=0, status='matched')]}
        add_pending_notes(analysis, list(pending_documents(self.owner)))
        first, other = analysis['comparisons']
        self.assertEqual((first['rapida'],first['kaspi']), (None,2))
        self.assertIn('Поставка ожидает',row_note(first)[0])
        self.assertNotIn('pending_receipt_note',other)
        self.assertFalse(pending_documents(self.owner).filter(lines__isnull=False).exists())
