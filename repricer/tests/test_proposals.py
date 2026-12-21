from copy import deepcopy
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from procurement.models import Activity
from repricer.models import KaspiWorkReport
from repricer.price_upload import price_plan
from repricer.tests import test_manager_review as manager_tests
from repricer.tests import test_monitoring as monitoring_tests


class ProposalTests(TestCase):
    setUp = manager_tests.ManagerReviewTests.setUp
    ready = manager_tests.ManagerReviewTests.ready
    verified = manager_tests.ManagerReviewTests.verified
    file = manager_tests.ManagerReviewTests.file
    page = manager_tests.ManagerReviewTests.page
    download = manager_tests.ManagerReviewTests.download

    def post(self, page=None, **values):
        page = page or self.page()
        data = {'plan_token': page.context['plan_token'], 'action': 'save_proposals'}
        data.update(values)
        return self.client.post(reverse('repricer:prepare_prices'), data,
                                HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def item(self):
        return next(row for row in price_plan(self.batch, self.staff) if row['id'] == self.active.pk)

    def test_edit_only_changes_draft_and_selected_file_cell(self):
        self.ready()
        before = list(self.batch.repricer_active_rows.values())
        product_before = (self.product.price, self.product.stock_qty)
        field = 'proposal_' + str(self.active.pk)
        response = self.post(**{field: '2050'})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.item()['proposal'], 2050)
        self.assertEqual(self.item()['proposal_delta'], -650)
        self.assertTrue(self.item()['proposal_edited'])
        self.assertEqual(list(self.batch.repricer_active_rows.values()), before)
        self.product.refresh_from_db()
        self.assertEqual((self.product.price, self.product.stock_qty), product_before)
        output = self.download(self.page())
        self.assertEqual(output.status_code, 200)
        changed = load_workbook(BytesIO(output.content))
        original = load_workbook(self.file())
        for old_sheet, new_sheet in zip(original, changed):
            for row in old_sheet:
                for cell in row:
                    expected = 2050 if old_sheet == original.active and cell.coordinate == 'D2' else cell.value
                    self.assertEqual(new_sheet[cell.coordinate].value, expected)
        self.assertContains(self.page(), 'Предложение репрайсера −3%')
        self.assertContains(self.page(), 'Сохранить предложения')

    def test_reject_invalid_unsaved_and_stale_values(self):
        self.ready()
        page = self.page()
        field = 'proposal_' + str(self.active.pk)
        count = Activity.objects.count()
        for value in ('0', '-1', '1.5', '2701', 'NaN', '1000000000'):
            self.assertEqual(self.post(page, **{field: value}).status_code, 400)
        self.assertEqual(Activity.objects.count(), count)
        response = self.download(page, **{field: '2050'})
        self.assertNotIn('Content-Disposition', response)
        self.assertEqual(self.post(page, **{field: '2050'}).status_code, 200)
        self.assertEqual(self.post(page, **{field: '2000'}).status_code, 400)
        self.assertEqual(self.item()['proposal'], 2050)

    def test_below_floor_draft_cannot_be_exported(self):
        self.ready()
        self.assertEqual(self.post(**{'proposal_' + str(self.active.pk): '1000'}).status_code, 200)
        self.assertTrue(self.item()['reason'])
        self.assertFalse(self.item()['proposal_selectable'])
        self.assertNotIn('Content-Disposition', self.download(self.page()))

    def test_override_can_lower_an_unchanged_calculation_and_clear_back_to_it(self):
        self.ready()
        self.verified(self.active, 3000)
        self.assertEqual(self.item()['proposal'], 2700)
        self.assertFalse(self.item()['proposal_selectable'])
        field = 'proposal_' + str(self.active.pk)
        self.assertEqual(self.post(**{field: '2050'}).status_code, 200)
        self.assertTrue(self.item()['proposal_selectable'])
        self.assertEqual(self.item()['new'], 2050)
        self.assertEqual(self.post(**{field: ''}).status_code, 200)
        self.assertEqual(self.item()['proposal'], 2700)
        self.assertFalse(self.item()['proposal_selectable'])

    def test_revoked_article_exception_uses_standard_proposal(self):
        self.ready()
        self.active.product_name = 'Воздушный фильтр 8126100U851025'
        self.active.save(update_fields=['product_name'])
        # This row has a linked product; its manufacturer article is authoritative.
        self.product.article = '8126100U851025'
        self.product.save(update_fields=['article'])
        item = self.item()
        self.assertEqual(item['article'], '8126100U851025')
        self.assertFalse(item['proposal_keep'])
        self.assertEqual(item['proposal'], 2134)
        self.assertEqual(item['proposal_delta'], -566)
        self.assertTrue(item['proposal_selectable'])
        self.assertEqual(self.post(**{'proposal_' + str(self.active.pk): '2000'}).status_code, 200)
        self.assertEqual(self.item()['proposal'], 2000)
        self.assertIn('Content-Disposition', self.download(self.page()))


class MonitoringProposalTests(TestCase):
    setUp = monitoring_tests.MonitoringTests.setUp
    payload = monitoring_tests.MonitoringTests.payload
    send = monitoring_tests.MonitoringTests.send
    page = monitoring_tests.MonitoringTests.page

    def test_monitoring_shows_minus_three_without_approval_or_price_changes(self):
        before = list(self.batch.repricer_active_rows.values())
        self.assertEqual(self.send(self.payload()).status_code, 200)
        report = deepcopy(KaspiWorkReport.objects.get(batch=self.batch).rows)
        page = self.page()
        item = next(row for row in page.context['plan'] if row['id'] == self.active.pk)
        price = item['new_monitoring']['best']['price']
        self.assertEqual(item['proposal'], int(price * 97 // 100))
        self.assertEqual(item['proposal_delta'], item['proposal'] - 2700)
        self.assertTrue(item['proposal_selectable'])
        self.assertFalse(page.context['eligible'])
        result = self.client.post(reverse('repricer:prepare_prices'), {
            'plan_token': page.context['plan_token'], 'action': 'save_proposals',
            'proposal_' + str(item['id']): '1800'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(result.status_code, 200, result.content)
        refreshed = self.page()
        self.assertFalse(refreshed.context['eligible'])
        self.assertEqual(KaspiWorkReport.objects.get(batch=self.batch).rows, report)
        self.assertEqual(list(self.batch.repricer_active_rows.values()), before)

    ready = monitoring_tests.MonitoringTests.ready
    verified = monitoring_tests.MonitoringTests.verified
    file = monitoring_tests.MonitoringTests.file

    def test_checkbox_selection_exports_exact_displayed_proposal_without_approval_or_min(self):
        self.ready()
        Activity.objects.filter(action__in=['repricer_manager_review', 'repricer_price_floor']).delete()
        self.assertEqual(self.send(self.payload()).status_code, 200)
        before = list(self.batch.repricer_active_rows.values())
        page = self.page()
        item = next(row for row in page.context['plan'] if row['id'] == self.active.pk)
        self.assertIsNone(item['floor'])
        self.assertTrue(item['proposal_selectable'])
        self.assertContains(page, 'Выберите галочками цены для файла Kaspi.')
        self.assertNotContains(page, 'value="' + str(item['id']) + '" checked')
        path = reverse('repricer:prepare_prices')
        data = {'plan_token': page.context['plan_token'], 'action': 'download'}
        self.assertEqual(self.client.post(path, data).status_code, 302)
        data['selected'] = [str(item['id'])]
        output = self.client.post(path, data)
        self.assertEqual(output.status_code, 200)
        self.assertEqual(output['X-Kaspi-Changed'], '1')
        original = load_workbook(self.file())
        changed = load_workbook(BytesIO(output.content))
        for old_sheet, new_sheet in zip(original, changed):
            for row in old_sheet:
                for cell in row:
                    expected = item['proposal'] if old_sheet == original.active and cell.coordinate == 'D2' else cell.value
                    self.assertEqual(new_sheet[cell.coordinate].value, expected)
        self.assertEqual(list(self.batch.repricer_active_rows.values()), before)
        self.assertFalse(Activity.objects.filter(action='repricer_manager_review').exists())
        data['selected'] = [str(item['id']), '999999']
        self.assertEqual(self.client.post(path, data).status_code, 302)
