"""Levels up to 21: whoever already has the points is at their new level at once (the level
follows the total points); this tells them, once (gamification.md, «Respetar la experiencia
ya ganada»). A failure never stops the deployment: `manage.py announce_new_levels` does the
same later."""

import logging

from django.db import migrations

logger = logging.getLogger("gamification")


def announce(apps, schema_editor):
    try:
        from gamification.services.celebrations import announce_new_levels

        announce_new_levels()
    except Exception:  # a notice is not worth a failed deployment
        logger.exception("event=announce_new_levels_failed")


class Migration(migrations.Migration):
    dependencies = [
        ("gamification", "0009_newlevelsannouncement_celebration"),
        ("notifications", "0012_notificationsettings_celebrations"),
    ]

    operations = [migrations.RunPython(announce, migrations.RunPython.noop)]
