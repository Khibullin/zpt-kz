from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('repricer','0018_monitoring_snapshot_history')]
    operations = [
        migrations.CreateModel(name='KaspiCardEvidence',fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('card_id',models.CharField(max_length=32)),
            ('source_url',models.URLField(max_length=500)),
            ('body_sha256',models.CharField(max_length=64)),
            ('checked_at',models.DateTimeField()),
            ('text',models.TextField()),
            ('created_at',models.DateTimeField(auto_now_add=True)),
            ('batch',models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,to='catalog.catalogimportbatch')),
        ],options={'constraints':[models.UniqueConstraint(
            fields=('batch','card_id','body_sha256'),name='repr_card_evidence_unique')]}),
    ]
