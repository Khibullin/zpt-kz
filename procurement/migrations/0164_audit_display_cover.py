from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('procurement', '0163_kaspi_presence_review')]
    operations = [migrations.AddIndex(
        model_name='kaspipriceaudit',
        index=models.Index(fields=['offer', '-observed_at', '-id'],
                           include=['roi', 'profit', 'cost_snapshot'],
                           name='proc_audit_display_cover'),
    )]
