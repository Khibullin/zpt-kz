"""One-time, explicitly configured import into private storage; never posts stock."""
import base64
from datetime import date
import hashlib
import json
import os
from django.conf import settings
from django.db import migrations


def record_checkpoint(apps, schema_editor):
    count=int(os.environ.get('ZPT_RECON_IMPORT_PARTS','0') or 0)
    if not count:return
    if count>12:raise ValueError('Reconciliation import exceeds configured limit')
    payload=''.join(os.environ.get(f'ZPT_RECON_IMPORT_{i}','') for i in range(count))
    data=json.loads(base64.b64decode(payload,validate=True))
    if data.get('operation')!='record_reconciliation_sources':raise ValueError('Invalid reconciliation import')
    User=apps.get_model(settings.AUTH_USER_MODEL)
    owner=User.objects.filter(username='admin',is_superuser=True,is_active=True).first()
    if not owner:raise ValueError('Authorized owner account is unavailable')
    # Runtime service executes only for this explicitly supplied private payload.
    # There is no embedded business data and no environment payload on fresh installs.
    from inventory.importing import import_file
    from inventory.baselines import create_baseline
    from django.contrib.auth import get_user_model
    user=get_user_model().objects.get(pk=owner.pk)
    as_of=date.fromisoformat(data['as_of'])
    Batch=apps.get_model('inventory','ImportBatch')
    rapida=Batch.objects.get(kind='pp2',digest=data['rapida_digest'],as_of=as_of)
    kaspi=Batch.objects.get(kind='stock',digest=data['kaspi_digest'],as_of=as_of)
    raw=base64.b64decode(data['sales_file'],validate=True)
    if len(raw)>10*1024*1024 or hashlib.sha256(raw).hexdigest()!=data['sales_digest']:
        raise ValueError('Reconciliation sales file checksum mismatch')
    sales,_=import_file(raw,'sales',data['sales_filename'],as_of,user)
    from inventory.models import ImportBatch
    create_baseline(as_of,ImportBatch.objects.get(pk=rapida.pk),ImportBatch.objects.get(pk=kaspi.pk),
        sales,user,kaspi_confirmed=False)


class Migration(migrations.Migration):
    atomic=True
    dependencies=[('inventory','0020_reconciliationbaseline')]
    operations=[migrations.RunPython(record_checkpoint,migrations.RunPython.noop)]
