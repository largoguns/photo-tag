"""The tones of the anecdotes (docs/spec/anecdote-videos.md, 3.5): each one is a music tag
of the same name, created empty when missing (as 0011 did with the fallback tags)."""

from django.conf import settings
from django.db import migrations

ENGLISH = {
    "Anécdota": "Anecdote",
    "Divertido": "Fun",
    "Emotivo": "Moving",
    "Nostálgico": "Nostalgic",
    "Tierno": "Tender",
    "Aventura": "Adventure",
}


def create(apps, schema_editor):
    MusicTag = apps.get_model("videos", "MusicTag")
    last = MusicTag.objects.order_by("-order").values_list("order", flat=True).first() or 0
    for name in [*settings.ANECDOTE_MOODS, *settings.VIDEO_ANECDOTE_MUSIC_TAGS]:
        if MusicTag.objects.filter(name__iexact=name).exists():
            continue
        last += 1
        MusicTag.objects.create(name=name, name_en=ENGLISH.get(name, ""), order=last)


class Migration(migrations.Migration):
    dependencies = [("videos", "0011_anecdote_music_tags")]

    operations = [migrations.RunPython(create, migrations.RunPython.noop)]
