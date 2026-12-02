from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import FileCleanup, Person
from tests.videos.conftest import make_face, make_job
from videos.http import RANGE_CHUNK, parse_range
from videos.models import VideoJob
from videos.services import storage

pytestmark = pytest.mark.django_db


@pytest.fixture
def carmen(db):
    return Person.objects.create(display_name="Carmen", honorific="Abuela")


@pytest.fixture
def carmen_faces(carmen):
    return [make_face(carmen, year) for year in (1950, 1970, 1990, 2010)]


def _login(client, user):
    client.force_login(user)
    return client


def _done_job(user, videos_dir, tmp_path, size=10_000, **fields):
    source = tmp_path / "video.mp4"
    source.write_bytes(bytes(range(256)) * (size // 256) + b"x" * (size % 256))
    video_key, thumbnail_key = storage.new_keys()
    storage.store(source, video_key)
    storage.store(source, thumbnail_key)
    defaults = {
        "status": VideoJob.Status.DONE,
        "video_key": video_key,
        "thumbnail_key": thumbnail_key,
        "video_size": size,
        "duration_seconds": 142.3,
    }
    defaults.update(fields)
    return make_job(user, **defaults)


# ---------------------------------------------------------------------------
# Creating a video
# ---------------------------------------------------------------------------


def test_person_page_offers_to_create_a_video(client, alice, carmen):
    response = _login(client, alice).get(reverse("person_detail", args=[carmen.pk]))
    assert reverse("new_person_video", args=[carmen.pk]) in response.content.decode()


def test_form_explains_why_there_are_not_enough_faces(client, alice, carmen):
    make_face(carmen, 1980)
    make_face(carmen, 1981, h=30)
    make_face(carmen)  # no date
    response = _login(client, alice).get(reverse("new_person_video", args=[carmen.pk]))
    html = response.content.decode()
    assert "al menos 2 años distintos" in html  # by hand; automatic videos need more
    assert "demasiado pequeñas" in html and "sin fecha aceptada" in html
    assert 'type="submit" class="button primary big" disabled' in html


def test_preview_never_sends_the_csrf_token_in_the_url(client, alice, carmen):
    html = _login(client, alice).get(reverse("new_person_video", args=[carmen.pk])).content.decode()
    assert 'hx-params="not csrfmiddlewaretoken"' in html


def test_form_previews_one_face_per_year(client, alice, carmen_faces):
    response = _login(client, alice).get(
        reverse("new_person_video", args=[carmen_faces[0].person_id])
    )
    html = response.content.decode()
    for face in carmen_faces:
        assert f'name="year-{face.photo.date_value.year}" value="{face.pk}"' in html
    assert 'class="button primary big" disabled' not in html


def test_preview_follows_the_year_range(client, alice, carmen, carmen_faces):
    url = reverse("person_video_preview", args=[carmen.pk])
    response = _login(client, alice).get(url, {"year_from": 1960, "year_to": 2020})
    html = response.content.decode()
    assert 'id="video-preview"' in html and "<html" not in html
    assert "year-1970" in html and "year-1990" in html and "year-2010" in html
    assert "year-1950" not in html
    assert "fuera del rango de años" in html
    assert "1 cara no se usa" in html
    assert 'id="video-submit" hx-swap-oob="true"' in html


def test_create_queues_a_job_with_the_picks(client, alice, carmen, carmen_faces):
    data = {
        "style": "years",
        "format": "square",
        "color": "sepia",
        "highlight_face": "on",
        "year-1950": "",  # «Ninguna»
        "year-1970": str(carmen_faces[1].pk),
    }
    response = _login(client, alice).post(reverse("new_person_video", args=[carmen.pk]), data)
    job = VideoJob.objects.get()
    assert response.status_code == 302 and response.url == reverse("video_detail", args=[job.pk])
    assert job.requested_by == alice and job.person == carmen
    assert job.status == VideoJob.Status.QUEUED and job.style == "years"
    assert [item["pk"] for item in job.items] == [f.pk for f in carmen_faces[1:]]
    assert (job.year_from, job.year_to) == (1970, 2010)
    assert job.options["color"] == "sepia" and job.options["highlight_face"] is True
    assert job.options["smooth_motion"] is False  # unchecked box
    assert job.title == "Abuela Carmen" and job.source_fingerprint
    assert AuditLog.objects.filter(action="video.create", user=alice).exists()


def test_create_refuses_too_few_years_and_a_second_manual_job(client, alice, carmen, carmen_faces):
    client = _login(client, alice)
    url = reverse("new_person_video", args=[carmen.pk])
    base = {"style": "years", "format": "square", "color": "natural"}
    picks = {"year-1950": "", "year-1970": "", "year-1990": ""}
    response = client.post(url, {**base, **picks}, follow=True)
    assert "al menos 2 años" in response.content.decode()
    assert not VideoJob.objects.exists()

    client.post(url, base)
    response = client.post(url, base, follow=True)
    assert "Ya tienes un vídeo en preparación" in response.content.decode()
    assert VideoJob.objects.count() == 1


def test_invalid_year_range(client, alice, carmen, carmen_faces):
    data = {"style": "years", "format": "square", "color": "natural"}
    data.update(year_from=2000, year_to=1990)
    response = _login(client, alice).post(reverse("new_person_video", args=[carmen.pk]), data)
    assert response.status_code == 200
    assert "no puede ser posterior" in response.content.decode()
    assert not VideoJob.objects.exists()


# ---------------------------------------------------------------------------
# Following, playing, downloading
# ---------------------------------------------------------------------------


def test_queued_video_page_polls_and_can_be_cancelled(client, alice, carmen):
    job = make_job(alice, person=carmen)
    client = _login(client, alice)
    html = client.get(reverse("video_detail", args=[job.pk])).content.decode()
    assert f'hx-get="{reverse("video_status", args=[job.pk])}"' in html
    assert reverse("video_cancel", args=[job.pk]) in html
    assert reverse("video_delete", args=[job.pk]) not in html  # active: cancel first

    client.post(reverse("video_cancel", args=[job.pk]))
    job.refresh_from_db()
    assert job.status == VideoJob.Status.CANCELLED
    assert AuditLog.objects.filter(action="video.cancel").exists()


def test_others_cannot_cancel(client, alice, bob, carmen):
    job = make_job(alice, person=carmen)
    response = _login(client, bob).post(reverse("video_cancel", args=[job.pk]))
    assert response.status_code == 403
    html = client.get(reverse("video_detail", args=[job.pk])).content.decode()
    assert reverse("video_cancel", args=[job.pk]) not in html


def test_finished_video_page_has_player_and_download(client, alice, carmen, videos_dir, tmp_path):
    job = _done_job(alice, videos_dir, tmp_path, person=carmen)
    html = _login(client, alice).get(reverse("video_detail", args=[job.pk])).content.decode()
    assert "<video" in html and "playsinline" in html
    assert f'src="{reverse("video_file", args=[job.pk])}"' in html
    assert reverse("video_download", args=[job.pk]) in html
    assert "hx-trigger" not in html
    assert "2:22" in html  # duration

    person_page = client.get(reverse("person_detail", args=[carmen.pk])).content.decode()
    assert reverse("video_detail", args=[job.pk]) in person_page


def test_video_file_supports_ranges(client, alice, videos_dir, tmp_path):
    job = _done_job(alice, videos_dir, tmp_path, size=10_000)
    client = _login(client, alice)
    url = reverse("video_file", args=[job.pk])

    whole = client.get(url)
    assert whole.status_code == 200 and whole["Accept-Ranges"] == "bytes"
    assert len(b"".join(whole.streaming_content)) == 10_000

    part = client.get(url, HTTP_RANGE="bytes=100-199")
    assert part.status_code == 206
    assert part["Content-Range"] == "bytes 100-199/10000"
    assert b"".join(part.streaming_content) == storage.path(job.video_key).read_bytes()[100:200]

    assert client.get(url, HTTP_RANGE="bytes=20000-").status_code == 416


def test_parse_range():
    assert parse_range("bytes=0-", 100) == (0, 99)
    assert parse_range("bytes=0-", RANGE_CHUNK * 3) == (0, RANGE_CHUNK - 1)  # capped
    assert parse_range("bytes=-10", 100) == (90, 99)
    assert parse_range("bytes=5-500", 100) == (5, 99)
    assert parse_range("bytes=200-", 100) == "invalid"
    assert parse_range("bytes=0-1,5-6", 100) is None  # multiple ranges: whole file
    assert parse_range(None, 100) is None


def test_download_has_a_readable_name(client, alice, videos_dir, tmp_path):
    job = _done_job(alice, videos_dir, tmp_path, title="Navidades", year_from=1970, year_to=2005)
    response = _login(client, alice).get(reverse("video_download", args=[job.pk]))
    assert response.status_code == 200
    assert response["Content-Disposition"] == 'attachment; filename="navidades-1970-2005.mp4"'


def test_files_of_unfinished_videos_do_not_exist(client, alice):
    job = make_job(alice)
    client = _login(client, alice)
    for name in ("video_file", "video_download", "video_thumbnail"):
        assert client.get(reverse(name, args=[job.pk])).status_code == 404


def test_videos_require_a_session(client, alice, videos_dir, tmp_path):
    job = _done_job(alice, videos_dir, tmp_path)
    for name in ("video_detail", "video_file", "video_download", "video_thumbnail"):
        response = client.get(reverse(name, args=[job.pk]))
        assert response.status_code == 302 and "login" in response.url


# ---------------------------------------------------------------------------
# Deleting
# ---------------------------------------------------------------------------


def test_creator_deletes_a_manual_video(client, alice, carmen, videos_dir, tmp_path):
    job = _done_job(alice, videos_dir, tmp_path, person=carmen)
    response = _login(client, alice).post(reverse("video_delete", args=[job.pk]))
    assert response.url == reverse("person_detail", args=[carmen.pk])
    assert not VideoJob.objects.exists()
    assert FileCleanup.objects.filter(kind=FileCleanup.Kind.VIDEO).count() == 2
    assert AuditLog.objects.filter(action="video.delete", details__name=job.title).exists()


def test_delete_permissions(client, alice, bob, admin_user, videos_dir, tmp_path):
    manual = _done_job(alice, videos_dir, tmp_path)
    auto = _done_job(None, videos_dir, tmp_path, origin=VideoJob.Origin.AUTO)
    client = _login(client, bob)
    assert client.post(reverse("video_delete", args=[manual.pk])).status_code == 403
    client = _login(client, alice)
    assert client.post(reverse("video_delete", args=[auto.pk])).status_code == 403
    client = _login(client, admin_user)
    client.post(reverse("video_delete", args=[auto.pk]))
    client.post(reverse("video_delete", args=[manual.pk]))
    assert not VideoJob.objects.exists()


# ---------------------------------------------------------------------------
# Event videos
# ---------------------------------------------------------------------------

WEDDING = "Boda de Luis y Ana"


@pytest.fixture
def wedding(db):
    from catalog.models import EventType
    from tests.videos.conftest import make_photo

    boda = EventType.objects.get(name="Boda")
    return boda, [make_photo(boda, WEDDING, year=1985) for _ in range(9)]


def _event_url(name, boda):
    from urllib.parse import quote

    return f"{reverse(name, args=[boda.pk])}?d={quote(WEDDING)}"


def test_photo_links_to_its_event_page(client, alice, wedding, photo):
    boda, rows = wedding
    from catalog.models import Photo

    Photo.objects.filter(pk=photo.pk).update(event_type=boda, event_description=WEDDING)
    html = _login(client, alice).get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert reverse("event_detail", args=[boda.pk]) + "?d=Boda%20de%20Luis%20y%20Ana" in html


def test_event_page_lists_photos_videos_and_offers_a_video(client, alice, wedding):
    boda, rows = wedding
    job = make_job(
        alice,
        source_type=VideoJob.SourceType.EVENT,
        event_type=boda,
        event_description=WEDDING,
        title=WEDDING,
    )
    html = _login(client, alice).get(_event_url("event_detail", boda)).content.decode()
    assert WEDDING in html and "1985" in html
    assert all(reverse("photo_detail", args=[r.pk]) in html for r in rows)
    assert reverse("video_detail", args=[job.pk]) in html
    assert reverse("new_event_video", args=[boda.pk]) in html


def test_unknown_event_is_not_found(client, alice, boda):
    response = _login(client, alice).get(reverse("event_detail", args=[boda.pk]) + "?d=Nada")
    assert response.status_code == 404


def test_event_form_explains_too_few_photos(client, alice, boda):
    from tests.videos.conftest import make_photo

    make_photo(boda, WEDDING, year=1985)
    html = _login(client, alice).get(_event_url("new_event_video", boda)).content.decode()
    assert "Hacen falta al menos 2 fotos" in html
    assert 'class="button primary big" disabled' in html


def test_create_event_video_with_the_ticked_photos(client, alice, wedding):
    boda, rows = wedding
    client = _login(client, alice)
    data = {
        "d": WEDDING,
        "style": "ken_burns",
        "format": "landscape",
        "color": "natural",
        "show_year": "on",
        "photos-sent": "1",
        "photo": [str(r.pk) for r in rows[1:]],
    }
    response = client.post(_event_url("new_event_video", boda), data)
    job = VideoJob.objects.get()
    assert response.url == reverse("video_detail", args=[job.pk])
    assert job.source_type == VideoJob.SourceType.EVENT and job.style == "ken_burns"
    assert (job.event_type, job.event_description, job.title) == (boda, WEDDING, WEDDING)
    assert [item["pk"] for item in job.items] == [r.pk for r in rows[1:]]
    assert job.options["format"] == "landscape" and job.options["show_year"] is True

    page = client.get(reverse("video_detail", args=[job.pk])).content.decode()
    assert f"Volver a {WEDDING}" in page
    assert reverse("event_detail", args=[boda.pk]) in page


def test_event_video_needs_enough_ticked_photos(client, alice, wedding):
    boda, rows = wedding
    data = {
        "d": WEDDING,
        "style": "ken_burns",
        "format": "landscape",
        "color": "natural",
        "photos-sent": "1",
        "photo": [str(rows[0].pk)],
    }
    response = _login(client, alice).post(_event_url("new_event_video", boda), data)
    html = response.content.decode()
    assert response.status_code == 200 and "Hacen falta al menos 2 fotos" in html
    assert html.count("checked") >= 1
    assert not VideoJob.objects.exists()


# ---------------------------------------------------------------------------
# Theme and person + theme videos
# ---------------------------------------------------------------------------


@pytest.fixture
def christmases(db):
    from catalog.models import EventType
    from tests.videos.conftest import make_photo

    navidad = EventType.objects.get(name="Navidad")
    rosa = Person.objects.create(display_name="Rosa", honorific="Abuela")
    rows = [
        make_photo(navidad, year=year, faces=[(100, 100, 80, 80, rosa)] if year % 2 else [])
        for year in (1971, 1972, 1973, 1975, 1977)
    ]
    return navidad, rosa, rows


def _theme_data(rows, **extra):
    return {
        "style": "ken_burns",
        "format": "landscape",
        "color": "natural",
        "photos-sent": "1",
        "photo": [str(r.pk) for r in rows],
        **extra,
    }


def test_event_type_page_and_links(client, alice, christmases, photo):
    navidad, rosa, rows = christmases
    from catalog.models import Photo

    client = _login(client, alice)
    html = client.get(reverse("event_type_detail", args=[navidad.pk])).content.decode()
    assert "Navidad" in html and "1971–1977" in html
    assert reverse("new_theme_video", args=[navidad.pk]) in html
    assert all(reverse("photo_detail", args=[r.pk]) in html for r in rows)

    Photo.objects.filter(pk=photo.pk).update(event_type=navidad, event_description="Cena")
    photo_page = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert reverse("event_type_detail", args=[navidad.pk]) in photo_page
    event_page = client.get(reverse("event_detail", args=[navidad.pk]) + "?d=Cena").content.decode()
    assert reverse("event_type_detail", args=[navidad.pk]) in event_page


def test_theme_form_by_chapters_and_too_few_photos(client, alice, christmases):
    navidad, rosa, rows = christmases
    client = _login(client, alice)
    html = client.get(reverse("new_theme_video", args=[navidad.pk])).content.decode()
    assert "Navidad 1971" in html and "Navidad 1977" in html
    assert html.count('name="photo"') == 5
    assert "5 fotos, unos 3 s cada una" in html

    data = _theme_data(rows[:1])
    response = client.post(reverse("new_theme_video", args=[navidad.pk]), data)
    assert "al menos 2 fotos (hay 1 elegidas)" in response.content.decode()
    assert not VideoJob.objects.exists()


def test_create_theme_video(client, alice, christmases):
    navidad, rosa, rows = christmases
    client = _login(client, alice)
    response = client.post(reverse("new_theme_video", args=[navidad.pk]), _theme_data(rows[1:]))
    job = VideoJob.objects.get()
    assert response.url == reverse("video_detail", args=[job.pk])
    assert job.source_type == VideoJob.SourceType.EVENT_TYPE and job.style == "ken_burns"
    assert job.title == "Navidad" and job.event_type == navidad and job.person is None
    assert [i["chapter"] for i in job.items] == ["1972", "1973", "1975", "1977"]
    assert job.options["chapter_type"] == navidad.pk
    assert "Volver a Navidad" in client.get(response.url).content.decode()
    type_page = client.get(reverse("event_type_detail", args=[navidad.pk])).content.decode()
    assert reverse("video_detail", args=[job.pk]) in type_page


def test_person_form_offers_to_combine(client, alice, christmases):
    navidad, rosa, rows = christmases
    client = _login(client, alice)
    url = reverse("new_person_video", args=[rosa.pk])
    html = client.get(url).content.decode()
    assert f"?combine={navidad.pk}" in html and "Navidad" in html

    combined = client.get(f"{url}?combine={navidad.pk}").content.decode()
    assert "Navidad 1971" in combined and "Navidad 1972" not in combined  # Rosa is not there
    assert f'name="combine" value="{navidad.pk}"' in combined


def test_create_person_theme_video(client, alice, christmases):
    navidad, rosa, rows = christmases
    client = _login(client, alice)
    with_rosa = [r for r in rows if r.faces.exists()]
    data = _theme_data(with_rosa, combine=str(navidad.pk))
    response = client.post(reverse("new_person_video", args=[rosa.pk]), data)
    job = VideoJob.objects.get()
    assert response.url == reverse("video_detail", args=[job.pk])
    assert job.source_type == VideoJob.SourceType.PERSON_EVENT_TYPE
    assert (job.person, job.event_type, job.title) == (rosa, navidad, "Abuela Rosa · Navidad")
    assert [i["focus"] for i in job.items] == [r.faces.get().pk for r in with_rosa]
    for page in (
        reverse("person_detail", args=[rosa.pk]),
        reverse("event_type_detail", args=[navidad.pk]),
    ):
        assert reverse("video_detail", args=[job.pk]) in client.get(page).content.decode()
    assert "Volver a Abuela Rosa" in client.get(response.url).content.decode()


def test_all_photos_of_a_person_with_undated_ones(client, alice, christmases):
    from tests.videos.conftest import make_photo

    navidad, rosa, rows = christmases
    undated = make_photo(faces=[(10, 10, 80, 80, rosa)])  # no event, no date
    client = _login(client, alice)
    url = reverse("new_person_video", args=[rosa.pk])
    assert "?combine=all" in client.get(url).content.decode()

    with translation.override("es"):
        html = client.get(f"{url}?combine=all").content.decode()
    assert 'name="combine" value="all"' in html
    assert "Sin fecha" in html and "Todas sus fotos" in html
    assert html.count('name="photo"') == 5  # Rosa: 1971, 1973, 1975, 1977 and undated

    with_rosa = [r for r in rows if r.faces.exists()] + [undated]
    data = _theme_data(with_rosa, combine="all", format="vertical")
    response = client.post(url, data)
    job = VideoJob.objects.get()
    assert response.url == reverse("video_detail", args=[job.pk])
    assert job.source_type == VideoJob.SourceType.PERSON_PHOTOS
    assert (job.person, job.event_type, job.title) == (rosa, None, "Abuela Rosa")
    assert [i["chapter"] for i in job.items] == ["1971", "1973", "1975", "1977", "undated"]
    assert "chapter_type" not in job.options
    assert job.options["hold_seconds"] == 3.0 and job.options["format"] == "vertical"
    assert job.is_vertical and job.canvas.size == (1080, 1920)
    person_page = client.get(reverse("person_detail", args=[rosa.pk])).content.decode()
    assert reverse("video_detail", args=[job.pk]) in person_page


def test_a_big_event_goes_faster_instead_of_leaving_photos_out(client, alice, boda, settings):
    from tests.videos.conftest import make_photo

    settings.VIDEO_MAX_FRAMES = 60
    rows = [make_photo(boda, WEDDING, year=1985) for _ in range(80)]
    client = _login(client, alice)
    html = client.get(_event_url("new_event_video", boda)).content.decode()
    assert "80 fotos, unos 2,8 s cada una" in html
    data = {
        "d": WEDDING,
        "style": "ken_burns",
        "format": "square",
        "color": "natural",
        "photos-sent": "1",
        "photo": [str(r.pk) for r in rows],
    }
    client.post(_event_url("new_event_video", boda), data)
    job = VideoJob.objects.get()
    assert len(job.items) == 80 and job.options["hold_seconds"] == 2.8


# ---------------------------------------------------------------------------
# Music
# ---------------------------------------------------------------------------


def test_without_navidrome_only_no_music_is_offered(client, alice, carmen_faces):
    url = reverse("new_person_video", args=[carmen_faces[0].person_id])
    html = _login(client, alice).get(url).content.decode()
    assert 'name="music" value="none"' in html
    assert 'value="auto"' not in html
    assert "no está disponible" in html


def test_songs_grouped_with_a_preview(client, alice, wedding, navidrome):
    from tests.videos.fake_navidrome import song

    boda, rows = wedding
    navidrome.playlists = {
        "PhotoTag": [song("g1", "Vals", "Orquesta", 125)],
        "PhotoTag – Boda": [song("b1", "Marcha nupcial", "Mendelssohn", 300)],
    }
    html = _login(client, alice).get(_event_url("new_event_video", boda)).content.decode()
    assert 'value="auto"' in html
    assert html.index("Marcha nupcial") < html.index("Vals")  # the type's playlist first
    assert "Para «Boda»" in html and "2:05" in html
    assert reverse("music_preview", args=["g1"]) in html
    assert 'name="fit_to_music" checked' in html


def test_create_a_video_with_a_song(client, alice, wedding, navidrome):
    from tests.videos.fake_navidrome import song

    boda, rows = wedding
    navidrome.playlists = {"PhotoTag": [song("g1", "Vals")]}
    data = {
        "d": WEDDING,
        "style": "ken_burns",
        "format": "landscape",
        "color": "natural",
        "music": "g1",
        "photos-sent": "1",
        "photo": [str(r.pk) for r in rows],
    }
    client = _login(client, alice)
    client.post(_event_url("new_event_video", boda), data)
    job = VideoJob.objects.get()
    assert job.options["music"] == "g1" and job.options["fit_to_music"] is False

    VideoJob.objects.all().delete()
    response = client.post(_event_url("new_event_video", boda), {**data, "music": "nope"})
    assert "ya no está en las playlists" in response.content.decode()
    assert not VideoJob.objects.exists()


def test_songs_are_searched_in_a_sheet_not_listed_in_the_form(client, alice, wedding, navidrome):
    from tests.videos.fake_navidrome import song

    boda, rows = wedding
    navidrome.playlists = {
        "PhotoTag": [song(f"g{i:02d}", f"Tema {i}", "Orquesta") for i in range(30)],
        "PhotoTag – Boda": [song("b1", "Marcha nupcial", "Mendelssohn")],
    }
    client = _login(client, alice)
    html = client.get(_event_url("new_event_video", boda)).content.decode()
    start = html.index('id="video-form"')
    form = html[start : html.index('id="sheet-music"')]
    assert 'name="music" value="g00"' not in form  # the songs are not in the form
    assert 'data-open-sheet="sheet-music"' in form and "Elegir una canción" in form
    sheet = html[html.index('id="sheet-music"') :]
    assert sheet.count('form="video-form"') == 20 and "Ver más" in sheet
    assert sheet.index("Marcha nupcial") < sheet.index("Tema 0")

    search = reverse("music_search")
    found = client.get(search, {"q": "marcha", "type": boda.pk}).content.decode()
    assert "Marcha nupcial" in found and "Tema" not in found
    found = client.get(search, {"q": "nada", "music": "g25"}).content.decode()
    assert 'value="g25" form="video-form" checked' in found
    assert "Ninguna canción coincide" not in found
    found = client.get(search, {"q": "nada"}).content.decode()
    assert "Ninguna canción coincide con la búsqueda." in found
    page = client.get(search, {"page": 2, "type": boda.pk}).content.decode()
    assert page.count('form="video-form"') == 11 and "Ver más" not in page


def test_the_chosen_song_is_shown_in_the_form(client, alice, wedding, navidrome):
    from tests.videos.fake_navidrome import song

    boda, rows = wedding
    navidrome.playlists = {"PhotoTag": [song("g1", "Vals", "Strauss")]}
    client = _login(client, alice)
    chip = client.get(reverse("music_choice"), {"music": "g1"}).content.decode()
    assert "Vals — Strauss" in chip and "Cambiar canción" in chip
    chip = client.get(reverse("music_choice"), {"music": "auto"}).content.decode()
    assert "Elegir una canción" in chip
    data = {"d": WEDDING, "music": "g1", "format": "landscape", "color": "natural"}
    html = client.post(_event_url("new_event_video", boda), {**data, "photo": []}).content
    assert "Vals — Strauss" in html.decode()  # kept when the form comes back


def test_music_texts_explain_automatic_and_fitting(client, alice, wedding, navidrome):
    from tests.videos.fake_navidrome import song

    boda, rows = wedding
    navidrome.playlists = {"PhotoTag": [song("g1")]}
    html = _login(client, alice).get(_event_url("new_event_video", boda)).content.decode()
    assert "PhotoTag elige una canción de la playlist del evento (o de la general)" in html
    assert "Que el vídeo dure lo mismo que la canción" in html
    assert "la música se corta con un fundido" in html
    assert "duración parecida" not in html


def test_music_preview(client, alice, navidrome):
    from tests.videos.fake_navidrome import song

    navidrome.playlists = {"PhotoTag": [song("g1")]}
    navidrome.files = {"g1": b"\xff\xfb" * 300_000, "other": b"x" * 10}
    url = reverse("music_preview", args=["g1"])
    assert client.get(url).status_code == 302  # login first

    client = _login(client, alice)
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "audio/mpeg"
    assert len(response.content) == 15 * 128 * 1000 // 8
    calls = len(navidrome.requests)
    client.get(url)
    assert len(navidrome.requests) == calls  # cached
    assert client.get(reverse("music_preview", args=["other"])).status_code == 404


def test_video_page_shows_the_song_and_the_notice(client, alice, videos_dir, tmp_path):
    job = _done_job(
        alice,
        videos_dir,
        tmp_path,
        music={"id": "g1", "title": "Vals", "artist": "Orquesta", "license": ""},
        notice="",
    )
    html = _login(client, alice).get(reverse("video_detail", args=[job.pk])).content.decode()
    assert "Vals — Orquesta" in html
    other = _done_job(alice, videos_dir, tmp_path, notice="Navidrome no respondió: sin música.")
    html = client.get(reverse("video_detail", args=[other.pk])).content.decode()
    assert "Navidrome no respondió" in html


# ---------------------------------------------------------------------------
# Plays, new videos, the «Vídeos» screen, outdated videos and administration
# ---------------------------------------------------------------------------


def test_plays_are_counted_from_the_start_and_not_repeated(client, alice, videos_dir, tmp_path):
    from videos.models import VideoView

    job = _done_job(alice, videos_dir, tmp_path)
    client = _login(client, alice)
    url = reverse("video_file", args=[job.pk])
    client.get(url, HTTP_RANGE="bytes=5000-")  # seeking: not a play
    assert not VideoView.objects.exists()
    client.get(url, HTTP_RANGE="bytes=0-")
    client.get(url)  # the player asks again for the start
    assert VideoView.objects.filter(video=job, user=alice).count() == 1


def test_downloads_count_as_plays(client, alice, bob, videos_dir, tmp_path):
    from videos.models import VideoView

    job = _done_job(alice, videos_dir, tmp_path)
    _login(client, bob).get(reverse("video_download", args=[job.pk]))
    assert VideoView.objects.filter(video=job, user=bob).exists()


def test_home_shows_new_videos_marked_until_seen(client, alice, videos_dir, tmp_path):
    from django.utils import timezone

    from videos.models import VideoView

    job = _done_job(alice, videos_dir, tmp_path, title="Navidades", finished_at=timezone.now())
    old = _done_job(
        alice,
        videos_dir,
        tmp_path,
        title="Vídeo antiguo",
        finished_at=timezone.now() - timedelta(days=20),
    )
    client = _login(client, alice)
    html = client.get(reverse("home")).content.decode()
    assert "Vídeos nuevos" in html and "Navidades" in html and "Vídeo antiguo" not in html
    assert ">Nuevo<" in html
    VideoView.objects.create(video=job, user=alice)
    assert ">Nuevo<" not in client.get(reverse("home")).content.decode()
    assert old


def test_home_without_new_videos(client, alice):
    assert "Vídeos nuevos" not in _login(client, alice).get(reverse("home")).content.decode()


def test_video_list_with_filters(client, alice, videos_dir, tmp_path):
    person = _done_job(alice, videos_dir, tmp_path, title="Abuela", source_type="person")
    event = _done_job(
        None, videos_dir, tmp_path, title="Boda", source_type="event", origin=VideoJob.Origin.AUTO
    )
    client = _login(client, alice)
    html = client.get(reverse("video_list")).content.decode()
    assert "Abuela" in html and "Boda" in html
    html = client.get(reverse("video_list"), {"source": "event"}).content.decode()
    assert "Boda" in html and "Abuela" not in html
    html = client.get(reverse("video_list"), {"origin": "manual"}).content.decode()
    assert "Abuela" in html and "Boda" not in html
    assert person and event
    menu = client.get(reverse("home")).content.decode()
    assert reverse("video_list") in menu


def test_outdated_manual_video_can_be_made_again(client, alice, bob, wedding, videos_dir, tmp_path):
    from tests.videos.conftest import make_photo
    from videos.services import creation

    boda, rows = wedding
    job = creation.create_event_video(alice, boda, WEDDING, {"format": "landscape"})
    source = tmp_path / "v.mp4"
    source.write_bytes(b"x" * 100)
    key, thumb = storage.new_keys()
    storage.store(source, key)
    storage.store(source, thumb)
    VideoJob.objects.filter(pk=job.pk).update(
        status=VideoJob.Status.DONE, video_key=key, thumbnail_key=thumb
    )
    client = _login(client, alice)
    url = reverse("video_detail", args=[job.pk])
    assert "Hay fotos nuevas" not in client.get(url).content.decode()

    make_photo(boda, WEDDING, year=1985)
    html = client.get(url).content.decode()  # recomputed when the page opens
    assert "Hay fotos nuevas desde que se creó este vídeo" in html
    assert reverse("video_regenerate", args=[job.pk]) in html
    assert ">Desactualizado<" in client.get(reverse("video_list")).content.decode()

    assert _login(client, bob).post(reverse("video_regenerate", args=[job.pk])).status_code == 403
    response = _login(client, alice).post(reverse("video_regenerate", args=[job.pk]))
    again = VideoJob.objects.exclude(pk=job.pk).get()
    assert response.url == reverse("video_detail", args=[again.pk])
    assert len(again.items) == 10 and again.options["format"] == "landscape"


def test_outdated_automatic_video_says_it_will_be_updated(
    client, alice, wedding, videos_dir, tmp_path
):
    job = _done_job(None, videos_dir, tmp_path, origin=VideoJob.Origin.AUTO)
    VideoJob.objects.filter(pk=job.pk).update(
        source_type="event",
        event_type=wedding[0],
        event_description=WEDDING,
        source_fingerprint="old",
    )
    html = _login(client, alice).get(reverse("video_detail", args=[job.pk])).content.decode()
    assert "Se actualizará solo en una noche próxima" in html
    assert "video_regenerate" not in html and "Volver a generar" not in html


def test_video_administration(
    client, alice, admin_user, settings, videos_dir, tmp_path, monkeypatch
):
    from videos.models import VideoSettings
    from videos.services import auto

    assert _login(client, alice).get(reverse("video_admin")).status_code == 403
    _done_job(alice, videos_dir, tmp_path, title="Hecho")
    make_job(alice, title="Esperando")
    client = _login(client, admin_user)
    html = client.get(reverse("video_admin")).content.decode()
    assert "Esperando" in html and "Hecho" in html and "02:00-06:00" in html
    assert reverse("video_admin") in client.get(reverse("admin_home")).content.decode()

    client.post(reverse("video_admin"), {"auto_event": "on", "auto_event_type": "on"})
    video_settings = VideoSettings.load()
    assert video_settings.auto_event and not video_settings.auto_person
    assert AuditLog.objects.filter(action="video.settings").exists()

    monkeypatch.setattr(auto, "free_ratio", lambda: 0.03)
    html = client.get(reverse("video_admin")).content.decode()
    assert "están en pausa" in html
    assert "en pausa" in client.get(reverse("admin_home")).content.decode()


def test_video_filters_are_translated(client, alice):
    from django.utils import translation

    client = _login(client, alice)
    client.cookies["django_language"] = "en"
    with translation.override("es"):  # the request switches the thread to English
        html = client.get(reverse("video_list"), HTTP_ACCEPT_LANGUAGE="en").content.decode()
    assert ">Automatic<" in html and ">Manual<" in html and ">People<" in html


def test_the_morph_option_is_saved(client, alice, carmen, carmen_faces):
    url = reverse("new_person_video", args=[carmen.pk])
    html = _login(client, alice).get(url).content.decode()
    assert 'name="morph"' in html and 'name="morph" checked' not in html  # off by default
    client.post(url, {"style": "years", "format": "square", "color": "natural", "morph": "on"})
    assert VideoJob.objects.get().options["morph"] is True


# ---------------------------------------------------------------------------
# Vetoed persons (docs/spec/vetoes.md)
# ---------------------------------------------------------------------------


def test_videos_of_a_vetoed_person_are_hidden_only_from_who_vetoed(client, alice, bob, carmen):
    from catalog.services import vetoes

    job = make_job(alice, person=carmen, title="Abuela Carmen", status=VideoJob.Status.DONE)
    vetoes.veto(bob, carmen)
    client = _login(client, bob)
    assert "Abuela Carmen" not in client.get(reverse("video_list")).content.decode()
    assert client.get(reverse("video_detail", args=[job.pk])).status_code == 404
    assert client.get(reverse("new_person_video", args=[carmen.pk])).status_code == 404
    client = _login(client, alice)
    assert "Abuela Carmen" in client.get(reverse("video_list")).content.decode()
    assert client.get(reverse("video_detail", args=[job.pk])).status_code == 200
