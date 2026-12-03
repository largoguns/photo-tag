"""Initial music tags and their event types (docs/spec/music-tags.md)."""

from django.db import migrations

# name, English name, Jamendo tags, search text, instrumental only, target
TAGS = [
    ("Emotivo", "Emotional", ["emotional", "sad", "melancholic", "romantic"], "", False, 40),
    ("Alegre", "Happy", ["happy", "positive", "upbeat", "fun"], "", False, 40),
    ("Festivo", "Festive", ["party", "energetic", "dance"], "", False, 40),
    ("Chill out", "Chill out", ["chillout", "relaxing", "lounge", "calm"], "", True, 40),
    ("Navidad", "Christmas", ["christmas"], "", False, 40),
    ("Sevillanas", "Sevillanas", ["flamenco"], "sevillanas", False, 20),
]

# event type → tags by preference (only the types that exist)
EVENT_TAGS = {
    "Navidad": ["Navidad"],
    "Feria": ["Sevillanas", "Festivo"],
    "Vacaciones": ["Chill out", "Alegre"],
    "Cumpleaños": ["Alegre", "Festivo"],
    "Boda": ["Emotivo", "Festivo"],
    "Comunión": ["Emotivo"],
    "Bautizo": ["Emotivo"],
}


def _key(text):
    return " ".join(str(text).split()).casefold()


def forward(apps, schema_editor):
    MusicTag = apps.get_model("videos", "MusicTag")
    EventType = apps.get_model("catalog", "EventType")
    EventTypeMusicTag = apps.get_model("videos", "EventTypeMusicTag")
    tags = {}
    for order, (name, name_en, jamendo, search, instrumental, target) in enumerate(TAGS):
        tags[name], _created = MusicTag.objects.get_or_create(
            name=name,
            defaults={
                "name_en": name_en,
                "jamendo_tags": jamendo,
                "jamendo_search": search,
                "instrumental_only": instrumental,
                "target": target,
                "order": order * 10,
            },
        )
    for event_type in EventType.objects.all():
        wanted = list(EVENT_TAGS.get(event_type.name, []))
        # A type with a tag of its own name is linked to it.
        for tag in tags.values():
            if _key(tag.name) in (_key(event_type.name), _key(event_type.name_en or "")):
                if tag.name not in wanted:
                    wanted.insert(0, tag.name)
        for position, name in enumerate(wanted):
            EventTypeMusicTag.objects.get_or_create(
                event_type=event_type, tag=tags[name], defaults={"position": position}
            )


class Migration(migrations.Migration):
    dependencies = [
        ("videos", "0005_music_tags"),
        ("catalog", "0035_event_link_skip"),
    ]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
