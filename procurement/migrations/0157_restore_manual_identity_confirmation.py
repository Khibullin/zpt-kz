"""Restore already recorded human decisions; never infer a new confirmation."""
from django.db import migrations
from django.utils.dateparse import parse_datetime


def restore_confirmations(apps, schema_editor):
    Material = apps.get_model('procurement', 'BuyingComparisonMaterial')
    Audit = apps.get_model('procurement', 'KaspiPriceAudit')
    Activity = apps.get_model('procurement', 'Activity')
    alias = schema_editor.connection.alias
    for material in Material.objects.using(alias).filter(kaspi_status='manual_verified').iterator():
        data = material.kaspi_data or {}
        if not isinstance(data, dict) or not data.get('manual_confirmed_by'):
            continue
        try:
            confirmed_at = parse_datetime(str(data.get('manual_confirmed_at') or ''))
        except (ValueError, TypeError):
            continue
        if confirmed_at is None:
            continue
        audits = Audit.objects.using(alias).filter(offer_id=material.offer_id,
            source_filename=material.source_filename, product_id=material.kaspi_product_id,
            identity_status='needs_review')
        # A deliberate later rejection/reopening takes precedence over the old save.
        if Activity.objects.using(alias).filter(action='kaspi_identity_review',
                created_at__gte=confirmed_at, details__offer=material.offer_id,
                details__source=material.source_filename,
                details__product_id=material.kaspi_product_id,
                details__status__in=['needs_review', 'mismatch']).exists():
            continue
        if audits.update(identity_status='verified'):
            Activity.objects.using(alias).create(action='kaspi_manual_confirmation_restored', details={
                'offer': material.offer_id, 'source': material.source_filename,
                'product_id': material.kaspi_product_id,
                'confirmed_by': data['manual_confirmed_by'],
                'confirmed_at': data['manual_confirmed_at'], 'status': 'verified'})


class Migration(migrations.Migration):
    dependencies = [('procurement', '0156_wholesale_min_cost_1000')]
    operations = [migrations.RunPython(restore_confirmations, migrations.RunPython.noop)]
