"""Owner-authorized identity links; allocation remains an explicit review."""
from django.db import migrations


def link_identities(apps, schema_editor):
    alias=schema_editor.connection.alias
    Item=apps.get_model('inventory','Item')
    Product=apps.get_model('catalog','Product')
    Listing=apps.get_model('catalog','ProductKaspiListing')
    # Verified existing catalogue records; protect against changed/missing identities.
    verified={'1056022300':2174,'1109110XKV08A':2046,'EM2E-8121211E':1990,
              '8126100U1510-06':2176,'F081109111HD':2141}
    for article,pk in verified.items():
        product=Product.objects.using(alias).filter(pk=pk,article=article).first()
        items=Item.objects.using(alias).filter(article=article,unit='piece')
        if not product or items.count()!=1:continue
        item=items.first()
        if item.catalog_product_id not in (None,pk):continue
        item.catalog_product_id=pk
        item.save(using=alias,update_fields=['catalog_product'])
    # Additional exact-article cards for the first two reviewed identity pairs.
    # No allocation is guessed and no price, public URL or stock is overwritten.
    for article,code in [('1056022300','123554287_737968474'),('1109110XKV08A','123401227_789976249')]:
        item=Item.objects.using(alias).filter(article=article,catalog_product_id=verified[article]).first()
        if not item or Listing.objects.using(alias).filter(master_sku=code).exists():continue
        Listing.objects.using(alias).create(product_id=item.catalog_product_id,master_sku=code,
            merchant_sku=article,is_active=True,publish_to_kaspi=False)


class Migration(migrations.Migration):
    dependencies=[('inventory','0029_reconciliation_operational_evidence')]
    operations=[migrations.RunPython(link_identities,migrations.RunPython.noop)]
