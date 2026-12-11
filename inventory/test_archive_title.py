from datetime import date
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from .models import GoodsDocument, StockEntry, StockDocument


class ArchiveTitleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('archive-title-owner', password='test')
        self.client.force_login(self.user)
        self.archive = GoodsDocument.objects.create(kind='transfer', number='001', date=date(2024,1,11), warehouse='PP1', destination='PP2', evidence_only=True, identity='original-source-identity', source_lines=[{'article':'4801012010','unit':'шт.','planned':40,'accepted':None}], created_by=self.user)
        self.url = reverse('inventory:goods_detail', args=[self.archive.pk])

    def test_rename_preserves_original_identity_date_lines_and_stock(self):
        original = (self.archive.date, self.archive.warehouse, self.archive.destination, self.archive.source_lines, self.archive.identity)
        response = self.client.post(self.url, {'action':'rename_archive','number':'Перемещение PP1 → Астана (Косов)'}, follow=True)
        self.assertContains(response, 'Перемещение PP1 → Астана (Косов)')
        self.archive.refresh_from_db()
        self.assertEqual((self.archive.date, self.archive.warehouse, self.archive.destination, self.archive.source_lines, self.archive.identity), original)
        self.assertIn('001', self.archive.note)
        self.assertIn(self.user.username, self.archive.note)
        note = self.archive.note
        self.client.post(self.url, {'action':'rename_archive','number':self.archive.number})
        self.archive.refresh_from_db()
        self.assertEqual(self.archive.note, note)
        self.assertFalse(StockEntry.objects.exists())
        self.assertFalse(StockDocument.objects.exists())

    def test_cannot_rename_regular_movement(self):
        self.archive.evidence_only = False
        self.archive.save()
        self.client.post(self.url, {'action':'rename_archive','number':'Other'})
        self.archive.refresh_from_db()
        self.assertEqual(self.archive.number, '001')

    def test_staff_without_change_permission_cannot_rename_archive(self):
        from procurement.models import EmployeeAccess
        user = get_user_model().objects.create_user('archive-viewer')
        EmployeeAccess.objects.create(user=user, email='viewer@example.test', enabled=True, email_verified=True, grants={'transfers':['view']})
        self.client.force_login(user)
        self.assertNotContains(self.client.get(self.url), 'Сохранить название')
        self.assertEqual(self.client.post(self.url, {'action':'rename_archive','number':'Other'}).status_code, 403)
        self.archive.refresh_from_db()
        self.assertEqual(self.archive.number, '001')

    def test_blank_or_long_name_does_not_change_archive(self):
        for name in (' ', 'a'*121):
            response = self.client.post(self.url, {'action':'rename_archive','number':name})
            self.assertEqual(response.status_code, 302)
            self.archive.refresh_from_db()
            self.assertEqual(self.archive.number, '001')
