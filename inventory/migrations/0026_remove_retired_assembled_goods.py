"""Remove virtual assembled goods from operational source rows only."""
import re
import unicodedata
from django.db import migrations

MARKING = re.compile(r'(?<![A-ZА-Я0-9])[TТ][OО]\s*[-‐‑–—]\s*\d{3,}\s*/\s*\d+(?!\d)', re.I)


def is_retired(*values):
    return any(MARKING.search(unicodedata.normalize('NFKC', str(v or ''))) for v in values)


def remove_retired(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model_name, fields in [('StockSnapshot', ('sku', 'name')), ('RapidaReference', ('article',))]:
        model = apps.get_model('inventory', model_name)
        ids = [r['pk'] for r in model.objects.using(alias).values('pk', *fields).iterator()
               if is_retired(*(r[f] for f in fields))]
        model.objects.using(alias).filter(pk__in=ids).delete()
    baseline_model = apps.get_model('inventory', 'ReconciliationBaseline')
    for baseline in baseline_model.objects.using(alias).all().iterator():
        rows = baseline.comparison_rows
        filtered = [r for r in rows if not is_retired(*(v for k, v in r.items()
                    if k in ('article', 'code', 'rapida_code', 'kaspi_code', 'rapida_name', 'kaspi_name', 'name')))]
        if filtered != rows:
            baseline.comparison_rows = filtered
            baseline.save(using=alias, update_fields=['comparison_rows'])
    # Remove obsolete model permissions from administration as well.
    apps.get_model('contenttypes', 'ContentType').objects.using(alias).filter(
        app_label='catalog', model__in=['maintenancekit', 'maintenancekititem', 'maintenancekitcarrequest']).delete()
    # Raw uploaded files and posted movements remain source evidence.
    apps.get_model('catalog', 'PublicSitemapSnapshot').objects.using(alias).all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ('inventory', '0025_reconciliation_stock_change'),
        ('catalog', '0094_remove_maintenancekit_brand_and_more'),
    ]
    operations = [migrations.RunPython(remove_retired, migrations.RunPython.noop)]
