from copy import deepcopy
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .manual_buying_upload import import_manual_buying_upload
from .models import Activity, KaspiPriceAudit, Offer, PermanentBuyingItem, Preferences, Supplier
from .upload_history import resolve_upload_filter


class UploadHistoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('uploads-owner', 'owner@example.test', 'test')
        self.client.force_login(self.user)
        Preferences.objects.create(user=self.user, commission=Decimal('12.5'), expenses=Decimal(250))
        self.supplier = Supplier.objects.create(name='Phaeton DC')
        self.offer = Offer.objects.create(supplier=self.supplier, brand='CTR', article='CQ0300L',
            name='Рычаг передний нижний левый', cost=Decimal(15633), stock='6')
        self.payload = {'supplier': 'Phaeton DC', 'label': 'Phaeton — 10 рычагов — 29.11.2026',
            'source': 'manual_arms_20261129.json', 'checked_on': '2026-11-29',
            'supplier_pricelist': 'Phaeton.xlsx', 'supplier_pricelist_sha256': 'a' * 64,
            'rows': [{'brand': 'CTR', 'article': 'CQ0300L', 'cost': 15633, 'stock': 5,
                'source_row': 1, 'price': 19260, 'product_id': '121149084',
                'url': 'https://kaspi.kz/shop/p/ctr-rychag-podveski-cq0300l-121149084/',
                'seller': 'STELLOX'}]}

    def import_event(self, price=None, source=None):
        payload = deepcopy(self.payload)
        if price is not None:
            payload['rows'][0]['price'] = price
        if source:
            payload['source'] = source
        return import_manual_buying_upload(payload, self.user)

    def test_history_reads_metadata_without_large_manual_payload(self):
        from .upload_history import upload_history
        event = self.import_event()
        details = {**event.details, 'raw_payload': 'preserve-original-' * 100000}
        Activity.objects.filter(pk=event.pk).update(details=details)
        # Only the metadata annotation should be hydrated from PostgreSQL.
        with patch.object(Activity, 'from_db', wraps=Activity.from_db) as hydrate:
            entries = upload_history(self.supplier)
        self.assertEqual(entries[0]['id'], event.pk)
        self.assertEqual(entries[0]['label'], self.payload['label'])
        for call in hydrate.call_args_list:
            self.assertNotIn('details', call.args[1])
        event.refresh_from_db()
        self.assertEqual(event.details, details)

    def test_history_preserves_session_completion_with_legacy_missing_field(self):
        from .upload_history import upload_history
        event = self.import_event()
        source = KaspiPriceAudit.objects.get().source_filename
        complete = Activity.objects.create(action='apify_upload_session', details={
            'filename': source, 'total_batches': 2, 'next_batch': 2})
        incomplete = Activity.objects.create(action='apify_upload_session', details={
            'filename': source, 'total_batches': 2, 'next_batch': 2, 'next_upload_batch': None})
        ids = [entry['id'] for entry in upload_history(self.supplier)]
        self.assertIn(complete.pk, ids)
        self.assertIn(event.pk, ids)
        self.assertNotIn(incomplete.pk, ids)

    def test_idempotent_import_preserves_supplier_and_records_nonqualifying_price(self):
        event = self.import_event()
        self.assertEqual(self.import_event().pk, event.pk)
        self.assertEqual(Activity.objects.filter(action='manual_buying_upload').count(), 1)
        self.assertEqual(KaspiPriceAudit.objects.count(), 1)
        self.assertFalse(PermanentBuyingItem.objects.exists())
        audit = KaspiPriceAudit.objects.get()
        self.assertEqual(audit.profit, Decimal('969.50'))
        self.assertFalse(audit.price_evidence['national_minimum_confirmed'])
        self.assertEqual(audit.identity_status, 'needs_review')
        self.offer.refresh_from_db()
        self.assertEqual((self.offer.cost, self.offer.stock, self.offer.kaspi_price), (Decimal(15633), '6', None))

    def test_failed_later_row_rolls_back_entire_batch(self):
        payload = deepcopy(self.payload)
        payload['rows'].append({**payload['rows'][0], 'article': 'MISSING'})
        with self.assertRaises(ValidationError):
            import_manual_buying_upload(payload, self.user)
        self.assertFalse(KaspiPriceAudit.objects.exists())
        self.assertFalse(Activity.objects.exists())

    def test_selected_upload_never_borrows_a_later_more_profitable_price(self):
        low = self.import_event()
        high = self.import_event(price=35000, source='other.json')
        url = reverse('procurement:dashboard')
        response = self.client.get(url, {'mode': 'best', 'calculation':'all', 'supplier': self.supplier.pk, 'upload': low.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total'], 1)
        row = response.context['page'][0]
        self.assertEqual(row['kaspi_price'], Decimal(19260))
        self.assertFalse(row['financial_eligible'])
        self.assertNotContains(response, 'name="offer_ids"')
        self.assertEqual(response.context['upload_summary']['total'], 1)
        self.assertContains(response, 'Доходность ниже 50%')
        quick = self.client.get(reverse('procurement:detail', args=[self.offer.pk]),
            {'apify_source': self.payload['source']})
        self.assertEqual(quick.context['analysis']['kaspi_price'], Decimal(19260))
        comparison = self.client.get(reverse('procurement:comparison', args=[self.offer.pk]),
            {'apify_source': self.payload['source']})
        self.assertEqual(comparison.context['kaspi_price'], Decimal(19260))
        response = self.client.get(url, {'mode': 'best', 'calculation':'all', 'supplier': self.supplier.pk, 'upload': high.pk})
        self.assertEqual(response.context['total'], 1)
        self.assertEqual(response.context['page'][0]['kaspi_price'], Decimal(35000))
        self.assertContains(response, 'Загружено')

    def test_latest_respects_supplier_and_today_uses_kazakhstan_date(self):
        event = self.import_event()
        stamped = datetime(2026, 11, 28, 20, 30, tzinfo=dt_timezone.utc)
        Activity.objects.filter(pk=event.pk).update(created_at=stamped)
        other = Supplier.objects.create(name='Omega')
        offer = Offer.objects.create(supplier=other, brand='TEST', article='OTHER', name='Other', cost=2000)
        audit = KaspiPriceAudit.objects.get()
        audit.pk = None
        audit.offer = offer
        audit.source_filename = 'omega.json'
        audit.save()
        Activity.objects.create(user=self.user, action='manual_buying_upload', details={
            'audit_source': 'omega.json', 'label': 'Omega later'})
        factory = RequestFactory()
        with patch('procurement.upload_history.timezone.now', return_value=datetime(2026, 11, 28, 22, tzinfo=dt_timezone.utc)):
            request = factory.get('/', {'upload': 'today'})
            _, chosen = resolve_upload_filter(request, self.supplier)
            self.assertEqual([x['id'] for x in chosen], [event.pk])
            request = factory.get('/', {'upload': 'latest'})
            resolve_upload_filter(request, self.supplier)
            self.assertEqual(request.buying_upload_sources, ['manual_arms_20261129.json'])

    def test_invalid_or_other_supplier_upload_stays_empty(self):
        self.import_event(price=35000)
        response = self.client.get(reverse('procurement:dashboard'), {
            'mode': 'best', 'calculation':'all', 'supplier': self.supplier.pk, 'upload': '999999'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total'], 0)
        self.assertEqual(response.context['upload_summary']['total'], 0)

    def test_admin_upload_redirects_to_the_exact_batch_and_rejects_wrong_supplier(self):
        import json
        def file():
            return SimpleUploadedFile('manual.json', json.dumps(self.payload).encode(), content_type='application/json')
        url = reverse('procurement:upload')
        self.assertContains(self.client.get(url), '<option value="manual_buying">', html=False)
        result = self.client.post(url, {'kind': 'manual_buying', 'supplier': 'Omega',
            'checked_on': '2026-11-29', 'file': file()})
        self.assertEqual(result.status_code, 400)
        self.assertFalse(KaspiPriceAudit.objects.exists())
        result = self.client.post(url, {'kind': 'manual_buying', 'supplier': 'Phaeton DC',
            'checked_on': '2026-11-29', 'file': file()})
        event = Activity.objects.get(action='manual_buying_upload')
        self.assertRedirects(result, reverse('procurement:dashboard') +
            f'?supplier={self.supplier.pk}&mode=best&upload={event.pk}')

    def test_all_ten_nonqualifying_rows_use_working_table_and_exact_card_links(self):
        import json
        from pathlib import Path
        payload = json.loads((Path(__file__).parent / 'data/manual_phaeton_10_arms_20261129.json').read_text())
        for line in payload['rows']:
            Offer.objects.get_or_create(supplier=self.supplier, brand=line['brand'], article=line['article'],
                defaults={'name': 'Рычаг подвески', 'cost': line['cost'], 'stock': str(line['stock'])})
        event = import_manual_buying_upload(payload, self.user)
        response = self.client.get(reverse('procurement:dashboard'), {'mode': 'best', 'calculation':'all', 'upload': event.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total'], 10)
        self.assertEqual(response.context['upload_summary']['excluded'], 10)
        self.assertNotContains(response, 'Состав загрузки и причины исключения')
        self.assertNotContains(response, 'name="offer_ids"')
        self.assertNotContains(response, '>Просмотр</button>')
        self.assertContains(response, '>Подробнее</a>', count=10)
        self.assertNotContains(response, 'Было:')
        rows = list(response.context['page'])
        self.assertEqual([r['markup'] for r in rows], sorted((r['markup'] for r in rows), reverse=True))
        for row in rows:
            expected = next(line for line in payload['rows'] if line['article'] == row['offer'].article)
            self.assertEqual(row['kaspi_price'], Decimal(expected['price']))
            self.assertEqual(row['candidate']['id'], expected['product_id'])
            self.assertEqual(row['audit_file'], payload['source'])
        comparison = self.client.get(reverse('procurement:comparison', args=[self.offer.pk]),
            {'apify_source': payload['source']})
        self.assertEqual(comparison.status_code, 200)
        self.assertEqual(comparison.context['selected_product_id'], '121149084')
        self.assertEqual(comparison.context['kaspi_price'], Decimal(19260))
        quick = self.client.get(reverse('procurement:detail', args=[self.offer.pk]),
            {'compact': 1, 'apify_source': payload['source']})
        self.assertEqual(quick.status_code, 200)
        self.assertEqual(quick.context['analysis']['kaspi_price'], Decimal(19260))
        self.assertContains(quick, '121149084')
        self.assertNotContains(quick, 'Карточка Kaspi не найдена')
        self.assertNotContains(quick, '>В список закупки</button>')
        self.assertNotContains(quick, '>Подтвердить совпадение</button>')
        searched = self.client.get(reverse('procurement:dashboard'),
            {'mode': 'best', 'calculation':'all', 'upload': event.pk, 'q': 'CTR CQ0300L'})
        self.assertEqual(searched.context['total'], 1)
        self.assertEqual(searched.context['page'][0]['offer'].pk, self.offer.pk)
        self.assertFalse(PermanentBuyingItem.objects.exists())
        self.offer.refresh_from_db()
        self.assertEqual((self.offer.cost, self.offer.stock, self.offer.kaspi_price), (Decimal(15633), '6', None))
        # Default profitable register keeps its financial gate.
        default = self.client.get(reverse('procurement:dashboard'), {'mode': 'best'})
        self.assertEqual(default.context['total'], 0)

    def test_review_does_not_allow_an_unrelated_source_or_product(self):
        event = self.import_event()
        comparison = reverse('procurement:comparison', args=[self.offer.pk])
        self.assertEqual(self.client.get(comparison, {'apify_source': 'missing.json'}).status_code, 404)
        other = Offer.objects.create(supplier=self.supplier, brand='CTR', article='OTHER', cost=2000)
        self.assertEqual(self.client.get(reverse('procurement:comparison', args=[other.pk]),
            {'apify_source': self.payload['source']}).status_code, 404)
        self.assertEqual(self.client.get(reverse('procurement:detail', args=[self.offer.pk]),
            {'apify_source': 'missing.json'}).status_code, 404)

    def test_upload_review_card_is_staff_only(self):
        from .models import Membership
        self.import_event()
        user = get_user_model().objects.create_user('ordinary-reader')
        Membership.objects.create(user=user, role='user')
        self.client.force_login(user)
        for name in ('procurement:detail', 'procurement:comparison'):
            response = self.client.get(reverse(name, args=[self.offer.pk]),
                {'apify_source': self.payload['source']})
            self.assertEqual(response.status_code, 403)

    def test_comparison_identifies_upload_and_returns_to_it_without_legacy_batch_link(self):
        from datetime import date
        self.offer.supplier_checked_on = date(2026, 11, 28)
        self.offer.save(update_fields=['supplier_checked_on'])
        self.payload['rows'][0]['application'] = 'Camry XV40/XV50'
        event = self.import_event()
        url = reverse('procurement:comparison', args=[self.offer.pk])
        response = self.client.get(url, {'apify_source': self.payload['source']})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Загрузка: ' + self.payload['label'])
        self.assertContains(response, 'Применимость из подбора: Camry XV40/XV50')
        self.assertNotContains(response, 'К первым 10')
        self.assertContains(response, 'Назад к загрузке')
        self.assertContains(response, 'Прайс Phaeton DC: дата неизвестна')
        self.assertContains(response, 'Город цены: Алматы')
        self.assertContains(response, 'Дата наблюдения в источнике: 2026-11-29')
        target = response.context['list_url']
        from urllib.parse import parse_qs, urlsplit
        self.assertEqual(parse_qs(urlsplit(target).query)['upload'], [str(event.pk)])
        self.assertEqual(self.client.get(target + '&calculation=all').context['total'], 1)
        # The original filter/search state remains on a valid return to this batch.
        target += '&q=CTR'
        response = self.client.get(url, {'apify_source': self.payload['source'], 'next': target})
        self.assertEqual(response.context['list_url'], target)
        # An unrelated older register is not a valid return target for this upload.
        response = self.client.get(url, {'apify_source': self.payload['source'],
            'next': reverse('procurement:dashboard') + '?mode=best&batch=next50'})
        self.assertIn('upload=' + str(event.pk), response.context['list_url'])

    def test_manual_unknown_pricelist_date_does_not_borrow_old_supplier_date(self):
        from datetime import date
        from .request_snapshot_import import supplier_snapshot_date
        self.import_event()
        audit = KaspiPriceAudit.objects.get()
        old = date(2026, 11, 28)
        self.assertIsNone(supplier_snapshot_date(audit, old))
        audit.price_evidence = {'supplier_checked_on': '2026-11-25'}
        self.assertEqual(supplier_snapshot_date(audit, old), date(2026, 11, 25))
        audit.price_evidence = {}
        self.assertEqual(supplier_snapshot_date(audit, old), old)
