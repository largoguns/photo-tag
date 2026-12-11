"""Automatic videos that do not repeat themselves (docs/spec/videos.md, 9): the previous
event and theme videos are found, one video a night taking turns by kind of source, a pause
and enough new photos before remaking one, catch-all event types left out, and the command
that deletes the repeated ones already made."""

import datetime
import importlib

import pytest
from django.apps import apps
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import Role
from catalog.models import EventType, Person
from tests.conftest import make_user
from tests.videos.conftest import make_face, make_job, make_photo
from videos.models import VideoJob, VideoSettings
from videos.services import auto, creation

pytestmark = pytest.mark.django_db

Status = VideoJob.Status
Source = VideoJob.SourceType
AUTO = VideoJob.Origin.AUTO
WEDDING = "Boda de Luis y Ana"


def at(hour, minute=0, day=2):
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.datetime(2026, 12, day, hour, minute), tz)


@pytest.fixture(autouse=True)
def night(settings, monkeypatch):
    settings.VIDEO_AUTO_ENABLED = True
    settings.VIDEO_AUTO_WINDOW = "02:00-06:00"
    settings.VIDEO_AUTO_MAX_PER_NIGHT = 1
    settings.VIDEO_AUTO_COOLDOWN_DAYS = 30
    settings.VIDEO_AUTO_MIN_NEW_PHOTOS = 5
    settings.VIDEO_AUTO_MIN_NEW_RATIO = 0.2
    settings.VIDEO_AUTO_MAX_BYTES = 2 * 1024**3
    settings.VIDEO_AUTO_PERSON_MIN_YEARS = 5
    monkeypatch.setattr(auto, "free_ratio", lambda: 0.5)
    with translation.override("es"):
        yield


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


def done(job, when):
    """The job, made at `when` (the simulated night, not the real date of the tests)."""
    VideoJob.objects.filter(pk=job.pk).update(status=Status.DONE, created_at=when)
    job.refresh_from_db()
    return job


def of(source_type, now=None):
    return auto.candidates_of(source_type, now=now)


# ---------------------------------------------------------------------------
# 1. The previous event and theme videos are found
# ---------------------------------------------------------------------------


def test_videos_without_the_birthday_key_are_found():
    """PostgreSQL gives NULL for a JSON key that is not there, and excluding NULL left out
    every event and theme video: the birthday check is done in Python."""
    plain = make_job(origin=AUTO, source_type=Source.EVENT_TYPE, options={})
    person = make_job(origin=AUTO, options={"birthday": None})
    birthday = make_job(origin=AUTO, options={"birthday": {"year": 2026}})
    assert list(auto._auto_jobs(Source.EVENT_TYPE)) == [plain]
    assert list(auto._auto_jobs(Source.PERSON)) == [person]
    assert birthday not in auto._auto_jobs(Source.PERSON)
    assert "birthday" not in str(auto._auto_jobs(Source.EVENT_TYPE).query)


def test_an_up_to_date_theme_video_is_not_proposed_again(christmases):
    (candidate,) = of(Source.EVENT_TYPE)
    done(auto.enqueue(candidate), timezone.now())
    assert of(Source.EVENT_TYPE) == []


def test_an_up_to_date_event_video_is_not_proposed_again(wedding):
    (candidate,) = of(Source.EVENT)
    done(auto.enqueue(candidate), timezone.now())
    assert of(Source.EVENT) == []


@pytest.mark.parametrize("fixture", ["wedding", "christmases"])
def test_two_ticks_never_queue_the_same_source_twice(request, settings, fixture):
    request.getfixturevalue(fixture)
    settings.VIDEO_AUTO_MAX_PER_NIGHT = 3
    first = auto.tick(at(2))
    done(first, at(2))
    second = auto.tick(at(2, 5))
    assert second is None or second.source_fingerprint != first.source_fingerprint
    assert VideoJob.objects.filter(origin=AUTO).count() == 1


# ---------------------------------------------------------------------------
# 2. Variety: pause, real changes, new ones first
# ---------------------------------------------------------------------------


def test_a_source_waits_its_pause_even_with_new_photos(wedding):
    boda, rows = wedding
    (candidate,) = of(Source.EVENT)
    done(auto.enqueue(candidate), timezone.now() - datetime.timedelta(days=10))
    for _ in range(20):
        make_photo(boda, WEDDING, year=1985)
    assert of(Source.EVENT) == []
    VideoJob.objects.update(created_at=timezone.now() - datetime.timedelta(days=31))
    (again,) = of(Source.EVENT)
    assert again.new_photos == 20


def test_only_real_changes_remake_a_video(settings):
    settings.VIDEO_MAX_FRAMES = 100
    boda = EventType.objects.get(name="Boda")
    rows = [make_photo(boda, WEDDING, year=1985) for _ in range(20)]
    (candidate,) = of(Source.EVENT)
    done(auto.enqueue(candidate), timezone.now() - datetime.timedelta(days=40))
    rows[0].date_value = datetime.date(1986, 1, 1)  # only a date: not enough
    rows[0].save()
    assert of(Source.EVENT) == []
    extra = [make_photo(boda, WEDDING, year=1985) for _ in range(3)]  # 3 < 5 and < 20 %
    assert of(Source.EVENT) == []
    extra += [make_photo(boda, WEDDING, year=1985) for _ in range(2)]
    (again,) = of(Source.EVENT)
    assert again.new_photos == 5


def test_a_small_collection_needs_only_a_share_more(wedding):
    """With 8 photos, 2 new ones are 25 % more: enough, though fewer than 5."""
    boda, rows = wedding
    (candidate,) = of(Source.EVENT)
    done(auto.enqueue(candidate), timezone.now() - datetime.timedelta(days=40))
    make_photo(boda, WEDDING, year=1985)
    assert of(Source.EVENT) == []  # 1 of 8: 12 %
    make_photo(boda, WEDDING, year=1985)
    (again,) = of(Source.EVENT)
    assert again.new_photos == 2


def test_a_source_never_made_goes_before_one_with_many_new_photos(wedding):
    boda, rows = wedding
    (candidate,) = of(Source.EVENT)
    done(auto.enqueue(candidate), timezone.now() - datetime.timedelta(days=60))
    for _ in range(30):
        make_photo(boda, WEDDING, year=1985)
    small = [make_photo(boda, "Boda de Pepa", year=1990) for _ in range(8)]
    found = of(Source.EVENT)
    assert [c.target["description"] for c in found] == ["Boda de Pepa", WEDDING]
    assert found[0].new_photos == len(small) < found[1].new_photos


def test_the_longest_without_a_video_goes_first_among_equals():
    boda = EventType.objects.get(name="Boda")
    for name in ("Boda de Ana", "Boda de Eva"):
        for _ in range(8):
            make_photo(boda, name, year=1985)
    made = {c.target["description"]: auto.enqueue(c) for c in of(Source.EVENT)}
    done(made["Boda de Ana"], timezone.now() - datetime.timedelta(days=90))
    done(made["Boda de Eva"], timezone.now() - datetime.timedelta(days=40))
    for name in ("Boda de Ana", "Boda de Eva"):
        for _ in range(5):
            make_photo(boda, name, year=1985)
    assert [c.target["description"] for c in of(Source.EVENT)] == ["Boda de Ana", "Boda de Eva"]


# ---------------------------------------------------------------------------
# One a night, taking turns
# ---------------------------------------------------------------------------


def test_three_nights_an_event_a_theme_and_a_person(wedding, christmases, grandma):
    kinds = []
    for day in (2, 3, 4):
        job = auto.tick(at(2, day=day))
        kinds.append(job.source_type)
        done(job, at(2, day=day))
        assert auto.tick(at(3, day=day)) is None  # one a night
    assert kinds == [Source.EVENT, Source.EVENT_TYPE, Source.PERSON]
    assert VideoSettings.load().auto_rotation == 0  # an event's turn again


def test_the_next_kind_when_the_turn_has_no_candidates(christmases, grandma):
    job = auto.tick(at(2))
    assert job.source_type == Source.EVENT_TYPE  # no events: the theme, the same night
    assert VideoSettings.load().auto_rotation == 2  # then a person


def test_a_birthday_takes_the_night_and_the_turn_waits(wedding, christmases, monkeypatch):
    from videos.services import birthdays

    def birthday(now, video_settings):
        return make_job(origin=AUTO, options={"birthday": {"year": 2026}})

    monkeypatch.setattr(birthdays, "queue_next", birthday)
    job = auto.tick(at(2))
    assert auto.is_birthday(job.options)
    done(job, at(2))
    assert auto.tick(at(3)) is None
    assert VideoSettings.load().auto_rotation == 0


def test_with_three_a_night_each_is_of_another_kind(wedding, christmases, grandma, settings):
    settings.VIDEO_AUTO_MAX_PER_NIGHT = 3
    kinds = []
    for minute in (0, 5, 10):
        job = auto.tick(at(2, minute))
        kinds.append(job.source_type)
        done(job, at(2, minute))
    assert sorted(kinds) == sorted([Source.EVENT, Source.EVENT_TYPE, Source.PERSON])


def test_a_whole_night_makes_one_automatic_video(wedding, christmases, grandma):
    for event_type, name in ((EventType.objects.get(name="Boda"), "Boda de Eva"),):
        for _ in range(8):
            make_photo(event_type, name, year=1990)
    tick = at(2)
    while tick < at(6):
        job = auto.tick(tick)
        if job is not None:
            done(job, tick)
        tick += datetime.timedelta(minutes=5)
    made = VideoJob.objects.filter(origin=AUTO).exclude(source_type=Source.ANECDOTE)
    assert made.count() == 1


# ---------------------------------------------------------------------------
# Catch-all event types
# ---------------------------------------------------------------------------


def test_a_catch_all_type_gets_no_automatic_theme_video(christmases, alice):
    navidad, rows = christmases
    navidad.auto_theme_videos = False
    navidad.save()
    assert of(Source.EVENT_TYPE) == []
    job = creation.create_theme_video(alice, navidad, {"format": "landscape"})
    assert job.source_type == Source.EVENT_TYPE  # by hand it is still made


def test_the_migration_switches_off_the_catch_all_types():
    migration = importlib.import_module("catalog.migrations.0061_event_type_auto_theme_videos")
    for name in ("Misceláneo", "Sin  clasificar", "Varios"):
        EventType.objects.get_or_create(name=name)
    EventType.objects.filter(name__in=["Misceláneo", "Sin  clasificar", "Varios"]).update(
        auto_theme_videos=True
    )
    migration.catch_all_off(apps, None)
    off = set(EventType.objects.filter(auto_theme_videos=False).values_list("name", flat=True))
    assert {"Misceláneo", "Sin  clasificar", "Varios"} <= off
    assert EventType.objects.get(name="Boda").auto_theme_videos


def test_the_event_type_form_has_the_checkbox(client):
    client.force_login(make_user("admin", role=Role.ADMIN))
    navidad = EventType.objects.get(name="Navidad")
    url = reverse("admin_event_type_edit", args=[navidad.pk])
    assert "Hacer vídeos automáticos de este tipo" in client.get(url).content.decode()
    data = {"name": navidad.name, "name_en": "", "subjects": 0, "order": 0, "active": "on"}
    client.post(url, data)
    navidad.refresh_from_db()
    assert navidad.auto_theme_videos is False


# ---------------------------------------------------------------------------
# video_auto_dedupe
# ---------------------------------------------------------------------------


def _repeated(alice):
    boda = EventType.objects.get(name="Boda")
    common = {
        "source_type": Source.EVENT_TYPE,
        "event_type": boda,
        "source_fingerprint": "same",
        "status": Status.DONE,
        "video_key": "videos/x.mp4",
        "video_size": 10_000_000,
    }
    jobs = [make_job(origin=AUTO, **common) for _ in range(3)]
    for days, job in zip((3, 2, 1), jobs, strict=True):
        VideoJob.objects.filter(pk=job.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=days)
        )
    manual = make_job(alice, **common)
    anecdote = make_job(origin=AUTO, **(common | {"source_type": Source.ANECDOTE}))
    other = make_job(origin=AUTO, **(common | {"source_fingerprint": "another"}))
    return jobs, [manual, anecdote, other]


def test_dedupe_dry_run_deletes_nothing(alice, capsys):
    jobs, others = _repeated(alice)
    call_command("video_auto_dedupe", "--dry-run")
    out = capsys.readouterr().out
    assert "2 repeated automatic videos (19" in out and "MB) would be deleted" in out
    assert VideoJob.objects.count() == 6


def test_dedupe_asks_and_keeps_the_most_recent(alice, monkeypatch):
    jobs, others = _repeated(alice)
    asked = []
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or "n")
    call_command("video_auto_dedupe")
    assert "Se borrarán 2 vídeos automáticos repetidos" in asked[0]
    assert VideoJob.objects.count() == 6
    monkeypatch.setattr("builtins.input", lambda text: "s")
    call_command("video_auto_dedupe")
    left = set(VideoJob.objects.values_list("pk", flat=True))
    assert left == {jobs[2].pk, *(job.pk for job in others)}  # manual and anecdote untouched
    from catalog.models import FileCleanup

    assert FileCleanup.objects.filter(name="videos/x.mp4").count() == 2


# ---------------------------------------------------------------------------
# Administration → Vídeos
# ---------------------------------------------------------------------------


def test_the_admin_says_whose_turn_and_when_a_video_can_be_remade(client, wedding):
    (candidate,) = of(Source.EVENT)
    job = done(auto.enqueue(candidate), timezone.now())
    VideoSettings.objects.update_or_create(pk=1, defaults={"auto_rotation": 1})
    client.force_login(make_user("admin", role=Role.ADMIN))
    page = client.get(reverse("video_admin")).content.decode()
    assert "Próxima noche: empieza por <strong>Temática</strong>" in page
    day = (job.created_at + datetime.timedelta(days=30)).astimezone(timezone.get_current_timezone())
    assert f"Se podrá rehacer a partir del {day:%d/%m/%Y}" in page
    assert "Se ha repetido un vídeo automático" not in page


def test_the_admin_warns_when_an_automatic_video_was_repeated(client, alice):
    _repeated(alice)
    client.force_login(make_user("admin", role=Role.ADMIN))
    page = client.get(reverse("video_admin")).content.decode()
    assert "Se ha repetido un vídeo automático; revisa los registros." in page
