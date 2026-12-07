"""What's new (docs/spec/whats-new.md): users who already exist start at 0, so they see the
first entries; new users start at the latest one (the field's default)."""

from django.db import migrations, models

import accounts.models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_restore"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="whats_new_seen",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AlterField(
            model_name="user",
            name="whats_new_seen",
            field=models.PositiveIntegerField(default=accounts.models.latest_whats_new),
        ),
    ]
