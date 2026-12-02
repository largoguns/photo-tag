import pytest
from django.urls import reverse

from catalog.models import EventType
from catalog.services import events
from tests.videos.conftest import make_job, make_photo
from videos.models import VideoJob

pytestmark = pytest.mark.django_db


@pytest.fixture
def types(db):
    EventType.objects.filter(name="Navidad").update(name_en="Christmas")
    # Free-text events here; events of persons are in test_event_people.py.
    EventType.objects.filter(name="Boda").update(subjects=EventType.Subjects.NONE)
    return EventType.objects.get(name="Boda"), EventType.objects.get(name="Navidad")


def _by_description(rows):
    return {row.description: row for row in rows}


def test_events_group_by_type_and_description(types):
    boda, navidad = types
    make_photo(boda, "Boda de Luis y Ana", year=1985, sharpness=5)
    best = make_photo(boda, "boda de luis y ana ", year=1987, sharpness=50)  # same event
    make_photo(boda, "Boda de Luis y Ana", year=1985)
    make_photo(navidad, "Boda de Luis y Ana", year=1985)  # another type: another event
    make_photo(boda, "", year=1990)  # no description: not an event (a theme)
    make_photo(boda, "Boda de Luis y Ana", year=1999, discarded=True)

    rows, type_rows = events.collect()
    assert len(rows) == 2
    wedding = next(row for row in rows if row.event_type == boda)
    assert wedding.description == "Boda de Luis y Ana"  # as most photos write it
    assert (wedding.photo_count, wedding.year_from, wedding.year_to) == (3, 1985, 1987)
    assert wedding.cover["pk"] == best.pk  # the sharpest photo
    assert wedding.url == reverse("event_detail", args=[boda.pk]) + "?d=Boda+de+Luis+y+Ana"

    boda_row = next(row for row in type_rows if row.event_type == boda)
    assert (boda_row.photo_count, boda_row.event_count, boda_row.year_to) == (4, 1, 1990)


def test_newest_first_then_by_name_and_undated_last(types):
    boda, _ = types
    make_photo(boda, "Zeta", year=1990)
    make_photo(boda, "Alfa", year=1990)
    make_photo(boda, "Antigua", year=1960)
    make_photo(boda, "Sin fecha")
    rows, _ = events.collect()
    assert [row.description for row in rows] == ["Alfa", "Zeta", "Antigua", "Sin fecha"]


def test_search_and_filter(types):
    boda, navidad = types
    make_photo(boda, "Boda de María", year=1980)
    make_photo(navidad, "Cena en casa de la abuela", year=1981)
    rows, type_rows = events.collect()
    assert [r.description for r in events.filter_events(rows, "maria")] == ["Boda de María"]
    assert [r.description for r in events.filter_events(rows, "christmas")] == [
        "Cena en casa de la abuela"
    ]
    assert [r.description for r in events.filter_events(rows, "", navidad)] == [
        "Cena en casa de la abuela"
    ]
    assert [r.event_type for r in events.filter_types(type_rows, "navi")] == [navidad]


def test_video_marks_only_finished_videos(types, alice):
    boda, navidad = types
    make_photo(boda, "Boda de Luis y Ana", year=1985)
    make_photo(navidad, year=1985)
    make_job(alice, source_type="event", event_type=boda, event_description="boda de luis y ana")
    rows, type_rows = events.collect()
    assert not rows[0].has_video
    VideoJob.objects.update(status=VideoJob.Status.DONE)
    make_job(None, source_type="event_type", event_type=navidad, status=VideoJob.Status.DONE)
    rows, type_rows = events.collect()
    assert rows[0].has_video
    assert {r.event_type: r.has_video for r in type_rows} == {boda: False, navidad: True}


# ---------------------------------------------------------------------------
# Screen
# ---------------------------------------------------------------------------


def _get(client, user, **params):
    client.force_login(user)
    return client.get(reverse("events"), params).content.decode()


def test_screen_links_to_events_and_types(client, alice, types):
    boda, navidad = types
    make_photo(boda, "Boda de Luis y Ana", year=1985)
    make_photo(navidad, year=1990)
    html = _get(client, alice)
    assert reverse("event_detail", args=[boda.pk]) + "?d=Boda+de+Luis+y+Ana" in html
    assert reverse("event_type_detail", args=[navidad.pk]) in html
    assert 'aria-current="page"><span><span>Eventos' in html  # the tab
    assert "Boda de Luis y Ana" in _get(client, alice, q="luis")
    assert "Boda de Luis y Ana" not in _get(client, alice, q="nada")


def test_screen_needs_a_session(client):
    response = client.get(reverse("events"))
    assert response.status_code == 302 and "login" in response.url


def test_empty_states(client, alice, types):
    assert "Todavía no hay eventos" in _get(client, alice)
    make_photo(types[0], "Boda", year=1985)
    assert "Ningún evento coincide" in _get(client, alice, q="zzz")


def test_pagination(client, alice, types, monkeypatch):
    from catalog import event_views

    monkeypatch.setattr(event_views, "EVENTS_PER_PAGE", 2)
    for name in ("Uno", "Dos", "Tres"):
        make_photo(types[0], name, year=1985)
    html = _get(client, alice)
    assert "Página 1 de 2" in html


def test_gallery_has_the_tabs_and_pages_go_back_to_events(client, alice, types):
    boda, navidad = types
    make_photo(boda, "Boda de Luis y Ana", year=1985)
    client.force_login(alice)
    gallery = client.get(reverse("gallery")).content.decode()
    assert reverse("events") in gallery and 'aria-current="page"><span><span>Fotos' in gallery
    for url in (
        reverse("event_detail", args=[boda.pk]) + "?d=Boda de Luis y Ana",
        reverse("event_type_detail", args=[boda.pk]),
    ):
        html = client.get(url).content.decode()
        assert f'href="{reverse("events")}"' in html and "Volver a Eventos" in html
        assert 'class="nav-item" href="/gallery/" aria-current="page"' in html


def test_the_eventos_tab_is_not_swapped_by_htmx(client, alice):
    """Inside the gallery's boosted area the tab loaded /events/ as a fragment: blank page."""
    client.force_login(alice)
    html = client.get(reverse("gallery")).content.decode()
    tab = html.index(f'href="{reverse("events")}"')
    assert tab < html.index('id="gallery-body"')  # before (outside) the boosted area
    nav = html.rfind("<nav", 0, tab)
    assert 'hx-boost="false"' in html[nav:tab]


# ---------------------------------------------------------------------------
# Renaming an event (administrators)
# ---------------------------------------------------------------------------

OLD = "Boda de Rosa y Antonio"


def _rename_url(event_type):
    return reverse("event_rename", args=[event_type.pk])


def test_rename_changes_every_photo_moves_videos_and_is_audited(types, admin_user):
    from accounts.models import AuditLog

    boda, navidad = types
    rows = [make_photo(boda, OLD, year=1962), make_photo(boda, "boda de rosa y antonio ")]
    other = make_photo(boda, "Otra boda", year=1962)
    job = make_job(
        admin_user, source_type=VideoJob.SourceType.EVENT, event_type=boda, event_description=OLD
    )
    renamed = events.rename(admin_user, boda, OLD, boda, "  Boda de  Rosa y Antonio (1962) ")
    assert (renamed.description, renamed.photos, renamed.merged) == (
        "Boda de Rosa y Antonio (1962)",
        2,
        0,
    )
    for photo in rows:
        photo.refresh_from_db()
        assert (photo.event_type, photo.event_description) == (boda, renamed.description)
    other.refresh_from_db()
    assert other.event_description == "Otra boda"
    job.refresh_from_db()
    assert job.event_description == renamed.description
    log = AuditLog.objects.get(action="event.rename")
    assert log.details["old"] == OLD and log.details["photos"] == 2 and log.details["videos"] == 1


def test_rename_to_an_existing_event_joins_both(types, admin_user):
    boda, navidad = types
    make_photo(boda, OLD, year=1962)
    make_photo(navidad, "Cena", year=1962)
    make_photo(navidad, "Cena", year=1963)
    renamed = events.rename(admin_user, boda, OLD, navidad, "cena")
    assert (renamed.event_type, renamed.photos, renamed.merged) == (navidad, 1, 2)
    rows, _ = events.collect()
    assert [(row.event_type, row.photo_count) for row in rows] == [(navidad, 3)]


def test_rename_needs_an_administrator_and_a_name(types, alice, admin_user):
    from django.core.exceptions import PermissionDenied, ValidationError

    boda, _ = types
    make_photo(boda, OLD, year=1962)
    with pytest.raises(PermissionDenied):
        events.rename(alice, boda, OLD, boda, "Otro")
    with pytest.raises(ValidationError):
        events.rename(admin_user, boda, OLD, boda, "   ")


def test_rename_from_the_event_page(client, types, alice, admin_user):
    from urllib.parse import quote

    boda, navidad = types
    make_photo(boda, OLD, year=1962)
    page = f"{reverse('event_detail', args=[boda.pk])}?d={quote(OLD)}"
    client.force_login(alice)
    assert 'id="sheet-rename"' not in client.get(page).content.decode()
    data = {"d": OLD, "description": "Bodorrio", "event_type": boda.pk}
    assert client.post(_rename_url(boda), data).status_code == 403

    client.force_login(admin_user)
    html = client.get(page).content.decode()
    assert 'id="sheet-rename"' in html and "Cambiar nombre" in html
    assert f'<option value="{boda.pk}" data-subjects="0" data-name="Boda" selected>' in html
    response = client.post(_rename_url(boda), data)
    assert response.url == reverse("event_detail", args=[boda.pk]) + "?d=Bodorrio"
    assert "Evento renombrado." in client.get(response.url).content.decode()

    response = client.post(_rename_url(boda), {**data, "d": "Bodorrio", "description": ""})
    assert response.url == reverse("event_detail", args=[boda.pk]) + "?d=Bodorrio"
    assert "Escribe el nombre del evento." in client.get(response.url).content.decode()


def test_renamed_photos_are_exported_again(types, admin_user):
    from django.utils import timezone

    from catalog.models import Photo

    boda, _ = types
    photo = make_photo(boda, OLD, year=1962)
    Photo.objects.filter(pk=photo.pk).update(exported_at=timezone.now(), catalog_changed_at=None)
    events.rename(admin_user, boda, OLD, boda, "Bodorrio")
    photo.refresh_from_db()
    assert photo.catalog_changed_at and photo.catalog_changed_at >= photo.exported_at
