import random

import pytest

from catalog.models import EventType
from tests.videos.fake_navidrome import song
from videos.services import music

pytestmark = pytest.mark.django_db


@pytest.fixture
def navidad(db):
    EventType.objects.filter(name="Navidad").update(name_en="Christmas")
    return EventType.objects.get(name="Navidad")


def test_playlists_by_role(navidrome, settings, navidad):
    settings.NAVIDROME_PLAYLIST_SHAREABLE = "PhotoTag CC"
    navidrome.playlists = {
        "PhotoTag": [song("g1")],
        "PhotoTag – Navidad": [song("x1")],  # en dash, as in the spec
        "phototag - cumpleaños": [song("c1")],  # hyphen and any case
        "PhotoTag CC": [song("cc1")],
        "Rock": [song("r1")],  # not PhotoTag's
    }
    found = music.library()
    assert found.available
    assert [s.id for s in found.general] == ["g1"]
    assert [s.id for s in found.shareable] == ["cc1"]
    assert [s.id for s in found.songs_for_type(navidad)] == ["x1"]
    assert [s.id for s in found.songs_for_type(EventType.objects.get(name="Cumpleaños"))] == ["c1"]
    assert found.find("r1") is None and found.find("cc1")[1] == music.SHAREABLE

    groups = music.choices_for(found, navidad)
    # The type's music, the library, every tag (a song is listed once when searching) and
    # the shareable playlist.
    assert [[s.id for s in songs] for _, songs in groups] == [
        ["x1"],
        ["g1"],
        ["x1"],
        ["c1"],
        ["cc1"],
    ]


def test_type_playlist_by_english_name(navidrome, navidad):
    navidrome.playlists = {"PhotoTag - christmas": [song("x1")]}
    assert [s.id for s in music.library().songs_for_type(navidad)] == ["x1"]


def test_the_library_is_cached(navidrome):
    navidrome.playlists = {"PhotoTag": [song("g1")]}
    music.library()
    calls = len(navidrome.requests)
    music.library()
    assert len(navidrome.requests) == calls


def test_unavailable_without_configuration_or_when_navidrome_is_down(navidrome, settings):
    navidrome.down = True
    assert not music.library().available
    settings.NAVIDROME_URL = ""
    from django.core.cache import cache

    cache.clear()
    assert not music.library().available


def _library(**playlists):
    found = music.Library(available=True)
    for name, songs in playlists.items():
        converted = [music.Song.from_json(s) for s in songs] if songs else []
        if name == "general":
            found.general = converted
        elif name == "shareable":
            found.shareable = converted
        else:
            found.by_type[name] = converted
    return found


def test_automatic_prefers_the_type_playlist_and_the_closest_length(navidad):
    found = _library(
        general=[song("g1", duration=60)],
        navidad=[song(f"x{d}", duration=d) for d in (30, 100, 110, 120, 400)],
    )
    picks = {music.automatic_song(found, navidad, 105, rng=random.Random(i)).id for i in range(40)}
    assert picks == {"x100", "x110", "x120"}  # random among the three closest
    other = EventType.objects.get(name="Boda")
    assert music.automatic_song(found, other, 105).id == "g1"  # no Boda playlist


def test_automatic_avoids_the_previous_song(navidad):
    found = _library(general=[song("a", duration=100), song("b", duration=300)])
    assert music.automatic_song(found, None, 100, avoid_id="a").id == "b"
    found = _library(general=[song("a", duration=100)])
    assert music.automatic_song(found, None, 100, avoid_id="a").id == "a"  # the only one


def test_shareable_music_only_when_it_is_the_only_one():
    found = _library(general=[song("g")], shareable=[song("cc")])
    assert music.automatic_song(found, None, 100).id == "g"
    assert music.automatic_song(_library(shareable=[song("cc")]), None, 100).id == "cc"
    assert music.automatic_song(_library(), None, 100) is None


def test_navidrome_check_command(navidrome):
    from io import StringIO

    from django.core.management import CommandError, call_command

    navidrome.playlists = {"PhotoTag": [song("g1")], "PhotoTag - Navidad": [song("x1")]}
    out = StringIO()
    call_command("navidrome_check", stdout=out)
    assert "Navidrome reachable" in out.getvalue()
    assert "1 songs; by event type: navidad" in out.getvalue()
    assert "test-password" not in out.getvalue()

    navidrome.down = True
    with pytest.raises(CommandError, match="did not answer"):
        call_command("navidrome_check", stdout=StringIO())


# ---------------------------------------------------------------------------
# Search in the sheet
# ---------------------------------------------------------------------------


def test_search_by_title_or_artist_without_accents(navidad):
    found = _library(
        navidad=[song("x1", "Campana sobre campana", "Coro")],
        general=[song("g1", "Canción de cuna", "Brahms"), song("g2", "Vals", "Strauss")],
    )
    rows, more = music.search(found, "cancion", navidad)
    assert [s.id for s, *_ in rows] == ["g1"] and not more
    assert [s.id for s, *_ in music.search(found, "STRAUSS", navidad)[0]] == ["g2"]
    everything = [s.id for s, *_ in music.search(found, "", navidad)[0]]
    assert everything == ["x1", "g1", "g2"]  # the type's playlist first


def test_search_pages_and_the_chosen_song_first():
    found = _library(general=[song(f"s{i:02d}", f"Tema {i}") for i in range(45)])
    first, more = music.search(found, "")
    assert len(first) == music.SEARCH_PAGE and more
    third, more = music.search(found, "", page=3)
    assert [s.id for s, *_ in third] == [f"s{i}" for i in range(40, 45)] and not more

    pinned, _ = music.search(found, "nada parecido", pinned="s30")
    assert [s.id for s, *_ in pinned] == ["s30"]  # searching does not lose the choice
    first, _ = music.search(found, "", pinned="s30")
    assert first[0][0].id == "s30" and [s.id for s, *_ in first].count("s30") == 1
    second, _ = music.search(found, "", page=2, pinned="s30")
    assert "s30" not in [s.id for s, *_ in second]
