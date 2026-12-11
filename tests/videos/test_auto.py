import datetime

import pytest
from django.utils import timezone

from catalog.models import EventType, Person
from tests.videos.conftest import make_face, make_job, make_photo
from videos.models import VideoJob, VideoSettings, VideoView
from videos.services import auto, queue

pytestmark = pytest.mark.django_db

Status = VideoJob.Status
AUTO = VideoJob.Origin.AUTO
WEDDING = "Boda de Luis y Ana"


def at(hour, minute=0, day=2):
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.datetime(2026, 12, day, hour, minute), tz)


@pytest.fixture(autouse=True)
def night(settings, monkeypatch):
    settings.VIDEO_AUTO_ENABLED = True
    settings.VIDEO_AUTO_WINDOW = "02:00-06:00"
    settings.VIDEO_AUTO_MAX_PER_NIGHT = 3
    settings.VIDEO_AUTO_MAX_BYTES = 2 * 1024**3
    monkeypatch.setattr(auto, "free_ratio", lambda: 0.5)


@pytest.fixture
def wedding(db):
    boda = EventType.objects.get(name="Boda")
    return boda, [make_photo(boda, WEDDING, year=1985) for _ in range(8)]


@pytest.fixture
def christmases(db):
    navidad = EventType.objects.get(name="Navidad")
    return navidad, [make_photo(navidad, year=y) for y in (1970, 1980, 1990)]


@pytest.fixture
def grandma(db):
    rosa = Person.objects.create(display_name="Rosa")
    for year in (1950, 1960, 1970, 1980, 1990):
        make_face(rosa, year)
    return rosa


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------


def test_window(settings):
    assert auto.in_window(at(2)) and auto.in_window(at(5, 59))
    assert not auto.in_window(at(6)) and not auto.in_window(at(1, 59))
    settings.VIDEO_AUTO_WINDOW = "23:00-04:00"  # crosses midnight
    assert auto.in_window(at(23, 30)) and auto.in_window(at(3))
    assert not auto.in_window(at(12))
    assert auto.window_start(at(3)) == at(23, day=1)
    assert auto.window_start(at(23, 30)) == at(23)


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


def test_candidates_of_every_source(wedding, christmases, grandma, settings):
    settings.VIDEO_AUTO_PERSON_MIN_YEARS = 5
    found = {c.source_type: c for c in auto.candidates()}
    assert set(found) == {"event", "event_type", "person"}
    assert found["event"].target["description"] == WEDDING
    assert found["person"].target["person"] == grandma
    # Kind by kind, from tonight's turn (videos.md, 9): an event, a theme, a person.
    assert [c.source_type for c in auto.candidates()] == ["event", "event_type", "person"]


def test_minimums(wedding, christmases, grandma, settings):
    settings.VIDEO_EVENT_MIN_PHOTOS = 9
    settings.VIDEO_THEME_MIN_YEARS = 4
    settings.VIDEO_AUTO_PERSON_MIN_YEARS = 6
    assert auto.candidates() == []


def test_automatic_videos_keep_their_minimums_and_dated_photos(christmases, settings):
    settings.VIDEO_EVENT_MIN_PHOTOS = 8
    settings.VIDEO_MANUAL_MIN_PHOTOS = 2
    navidad, rows = christmases
    undated = make_photo(navidad)
    boda = EventType.objects.get(name="Boda")
    for _ in range(3):
        make_photo(boda, "Boda pequeña", year=1990)  # enough by hand, not at night
    (candidate,) = auto.candidates()
    assert candidate.source_type == "event_type"
    job = auto.enqueue(candidate)
    assert undated.pk not in {item["pk"] for item in job.items}
    assert job.options["hold_seconds"] == 3.0


def test_sources_can_be_switched_off(wedding, christmases, grandma):
    VideoSettings.objects.update_or_create(
        pk=1, defaults={"auto_person": False, "auto_event_type": False}
    )
    assert [c.source_type for c in auto.candidates()] == ["event"]


def test_an_up_to_date_automatic_video_is_not_made_again(wedding):
    (candidate,) = auto.candidates()
    job = auto.enqueue(candidate)
    assert job.origin == AUTO and job.requested_by is None
    assert auto.candidates() == []  # queued counts as up to date
    VideoJob.objects.filter(pk=job.pk).update(status=Status.DONE)
    assert auto.candidates() == []

    boda, rows = wedding
    for _ in range(5):
        make_photo(boda, WEDDING, year=1985)  # the event changes enough…
    assert auto.candidates() == []  # …but it waits VIDEO_AUTO_COOLDOWN_DAYS
    later = timezone.now() + datetime.timedelta(days=31)
    (again,) = auto.candidates(now=later)
    assert again.previous == job and again.new_photos == 5


def test_an_up_to_date_person_video_is_not_made_again(grandma, settings):
    """Person videos store every render option, «birthday» too (as null): they are
    still not taken for birthday videos, so they are not made again every night."""
    settings.VIDEO_AUTO_PERSON_MIN_YEARS = 5
    (candidate,) = [c for c in auto.candidates() if c.source_type == "person"]
    job = auto.enqueue(candidate)
    assert job.options["birthday"] is None
    VideoJob.objects.filter(pk=job.pk).update(status=Status.DONE)
    assert [c for c in auto.candidates() if c.source_type == "person"] == []

    for year in (2000, 2001, 2002, 2003, 2004):  # the person changes: the new video
        make_face(grandma, year)  # replaces this one, after the pause
    later = timezone.now() + datetime.timedelta(days=31)
    (again,) = [c for c in auto.candidates(now=later) if c.source_type == "person"]
    assert again.previous == job and auto.enqueue(again).replaces == job


def test_automatic_options(wedding, grandma, christmases, settings):
    settings.VIDEO_AUTO_PERSON_MIN_YEARS = 5
    jobs = {c.source_type: auto.enqueue(c) for c in auto.candidates()}
    person, event, theme = jobs["person"], jobs["event"], jobs["event_type"]
    assert person.style == "years" and person.options["format"] == "square"
    assert person.options["highlight_face"] is True
    assert event.style == "ken_burns" and event.options["format"] == "landscape"
    assert theme.options["chapter_type"] == christmases[0].pk
    for job in jobs.values():
        assert job.options["music"] == "auto" and job.options["fit_to_music"] is True
        assert job.options["color"] == "natural"


# ---------------------------------------------------------------------------
# Night
# ---------------------------------------------------------------------------


def test_one_at_a_time_and_a_maximum_per_night(wedding, christmases, grandma, settings):
    settings.VIDEO_AUTO_MAX_PER_NIGHT = 2
    first = auto.tick(at(2))
    assert first is not None
    assert auto.tick(at(2, 5)) is None  # the first one is still waiting
    # Made at the simulated night, not at the real date the tests run.
    VideoJob.objects.filter(pk=first.pk).update(status=Status.DONE, created_at=at(2))
    second = auto.tick(at(2, 10))
    assert second is not None and second.source_type != first.source_type
    VideoJob.objects.filter(pk=second.pk).update(status=Status.DONE, created_at=at(2, 10))
    assert auto.tick(at(2, 15)) is None  # two tonight
    # The next night starts again.
    assert auto.tick(at(2, day=3)) is not None


def test_nothing_outside_the_window_and_waiting_ones_are_cancelled(wedding):
    assert auto.tick(at(12)) is None
    job = auto.tick(at(5, 55))
    assert job.status == Status.QUEUED
    auto.tick(at(6, 1))
    job.refresh_from_db()
    assert job.status == Status.CANCELLED


def test_manual_videos_still_go_first(wedding, alice):
    automatic = auto.tick(at(2))
    manual = make_job(alice)
    assert queue.claim_next() == manual
    assert automatic.status == Status.QUEUED


def test_switched_off_or_disk_almost_full(wedding, settings, monkeypatch):
    settings.VIDEO_AUTO_ENABLED = False
    assert auto.tick(at(2)) is None
    settings.VIDEO_AUTO_ENABLED = True
    settings.VIDEO_CLEANUP_FREE_RATIO = 0.10
    monkeypatch.setattr(auto, "free_ratio", lambda: 0.05)
    assert auto.suspended()
    assert auto.tick(at(2)) is None
    monkeypatch.setattr(auto, "free_ratio", lambda: 0.5)
    assert auto.tick(at(2)) is not None


def test_outdated_videos_are_marked_once_a_night(wedding, monkeypatch):
    calls = []
    monkeypatch.setattr(auto.freshness, "refresh_all", lambda: calls.append(1))
    auto.tick(at(2))
    auto.tick(at(3))
    assert calls == [1]
    auto.tick(at(2, day=3))
    assert calls == [1, 1]


# ---------------------------------------------------------------------------
# Space
# ---------------------------------------------------------------------------


def _done(origin=AUTO, size=4_000_000, days_ago=0, plays=0, viewer=None):
    job = make_job(
        viewer if origin == VideoJob.Origin.MANUAL else None,
        origin=origin,
        status=Status.DONE,
        video_key=f"videos/{size}-{days_ago}-{plays}.mp4",
        video_size=size,
        duration_seconds=60,
        created_at=timezone.now() - datetime.timedelta(days=days_ago),
    )
    for _ in range(plays):
        VideoView.objects.create(video=job, user=viewer)
    return job


def test_make_room_deletes_the_least_watched_then_the_oldest(alice, settings):
    settings.VIDEO_AUTO_MAX_BYTES = 10_000_000
    watched = _done(plays=3, viewer=alice, days_ago=9)
    unwatched_old = _done(days_ago=5)
    unwatched_new = _done(days_ago=1)
    manual = _done(origin=VideoJob.Origin.MANUAL, viewer=alice, size=50_000_000)
    assert auto.make_room(1_000_000)  # 12 MB used + 1 MB: one must go
    remaining = set(VideoJob.objects.values_list("pk", flat=True))
    assert remaining == {watched.pk, unwatched_new.pk, manual.pk}
    assert unwatched_old.pk not in remaining


def test_the_limit_is_never_exceeded_after_a_video_is_made(settings):
    settings.VIDEO_AUTO_MAX_BYTES = 10_000_000
    old = _done(size=6_000_000, days_ago=3)
    new = _done(size=6_000_000)
    auto.enforce_limit(new)
    assert set(VideoJob.objects.values_list("pk", flat=True)) == {new.pk}
    too_big = _done(size=20_000_000)
    auto.enforce_limit(too_big)
    assert not VideoJob.objects.filter(pk=too_big.pk).exists()
    assert old.pk not in VideoJob.objects.values_list("pk", flat=True)


def test_estimate_from_the_videos_already_made():
    assert auto.estimate_bytes(10) == 10 * auto.DEFAULT_BYTES_PER_SECOND
    _done(size=6_000_000)  # 60 s → 100 kB/s
    assert auto.estimate_bytes(10) == 1_000_000
