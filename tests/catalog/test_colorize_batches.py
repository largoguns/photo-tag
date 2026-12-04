"""Colorize batches (gradual, within the per-user limit) and the Coloreado admin screen."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import ColorizeBatch, ColorizeJob, EventType, Photo, PhotoVariant
from catalog.services import colorize_batches, colorize_jobs
from catalog.services.colorize_jobs import MAX_ACTIVE_PER_USER, ColorizeError
from scanner.services import colorize
from tests.catalog.test_colorize_jobs import FakeEngine
from tests.helpers import add_event

pytestmark = pytest.mark.django_db
Mode = Photo.ColorMode
Status = ColorizeJob.Status
BatchStatus = ColorizeBatch.Status


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def fake_engine(settings, monkeypatch):
    monkeypatch.setattr(colorize, "ENGINES", {"fake": FakeEngine})
    settings.COLORIZE_ENGINE = "fake"


def copies(source, count, mode=Mode.SEPIA, **fields):
    """Photos sharing the stored file of `source` (the fake engine does not mind)."""
    start = Photo.objects.filter(scan=source.scan).order_by("-index").first().index + 1
    return [
        Photo.objects.create(
            scan=source.scan,
            file_name=source.file_name,
            index=index,
            width=source.width,
            height=source.height,
            color_mode=mode,
            **fields,
        )
        for index in range(start, start + count)
    ]


def active_of(user):
    return ColorizeJob.objects.filter(requested_by=user, status__in=ColorizeJob.ACTIVE_STATUSES)


def drain(user=None, check=None):
    """Run the worker until nothing is left; `check` runs before every job."""
    for _ in range(200):
        if check:
            check()
        if colorize_jobs.run_next() is None:
            return
    raise AssertionError("the queue never emptied")


# --- Service ----------------------------------------------------------------------------


def test_candidates_are_monochrome_visible_and_not_colorized(photo, admin_user):
    sepia, grey, colour, unknown, discarded, done = copies(photo, 6)
    Photo.objects.filter(pk=grey.pk).update(color_mode=Mode.GRAYSCALE)
    Photo.objects.filter(pk=colour.pk).update(color_mode=Mode.COLOR)
    Photo.objects.filter(pk=unknown.pk).update(color_mode=Mode.UNKNOWN)
    Photo.objects.filter(pk=discarded.pk).update(discarded=True)
    PhotoVariant.objects.create(photo=done, engine="fake", image_key="colorized/x.jpg")
    photos = [sepia, grey, colour, unknown, discarded, done]

    assert colorize_batches.candidates(photos, "fake") == [sepia, grey]


def test_a_batch_needs_candidates_and_an_administrator(photo, admin_user, alice):
    with pytest.raises(ColorizeError):
        colorize_batches.create(admin_user, [photo], "Nada")  # photo is not monochrome
    with pytest.raises(PermissionDenied):
        colorize_batches.create(alice, copies(photo, 1), "Mío")
    with pytest.raises(ColorizeError):
        colorize_batches.create(admin_user, copies(photo, 1), "Mucho", saturation=3)


def test_creating_a_batch_audits_once(photo, admin_user):
    batch = colorize_batches.create(admin_user, copies(photo, 3), "Boda", saturation=1.3)

    assert batch.total == 3 and batch.status == BatchStatus.ACTIVE
    assert (
        batch.options == {"saturation": 1.3, "clean": True, "skin": True} and batch.engine == "fake"
    )
    assert AuditLog.objects.filter(action="colorize.batch").count() == 1
    assert not AuditLog.objects.filter(action="colorize.request").exists()


def test_a_batch_never_takes_more_than_the_user_limit(photo, admin_user):
    batch = colorize_batches.create(admin_user, copies(photo, 12), "Doce")

    colorize_batches.feed()
    assert active_of(admin_user).count() == MAX_ACTIVE_PER_USER
    batch.refresh_from_db()
    assert len(batch.pending) == 12 - MAX_ACTIVE_PER_USER

    def never_more():
        assert active_of(admin_user).count() <= MAX_ACTIVE_PER_USER

    drain(check=never_more)

    batch.refresh_from_db()
    assert batch.status == BatchStatus.DONE and batch.finished_at and batch.pending == []
    assert PhotoVariant.objects.count() == 12
    assert set(batch.jobs.values_list("status", flat=True)) == {Status.DONE}
    progress = colorize_batches.progress(batch)
    assert progress["finished"] == progress["total"] == progress["done"] == 12
    assert progress["percent"] == 100


def test_photos_that_changed_meanwhile_are_skipped(photo, admin_user):
    photos = copies(photo, 3)
    batch = colorize_batches.create(admin_user, photos, "Tres")
    Photo.objects.filter(pk=photos[0].pk).update(color_mode=Mode.COLOR)
    photos[1].delete()

    drain()

    batch.refresh_from_db()
    assert batch.status == BatchStatus.DONE and batch.skipped == 2
    assert list(PhotoVariant.objects.values_list("photo_id", flat=True)) == [photos[2].pk]


def test_a_photo_already_on_its_way_is_not_queued_twice(photo, admin_user, alice):
    photos = copies(photo, 2)
    theirs = colorize_jobs.enqueue(alice, photos[0])
    batch = colorize_batches.create(admin_user, photos, "Dos")

    colorize_batches.feed()

    batch.refresh_from_db()
    assert batch.skipped == 1 and ColorizeJob.objects.filter(photo=photos[0]).count() == 1
    assert ColorizeJob.objects.get(pk=theirs.pk).batch is None


def test_single_requests_interleave_with_a_batch(photo, admin_user, alice):
    colorize_batches.create(admin_user, copies(photo, 8), "Ocho")
    colorize_batches.feed()  # five of the batch are queued
    own = colorize_jobs.enqueue(alice, copies(photo, 1, mode=Mode.GRAYSCALE)[0])

    order = []
    for _ in range(20):
        job = colorize_jobs.run_next()
        if job is None:
            break
        order.append(job.pk)

    # Alice's photo runs after the five already queued, before the remaining three.
    assert order.index(own.pk) == MAX_ACTIVE_PER_USER


def test_batches_are_fed_oldest_first(photo, admin_user):
    first = colorize_batches.create(admin_user, copies(photo, 6), "Primero")
    second = colorize_batches.create(admin_user, copies(photo, 2), "Segundo")

    colorize_batches.feed()

    assert first.jobs.count() == MAX_ACTIVE_PER_USER and second.jobs.count() == 0


def test_cancelling_a_batch(photo, admin_user, alice):
    batch = colorize_batches.create(admin_user, copies(photo, 8), "Ocho")
    colorize_batches.feed()

    with pytest.raises(PermissionDenied):
        colorize_batches.cancel(batch, alice)
    colorize_batches.cancel(batch, admin_user)

    batch.refresh_from_db()
    assert batch.status == BatchStatus.CANCELLED and batch.pending == []
    assert not active_of(admin_user).exists()
    assert colorize_jobs.run_next() is None
    assert colorize_batches.progress(batch)["finished"] == 8
    assert AuditLog.objects.filter(action="colorize.batch_cancel").exists()


# --- Screens ------------------------------------------------------------------------------


def test_the_colorize_screen_is_for_administrators(client, photo, alice):
    client.force_login(alice)

    assert client.get(reverse("admin_colorize")).status_code == 403
    assert client.post(reverse("admin_colorize_batch"), {"ids": str(photo.pk)}).status_code == 403


def test_the_colorize_screen_shows_modes_space_and_batches(client, photo, admin_user):
    photos = copies(photo, 3)
    Photo.objects.filter(pk=photos[0].pk).update(color_mode=Mode.GRAYSCALE)
    batch = colorize_batches.create(admin_user, photos, "Boda de Luis y Ana")
    colorize_batches.feed()
    colorize_jobs.run_next()
    client.force_login(admin_user)

    content = client.get(reverse("admin_colorize")).content.decode()

    assert "Fotos por modo de color" in content and "?color=sepia" in content
    assert "Boda de Luis y Ana" in content and "1 de 3" in content
    assert reverse("admin_colorize_batch_cancel", args=[batch.pk]) in content
    assert "Sin clasificar" in content
    home = client.get(reverse("admin_home")).content.decode()
    assert reverse("admin_colorize") in home and "1 lote en curso" in home


def test_a_batch_from_a_selection(client, photo, admin_user):
    photos = copies(photo, 3)
    client.force_login(admin_user)

    response = client.post(
        reverse("admin_colorize_batch"),
        {"ids": ",".join(str(p.pk) for p in [photo, *photos]), "saturation": "0.8"},
    )

    assert response.status_code == 302 and response["Location"] == reverse("admin_colorize")
    batch = ColorizeBatch.objects.get()
    assert batch.pending == [p.pk for p in photos] and batch.options == {
        "saturation": 0.8,
        "clean": True,
        "skin": True,
    }
    assert batch.label == "Selección de 4 fotos"


def test_a_batch_without_candidates_goes_back_with_an_error(client, photo, admin_user):
    client.force_login(admin_user)
    url = reverse("gallery")

    response = client.post(reverse("admin_colorize_batch"), {"ids": photo.pk, "next": url})

    assert response["Location"] == url and not ColorizeBatch.objects.exists()


def test_the_selection_sheet_counts_the_candidates(client, photo, admin_user):
    photos = copies(photo, 2)
    client.force_login(admin_user)
    ids = ",".join(str(p.pk) for p in [photo, *photos])

    content = client.get(reverse("admin_colorize_batch_sheet"), {"ids": ids}).content.decode()

    assert "2 de 3 fotos son monocromas" in content and "Colorear 2 fotos" in content
    assert f'value="{ids}"' in content


def test_the_selection_bar_offers_colorizing_to_administrators(client, photo, admin_user, alice):
    client.force_login(alice)
    assert 'data-selection="colorize"' not in client.get(reverse("gallery")).content.decode()
    client.force_login(admin_user)
    assert 'data-selection="colorize"' in client.get(reverse("gallery")).content.decode()


@pytest.fixture
def event(photo):
    boda = EventType.objects.get(name="Navidad")
    photos = copies(photo, 2)
    for each in (photo, *photos):
        add_event(each, boda, "Navidad en casa")
    return boda, photos


def test_a_batch_from_an_event(client, event, admin_user, alice):
    event_type, photos = event
    url = reverse("event_detail", args=[event_type.pk]) + "?d=Navidad%20en%20casa"

    client.force_login(alice)
    assert "sheet-colorize-batch" not in client.get(url).content.decode()
    client.force_login(admin_user)
    content = client.get(url).content.decode()
    assert "Colorear 2 monocromas" in content and 'id="sheet-colorize-batch"' in content

    client.post(
        reverse("admin_colorize_batch"), {"event_type": event_type.pk, "d": "Navidad en casa"}
    )

    batch = ColorizeBatch.objects.get()
    assert sorted(batch.pending) == sorted(p.pk for p in photos)
    assert batch.label == "Navidad en casa"


def test_no_event_button_without_candidates(client, event, admin_user):
    event_type, photos = event
    Photo.objects.filter(pk__in=[p.pk for p in photos]).update(color_mode=Mode.COLOR)
    client.force_login(admin_user)

    content = client.get(
        reverse("event_detail", args=[event_type.pk]) + "?d=Navidad%20en%20casa"
    ).content.decode()

    assert "sheet-colorize-batch" not in content
