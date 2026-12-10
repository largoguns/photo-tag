"""Tagged music for the videos: the Jamendo importer, tag folders, linking with Navidrome
and PhotoTag's playlists (docs/spec/music-tags.md). Jamendo and Navidrome are fakes."""

import random
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog
from catalog.models import EventType
from tests.videos.fake_jamendo import FakeJamendo, track
from tests.videos.fake_navidrome import song
from videos.models import (
    EventTypeMusicTag,
    ImportedSong,
    MusicImport,
    MusicTag,
    MusicTagAssignment,
)
from videos.services import jamendo, music, music_import

pytestmark = pytest.mark.django_db
Status = ImportedSong.Status
FFMPEG = shutil.which("ffmpeg")


@pytest.fixture
def net(navidrome, monkeypatch, settings, tmp_path):
    """Jamendo and Navidrome answered by fakes; music in a temporary folder."""
    from videos.services import subsonic

    fake = FakeJamendo()

    def route(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        if fake.handles(url):
            return fake.urlopen(request, timeout)
        return navidrome.urlopen(request, timeout)

    monkeypatch.setattr(subsonic.urllib.request, "urlopen", route)
    settings.JAMENDO_CLIENT_ID = "secret-client-id"
    settings.JAMENDO_API_URL = "https://api.jamendo.test/v3.0"
    settings.MUSIC_DIR = tmp_path / "music"
    settings.MUSIC_IMPORT_DELAY_SECONDS = 0
    fake.navidrome = navidrome
    return fake


@pytest.fixture
def copy_tags(monkeypatch):
    """ffmpeg is not installed locally: tags are «written» by copying the file."""
    monkeypatch.setattr(
        music_import, "write_tags", lambda source, target, s: shutil.copy(source, target)
    )


def tag(name):
    return MusicTag.objects.get(name=name)


def only(*names):
    """Leave active only these tags (with a target that asks for songs)."""
    MusicTag.objects.exclude(name__in=names).update(active=False)
    return [tag(name) for name in names]


def preview(user=None, **kwargs):
    return music_import.build_preview(user, **kwargs)


# --- Preview --------------------------------------------------------------------------------


def test_search_by_tags_text_and_instrumental(net):
    only("Sevillanas", "Chill out")
    net.tracks = [
        track(1, "Feria", tags=("flamenco",)),
        track(2, "Sevillanas del Rocío", tags=("pop",)),
        track(3, "Calma", tags=("chillout",), instrumental=True),
        track(4, "Calma cantada", tags=("chillout",)),
    ]
    batch = preview()
    assert sorted(batch.songs.values_list("jamendo_id", flat=True)) == ["1", "2", "3"]
    queries = [params for path, params in net.requests if path.endswith("/tracks/")]
    assert any(q.get("fuzzytags") == "flamenco" for q in queries)
    assert any(q.get("search") == "sevillanas" for q in queries)
    chill = next(q for q in queries if q.get("fuzzytags") == "chillout relaxing lounge calm")
    assert chill["vocalinstrumental"] == "instrumental" and chill["order"] == "popularity_total"
    assert chill["include"] == "musicinfo licenses" and chill["audiodlformat"] == "mp32"


def test_only_downloadable_tracks_with_a_licence_for_videos(net, settings):
    only("Alegre")
    settings.MUSIC_IMPORT_LICENSES = ["cc0", "by", "by-sa", "by-nc", "by-nc-sa"]
    nc = "http://creativecommons.org/licenses/by-nc-sa/3.0/"
    net.tracks = [
        track(1, download=False),
        track(2, licence="http://creativecommons.org/licenses/by-nd/3.0/"),
        track(3, licence="http://creativecommons.org/licenses/by-nc-nd/3.0/"),
        track(4, licence=nc),
        track(5, licence="http://creativecommons.org/publicdomain/zero/1.0/"),
        track(6, duration=30),
        track(7, duration=9 * 60),
        track(8),
        track(9),
    ]
    ImportedSong.objects.create(jamendo_id="8", status=Status.READY)
    ImportedSong.objects.create(jamendo_id="9", status=Status.REJECTED)
    songs = {s.jamendo_id: s for s in preview().songs.all()}
    assert sorted(songs) == ["4", "5"]
    assert songs["4"].license_name == "CC BY-NC-SA 3.0" and songs["5"].license_name == "CC0 1.0"


def test_the_space_limit_is_respected(net, settings):
    only("Alegre")
    settings.MUSIC_IMPORT_MAX_BYTES = 180 * music_import.BYTES_PER_SECOND * 2 + 10
    net.tracks = [track(i) for i in range(1, 6)]
    assert preview().songs.count() == 2


def test_a_song_gets_every_matching_tag(net):
    net.tracks = [track(1, tags=("happy", "party", "christmas"))]
    candidate = preview(tags=[tag("Alegre")]).songs.get()
    assert sorted(candidate.tags.values_list("name", flat=True)) == ["Alegre", "Festivo", "Navidad"]


def test_up_to_the_target_and_search_more_goes_on(net):
    alegre = only("Alegre")[0]
    alegre.target = 2
    alegre.save()
    net.tracks = [track(i) for i in range(1, 8)]
    assert list(preview().songs.values_list("jamendo_id", flat=True)) == ["1", "2"]
    music_import.discard_previews()
    later = preview(more=True)
    assert list(later.songs.values_list("jamendo_id", flat=True)) == ["3", "4"]
    assert MusicImport.objects.filter(status=MusicImport.Status.CANCELLED).count() == 1


def test_the_client_id_never_shows_in_errors(net, monkeypatch):
    def failing(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(jamendo.urllib.request, "urlopen", failing)
    with pytest.raises(jamendo.JamendoError) as error:
        jamendo.Client.from_settings().tracks(tags=("happy",))
    assert "secret-client-id" not in str(error.value)


# --- Confirm and download -------------------------------------------------------------------


def _confirmed(net, *tracks, keep=None):
    only("Alegre")
    net.tracks = list(tracks)
    batch = preview()
    ids = [s.pk for s in batch.songs.all() if keep is None or s.jamendo_id in keep]
    music_import.confirm(None, batch, ids)
    return batch


def test_confirm_downloads_the_chosen_ones(net, admin_user, copy_tags, settings):
    batch = _confirmed(net, track(1, "Feliz: día/noche?", "Ana & Co"), track(2), keep={"1"})
    assert batch.songs.count() == 1  # the unticked candidate is forgotten (not rejected)
    assert not ImportedSong.objects.filter(jamendo_id="2").exists()
    music_import.download_next()
    downloaded = ImportedSong.objects.get(jamendo_id="1")
    assert downloaded.status == Status.WAITING
    assert downloaded.path == "Jamendo/Ana & Co/Ana & Co - Feliz día noche [1].mp3"
    assert (Path(settings.MUSIC_DIR) / downloaded.path).stat().st_size == downloaded.size
    music_import.download_next()
    batch.refresh_from_db()
    assert batch.status == MusicImport.Status.DONE
    assert music_import.used_bytes() == downloaded.size


def test_an_error_page_is_not_saved_as_a_song(net, copy_tags, settings):
    net.files["1"] = b"<!DOCTYPE html><html><body>Track not available</body></html>"
    _confirmed(net, track(1))
    music_import.download_next()
    failed = ImportedSong.objects.get(jamendo_id="1")
    assert failed.status == Status.FAILED
    assert not [p for p in Path(settings.MUSIC_DIR).rglob("*") if p.is_file()]


def test_a_broken_download_leaves_no_file(net, copy_tags, settings):
    net.cut.add("1")
    _confirmed(net, track(1))
    music_import.download_next()
    failed = ImportedSong.objects.get(jamendo_id="1")
    assert failed.status == Status.FAILED and "Descarga fallida" in failed.error
    assert not [p for p in Path(settings.MUSIC_DIR).rglob("*") if p.is_file()]


def test_downloads_wait_for_a_video_and_can_be_paused(net, copy_tags, alice):
    from tests.videos.conftest import make_job
    from videos.models import VideoJob

    batch = _confirmed(net, track(1), track(2))
    running = make_job(alice, status=VideoJob.Status.RUNNING)
    assert music_import.download_next() is None
    VideoJob.objects.filter(pk=running.pk).update(status=VideoJob.Status.DONE)
    music_import.set_paused(batch, True)
    assert music_import.download_next() is None
    music_import.set_paused(batch, False)
    assert music_import.download_next() is not None
    assert music_import.progress(batch) == (1, 2)


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_tags_and_licence_are_written_in_the_file(net, settings, tmp_path):
    source = tmp_path / "tone.mp3"
    subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(source)],
        check=True,
    )
    net.files["1"] = source.read_bytes()
    _confirmed(net, track(1, "Feliz", "Ana"))
    music_import.download_next()
    downloaded = ImportedSong.objects.get(jamendo_id="1")
    title, artist, duration, note = music_import._probe_tags(
        Path(settings.MUSIC_DIR) / downloaded.path
    )
    assert (title, artist) == ("Feliz", "Ana") and duration > 1
    assert note == "CC BY-SA 3.0 · http://creativecommons.org/licenses/by-sa/3.0/ · Jamendo 1"


# --- Navidrome --------------------------------------------------------------------------------


def _waiting(title="Feliz", artist="Ana", duration=180, tags=("Alegre",)):
    now = timezone.now()
    found = ImportedSong.objects.create(
        jamendo_id=f"j{ImportedSong.objects.count()}",
        title=title,
        artist=artist,
        duration=duration,
        status=Status.WAITING,
        waiting_since=now,
        next_try_at=now,
        license_url="http://creativecommons.org/licenses/by-nc/3.0/",
        license_name="CC BY-NC 3.0",
    )
    for name in tags:
        MusicTagAssignment.objects.create(song=found, tag=tag(name))
    return found


def test_linked_by_title_artist_and_length(net):
    waiting = _waiting()
    net.navidrome.library = [song("n9", "Feliz", "Otra", 180), song("n1", "Feliz", "Ána", 181.5)]
    assert music_import.link_waiting() == 1
    waiting.refresh_from_db()
    assert (waiting.status, waiting.navidrome_id) == (Status.READY, "n1")


def test_waits_and_then_fails_visibly(net, settings):
    waiting = _waiting()
    now = timezone.now()
    assert music_import.link_waiting(now=now) == 0
    waiting.refresh_from_db()
    assert waiting.status == Status.WAITING and waiting.next_try_at > now
    later = now + timedelta(hours=settings.NAVIDROME_SCAN_WAIT_HOURS + 1)
    music_import.link_waiting(now=later)
    waiting.refresh_from_db()
    assert waiting.status == Status.FAILED and "Navidrome" in waiting.error


def _ready(navidrome_id, tags=("Alegre",), **fields):
    created = _waiting(tags=tags, **fields)
    ImportedSong.objects.filter(pk=created.pk).update(
        status=Status.READY, navidrome_id=navidrome_id
    )
    return ImportedSong.objects.get(pk=created.pk)


def test_playlists_are_created_public_and_filled(net, settings):
    settings.NAVIDROME_PLAYLIST_SHAREABLE = "PhotoTag CC"
    nav = net.navidrome
    nav.playlists = {"PhotoTag": [song("own")]}
    for index in range(120):
        _ready(f"n{index}", tags=("Alegre", "Festivo"))
    assert music_import.sync_playlists()
    assert "PhotoTag – Alegre" in nav.public and "PhotoTag – Festivo" in nav.public
    assert len(nav.playlists["PhotoTag – Alegre"]) == 120
    adds = [p for e, p in nav.requests if e == "updatePlaylist" and "songIdToAdd" in p]
    assert len(adds) == 2 * 2 + 2  # 120 songs in groups of 100, per playlist
    assert [s["id"] for s in nav.playlists["PhotoTag"]][0] == "own"  # never touched
    assert nav.playlists["PhotoTag CC"] == []  # NC music is not for sharing
    assert MusicTag.objects.get(name="Alegre").navidrome_playlist_id


def test_a_song_removed_by_hand_is_not_added_again(net):
    nav = net.navidrome
    added = _ready("n1")
    music_import.sync_playlists()
    nav.playlists["PhotoTag – Alegre"] = [song("mine")]  # removed n1, added one of their own
    music_import.sync_playlists()
    music_import.sync_playlists()
    assert [s["id"] for s in nav.playlists["PhotoTag – Alegre"]] == ["mine"]
    assert MusicTagAssignment.objects.get(song=added).removed_by_hand


def test_a_renamed_tag_renames_its_playlist(net, client, admin_user):
    _ready("n1")
    music_import.sync_playlists()
    alegre = tag("Alegre")
    client.force_login(admin_user)
    data = {"name": "Alegría", "jamendo_tags": "happy", "target": 40, "order": 0, "active": "on"}
    client.post(reverse("music_tag_edit", args=[alegre.pk]), data)
    assert "PhotoTag – Alegría" in net.navidrome.playlists
    assert "PhotoTag – Alegre" not in net.navidrome.playlists
    assert AuditLog.objects.filter(action="music.tag_rename").exists()


def test_tag_folders_join_their_playlist(net, settings, monkeypatch):
    folder = Path(settings.MUSIC_DIR) / "Etiquetas" / "Rumbas"
    folder.mkdir(parents=True)
    (folder / "rumba.mp3").write_bytes(b"ID3 rumba")
    (folder / "notas.txt").write_text("no")
    monkeypatch.setattr(
        music_import, "_probe_tags", lambda path: ("Rumba", "Los Del Río", 200, "CC BY 4.0")
    )
    assert music_import.scan_tag_folders() == 1
    assert music_import.scan_tag_folders() == 0  # already known
    found = ImportedSong.objects.get(source=ImportedSong.Source.FOLDER)
    assert found.path == "Etiquetas/Rumbas/rumba.mp3" and found.license_name == "CC BY 4.0"
    net.navidrome.library = [song("r1", "Rumba", "Los del Rio", 200)]
    music_import.run_link_job()
    assert [s["id"] for s in net.navidrome.playlists["PhotoTag – Rumbas"]] == ["r1"]
    assert MusicTag.objects.filter(name="Rumbas").exists()


# --- Library, selector and automatic music ------------------------------------------------------


def test_an_existing_christmas_playlist_is_a_tag(net):
    nav = net.navidrome
    nav.playlists = {"PhotoTag": [song("g1")], "PhotoTag – Navidad": [song("x1", duration=120)]}
    navidad = EventType.objects.get(name="Navidad")
    found = music.library()
    assert ("navidad", "Navidad") in music.available_tags(found)
    assert music.automatic_song(found, navidad, 120).id == "x1"


def _tag_library(**tags):
    found = music.Library(available=True, general=[music.Song.from_json(song("g1"))])
    for name, songs in tags.items():
        found.by_tag[name] = [music.Song.from_json(s) for s in songs]
    return found


def test_automatic_all_tags_then_the_first_then_general():
    feria = EventType.objects.create(name="Feria")
    for position, name in enumerate(("Sevillanas", "Festivo")):
        EventTypeMusicTag.objects.create(event_type=feria, tag=tag(name), position=position)
    both = song("both", duration=100)
    found = _tag_library(sevillanas=[both, song("s1", duration=100)], festivo=[both])
    picks = {music.automatic_song(found, feria, 100, rng=random.Random(i)).id for i in range(20)}
    assert picks == {"both"}
    found = _tag_library(sevillanas=[song("s1")], festivo=[song("f1")])
    assert music.automatic_song(found, feria, 100).id == "s1"
    assert music.automatic_song(_tag_library(festivo=[song("f1")]), feria, 100).id == "g1"


def test_person_videos_use_emotional_music(settings):
    found = _tag_library(emotivo=[song("e1")], alegre=[song("a1")])
    assert music.automatic_song(found, None, 100).id == "e1"
    settings.VIDEO_PERSON_MUSIC_TAGS = ["Alegre"]
    assert music.automatic_song(found, None, 100).id == "a1"


def test_the_sheet_opens_filtered_by_the_event_type(net, client, alice):
    from tests.videos.conftest import make_photo

    boda = EventType.objects.get(name="Boda")
    for _ in range(3):
        make_photo(boda, "Boda de Pepe", year=1990)
    net.navidrome.playlists = {
        "PhotoTag": [song("g1", "Vals"), song("e1", "Lágrimas"), song("f1", "Fiesta")],
        "PhotoTag – Emotivo": [song("e1", "Lágrimas"), song("both", "Las dos")],
        "PhotoTag – Festivo": [song("f1", "Fiesta"), song("both", "Las dos")],
    }
    _ready("both", tags=("Emotivo",))
    ImportedSong.objects.filter(navidrome_id="both").update(license_name="CC BY 3.0")
    client.force_login(alice)
    url = reverse("new_event_video", args=[boda.pk]) + "?d=Boda%20de%20Pepe"
    html = client.get(url).content.decode()
    sheet = html.split('id="sheet-music"', 1)[1]
    assert 'name="tag" value="emotivo" checked' in sheet
    assert 'name="tag" value="festivo" checked' in sheet
    results = sheet.split('id="song-results"', 1)[1].split("</ul>", 1)[0]
    assert "Las dos" in results and "Vals" not in results and "CC BY 3.0" in results
    found = client.get(reverse("music_search"), {"tag": ["festivo"], "q": "fies"}).content.decode()
    assert "Fiesta" in found and "Las dos" not in found


def test_imported_music_credits_its_licence():
    assert music.licence_in("CC BY-SA 4.0 · https://creativecommons.org/licenses/by-sa/4.0/")
    assert music.licence_in("Ripped by me") == ""


# --- Administration --------------------------------------------------------------------------


def test_preview_and_confirm_from_administration(net, client, admin_user, alice):
    only("Alegre")
    net.tracks = [track(1, "Uno"), track(2, "Dos")]
    client.force_login(alice)
    assert client.get(reverse("music_admin")).status_code == 403
    client.force_login(admin_user)
    response = client.post(reverse("music_import_start"))
    assert response.url == reverse("music_import_preview")
    html = client.get(response.url).content.decode()
    assert "Uno" in html and "https://jamendo.test/stream/1" in html and "CC BY-SA 3.0" in html
    keep = ImportedSong.objects.get(jamendo_id="1")
    client.post(response.url, {"action": "confirm", "song": [keep.pk]})
    assert list(ImportedSong.objects.values_list("jamendo_id", "status")) == [
        ("1", Status.DOWNLOADING)
    ]
    log = AuditLog.objects.get(action="music.import_start")
    assert log.details["songs"] == 1
    html = client.get(reverse("music_admin")).content.decode()
    assert "0 de 1 canción" in html and "Pausar" in html


def test_change_tags_and_delete(net, client, admin_user, settings):
    nav = net.navidrome
    kept = _ready("n1", tags=("Alegre",))
    kept.path = "Jamendo/A/a.mp3"
    kept.size = 10
    kept.save()
    target = Path(settings.MUSIC_DIR) / kept.path
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x" * 10)
    music_import.sync_playlists()
    client.force_login(admin_user)
    url = reverse("music_song", args=[kept.pk])
    client.post(url, {"action": "tags", "tag": [tag("Emotivo").pk]})
    assert [s["id"] for s in nav.playlists["PhotoTag – Emotivo"]] == ["n1"]
    assert nav.playlists["PhotoTag – Alegre"] == []
    assert MusicTagAssignment.objects.get(song=kept).origin == "manual"

    client.post(url, {"action": "delete"})
    kept.refresh_from_db()
    assert kept.status == Status.REJECTED and nav.playlists["PhotoTag – Emotivo"] == []
    assert nav.playlists["PhotoTag"] == []
    music_import.delete_files()
    assert not target.exists()
    assert set(AuditLog.objects.values_list("action", flat=True)) >= {
        "music.tag_edit",
        "music.song_delete",
    }


def test_retry_a_failed_download(net, copy_tags):
    _confirmed(net, track(1))
    net.cut.add("1")
    music_import.download_next()
    failed = ImportedSong.objects.get(jamendo_id="1")
    net.cut.clear()
    music_import.retry(failed)
    music_import.download_next()
    failed.refresh_from_db()
    assert failed.status == Status.WAITING


def test_without_jamendo_or_navidrome_videos_still_work(settings, client, admin_user):
    settings.JAMENDO_CLIENT_ID = ""
    settings.NAVIDROME_URL = ""
    client.force_login(admin_user)
    html = client.get(reverse("music_admin")).content.decode()
    assert "Falta JAMENDO_CLIENT_ID" in html
    assert music.automatic_song(music.library(), None, 100) is None


def test_commands(net, copy_tags, capsys):
    from django.core.management import call_command

    only("Alegre")
    net.tracks = [track(1), track(2, download=False)]
    call_command("jamendo_check")
    assert "Alegre: 1 downloadable" in capsys.readouterr().out
    call_command("music_import", "--dry-run")
    assert "1 candidates." in capsys.readouterr().out and not ImportedSong.objects.exists()
    call_command("music_import", "--tag", "Alegre", "--limit", "1")
    assert ImportedSong.objects.get().status == Status.WAITING
    net.navidrome.library = [song("n1", "Tema", "Artista", 180)]
    call_command("music_link")
    assert "Linked with Navidrome: 1" in capsys.readouterr().out


def test_event_types_choose_their_music_tags(client, admin_user):
    feria = EventType.objects.create(name="Feria", order=60)
    client.force_login(admin_user)
    url = reverse("admin_event_type_edit", args=[feria.pk])
    data = {"name": "Feria", "subjects": 0, "order": 60, "active": "on"}
    response = client.post(url, {**data, "music_tags": "sevillanas, Nada"})
    assert "No existen estas etiquetas de música: Nada." in response.content.decode()
    client.post(url, {**data, "music_tags": "Sevillanas, festivo"})
    assert music.event_type_tags(feria) == ["sevillanas", "festivo"]
    assert 'value="Sevillanas, Festivo"' in client.get(url).content.decode()


def test_initial_tags_and_links():
    assert list(MusicTag.objects.values_list("name", flat=True)) == [
        "Emotivo",
        "Alegre",
        "Festivo",
        "Chill out",
        "Navidad",
        "Sevillanas",
        "Anécdota",  # docs/spec/anecdote-videos.md (VIDEO_ANECDOTE_MUSIC_TAGS)
        "Divertido",
        "Nostálgico",  # the tones (3.5, ANECDOTE_MOODS)
        "Tierno",
        "Aventura",
    ]
    assert tag("Chill out").instrumental_only and tag("Sevillanas").jamendo_search == "sevillanas"
    links = {t.name: music.event_type_tags(t) for t in EventType.objects.all()}
    assert links["Navidad"] == ["navidad"]
    assert links["Boda"] == ["emotivo", "festivo"]
    assert links["Vacaciones"] == ["chill out", "alegre"]


def test_the_web_sees_at_once_what_the_worker_changed(net):
    """Each process has its own cache: the worker's change reaches the web through the
    database, not through its cache."""
    from videos.models import VideoSettings

    nav = net.navidrome
    nav.playlists = {"PhotoTag": [song("g1")]}
    assert music.library().by_tag == {}  # the web caches the library
    nav.playlists["PhotoTag – Emotivo"] = [song("e1")]
    assert music.library().by_tag == {}  # still cached
    # The worker (another process) changes the playlists: only the database is shared.
    VideoSettings.load()
    VideoSettings.objects.filter(pk=1).update(music_changed_at=timezone.now())
    assert [s.id for s in music.library().by_tag["emotivo"]] == ["e1"]
