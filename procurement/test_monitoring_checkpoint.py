import json
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from .models import Supplier,Activity,KaspiPriceAudit
class MonitoringCheckpointTests(TestCase):
    def test_authorized_idempotent_draft_never_creates_price_audit(self):
        user=get_user_model().objects.create_superuser('checkpoint','','test')
        supplier=Supplier.objects.create(name='Omega')
        url=reverse('procurement:monitoring_checkpoint')
        self.assertEqual(self.client.get(url).status_code,302)
        self.client.force_login(user)
        data={'job':'omega_remaining_20261130','supplier_id':supplier.pk,'kind':'search','records':[{'article':'TEST','hits':[]}]}
        for _ in range(2):
            result=self.client.post(url,{'observations':json.dumps(data)})
            self.assertEqual(result.status_code,302)
            self.assertContains(self.client.get(result.url),'Черновик сохранён:')
        self.assertEqual(Activity.objects.filter(action='manual_monitoring_checkpoint').count(),1)
        self.assertEqual(KaspiPriceAudit.objects.count(),0)
        self.assertEqual(self.client.post(url,{'observations':'{}'}).status_code,400)

    def test_json_file_uses_same_validation_and_does_not_change_prices(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        user=get_user_model().objects.create_superuser('upload-checkpoint','','test')
        supplier=Supplier.objects.create(name='Omega')
        self.client.force_login(user)
        data={'job':'test-report','supplier_id':supplier.pk,'kind':'search','records':[{'article':'A'}]}
        url=reverse('procurement:monitoring_checkpoint')
        response=self.client.post(url,{'file':SimpleUploadedFile('report.json',json.dumps(data).encode())})
        self.assertEqual(response.status_code,302)
        self.assertEqual(Activity.objects.get().details['records'],data['records'])
        self.assertFalse(KaspiPriceAudit.objects.exists())
        self.assertEqual(self.client.post(url,{'file':SimpleUploadedFile('report.json',b'invalid')}).status_code,400)
