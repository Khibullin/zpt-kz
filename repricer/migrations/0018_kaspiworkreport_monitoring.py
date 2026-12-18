from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('repricer', '0017_kaspiworkreport')]
    operations = [migrations.AddField(
        model_name='kaspiworkreport', name='monitoring',
        field=models.JSONField(blank=True, default=dict),
    )]
