import unicodedata

from django.db import migrations, models

# «Misceláneo» is the catch-all type (docs/spec/photo-suggestions.md, «Mismo momento»).
CATCH_ALL = "miscelaneo"


def _key(name):
    """Like names.name_key: lower case, no accents, single spaces."""
    folded = unicodedata.normalize("NFKD", str(name).casefold())
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())


def mark_catch_all(apps, schema_editor):
    EventType = apps.get_model("catalog", "EventType")
    for event_type in EventType.objects.all():
        if _key(event_type.name) == CATCH_ALL:
            EventType.objects.filter(pk=event_type.pk).update(is_catch_all=True)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0068_photo_placeholders"),
    ]

    operations = [
        migrations.AddField(
            model_name="eventtype",
            name="is_catch_all",
            field=models.BooleanField(
                default=False,
                help_text="Como «Misceláneo»: sus eventos no son concretos y, al aceptar un "
                "evento concreto en una foto que solo tiene uno de este tipo, lo sustituye.",
                verbose_name="Tipo cajón de sastre",
            ),
        ),
        migrations.RunPython(mark_catch_all, migrations.RunPython.noop),
    ]
