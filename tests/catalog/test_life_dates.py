"""Life dates of the persons: proposals, dating photos, ages, birthdays and their videos
(docs/spec/life-dates.md)."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone, translation

from catalog.models import Face, FaceAge, LifeDateReview, Person, Photo, Proposal
from catalog.services import apparent_age, life_dates, vetoes
from gamification.models import ScoreEvent

pytestmark = pytest.mark.django_db
Kind = Proposal.Kind
Status = Proposal.Status


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def born(person, year, precision="year", month=1, day=1, died=None):
    person.birth_date = datetime.date(year, month, day)
    person.birth_precision = precision
    if died:
        person.death_date, person.death_precision = datetime.date(died, 1, 1), "year"
    person.save()
    return person


def dated(photo, year, precision=Photo.DatePrecision.YEAR):
    Photo.objects.filter(pk=photo.pk).update(
        date_value=datetime.date(year, 1, 1), date_precision=precision
    )
    photo.refresh_from_db()
    return photo


@pytest.fixture
def carmen(photo):
    person = Person.objects.create(display_name="Carmen")
    Face.objects.filter(pk=photo.faces.order_by("x").first().pk).update(person=person)
    return person


@pytest.fixture
def pedro(photo):
    person = Person.objects.create(display_name="Pedro")
    Face.objects.filter(pk=photo.faces.order_by("x").last().pk).update(person=person)
    return person


# --- Proposals ----------------------------------------------------------------------------


def test_a_birth_date_is_proposed_voted_and_accepted(carmen, alice, bob):
    proposal, warnings = life_dates.propose(alice, carmen, "birth", "day", 1950, 6, 12)

    assert proposal.photo is None and proposal.person == carmen and proposal.is_open
    assert proposal.label() == "12 jun 1950" and not warnings
    from catalog.services import voting

    voting.cast_vote(bob, proposal, 1)
    proposal.refresh_from_db()
    carmen.refresh_from_db()
    assert proposal.status == Status.ACCEPTED
    assert carmen.birth_date == datetime.date(1950, 6, 12) and carmen.birth_precision == "day"
    assert ScoreEvent.objects.filter(user=alice, reason="proposal.person_date").exists()


def test_competing_proposals_and_administrators(carmen, alice, admin_user):
    first, _w = life_dates.propose(alice, carmen, "birth", "year", 1950)
    second, _w = life_dates.propose(admin_user, carmen, "birth", "decade", 1953)

    first.refresh_from_db()
    carmen.refresh_from_db()
    assert second.status == Status.ACCEPTED  # what an administrator saves is accepted
    assert first.status == Status.SUPERSEDED
    assert carmen.birth_date == datetime.date(1950, 1, 1) and carmen.birth_precision == "decade"


@pytest.mark.parametrize(
    ("which", "args", "message"),
    [
        ("birth", ("year", 2999), "Año fuera de rango"),
        ("death", ("year", 1940), "anterior al nacimiento"),
        ("birth", ("day", 1950, 2, 30), "Fecha no válida"),
    ],
)
def test_validations(carmen, alice, which, args, message):
    born(carmen, 1950)
    with pytest.raises(ValidationError, match=message):
        life_dates.propose(alice, carmen, which, *args)


def test_a_birth_after_a_photo_is_only_a_warning(photo, carmen, alice):
    dated(photo, 1975)

    proposal, warnings = life_dates.propose(alice, carmen, "birth", "year", 1980)

    assert proposal.pk and warnings and "puede que la foto esté mal datada" in warnings[0]


def test_person_page_proposes_and_votes(client, carmen, alice, bob):
    client.force_login(alice)
    page = reverse("person_detail", args=[carmen.pk])
    response = client.post(
        reverse("propose_life_date", args=[carmen.pk]),
        {"which": "birth", "precision": "month", "year": "1950", "month": "6"},
    )
    assert response.status_code == 302 and response["Location"].endswith(
        "?sheet=data&section=life-dates"
    )
    proposal = Proposal.objects.get(kind=Kind.PERSON_BIRTH)
    client.force_login(bob)
    content = client.get(page).content.decode()
    assert 'id="life-dates"' in content and "jun 1950" in content
    response = client.post(reverse("vote", args=[proposal.pk]), {"value": "up"})
    assert response["Location"] == f"{page}?sheet=data&section=life-dates"
    carmen.refresh_from_db()
    assert carmen.birth_precision == "month"
    content = client.get(page).content.decode()
    assert "n. jun 1950" in content and "años" in content
    # Inicio lists it while it waits for votes; then it is gone.
    home = client.get(reverse("home")).content.decode()
    assert "thumb-person" not in home


def test_home_lists_a_person_proposal_to_vote(client, carmen, alice, bob):
    life_dates.propose(alice, carmen, "death", "year", 2010)
    client.force_login(bob)

    home = client.get(reverse("home")).content.decode()

    # Inicio keeps a line with the proposals waiting for the vote (docs/spec/home.md).
    assert "<strong>1 propuesta</strong> espera tu voto" in home


# --- Labels and ages ---------------------------------------------------------------------


def test_labels_and_ages(carmen):
    born(carmen, 1950, "day", 6, 12, died=2010)
    assert life_dates.life_label(carmen) == "12 jun 1950 – 2010"
    assert life_dates.years_label(carmen) == "1950–2010"
    assert life_dates.current_age_label(carmen).startswith("murió con")
    carmen.death_date = None
    today = datetime.date(2026, 12, 4)
    assert life_dates.current_age_label(carmen, today) == "76 años"
    assert life_dates.age_text((29, 29)) == "29 años"
    assert life_dates.age_text((29, 31)) == "unos 30 años"
    assert life_dates.age_text((0, 0)) == "menos de 1 año"
    assert life_dates.age_text((1, 1)) == "1 año"


def test_ages_in_the_videos_say_how_old_they_were():
    assert life_dates.age_caption((29, 29)) == "Tenía 29 años"
    assert life_dates.age_caption((1, 1)) == "Tenía 1 año"
    assert life_dates.age_caption((29, 31)) == "Tenía unos 30 años"
    assert life_dates.age_caption((0, 0)) == "Tenía menos de 1 año"
    assert life_dates.age_caption(None) == ""


def test_months_between():
    d = datetime.date
    assert life_dates.months_between(d(1973, 3, 2), d(1973, 8, 2)) == 5
    assert life_dates.months_between(d(1973, 3, 2), d(1973, 8, 1)) == 4
    assert life_dates.months_between(d(1972, 11, 15), d(1973, 2, 20)) == 3


def _baby(person, birth, precision, when):
    """(age_text, age_caption) of `person` born on `birth` during the period `when`."""
    person.birth_date, person.birth_precision = birth, precision
    ages = life_dates.age_range(person, when)
    months = life_dates.month_range(person, when)
    return life_dates.age_text(ages, months), life_dates.age_caption(ages, months)


BABIES = [
    # (birth, precision, photo period, text, caption)
    ((1973, 3, 2), "day", ((1973, 8, 20), (1973, 8, 20)), "5 meses", "Tenía 5 meses"),
    ((1973, 3, 2), "day", ((1973, 3, 12), (1973, 3, 12)), "menos de 1 mes", "Tenía menos de 1 mes"),
    ((1973, 3, 1), "month", ((1973, 6, 15), (1973, 6, 15)), "3 meses", "Tenía 3 meses"),
    (
        (1973, 6, 1),
        "month",
        ((1973, 1, 1), (1973, 12, 31)),
        "menos de 1 año",
        "Tenía menos de 1 año",
    ),
    (
        (1973, 1, 1),
        "year",
        ((1973, 8, 20), (1973, 8, 20)),
        "menos de 1 año",
        "Tenía menos de 1 año",
    ),
]


@pytest.mark.parametrize(("birth", "precision", "when", "text", "caption"), BABIES)
def test_a_babys_age_in_months(carmen, birth, precision, when, text, caption):
    period = tuple(datetime.date(*day) for day in when)
    assert _baby(carmen, datetime.date(*birth), precision, period) == (text, caption)


def test_a_range_of_a_few_months_is_approximate():
    assert life_dates.age_text((0, 0), (2, 5)) == "unos 4 meses"
    assert life_dates.age_caption((0, 0), (2, 5)) == "Tenía unos 4 meses"
    assert life_dates.age_text((0, 0), (1, 1)) == "1 mes"


def test_a_baby_never_shows_a_bare_meses():
    for months in [None, (0, 0), (0, 1), (3, 4), (2, 5), (0, 11)]:
        assert life_dates.age_text((0, 0), months) != "meses"
        assert life_dates.age_caption((0, 0), months) != "Tenía meses"
    assert life_dates.age_text((0, 0)) == "menos de 1 año"


def test_a_baby_born_on_a_known_day_shows_months_today(carmen):
    born(carmen, 2026, "day", 9, 1)
    assert life_dates.current_age_label(carmen, datetime.date(2026, 12, 4)) == "3 meses"


def test_who_is_in_it_shows_their_age(client, photo, carmen, alice):
    born(carmen, 1950, "day", 6, 12)
    dated(photo, 1979, Photo.DatePrecision.EXACT)
    Photo.objects.filter(pk=photo.pk).update(date_value=datetime.date(1979, 8, 1))
    client.force_login(alice)

    content = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1"}).content.decode()

    assert "29 años" in content


# --- Dating photos by who is in them -------------------------------------------------------


def test_possible_range_of_a_photo(photo, carmen, pedro):
    born(carmen, 1950, died=2010)
    born(pedro, 1980, "decade")

    found = life_dates.possible_range(photo)

    assert found["start"] == datetime.date(1980, 1, 1) and found["born"] == pedro
    assert found["end"] == datetime.date(2010, 12, 31) and found["died"] == carmen


def test_date_panel_suggests_by_who_is_in_it(client, photo, carmen, pedro, alice):
    born(carmen, 1980, died=1989)
    born(pedro, 1983)
    client.force_login(alice)

    content = client.get(reverse("photo_detail", args=[photo.pk]), {"edit": "1"}).content.decode()

    assert "Entre 1983 y 1989, por quién sale" in content
    assert "Proponer los años 1980" in content  # within one decade


def test_apparent_ages_narrow_the_suggestion(photo, carmen, pedro):
    born(carmen, 1980)
    born(pedro, 1950)
    faces = {f.person_id: f for f in photo.faces.all()}
    FaceAge.objects.create(face=faces[carmen.pk], low=4, high=6, confidence=0.9, model_version="t")
    FaceAge.objects.create(face=faces[pedro.pk], low=30, high=36, confidence=0.6, model_version="t")

    found = life_dates.suggestion(photo)

    assert found["text"].startswith("Hacia 1984–1986, por la edad de")
    assert "Carmen (4–6 años)" in found["text"] and found["value"]["precision"] == "decade"


def test_apparent_ages_that_disagree_take_the_weighted_median(photo, carmen, pedro):
    born(carmen, 1980)
    born(pedro, 1950)
    faces = {f.person_id: f for f in photo.faces.all()}
    FaceAge.objects.create(face=faces[carmen.pk], low=4, high=6, confidence=0.9, model_version="t")
    FaceAge.objects.create(face=faces[pedro.pk], low=60, high=75, confidence=0.1, model_version="t")

    years = apparent_age.estimate_photo_years(photo)["years"]

    assert years[0] == years[1] and 1984 <= years[0] <= 1986


def test_each_face_is_analysed_once(photo, carmen, settings, monkeypatch):
    born(carmen, 1980)

    class FakeModel:
        version = "fake-1"
        calls = 0

        def estimate(self, crop):
            FakeModel.calls += 1
            return 25, 32, 0.8

    monkeypatch.setattr(apparent_age, "model", lambda: FakeModel())
    monkeypatch.setattr(apparent_age, "_face_crop", lambda face: object())

    assert apparent_age.estimate_faces() == 1
    assert apparent_age.estimate_faces() == 0
    assert FakeModel.calls == 1 and FaceAge.objects.get().low == 25


def test_a_photo_date_out_of_range_warns(client, photo, carmen, alice):
    born(carmen, 1980)
    client.force_login(alice)

    response = client.post(
        reverse("propose_date", args=[photo.pk]), {"precision": "year", "year": "1975"}, follow=True
    )

    messages = [str(m) for m in response.context["messages"]]
    assert any("Carmen nació en 1980: ¿seguro que es de 1975?" in m for m in messages)
    assert Proposal.objects.filter(kind=Kind.DATE).exists()  # not blocked


def test_incoherent_dates_in_administration(client, photo, carmen, admin_user):
    born(carmen, 1980)
    dated(photo, 1975)
    client.force_login(admin_user)
    url = reverse("admin_incoherent_dates")

    content = client.get(url).content.decode()
    assert "Sale Carmen (nacimiento: 1980) en una foto de 1975" in content
    assert "Fechas incoherentes" in client.get(reverse("admin_home")).content.decode()

    client.post(url, {"photo": photo.pk})
    assert LifeDateReview.objects.filter(photo=photo).exists()
    assert "Sale Carmen" not in client.get(url).content.decode()


def test_gallery_hint_for_undated_photos_of_a_decade(client, photo, carmen, pedro, alice):
    born(carmen, 1981, died=1988)
    client.force_login(alice)

    assert life_dates.possible_in_decade(1980) == [photo.pk]
    content = client.get(reverse("gallery"), {"decade": "1980"}).content.decode()
    assert "?maybe_decade=1980" in content
    response = client.get(reverse("gallery"), {"maybe_decade": "1980"})
    assert [pk for block in response.context["blocks"] for pk in block.ids] == [photo.pk]


def test_a_too_young_parent_is_warned(carmen, pedro):
    born(carmen, 1950)
    born(pedro, 1955)
    assert "menos de 12 años" in life_dates.parent_too_young(carmen, pedro)
    born(pedro, 1975)  # a 25-year-old mother: fine
    assert life_dates.parent_too_young(carmen, pedro) == ""


# --- Birthdays -----------------------------------------------------------------------------


@pytest.fixture
def push(settings, monkeypatch):
    from notifications.services import push

    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    settings.NOTIFY_QUIET_HOURS = "22-9"
    sent = []
    monkeypatch.setattr(
        push, "send", lambda sub, payload: sent.append((sub.user_id, payload)) or True
    )
    return sent


def subscribe(*users):
    from notifications.models import PushSubscription

    for user in users:
        PushSubscription.objects.create(
            user=user, endpoint=f"https://p/{user.pk}", p256dh="k", auth="a"
        )


def morning(day=4, hour=10):
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.datetime(2026, 12, day, hour), tz)


def test_birthday_notification_once_a_day_after_the_quiet_hours(carmen, pedro, alice, bob, push):
    from notifications.services import digest

    born(carmen, 1941, "day", 12, 4)
    born(pedro, 1950, "day", 12, 4)
    pedro.user = bob  # «Soy yo»: bob is Pedro
    pedro.save()
    subscribe(alice, bob)

    assert digest.send_birthdays(morning(hour=7)) == 0  # quiet hours
    assert digest.send_birthdays(morning()) == 2
    assert digest.send_birthdays(morning(hour=12)) == 0  # once a day

    bodies = dict((user, payload["body"]) for user, payload in push)
    assert "Carmen y Pedro" in bodies[alice.pk]
    assert bodies[bob.pk] == "Hoy es el cumpleaños de Carmen: 85 años 🎂"  # not his own


def test_birthdays_of_those_gone_vetoed_and_pets(carmen, pedro, alice, push):
    from notifications.models import NotificationSettings
    from notifications.services import digest

    born(carmen, 1941, "day", 12, 4, died=2010)
    born(pedro, 1950, "day", 12, 4)
    vetoes.veto(alice, pedro)
    subscribe(alice)

    assert digest.send_birthdays(morning()) == 0  # Carmen is gone, Pedro vetoed
    prefs = NotificationSettings.for_user(alice)
    prefs.birthdays_deceased, prefs.birthdays_sent_on = True, None
    prefs.save()
    assert digest.send_birthdays(morning()) == 1
    assert push[0][1]["body"] == "Hoy Carmen habría cumplido 85 años"


def test_home_card(client, carmen, alice):
    born(carmen, 1941, "day", *(lambda d: (d.month, d.day))(timezone.localdate()))
    client.force_login(alice)

    content = client.get(reverse("home")).content.decode()

    assert 'id="birthdays"' in content and "cumple" in content


# --- Birthday videos -----------------------------------------------------------------------


@pytest.fixture
def grandma(db):
    from tests.videos.conftest import make_face

    rosa = born(Person.objects.create(display_name="Rosa"), 1940, "day", 12, 4)
    for year in (1950, 1960, 1970, 1980):
        make_face(rosa, year)
    return rosa


def test_the_birthday_video_is_made_the_night_before_and_first(grandma, settings, monkeypatch):
    from videos.models import VideoJob, VideoSettings
    from videos.services import auto, birthdays

    settings.VIDEO_AUTO_ENABLED = True
    settings.VIDEO_AUTO_WINDOW = "02:00-06:00"
    monkeypatch.setattr(auto, "free_ratio", lambda: 0.5)
    night = timezone.make_aware(datetime.datetime(2026, 12, 4, 3), timezone.get_current_timezone())

    job = auto.tick(night)

    assert job.options["birthday"] == {"year": 2026, "date": "2026-12-04", "gone": False}
    assert job.options["show_age"] and job.options["music_tags"] == ["Alegre", "Festivo"]
    assert job.title == "¡Feliz cumpleaños, Rosa!"
    assert birthdays.candidates(datetime.date(2026, 12, 4)) == []  # not twice a year
    VideoJob.objects.filter(pk=job.pk).update(status=VideoJob.Status.DONE)
    assert birthdays.video_for(grandma, datetime.date(2026, 12, 4)).pk == job.pk
    # Switched off in Administration: nothing next year.
    VideoSettings.objects.filter(pk=VideoSettings.load().pk).update(auto_birthday=False)
    assert birthdays.queue_next(night.replace(year=2027), VideoSettings.load()) is None


def test_no_birthday_video_with_fewer_than_three_years(settings):
    from tests.videos.conftest import make_face
    from videos.services import birthdays

    luis = born(Person.objects.create(display_name="Luis"), 1960, "day", 12, 4)
    for year in (1970, 1980):
        make_face(luis, year)

    assert birthdays.candidates(datetime.date(2026, 12, 4)) == []


def test_ages_in_the_captions(grandma):
    from videos.services.engine import Item
    from videos.services.styles import years

    face = Face.objects.filter(person=grandma).select_related("photo", "person").first()
    item = Item(kind="face", pk=face.pk, year=face.photo.date_value.year)

    assert years._caption(face, item, False, show_age=True) == "Tenía unos 10 años"
    assert years._caption(face, item, False) == "1950"


def test_the_quiz_asks_ages(db):
    from gamification.services import quiz

    assert "ages" in quiz.BUILDERS and quiz.KIND_LABELS["ages"] == "Edades"


def test_the_longest_age_caption_fits_in_one_line_at_1080():
    from videos.services import canvas, text

    for frame in (canvas.Canvas(1080, 1080), canvas.Canvas(1080, 1920), canvas.Canvas(1920, 1080)):
        overlay = text.caption("Tenía unos 30 años · Boda", frame)
        size = max(18, frame.short_side // 22)
        assert overlay.alpha.shape[1] < frame.width
        assert overlay.alpha.shape[0] < 2.2 * size  # a single line
