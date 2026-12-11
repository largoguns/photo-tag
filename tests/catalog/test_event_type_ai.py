"""Suggestions of the text AI for an event type (docs/spec/events.md, «Sugerencias de la
IA»): English name, music tags among those that exist and protagonists, from the name;
asked from the form, answered by the worker, nothing saved but a new type's English."""

import json
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import AuditLog, Role
from catalog.models import EventType, Person, Photo, PhotoEvent, Scan, TextAiRequest
from catalog.services import catalog_review, event_type_ai, text_ai
from scanner.services import text_ai as engines
from scanner.services.ai_edit import base
from tests.catalog.test_anecdote_question import TextFake
from tests.conftest import make_user
from videos.models import EventTypeMusicTag, MusicTag

pytestmark = pytest.mark.django_db

TAGS = ["Emotivo", "Acusticas", "Festivo", "Alegre"]
Status = TextAiRequest.Status


def answer(name_en="Wedding anniversary", tags=("Emotivo", "Acusticas"), subjects=2):
    return json.dumps({"name_en": name_en, "music_tags": list(tags), "subjects": subjects})


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def tags(db):
    MusicTag.objects.all().delete()
    for order, name in enumerate(TAGS):
        MusicTag.objects.create(name=name, order=order)
    MusicTag.objects.create(name="Retirada", active=False)


@pytest.fixture
def engine(settings):
    settings.TEXT_AI_DAILY_MAX = 50
    provider = TextFake(name="openai", paid=False)
    engines.use_engine(provider)
    text_ai.refresh_status()
    yield provider
    engines.use_engine(None)


@pytest.fixture
def admin(db):
    return make_user("admin-ai", Role.ADMIN)


@pytest.fixture
def admin_client(client, admin):
    client.force_login(admin)
    return client


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_a_valid_json_gives_the_three_suggestions():
    result = event_type_ai.parse(answer(), "Aniversario de boda", TAGS)
    assert result == {
        "name_en": "Wedding anniversary",
        "music_tags": ["Emotivo", "Acusticas"],
        "subjects": 2,
    }


def test_a_json_inside_a_code_block_is_read():
    text = f"```json\n{answer()}\n```"
    assert event_type_ai.parse(text, "Aniversario de boda", TAGS)["subjects"] == 2


def test_tags_are_matched_without_case_or_accents_and_unknown_ones_dropped():
    text = answer(tags=["emotivo", "Acústicas", "Rock duro"])
    assert event_type_ai.parse(text, "Boda", TAGS)["music_tags"] == ["Emotivo", "Acusticas"]


def test_at_most_three_tags_without_repeats():
    text = answer(tags=["Alegre", "alegre", "Festivo", "Emotivo", "Acusticas"])
    assert event_type_ai.parse(text, "Feria", TAGS)["music_tags"] == [
        "Alegre",
        "Festivo",
        "Emotivo",
    ]


def test_no_valid_tag_leaves_the_music_empty():
    assert event_type_ai.parse(answer(tags=["Jazz"]), "Feria", TAGS)["music_tags"] == []


def test_inactive_tags_are_not_offered():
    assert event_type_ai.available_tags() == TAGS


@pytest.mark.parametrize("subjects", [3, "dos", "2", True, None])
def test_wrong_subjects_are_invalid(subjects):
    with pytest.raises(event_type_ai.Invalid):
        event_type_ai.parse(answer(subjects=subjects), "Boda", TAGS)


@pytest.mark.parametrize("name_en", ["", "x" * 101, "Two\nlines", "«Wedding»", '"Fair"', 5])
def test_wrong_english_names_are_invalid(name_en):
    with pytest.raises(event_type_ai.Invalid):
        event_type_ai.parse(answer(name_en=name_en), "Boda", TAGS)


def test_the_same_name_is_rejected_only_with_spanish_letters():
    with pytest.raises(event_type_ai.Invalid):
        event_type_ai.parse(answer(name_en="Comunión"), "Comunión", TAGS)
    assert event_type_ai.parse(answer(name_en="Halloween"), "Halloween", TAGS)


def test_wrong_subjects_are_asked_again_and_then_fail(engine):
    engine.answers = [answer(subjects=3), answer(subjects="dos")]
    with pytest.raises(event_type_ai.Invalid):
        event_type_ai.suggest(engine, "Boda", TAGS)
    assert len(engine.prompts) == 2
    assert engine.prompts[1].endswith(event_type_ai.CORRECTION)


def test_an_answer_that_is_not_json_is_asked_again_once(engine):
    engine.answers = ["Wedding, claro", answer(name_en="Wedding")]
    assert event_type_ai.suggest(engine, "Boda", TAGS)["name_en"] == "Wedding"
    assert len(engine.prompts) == 2


def test_the_couple_examples_are_in_the_instructions(engine):
    engine.answers = [answer()]
    event_type_ai.suggest(engine, "Viaje de novios", TAGS)
    assert "viaje de novios" in engine.systems[0]
    assert "aniversario de boda" in engine.systems[0]


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------


def test_only_the_masked_name_and_the_tags_are_sent(engine):
    Person.objects.create(display_name="Yolanda Ruiz")
    engine.answers = [answer(name_en="Birthday", subjects=1)]
    event_type_ai.suggest(engine, "Cumpleaños de Yolanda", TAGS)
    assert engine.prompts[0] == (
        "Tipo de evento: Cumpleaños de ███\n"
        "Etiquetas disponibles: Emotivo, Acusticas, Festivo, Alegre"
    )


# ---------------------------------------------------------------------------
# The form
# ---------------------------------------------------------------------------


def test_the_button_only_with_the_engine_available(admin_client, boda):
    url = reverse("admin_event_type_edit", args=[boda.pk])
    assert "data-ai-suggest" not in admin_client.get(url).content.decode()
    engines.use_engine(TextFake(name="openai", paid=False))
    try:
        text_ai.refresh_status()
        html = admin_client.get(url).content.decode()
        assert "data-ai-suggest" in html and "Sugerir con IA" in html
        text_ai.pause(text_ai.status_row(), base.QuotaExceeded("quota"))
        assert "data-ai-suggest" not in admin_client.get(url).content.decode()
    finally:
        engines.use_engine(None)


def test_the_button_is_disabled_without_a_name(admin_client, engine):
    html = admin_client.get(reverse("admin_event_types")).content.decode()
    button = html[html.index("data-ai-suggest") : html.index("Sugerir con IA")]
    assert " disabled" in button


def suggest(client, name="Aniversario de boda", event_type=""):
    return client.post(
        reverse("admin_event_type_suggest"), {"name": name, "event_type": event_type}
    )


def status(client, entry, event_type="", **fields):
    url = reverse("admin_event_type_suggest_status", args=[entry.pk])
    return client.get(url, {"event_type": event_type, **fields}).content.decode()


def test_suggest_leaves_a_request_with_the_written_name(admin_client, engine, admin):
    response = suggest(admin_client, "  Aniversario   de boda ")
    entry = TextAiRequest.objects.get()
    assert entry.payload == {"name": "Aniversario de boda", "tags": TAGS}
    assert entry.requested_by == admin and entry.status == Status.PENDING
    assert "Pidiendo sugerencias" in response.content.decode()
    assert "every 2s" in response.content.decode()


def test_the_worker_answers_and_the_form_shows_the_rows(admin_client, engine):
    suggest(admin_client)
    engine.answers = [answer()]
    assert event_type_ai.run_pending() == 1
    entry = TextAiRequest.objects.get()
    assert entry.status == Status.DONE and entry.finished_at
    html = status(admin_client, entry, name_en="", music_tags="", subjects="0")
    assert "Sugerencias de la IA" in html
    assert 'data-ai-use="name_en" data-ai-value="Wedding anniversary"' in html
    assert 'data-ai-use="music_tags" data-ai-value="Emotivo, Acusticas"' in html
    assert 'data-ai-use="subjects" data-ai-value="2"' in html
    assert "Dos personas" in html
    assert "Usar todas" in html and "Descartar" in html
    assert "(ahora: Ninguna" in html  # what the field holds now
    assert not EventType.objects.filter(name_en="Wedding anniversary").exists()  # not saved


def test_same_as_now_without_a_button(admin_client, engine):
    suggest(admin_client)
    engine.answers = [answer()]
    event_type_ai.run_pending()
    entry = TextAiRequest.objects.get()
    html = status(
        admin_client, entry, name_en="Wedding anniversary", music_tags="emotivo,Acústicas"
    )
    assert 'data-ai-use="name_en"' not in html
    assert 'data-ai-use="music_tags"' not in html
    assert 'data-ai-use="subjects"' in html
    assert html.count("Igual que ahora") == 3  # the third one hidden, shown after «Usar»
    assert html.count("hidden>✓") == 1


def make_events(event_type, count):
    for index in range(count):
        scan = Scan.objects.create(reviewed=True, sha256=f"{index:064d}", file_name="s.jpg")
        photo = Photo.objects.create(
            scan=scan, file_name=f"p{index}.jpg", index=0, width=10, height=10
        )
        PhotoEvent.objects.create(
            photo=photo, event_type=event_type, description=f"E{index}", description_key=f"e{index}"
        )


def test_the_protagonists_warning_only_with_events_and_a_change(admin_client, engine, boda):
    make_events(boda, 2)
    suggest(admin_client, "Boda", event_type=boda.pk)
    engine.answers = [answer(name_en="Wedding", subjects=2)]
    event_type_ai.run_pending()
    entry = TextAiRequest.objects.get()
    changed = status(admin_client, entry, event_type=boda.pk, subjects="0")
    assert "Este tipo ya tiene 2 eventos" in changed
    same = status(admin_client, entry, event_type=boda.pk, subjects="2")
    assert "Este tipo ya tiene" not in same
    new_type = status(admin_client, entry, subjects="0")
    assert "Este tipo ya tiene" not in new_type


def test_at_most_ten_requests_an_hour(admin_client, engine):
    for _ in range(10):
        suggest(admin_client)
    html = suggest(admin_client).content.decode()
    assert "Has pedido muchas sugerencias" in html
    assert TextAiRequest.objects.count() == 10
    TextAiRequest.objects.update(created_at=timezone.now() - timedelta(hours=2))
    suggest(admin_client)
    assert TextAiRequest.objects.count() == 11


def test_unavailable_engine_says_so(admin_client):
    html = suggest(admin_client).content.decode()
    assert "La IA de texto no está disponible ahora" in html
    assert not TextAiRequest.objects.exists()


def test_a_failure_or_the_time_up_says_try_again(admin_client, engine):
    suggest(admin_client)
    engine.answers = ["nada", "nada"]
    event_type_ai.run_pending()
    entry = TextAiRequest.objects.get()
    assert entry.status == Status.FAILED
    assert "No se han podido obtener sugerencias" in status(admin_client, entry)
    suggest(admin_client)
    late = TextAiRequest.objects.latest("pk")
    TextAiRequest.objects.filter(pk=late.pk).update(
        created_at=timezone.now() - timedelta(seconds=61)
    )
    assert "No se han podido obtener sugerencias" in status(admin_client, late)


def test_the_daily_maximum_is_said(admin_client, engine, settings):
    suggest(admin_client)
    settings.TEXT_AI_DAILY_MAX = 0
    event_type_ai.run_pending()
    entry = TextAiRequest.objects.get()
    assert entry.error == event_type_ai.LIMIT
    assert "máximo de peticiones de IA de hoy" in status(admin_client, entry)


def test_only_administrators(client, engine):
    client.force_login(make_user("colab"))
    assert suggest(client).status_code == 403
    entry = TextAiRequest.objects.create(kind=TextAiRequest.Kind.EVENT_TYPE)
    url = reverse("admin_event_type_suggest_status", args=[entry.pk])
    assert client.get(url).status_code == 403


def test_another_admins_request_is_not_shown(admin_client, engine):
    entry = TextAiRequest.objects.create(
        kind=TextAiRequest.Kind.EVENT_TYPE, requested_by=make_user("otro", Role.ADMIN)
    )
    url = reverse("admin_event_type_suggest_status", args=[entry.pk])
    assert admin_client.get(url).status_code == 404


# ---------------------------------------------------------------------------
# The worker
# ---------------------------------------------------------------------------


def test_each_request_counts_in_the_daily_maximum(admin_client, engine):
    suggest(admin_client)
    suggest(admin_client)
    engine.answers = [answer(), answer()]
    assert event_type_ai.run_pending() == 2
    assert text_ai.requests_today() == 2


def test_nothing_while_paused(admin_client, engine):
    suggest(admin_client)
    text_ai.pause(text_ai.status_row(), base.QuotaExceeded("quota"))
    assert event_type_ai.run_pending() == 0
    assert engine.prompts == []
    assert TextAiRequest.objects.get().status == Status.PENDING


def test_at_most_five_per_round(admin_client, engine):
    for _ in range(7):
        suggest(admin_client)
    engine.answers = [answer()] * 7
    assert event_type_ai.run_pending() == 5
    assert TextAiRequest.objects.filter(status=Status.PENDING).count() == 2


def test_old_requests_are_deleted_at_night():
    old = TextAiRequest.objects.create(
        kind=TextAiRequest.Kind.EVENT_TYPE, created_at=timezone.now() - timedelta(hours=25)
    )
    recent = TextAiRequest.objects.create(kind=TextAiRequest.Kind.EVENT_TYPE)
    assert event_type_ai.cleanup() == 1
    assert list(TextAiRequest.objects.values_list("pk", flat=True)) == [recent.pk]
    assert not TextAiRequest.objects.filter(pk=old.pk).exists()


# ---------------------------------------------------------------------------
# New types
# ---------------------------------------------------------------------------


def test_a_type_accepted_without_english_gets_it(engine, admin):
    event_type = EventType.objects.create(name="Romería", is_provisional=True, active=False)
    catalog_review.accept(admin, event_type, "")
    engine.answers = [answer(name_en="Pilgrimage", tags=["Festivo"], subjects=0)]
    event_type_ai.run_pending()
    event_type.refresh_from_db()
    assert event_type.name_en == "Pilgrimage"
    assert event_type.subjects == 0 and not event_type.music_links.exists()  # only English
    assert AuditLog.objects.filter(action="event_type.name_en_ai").exists()


def test_a_type_with_english_is_not_touched(engine, admin):
    event_type = EventType.objects.create(
        name="Verbena", name_en="Street party", is_provisional=True, active=False
    )
    catalog_review.accept(admin, event_type, "")
    assert not TextAiRequest.objects.exists()
    event_type.name_en = ""
    assert event_type_ai.queue_name_en(event_type)
    EventType.objects.filter(pk=event_type.pk).update(name_en="Fair night")
    assert event_type_ai.run_pending() == 1
    assert engine.prompts == []
    event_type.refresh_from_db()
    assert event_type.name_en == "Fair night"


def test_a_type_created_by_hand_without_english_gets_it(admin_client, engine):
    admin_client.post(
        reverse("admin_event_types"),
        {"name": "Matanza", "name_en": "", "subjects": 0, "order": 5, "active": "on"},
    )
    entry = TextAiRequest.objects.get()
    assert entry.kind == TextAiRequest.Kind.EVENT_TYPE_NAME_EN


# ---------------------------------------------------------------------------
# event_types_ai
# ---------------------------------------------------------------------------


def run(*args):
    out = StringIO()
    call_command("event_types_ai", *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def without_english(db):
    EventType.objects.update(active=False)
    first = EventType.objects.create(name="Matanza", order=1)
    second = EventType.objects.create(name="Feria", name_en="Fair", order=2)
    return first, second


def test_english_dry_run_changes_nothing(engine, without_english):
    engine.answers = [answer(name_en="Pig slaughter", subjects=0)]
    out = run("--english", "--dry-run")
    assert "Matanza → Pig slaughter" in out
    assert EventType.objects.get(name="Matanza").name_en == ""
    assert len(engine.prompts) == 1  # only the one without English


def test_english_fills_only_the_empty_ones(engine, without_english):
    engine.answers = [answer(name_en="Pig slaughter", subjects=0)]
    run("--english")
    assert EventType.objects.get(name="Matanza").name_en == "Pig slaughter"
    assert EventType.objects.get(name="Feria").name_en == "Fair"


def test_report_changes_nothing(engine, without_english):
    feria = without_english[1]
    EventTypeMusicTag.objects.create(
        event_type=feria, tag=MusicTag.objects.get(name="Festivo"), position=0
    )
    engine.answers = [
        answer(name_en="Pig slaughter", tags=["Alegre"], subjects=0),
        answer(name_en="Fair", tags=["Festivo"], subjects=0),
    ]
    out = run("--report")
    assert "* English: — → Pig slaughter" in out
    assert "  English: Fair → Fair" in out
    assert "  Music: Festivo → Festivo" in out
    assert EventType.objects.get(name="Matanza").name_en == ""


def test_the_command_stops_at_the_daily_maximum(engine, without_english, settings):
    settings.TEXT_AI_DAILY_MAX = 0
    out = run("--report")
    assert "2 event types left" in out
    assert engine.prompts == []
