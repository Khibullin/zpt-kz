from copy import deepcopy
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from procurement.models import Activity
from repricer.models import KaspiActiveSourceFile
from repricer.price_upload import current_export_prices, update_price_file
from repricer.tests import test_monitoring as monitoring_tests


class CurrentPriceExportTests(TestCase):
    setUp = monitoring_tests.MonitoringTests.setUp
    ready = monitoring_tests.MonitoringTests.ready
    verified = monitoring_tests.MonitoringTests.verified
    file = monitoring_tests.MonitoringTests.file
    page = monitoring_tests.MonitoringTests.page
    payload = monitoring_tests.MonitoringTests.payload
    send = monitoring_tests.MonitoringTests.send

    def monitor_prices(self, unselected_price=1930, selected_price=2700):
        self.ready()
        Activity.objects.filter(action__in=[
            'repricer_manager_review', 'repricer_price_floor']).delete()
        payload = self.payload()
        snapshot = payload['monitoring_snapshot']
        snapshot['offers'][0]['price_kzt'] = selected_price
        card = deepcopy(snapshot['cards'][0])
        card.update(card_id='987654321', url='https://kaspi.kz/shop/p/other-987654321/')
        snapshot['cards'].append(card)
        snapshot['products'][1]['candidate_card_ids'] = [card['card_id']]
        own = deepcopy(snapshot['offers'][0])
        own.update(card_id=card['card_id'], card_url=card['url'],
                   merchant_sku=self.unknown.master_sku, price_kzt=unselected_price)
        competitor = deepcopy(snapshot['offers'][1])
        competitor.update(card_id=card['card_id'], card_url=card['url'], price_kzt=1000)
        snapshot['offers'].extend([own, competitor])
        self.assertEqual(self.send(payload).status_code, 200)
        return payload

    def download(self, page, action='download'):
        return self.client.post(reverse('repricer:prepare_prices'), {
            'action': action, 'plan_token': page.context['plan_token'],
            'selected': [str(self.active.pk)]}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def test_unselected_current_price_survives_old_active_in_both_directions(self):
        for current in (1930, 6000):
            with self.subTest(current=current):
                self.monitor_prices(unselected_price=current)
                page = self.page()
                item = next(i for i in page.context['plan'] if i['id'] == self.active.pk)
                unselected = next(i for i in page.context['plan'] if i['id'] == self.unknown.pk)
                self.assertNotEqual(unselected['proposal'], current)
                source = bytes(KaspiActiveSourceFile.objects.get(batch=self.batch).content)
                before = list(self.batch.repricer_active_rows.values())
                activities = list(Activity.objects.values())
                self.product.refresh_from_db()
                self.listing.refresh_from_db()
                stock_before = (self.product.price, self.product.stock_qty,
                                self.listing.last_known_our_price,
                                self.listing.last_known_kaspi_qty)

                result = self.download(page)
                self.assertEqual(result.status_code, 200, result.content[:500])
                self.assertEqual(result['X-Kaspi-Changed'], '1')
                original = load_workbook(BytesIO(source))
                exported = load_workbook(BytesIO(result.content))
                self.assertEqual(exported.sheetnames, original.sheetnames)
                for old_sheet, new_sheet in zip(original, exported):
                    for row in old_sheet:
                        for cell in row:
                            expected = cell.value
                            if old_sheet == original.active:
                                expected = {'D2': item['proposal'], 'D3': current}.get(cell.coordinate, expected)
                            self.assertEqual(new_sheet[cell.coordinate].value, expected,
                                             (old_sheet.title, cell.coordinate))
                self.assertEqual(exported.active['A4'].value, '00123')
                self.assertEqual(bytes(KaspiActiveSourceFile.objects.get(batch=self.batch).content), source)
                self.assertEqual(list(self.batch.repricer_active_rows.values()), before)
                self.assertEqual(list(Activity.objects.values()), activities)
                self.product.refresh_from_db()
                self.listing.refresh_from_db()
                self.assertEqual((self.product.price, self.product.stock_qty,
                                  self.listing.last_known_our_price,
                                  self.listing.last_known_kaspi_qty), stock_before)

    def test_selected_price_uses_observation_when_source_price_is_older(self):
        self.monitor_prices(selected_price=2400)
        page = self.page()
        item = next(i for i in page.context['plan'] if i['id'] == self.active.pk)
        self.assertEqual(item['current'], 2700)
        self.assertEqual(item['proposal_current'], 2400)
        result = self.download(page)
        self.assertEqual(result.status_code, 200, result.content[:500])
        exported = load_workbook(BytesIO(result.content))
        self.assertEqual(exported.active['D2'].value, item['proposal'])
        self.assertLess(exported.active['D2'].value, 2400)
        self.assertEqual(exported.active['D3'].value, 1930)

    def test_conflicting_own_prices_on_unselected_row_block_export(self):
        payload = self.monitor_prices()
        snapshot = payload['monitoring_snapshot']
        card = deepcopy(snapshot['cards'][1])
        card.update(card_id='987654322', url='https://kaspi.kz/shop/p/other-987654322/',
                    seller_count=1)
        snapshot['cards'].append(card)
        snapshot['products'][1]['candidate_card_ids'].append(card['card_id'])
        own = deepcopy(snapshot['offers'][2])
        own.update(card_id=card['card_id'], card_url=card['url'], price_kzt=1931)
        snapshot['offers'].append(own)
        self.assertEqual(self.send(payload).status_code, 200)
        result = self.download(self.page())
        self.assertEqual(result.status_code, 400)
        self.assertIn('Неоднозначная текущая цена SKU UNMAPPED', result.json()['error'])
        self.assertNotIn('Content-Disposition', result)

    def test_original_source_download_remains_exact(self):
        self.monitor_prices()
        source = bytes(KaspiActiveSourceFile.objects.get(batch=self.batch).content)
        result = self.download(self.page(), action='download_source')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content, source)

    def test_invalid_unselected_current_price_is_not_replaced_by_old_source(self):
        for current in (None, 0, -1, 'NaN', 'Infinity'):
            with self.subTest(current=current), self.assertRaisesMessage(ValueError, 'Нет текущей цены SKU UNMAPPED'):
                update_price_file(self.file(), [{'sku': self.active.master_sku,
                    'current': 2700, 'new': 2134}], current_prices={
                    self.active.master_sku: 2700, self.unknown.master_sku: current})

    def test_duplicate_plan_sku_is_not_silently_overwritten(self):
        with self.assertRaisesMessage(ValueError, 'Неоднозначная текущая цена SKU 00123'):
            current_export_prices([
                {'sku': '00123', 'proposal_current': 900},
                {'sku': '00123', 'proposal_current': 950},
            ])
