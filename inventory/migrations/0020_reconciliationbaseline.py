from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies=[('inventory','0019_shared_manager_account'),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.AddField(model_name='importbatch',name='source_rows',field=models.PositiveIntegerField(null=True,editable=False)),
        migrations.AddField(model_name='importbatch',name='period_start',field=models.DateField(null=True,editable=False)),
        migrations.AddField(model_name='importbatch',name='period_end',field=models.DateField(null=True,editable=False)),
        migrations.CreateModel(name='ReconciliationBaseline',fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('as_of',models.DateField()),('sales_events',models.JSONField(default=dict,editable=False)),
            ('ledger_cursor',models.PositiveBigIntegerField(default=0,editable=False)),
            ('kaspi_confirmed',models.BooleanField(default=False)),('created_at',models.DateTimeField(auto_now_add=True)),
            ('created_by',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to=settings.AUTH_USER_MODEL)),
            ('rapida_batch',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name='+',to='inventory.importbatch')),
            ('kaspi_batch',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name='+',to='inventory.importbatch')),
            ('sales_batch',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name='+',to='inventory.importbatch')),
        ],options={'constraints':[models.UniqueConstraint(fields=('as_of','rapida_batch','kaspi_batch','sales_batch'),name='inventory_recon_baseline_sources')]}),
    ]
