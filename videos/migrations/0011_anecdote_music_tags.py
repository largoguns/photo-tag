"""The music tags of the anecdote videos (docs/spec/anecdote-videos.md, 3.5): created
empty when missing, so they appear on the music screen and songs can be given to them."""

from django.conf import settings
from django.db import migrations

ENGLISH = {"Anécdota": "Anecdote", "Divertido": "Fun", "Emotivo": "Moving"}


def create(apps, schema_editor):
    MusicTag = apps.get_model("videos", "MusicTag")
    last = MusicTag.objects.order_by("-order").values_list("order", flat=True).first() or 0
    for name in settings.VIDEO_ANECDOTE_MUSIC_TAGS:
        if MusicTag.objects.filter(name__iexact=name).exists():
            continue
        last += 1
        MusicTag.objects.create(name=name, name_en=ENGLISH.get(name, ""), order=last)


class Migration(migrations.Migration):
    dependencies = [("videos", "0010_anecdote_videos")]

    operations = [migrations.RunPython(create, migrations.RunPython.noop)]
