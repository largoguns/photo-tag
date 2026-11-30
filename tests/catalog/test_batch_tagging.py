import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from accounts.models import AuditLog
from catalog.models import EventType, Location, Photo, Proposal, Scan
from catalog.services import batch_tagging

pytestmark = pytest.mark.django_db


def make_photos(count, **accepted):
    scan = Scan.objects.create(sha256=f"{Scan.objects.count() + 1:064d}", file_name="s.png")
    photos = [
        Photo.objects.create(scan=scan, file_name=f"b{i}.jpg", index=i, width=800, height=600)
        for i in range(count)
    ]
    if accepted:
        Photo.objects.filter(pk__in=[p.pk for p in photos]).update(**accepted)
    return photos


@pytest.fixture
def navidad(db):
    return EventType.objects.get(name="Navidad")


def ids(photos):
    return [p.pk for p in photos]


def test_an_admin_saves_event_date_and_location_in_every_photo(admin_user, navidad):
    photos = make_photos(3)

    results = batch_tagging.apply(
        admin_user,
        ids(photos),
        event={"event_type": navidad, "description": "Nochebuena 1985"},
        date={"precision": "year", "year": "1985"},
        location={"name": "Casa de los abuelos", "locality": "Sevilla"},
    )

    assert {name: r.saved for name, r in results.items()} == {
        "event": 3,
        "date": 3,
        "location": 3,
    }
    casa = Location.objects.get(name="Casa de los abuelos")
    assert casa.locality == "Sevilla" and not casa.is_provisional
    for photo in Photo.objects.filter(pk__in=ids(photos)):
        assert photo.event_type == navidad and photo.event_description == "Nochebuena 1985"
        assert photo.date_value == datetime.date(1985, 1, 1) and photo.date_precision == "year"
        assert photo.location == casa
    assert Proposal.objects.filter(status=Proposal.Status.ACCEPTED).count() == 9
    log = AuditLog.objects.get(action="photo.batch_tag")
    assert log.details["ids"] == ids(photos) and log.details["event"]["saved"] == 3


def test_photos_with_another_value_are_skipped_unless_asked(admin_user, boda, navidad):
    fresh = make_photos(2)
    same = make_photos(1, event_type=navidad)
    other = make_photos(1, event_type=boda)
    selection = ids(fresh + same + other)

    result = batch_tagging.apply(admin_user, selection, event={"event_type": navidad})["event"]
    assert (result.saved, result.already, result.other) == (2, 1, 1)
    assert Photo.objects.get(pk=other[0].pk).event_type == boda

    result = batch_tagging.apply(
        admin_user, selection, event={"event_type": navidad}, overwrite=True
    )["event"]
    assert (result.saved, result.already, result.other) == (1, 3, 0)
    assert Photo.objects.get(pk=other[0].pk).event_type == navidad


def test_a_new_event_type_is_created_once(admin_user):
    photos = make_photos(3)

    batch_tagging.apply(admin_user, ids(photos), event={"event_name": "Graduación"})

    graduation = EventType.objects.get(name="Graduación")
    assert not graduation.is_provisional
    assert Photo.objects.filter(event_type=graduation).count() == 3


def test_only_administrators_tag_in_batch(alice):
    with pytest.raises(PermissionDenied):
        batch_tagging.apply(alice, ids(make_photos(1)), date={"precision": "year", "year": 1980})


def test_nothing_to_save_or_too_many_photos_is_refused(admin_user, settings):
    photos = make_photos(3)
    with pytest.raises(ValidationError):
        batch_tagging.apply(admin_user, ids(photos))
    settings.BATCH_MAX_PHOTOS = 2
    with pytest.raises(ValidationError):
        batch_tagging.parse_ids(",".join(str(pk) for pk in ids(photos)))


def test_invalid_date_saves_nothing(admin_user):
    photos = make_photos(2)
    with pytest.raises(ValidationError):
        batch_tagging.apply(admin_user, ids(photos), date={"precision": "year", "year": "1700"})
    assert not Proposal.objects.exists()


# --- Views -----------------------------------------------------------------------------------


def test_tag_button_and_sheet_are_for_administrators(client, alice, admin_user, data_dirs):
    photos = make_photos(2)
    url = reverse("batch_tag") + "?ids=" + ",".join(str(pk) for pk in ids(photos))

    client.force_login(alice)
    assert 'data-selection="tag"' not in client.get(reverse("gallery")).content.decode()
    assert client.get(url).status_code == 403
    assert client.post(reverse("batch_tag"), {"ids": "1"}).status_code == 403

    client.force_login(admin_user)
    assert 'data-selection="tag"' in client.get(reverse("gallery")).content.decode()
    html = client.get(url, HTTP_HX_REQUEST="true").content.decode()
    assert "Etiquetar 2 fotos" in html and "Guardar en 2 fotos" in html


def test_sheet_suggests_values_for_the_selection(client, admin_user, navidad, data_dirs):
    tagged = make_photos(1, event_type=navidad)
    others = make_photos(1)
    Photo.objects.filter(pk=others[0].pk).update(scan=tagged[0].scan, index=1)
    client.force_login(admin_user)

    url = f"{reverse('batch_tag')}?ids={tagged[0].pk},{others[0].pk}"
    html = client.get(url, HTTP_HX_REQUEST="true").content.decode()

    assert 'data-batch-fill="event"' in html and f'data-event-type="{navidad.pk}"' in html
    assert "Ya la tienen 1 de las seleccionadas" in html
    assert "1 ya tiene evento." in html


def test_posting_the_sheet_saves_and_returns_to_the_gallery(client, admin_user, navidad):
    photos = make_photos(2)
    client.force_login(admin_user)

    response = client.post(
        reverse("batch_tag"),
        {
            "ids": ",".join(str(pk) for pk in ids(photos)),
            "next": "/gallery/?decade=1980",
            "event_type": str(navidad.pk),
            "description": "",
            "precision": "decade",
            "year": "1984",
            "location": "",
        },
        follow=True,
    )

    assert response.redirect_chain[-1][0] == "/gallery/?decade=1980"
    assert "Evento: guardado en 2. Fecha: guardado en 2." in response.content.decode()
    for photo in Photo.objects.filter(pk__in=ids(photos)):
        assert photo.event_type == navidad and photo.date_label() == "Década de 1980"
        assert photo.location is None


def test_posting_with_an_error_says_why(client, admin_user):
    photos = make_photos(1)
    client.force_login(admin_user)
    response = client.post(
        reverse("batch_tag"),
        {"ids": str(photos[0].pk), "next": "https://evil.example/", "year": ""},
        follow=True,
    )
    assert response.redirect_chain[-1][0] == reverse("gallery")
    assert "Elige al menos un dato que guardar." in response.content.decode()
