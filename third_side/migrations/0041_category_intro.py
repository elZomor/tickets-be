from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('third_side', '0040_seed_certificate_templates'),
    ]

    operations = [
        migrations.AddField(
            model_name='category',
            name='intro',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
