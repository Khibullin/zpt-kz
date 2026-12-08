"""Retain Omega versions, retire the supplier-comparison-only snapshots."""
import hashlib
import json
from django.db import migrations


def archive_omega(apps, schema_editor):
    alias = schema_editor.connection.alias
    Archive = apps.get_model('procurement', 'OmegaPriceList')
    Legacy = apps.get_model('procurement', 'SupplierComparisonPriceList')
    Update = apps.get_model('procurement', 'PriceUpdate')
    def save(rows, filename, checked_on, user_id, uploaded_at):
        # Partial catalogue updates are excluded below: their missing lines do
        # not establish a product's absence from an Omega price list.
        if not rows: return
        normalized = [{k: str(r.get(k) if r.get(k) is not None else '') for k in ('brand','article','name','cost','stock')}
                      for r in rows if r.get('brand') and r.get('article') and r.get('cost') is not None]
        if not normalized: return
        digest = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        archived, created = Archive.objects.using(alias).get_or_create(sha256=digest, defaults=dict(
            filename=filename, checked_on=checked_on, uploaded_by_id=user_id,
            rows=normalized, row_count=len(normalized)))
        if created:
            Archive.objects.using(alias).filter(pk=archived.pk).update(uploaded_at=uploaded_at)
    for batch in Update.objects.using(alias).filter(supplier__name__in=['Omega','Омега'], status='done', full_catalog=True).order_by('checked_on','pk').iterator(chunk_size=1):
        save(batch.rows, batch.filename, batch.checked_on, batch.user_id, batch.created_at)
    for batch in Legacy.objects.using(alias).filter(supplier_code='Omega').iterator(chunk_size=1):
        save(batch.rows, batch.filename, batch.checked_on, batch.uploaded_by_id, batch.uploaded_at)


class Migration(migrations.Migration):
    dependencies = [('procurement', '0161_omega_price_history')]
    operations = [migrations.RunPython(archive_omega, migrations.RunPython.noop),
                  migrations.DeleteModel(name='SupplierComparisonPriceList')]
