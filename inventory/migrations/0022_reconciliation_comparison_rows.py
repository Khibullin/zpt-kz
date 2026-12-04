from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('inventory', '0021_authorized_reconciliation_checkpoint')]
    operations = [
        migrations.AddField(model_name='reconciliationbaseline', name='comparison_rows',
                            field=models.JSONField(default=list, editable=False)),
        migrations.AddField(model_name='reconciliationbaseline', name='period_start',
                            field=models.DateField(null=True, editable=False)),
    ]
