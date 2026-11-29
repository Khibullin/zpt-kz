import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("repricer", "0015_kaspiactivecitycheck")]
    operations = [
        migrations.CreateModel(
            name="KaspiActiveSourceFile",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("filename", models.CharField(max_length=255)),
                ("sha256", models.CharField(max_length=64)),
                ("content", models.BinaryField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("batch", models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="repricer_source_file", to="catalog.catalogimportbatch")),
            ],
        ),
    ]
