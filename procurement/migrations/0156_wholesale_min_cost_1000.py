from django.db import migrations, models


def set_approved_cost(apps, schema_editor):
    # Only the shared active rule; historical request JSON and source offers stay intact.
    Rule = apps.get_model('procurement', 'WholesaleSelectionRule')
    Rule.objects.filter(singleton_key=1).update(min_cost=1000)


class Migration(migrations.Migration):
    dependencies = [('procurement', '0155_kaspi_price_evidence')]
    operations = [
        migrations.AlterField(model_name='wholesaleselectionrule', name='min_cost',
            field=models.DecimalField(decimal_places=2, default=1000, max_digits=14)),
        migrations.RunPython(set_approved_cost, migrations.RunPython.noop),
    ]
