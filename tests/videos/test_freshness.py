import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from catalog.models import EventType, Face, Person, Photo, PhotoEvent
from tests.videos.conftest import make_face, make_photo
from videos.models import VideoJob
from videos.services import auto, creation, freshness

pytestmark = pytest.mark.django_db

Status = VideoJob.Status
WEDDING = "Boda de Luis y Ana"


@pytest.fixture
def boda(db):
    return EventType.objects.get(name="Boda")


def _event_video(user, boda, count=8):
    rows = [make_photo(boda, WEDDING, year=1985) for _ in range(count)]
    options = {"format": "landscape", "color": "natural"}
    job = creation.create_event_video(user, boda, WEDDING, options)
    VideoJob.objects.filter(pk=job.pk).update(status=Status.DONE)
    job.refresh_from_db()
    return job, rows


def test_new_photos_make_a_video_outdated(alice, boda):
    job, rows = _event_video(alice, boda)
    assert not freshness.is_stale(job)
    make_photo(boda, WEDDING, year=1985)
    assert freshness.refresh(job) is True
    assert VideoJob.objects.get(pk=job.pk).stale


def test_a_photo_leaving_the_event_or_a_date_change(alice, boda):
    job, rows = _event_video(alice, boda, count=9)
    PhotoEvent.objects.filter(photo=rows[0]).update(description="Otra", description_key="otra")
    assert freshness.is_stale(job)

    navidad = EventType.objects.get(name="Navidad")
    for year in (1970, 1980, 1990):
        make_photo(navidad, year=year)
    theme = creation.create_theme_video(None, navidad, {}, origin=VideoJob.Origin.AUTO)
    assert not freshness.is_stale(theme)
    photo = Photo.objects.with_event_type(navidad).first()
    Photo.objects.filter(pk=photo.pk).update(date_value=photo.date_value.replace(year=1975))
    assert freshness.is_stale(theme)


def test_accepting_another_face_of_the_person(alice):
    rosa = Person.objects.create(display_name="Rosa")
    for year in (1950, 1960, 1970):
        make_face(rosa, year)
    job = creation.create_person_video(alice, rosa, {"format": "square"})
    assert not freshness.is_stale(job)
    face = make_face(None, 1980)
    Face.objects.filter(pk=face.pk).update(person=rosa)
    assert freshness.is_stale(job)


def test_refresh_all(alice, boda):
    job, rows = _event_video(alice, boda)
    assert freshness.refresh_all() == 0
    make_photo(boda, WEDDING, year=1985)
    assert freshness.refresh_all() == 1
    assert VideoJob.objects.get(pk=job.pk).stale


def test_regenerate_with_the_same_options(alice, bob, admin_user, boda):
    job, rows = _event_video(alice, boda)
    make_photo(boda, WEDDING, year=1985)
    with pytest.raises(PermissionDenied):
        freshness.regenerate(job, bob)
    again = freshness.regenerate(job, alice)
    assert again.origin == VideoJob.Origin.MANUAL and again.requested_by == alice
    assert again.options["format"] == "landscape"
    assert len(again.items) == 9
    VideoJob.objects.filter(pk=again.pk).update(status=Status.DONE)
    assert freshness.can_regenerate(admin_user, job)


def test_the_new_automatic_video_replaces_the_old_one_only_when_done(boda):
    rows = [make_photo(boda, WEDDING, year=1985) for _ in range(8)]
    (candidate,) = auto.candidates()
    old = auto.enqueue(candidate)
    VideoJob.objects.filter(pk=old.pk).update(status=Status.DONE)
    make_photo(boda, WEDDING, year=1985)  # 2 of 8: a quarter more (videos.md, 9.2)
    make_photo(boda, WEDDING, year=1985)
    later = timezone.now() + datetime.timedelta(days=31)  # after the pause
    (candidate,) = auto.candidates(now=later)
    new = auto.enqueue(candidate)
    assert new.replaces_id == old.pk

    VideoJob.objects.filter(pk=new.pk).update(status=Status.FAILED)
    assert VideoJob.objects.filter(pk=old.pk).exists()  # a failure keeps the old one

    VideoJob.objects.filter(pk=new.pk).update(status=Status.DONE)
    new.refresh_from_db()
    auto.after_done(new)
    assert not VideoJob.objects.filter(pk=old.pk).exists()
    assert rows
