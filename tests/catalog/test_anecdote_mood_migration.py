"""The tones' music tags are created without duplicates (videos 0012) and the transcript of
the narrations already made is rebuilt from their words (catalog 0060): their data
functions, run on the current models (no flushing migrations, which would empty the rows
other migration tests expect)."""

import importlib

import pytest
from django.apps import apps

from catalog.models import Anecdote
from videos.models import MusicTag

pytestmark = [pytest.mark.migration, pytest.mark.django_db]

catalog_0060 = importlib.import_module("catalog.migrations.0060_anecdote_mood_transcript")
videos_0012 = importlib.import_module("videos.migrations.0012_anecdote_mood_tags")


def test_the_transcript_is_rebuilt_from_the_words():
    words = [{"w": "Aquel", "s": 0.1, "e": 0.4}, {"w": "verano,", "s": 0.4, "e": 0.8}]
    told = Anecdote.objects.create(text="x" * 50, narration_words=words)
    silent = Anecdote.objects.create(text="y" * 50)
    catalog_0060.transcripts(apps, None)
    told.refresh_from_db()
    silent.refresh_from_db()
    assert told.narration_transcript == "Aquel verano,"
    assert silent.narration_transcript == ""


def test_the_tone_tags_are_created_once(settings):
    settings.ANECDOTE_MOODS = ["Divertido", "Tierno", "Aventura"]
    MusicTag.objects.filter(name__in=["Tierno", "Aventura"]).delete()
    MusicTag.objects.create(name="tierno", order=99)
    videos_0012.create(apps, None)
    videos_0012.create(apps, None)  # twice: nothing more
    names = list(MusicTag.objects.values_list("name", flat=True))
    assert names.count("Divertido") == 1 and names.count("Anécdota") == 1
    assert "tierno" in names and "Tierno" not in names
    assert names.count("Aventura") == 1
    assert MusicTag.objects.get(name="Aventura").name_en == "Adventure"


def test_the_anecdote_tags_get_jamendo_terms_unless_edited():
    videos_0013 = importlib.import_module("videos.migrations.0013_anecdote_tags_jamendo")
    MusicTag.objects.filter(name="Tierno").update(jamendo_tags=[], instrumental_only=False)
    MusicTag.objects.filter(name="Aventura").update(jamendo_tags=["mine"])
    videos_0013.fill(apps, None)
    tierno = MusicTag.objects.get(name="Tierno")
    assert tierno.jamendo_tags == ["tender", "sweet", "soft", "lullaby"]
    assert tierno.instrumental_only
    assert MusicTag.objects.get(name="Aventura").jamendo_tags == ["mine"]
    assert MusicTag.objects.get(name="Emotivo").jamendo_tags[0] == "emotional"  # untouched
