"""WriterRequest.group: NavGroup FK -> slug of a fixed writer group.

The FE offers fixed groups (visual/written), not the BE nav groups, and
production has no nav groups, so every request failed with "Unknown group".
No request was ever stored, so the column is dropped and re-added.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('third_side', '0044_soft_delete'),
    ]

    operations = [
        migrations.RemoveField(model_name='writerrequest', name='group'),
        migrations.AddField(
            model_name='writerrequest',
            name='group',
            field=models.CharField(blank=True, default='', max_length=20),
        ),
    ]
