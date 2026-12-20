from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.contrib.auth.models import User
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from repricer.models import KaspiWorkReport
from repricer.price_upload import price_plan
from repricer.tests import test_price_upload as legacy


class WorkReportTests(TestCase):
    setUp = legacy.KaspiPriceUploadTests.setUp
    verified = legacy.KaspiPriceUploadTests.verified
    ready = legacy.KaspiPriceUploadTests.ready
    file = legacy.KaspiPriceUploadTests.file
    page = legacy.KaspiPriceUploadTests.page
    download = legacy.KaspiPriceUploadTests.download

    def payload(self, price=2201):
        return {'batch_id': self.batch.pk, 'source_sha256': self.batch.file_sha256,
                'rows': [{'row_id': self.active.pk, 'status': 'verified',
                          'article': '1017110XEN01', 'manufacturer': 'Manufacturer',
                          'same_variant': True, 'manufacturer_confirmed': True,
                          'note': 'Полный артикул, производитель, исполнение и комплектность проверены по карточкам.',
                          'offers': [{'seller': 'Other shop', 'seller_id': 'other', 'price': price,
                                      'available': True, 'city': 'Atyrau',
                                      'url': 'https://kaspi.kz/shop/p/filter-123456789/',
                                      'checked_at': timezone.now().isoformat()}]}]}

    def send(self, payload):
        response = self.client.post(reverse('repricer:work_report'), payload, content_type='application/json')
        if response.status_code == 200 and payload['rows'][0]['status'] == 'verified':
            legacy.approve_row(self, self.active)
        return response

    def test_work_prices_do_not_require_selected_cities_and_only_prices_change(self):
        self.ready()
        self.assertEqual(self.send(self.payload()).status_code, 200)
        page = self.page()
        self.assertEqual(page.context['eligible'][0]['new'], 2134)
        response = self.download(page)
        original, changed = load_workbook(self.file()), load_workbook(BytesIO(response.content))
        for before, after in zip(original, changed):
            for row in before:
                for cell in row:
                    expected = 2134 if before == original.active and cell.coordinate == 'D2' else cell.value
                    self.assertEqual(after[cell.coordinate].value, expected)

    def test_percent_accepts_comma_persists_and_invalidates_old_download(self):
        old = self.ready()
        self.send(self.payload())
        old = self.page()
        response = self.client.post(reverse('repricer:prepare_prices'), {
            'action': 'save_percent', 'plan_token': old.context['plan_token'], 'discount_percent': '2,5'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).discount_percent, Decimal('2.50'))
        self.assertEqual(price_plan(self.batch, self.staff)[0]['new'], 2145)
        self.assertEqual(self.download(old).status_code, 302)
        self.assertContains(self.client.get(reverse('repricer:dashboard')), '2.50')

    def test_no_raise_or_below_floor(self):
        self.ready()
        self.send(self.payload(3000))
        plan = price_plan(self.batch, self.staff)[0]
        self.assertEqual(plan['final'], 2700)
        self.assertFalse(plan['outcome'] == 'lower')
        self.send(self.payload(1500))
        plan = price_plan(self.batch, self.staff)[0]
        self.assertEqual(plan['final'], 2700)
        self.assertIn('ниже допустимого', plan['reason'])

    def test_analogue_and_stale_offer_never_exported(self):
        self.ready()
        payload = self.payload()
        payload['rows'][0]['status'] = 'analogue'
        self.send(payload)
        self.assertFalse(self.page().context['eligible'])
        self.assertContains(self.client.get(reverse('repricer:comparison', args=[self.active.pk])), 'Другой бренд или аналог')
        payload = self.payload()
        payload['rows'][0]['offers'][0]['checked_at'] = (timezone.now() - timedelta(days=4)).isoformat()
        self.send(payload)
        self.assertFalse(self.page().context['eligible'])

    def test_reject_wrong_file_own_seller_identity_unknown_row_atomically(self):
        self.ready()
        base = self.payload()
        variants = []
        p = deepcopy(base); p['source_sha256'] = 'bad'; variants.append(p)
        p = deepcopy(base); p['rows'][0]['row_id'] = 999999; variants.append(p)
        p = deepcopy(base); p['rows'][0]['manufacturer'] = 'AG Parts'; variants.append(p)
        p = deepcopy(base); p['rows'][0]['article'] += 'R'; variants.append(p)
        p = deepcopy(base); p['rows'][0]['offers'][0]['seller'] = 'AG Parts'; variants.append(p)
        p = deepcopy(base); p['rows'][0]['offers'][0]['seller_id'] = '30363568'; variants.append(p)
        p = deepcopy(base); p['rows'][0]['offers'][0]['url'] = 'https://example.com/shop/p/123/'; variants.append(p)
        p = deepcopy(base); p['rows'][0]['offers'][0]['available'] = False; variants.append(p)
        for payload in variants:
            with self.subTest(payload=payload):
                self.assertEqual(self.send(payload).status_code, 400)
        self.assertFalse(KaspiWorkReport.objects.exists())

    def test_bad_percent_and_access_csrf(self):
        page = self.ready()
        for percent in ('NaN', 'Infinity', '-1', '100', '3.141', '1e100000'):
            self.assertEqual(self.client.post(reverse('repricer:prepare_prices'), {
                'action': 'save_percent', 'plan_token': page.context['plan_token'],
                'discount_percent': percent}, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 400)
        user = User.objects.create_user('no-repricing')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('repricer:work_report')).status_code, 403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        self.assertEqual(csrf.post(reverse('repricer:work_report'), self.payload(), content_type='application/json').status_code, 403)

    def test_single_table_without_old_controls_and_bound_read_api(self):
        self.ready()
        page = self.client.get(reverse('repricer:dashboard'))
        self.assertContains(page, '<table', count=1)
        for text in ('pc-cities-grid', 'name="cities"', 'JSON с предложениями', 'Apify', 'manual/start'):
            self.assertNotContains(page, text)
        response = self.client.get(reverse('repricer:work_report')).json()
        self.assertEqual(response['batch_id'], self.batch.pk)
        self.assertEqual(response['source_sha256'], self.batch.file_sha256)
        self.assertEqual(len(response['rows']), 2)

    def test_browser_form_uses_same_file_binding_validation_and_permissions(self):
        import json
        self.ready()
        page = self.client.get(reverse('repricer:work_report') + '?view=import')
        self.assertContains(page, 'name="report"')
        payload = self.payload()
        bad = deepcopy(payload)
        bad['source_sha256'] = 'wrong'
        self.assertEqual(self.client.post(reverse('repricer:work_report'), {'report': json.dumps(bad)}).status_code, 400)
        self.assertFalse(KaspiWorkReport.objects.exists())
        response = self.client.post(reverse('repricer:work_report'), {'report': json.dumps(payload)})
        self.assertRedirects(response, reverse('repricer:dashboard'))
        self.assertEqual(len(KaspiWorkReport.objects.get(batch=self.batch).rows), 1)

    def test_observed_quote_with_unknown_identity_is_not_mislabeled_analogue_or_exported(self):
        self.ready()
        payload = self.payload()
        payload['rows'][0]['status'] = 'unconfirmed'
        self.assertEqual(self.send(payload).status_code, 200)
        report = KaspiWorkReport.objects.get(batch=self.batch)
        self.assertEqual(report.rows[str(self.active.pk)]['status'], 'unconfirmed')
        plan = price_plan(self.batch, self.staff)[0]
        self.assertEqual(plan['minimum'], 2201)
        self.assertEqual(plan['final'], 2700)
        self.assertEqual(plan['outcome'], 'review')

    def test_unconfirmed_quote_can_be_exported_by_explicit_selection(self):
        self.ready()
        payload = self.payload(1824)
        payload['rows'][0]['status'] = 'unconfirmed'
        self.assertEqual(self.send(payload).status_code, 200)
        page = self.page()
        self.assertEqual(page.context['plan'][0]['new'], 1769)
        self.assertContains(page, 'value="1769" data-proposal-input')
        self.assertTrue(page.context['plan'][0]['proposal_selectable'])
        self.assertFalse(page.context['eligible'])  # No manager approval is invented.
        self.assertEqual(self.download(page).status_code, 200)
        self.active.refresh_from_db()
        self.assertEqual(self.active.price, 2700)

    def save_manual(self, **values):
        page = self.page()
        data = {'action': 'save_prices', 'plan_token': page.context['plan_token'],
                'manual_' + str(self.active.pk): '',
                'our_pack_' + str(self.active.pk): '1',
                'competitor_pack_' + str(self.active.pk): '1'}
        data.update({name + '_' + str(self.active.pk): value for name, value in values.items()})
        if values.get('confirm') == 'on' and not values.get('manual'):
            data['action'] = 'review_confirm'
            data['row_id'] = self.active.pk
            data['offer_' + str(self.active.pk)] = page.context['plan'][0]['selected_offer_key']
        return self.client.post(reverse('repricer:prepare_prices'), data)

    def test_pack_normalization_and_confirmation_are_required_for_unknown_identity(self):
        self.ready()
        payload = self.payload(600)
        payload['rows'][0]['status'] = 'unconfirmed'
        self.send(payload)
        self.save_manual(our_pack='4', competitor_pack='1')
        plan = self.page().context['plan'][0]
        self.assertEqual(plan['new'], 2328)
        self.assertEqual(plan['outcome'], 'review')
        self.save_manual(our_pack='4', competitor_pack='1', confirm='on')
        self.assertEqual(self.page().context['eligible'][0]['new'], 2328)
        output = self.download(self.page())
        changed = load_workbook(BytesIO(output.content))
        original = load_workbook(self.file())
        for before, after in zip(original, changed):
            for row in before:
                for cell in row:
                    expected = 2328 if before == original.active and cell.coordinate == 'D2' else cell.value
                    self.assertEqual(after[cell.coordinate].value, expected)

    def test_manual_price_survives_percent_and_report_updates_and_can_be_cleared(self):
        self.ready()
        self.send(self.payload())
        self.save_manual(manual='2100', confirm='on')
        page = self.page()
        self.client.post(reverse('repricer:prepare_prices'), {'action': 'save_percent',
            'plan_token': page.context['plan_token'], 'discount_percent': '10'})
        self.send(self.payload(2400))
        self.assertEqual(self.page().context['eligible'][0]['new'], 2100)
        self.save_manual(manual='', confirm='on')
        self.assertEqual(self.page().context['eligible'][0]['new'], 2160)

    def test_manual_confirmation_cannot_bypass_floor_or_raise_price(self):
        self.ready()
        for price in ('1400', '3000'):
            self.save_manual(manual=price, confirm='on')
            self.assertFalse(self.page().context['eligible'])
        self.save_manual(manual='2100')
        self.assertFalse(self.page().context['eligible'])
        self.save_manual(manual='2100', confirm='on')
        self.assertEqual(self.page().context['eligible'][0]['new'], 2100)
        self.active.refresh_from_db()
        self.assertEqual(self.active.price, 2700)

    def test_invalid_pack_is_atomic_and_unsaved_input_blocks_download(self):
        self.ready()
        self.save_manual(manual='2100', confirm='on', our_pack='0')
        self.assertIsNone(self.page().context['plan'][0]['manual_price'])
        page = self.page()
        response = self.download(page, **{'manual_' + str(self.active.pk): '2000'})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('Content-Disposition', response)

    def test_verified_card_still_requires_pack_confirmation_and_new_batch_is_separate(self):
        self.ready()
        self.send(self.payload(600))
        self.save_manual(our_pack='4')
        self.assertFalse(self.page().context['eligible'])
        self.save_manual(our_pack='4', confirm='on')
        self.assertEqual(self.page().context['eligible'][0]['new'], 2328)
        from repricer.manual_prices import corrections
        other = type(self.batch).objects.create(filename='new.xlsx', seller_profile_id=self.batch.seller_profile_id, started_at=timezone.now())
        self.assertEqual(corrections(other), {})

    def test_no_eligible_prices_explains_blocks_and_downloads_exact_original(self):
        self.ready()
        self.send(self.payload())
        self.save_manual(manual='2700', confirm='on')
        page = self.page()
        self.assertFalse(page.context['eligible'])
        self.assertContains(page, 'В файл входят только отмеченные вами новые цены. Остальные цены и остатки сохраняются.')
        self.assertContains(page, 'Скачать исходный ACTIVE')
        response = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': page.context['plan_token'], 'action': 'download_source'})
        from repricer.models import KaspiActiveSourceFile
        self.assertEqual(response.content, bytes(KaspiActiveSourceFile.objects.get(batch=self.batch).content))
        self.assertEqual(response['X-Kaspi-Changed'], '0')
        self.assertIn('ACTIVE_original_', response['Content-Disposition'])
        self.assertEqual(self.download(self.page()).status_code, 302)

    def test_original_download_requires_saved_inputs_and_intact_source(self):
        self.ready()
        page = self.page()
        response = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': page.context['plan_token'], 'action': 'download_source',
            'manual_' + str(self.active.pk): '2100'})
        self.assertNotIn('Content-Disposition', response)
        from repricer.models import KaspiActiveSourceFile
        KaspiActiveSourceFile.objects.filter(batch=self.batch).update(content=b'corrupt')
        response = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': page.context['plan_token'], 'action': 'download_source'})
        self.assertNotIn('Content-Disposition', response)

    def test_compact_review_keeps_controls_collapsed_and_names_missing_evidence(self):
        self.ready()
        payload = self.payload()
        payload['rows'][0]['status'] = 'unconfirmed'
        payload['rows'][0]['note'] = 'Производитель не подтверждён. Минимальное наблюдаемое предложение: Other filter ABC — 2201 ₸, Other shop. Проверено карточек: 2.'
        self.send(payload)
        page = self.page()
        item = page.context['plan'][0]
        self.assertEqual(item['review_title'], '')
        self.assertIn('Other filter ABC', item['candidate'])
        self.assertIn('производителя', item['review_hint'])
        self.assertNotContains(page, 'class="pc-comparison-row"')
        self.assertContains(page, 'class="buying-more"')
        detail = self.client.get(reverse('repricer:comparison', args=[self.active.pk]))
        self.assertContains(detail, '<th>Параметр</th>', html=True)
        self.assertContains(page, '<th colspan="2" scope="colgroup" class="repricer-proposal-head">Предложение репрайсера −3%</th>', html=True)
        self.assertNotContains(page, '<th>Комплект, шт.</th>')
        self.assertNotContains(page, '<th>Допустимый минимум, ₸</th>')
        payload['rows'][0]['offers'] = []
        self.send(payload)
        self.assertEqual(self.page().context['plan'][0]['review_title'], 'Нет подтверждённой цены конкурента')
