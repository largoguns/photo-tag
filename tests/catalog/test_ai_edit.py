"""Restoring and colorizing with Google's AI (docs/spec/ai-editing-gemini.md): what is
offered, the budget, «now» and the night batch, pauses and warnings, the versions it
makes, the trials and the pages. A fake provider stands in for Gemini: no real call."""

import datetime
from zoneinfo import ZoneInfo

import cv2
import numpy as np
import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import translation

from catalog.models import (
    AiBatch,
    AiProviderStatus,
    AiTrial,
    AiUsage,
    ColorizeJob,
    Person,
    Photo,
    PhotoVariant,
)
from catalog.services import ai_budget, ai_edit_jobs, colorize_jobs, variant_storage
from notifications.models import PushSubscription
from notifications.services import push
from scanner.services import ai_edit, colorize, images
from scanner.services.ai_edit import base, framing, prompts
from tests.scanner.test_restore import textured

pytestmark = pytest.mark.django_db
Status = ColorizeJob.Status
Schedule = ColorizeJob.Schedule
MADRID = ZoneInfo("Europe/Madrid")
NIGHT = datetime.datetime(2026, 12, 8, 1, 20, tzinfo=MADRID)
AFTERNOON = datetime.datetime(2026, 12, 8, 17, 0, tzinfo=MADRID)
KEY = "AIzaTEST-SECRET-KEY"


class Fake(base.Provider):
    """Answers with what it was sent (tinted when colorizing), or with queued errors."""

    name = "gemini"

    def __init__(self):
        self.api_key = KEY
        self.sent = []
        self.errors = []  # raised in order by edit()
        self.batches = {}
        self.state = base.SUCCEEDED
        self.extra_cost = 0.0  # added to the real cost of each answer
        self.shift = (0, 0)
        self.cancelled = []
        self.invent = False  # add fine detail of its own (what «Fiel» must leave out)

    def available(self):
        return True, ""

    def models(self):
        return {"normal": "fake-normal", "max": "fake-max"}

    def price(self, model, size, batch):
        each = 0.10 if model == "fake-normal" else 0.20
        return each / 2 if batch else each

    def cost(self, model, usage, batch):
        return usage.get("cost") if usage else None

    def answer(self, request, batch=False):
        # Step 2 of a conversation has no image of its own: it starts from the last answer.
        image = framing.decode(request.jpeg or answer_image(request.history[-1]))
        if "olorea" in request.prompt:
            lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
            lab[..., 1] = 160  # reddish
            lab[..., 2] = 150
            image = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
        if self.invent:
            noise = np.random.default_rng(4).normal(0, 30, image.shape[:2])
            image = np.clip(image + noise[..., None], 0, 255).astype(np.uint8)
        if request.model == "fake-max":  # a different answer from each model
            image = cv2.add(image, np.full_like(image, 4))
        if self.shift != (0, 0):
            matrix = np.float32([[1, 0, self.shift[0]], [0, 1, self.shift[1]]])
            image = cv2.warpAffine(
                image, matrix, image.shape[1::-1], borderMode=cv2.BORDER_REPLICATE
            )
        image = cv2.resize(image, None, fx=1.5, fy=1.5)  # its own resolution
        cost = self.price(request.model, request.image_size, batch) + self.extra_cost
        jpeg = framing.encode_jpeg(image)
        return base.Result(
            image=jpeg,
            usage={"input_tokens": 1000, "output_tokens": 1000, "cost": cost},
            images=1,
            turn=model_turn(jpeg),
        )

    def edit(self, request):
        self.sent.append(request)
        if self.errors:
            raise self.errors.pop(0)
        return self.answer(request)

    def submit_batch(self, requests):
        name = f"batches/{len(self.batches) + 1}"
        self.batches[name] = list(requests)
        self.sent.extend(requests)
        return name

    def poll_batch(self, batch_id):
        return self.state

    def fetch_batch(self, batch_id):
        return {request.key: self.answer(request, True) for request in self.batches[batch_id]}

    def cancel_batch(self, batch_id):
        self.cancelled.append(batch_id)

    def check(self):
        return ["fake-normal", "fake-max", "text-model"]


def model_turn(jpeg):
    """The model's turn as Gemini gives it: the image with its signature."""
    from google.genai import types

    part = types.Part(
        inline_data=types.Blob(data=jpeg, mime_type="image/jpeg"), thought_signature=b"firma"
    )
    return types.Content(role="model", parts=[part]).model_dump_json(exclude_none=True)


def answer_image(turn):
    from google.genai import types

    return types.Content.model_validate_json(turn).parts[0].inline_data.data


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def fake(settings):
    provider = Fake()
    ai_edit.use_provider(provider)
    settings.GEMINI_MONTHLY_BUDGET_USD = 5
    settings.GEMINI_BATCH_HOUR = 1
    settings.TIME_ZONE = "Europe/Madrid"
    ai_edit_jobs.refresh_status(force=True)
    yield provider
    ai_edit.use_provider(None)


@pytest.fixture
def no_engine():
    ai_edit.use_provider(None)
    ai_edit_jobs.refresh_status(force=True)


def textured_photo(photo, mode=Photo.ColorMode.GRAYSCALE):
    """The fixture photo with something to align on, monochrome by default."""
    image = textured((600, 800), seed=7)
    rng = np.random.default_rng(1)
    for _ in range(60):
        centre = (int(rng.integers(0, 800)), int(rng.integers(0, 600)))
        cv2.circle(
            image, centre, int(rng.integers(5, 25)), [int(v) for v in rng.integers(0, 255, 3)], -1
        )
    if mode != Photo.ColorMode.COLOR:
        image = cv2.cvtColor(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    images.save_photo(image, photo.file_name)
    images.make_thumbnails(photo.file_name)
    Photo.objects.filter(pk=photo.pk).update(color_mode=mode)
    photo.refresh_from_db()
    return photo


def read(variant):
    return cv2.imread(str(variant_storage.path(variant.image_key)), cv2.IMREAD_COLOR)


@pytest.fixture
def mono(photo):
    return textured_photo(photo)


@pytest.fixture
def sent(monkeypatch, settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    calls = []
    monkeypatch.setattr(push, "send", lambda sub, payload: calls.append((sub, payload)) or True)
    return calls


def subscribe(user):
    return PushSubscription.objects.create(
        user=user, endpoint=f"https://push.example.com/{user.username}", p256dh="k", auth="a"
    )


# --- Offered or not -----------------------------------------------------------------------------


def test_without_a_key_nothing_of_it_shows(no_engine, admin_user, client, mono):
    assert not ai_edit_jobs.offered()
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    assert "IA de Google" not in page
    assert "IA de Google" not in client.get(reverse("gallery")).content.decode()
    assert "IA de pago" not in client.get(reverse("admin_home")).content.decode()


def test_with_a_key_only_administrators_see_it(fake, admin_user, alice, client, mono):
    assert ai_edit_jobs.offered() and ai_edit_jobs.can_use(admin_user)
    assert not ai_edit_jobs.can_use(alice)
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    assert "IA de Google · de pago" in page and "IA en el NAS · de noche" not in page
    assert "Restaurar esta noche" in page and "0,05 $" in page
    assert "Restaurar y colorear a la vez" in page
    client.force_login(alice)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    assert "IA de Google" not in page
    with pytest.raises(PermissionDenied):
        ai_edit_jobs.mark(alice, mono, "restore")
    response = client.post(
        reverse("restore_box", args=[mono.pk]), {"mode": "gemini", "schedule": "night"}
    )
    assert response.status_code == 403


def test_the_key_never_reaches_web(fake, admin_user, client, mono, settings):
    settings.GEMINI_API_KEY = KEY
    client.force_login(admin_user)
    for url in (reverse("admin_ai"), reverse("photo_detail", args=[mono.pk])):
        assert KEY not in client.get(url).content.decode()
    row = AiProviderStatus.objects.get()
    assert KEY not in str(row.__dict__)


# --- The budget ---------------------------------------------------------------------------------


def test_a_request_that_would_pass_the_budget_is_not_reserved(fake, settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.25
    reserve = dict(model="fake-normal", operation="restore", size="2K", batched=False)
    first = ai_budget.reserve(estimate=0.10, **reserve)
    second = ai_budget.reserve(estimate=0.10, **reserve)
    assert first and second
    assert ai_budget.reserve(estimate=0.10, **reserve) is None
    ai_budget.release(second)
    assert ai_budget.reserve(estimate=0.10, **reserve) is not None


def test_the_real_cost_replaces_the_estimate(fake):
    usage = ai_budget.reserve(
        model="fake-normal", operation="restore", size="2K", batched=False, estimate=0.10
    )
    assert ai_budget.spent() == (0, 0.10)
    ai_budget.charge(usage, real=0.07)
    assert ai_budget.spent() == (0.07, 0)
    other = ai_budget.reserve(
        model="fake-normal", operation="restore", size="2K", batched=False, estimate=0.10
    )
    ai_budget.charge(other)  # no real cost: the estimate counts
    assert ai_budget.spent() == (0.17, 0)


def test_the_month_follows_the_time_zone(fake):
    december = datetime.datetime(2026, 12, 31, 23, 30, tzinfo=MADRID)  # 22:30 UTC
    january = datetime.datetime(2027, 1, 1, 0, 30, tzinfo=MADRID)  # 23:30 UTC of the 31st
    ai_budget.reserve(
        model="m", operation="restore", size="2K", batched=False, estimate=1.0, now=december
    )
    assert ai_budget.spent(december) == (0, 1.0)
    assert ai_budget.spent(january) == (0, 0)


# --- «Ahora» ------------------------------------------------------------------------------------


def test_restore_now_makes_the_restored_version_with_the_exact_size(fake, admin_user, mono):
    PhotoVariant.objects.create(
        photo=mono, kind="restored", engine="classic", image_key="restored/x.jpg"
    )

    job = ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()

    job.refresh_from_db()
    assert job.status == Status.DONE, job.error
    variant = PhotoVariant.objects.get(photo=mono, kind="restored")  # the classic one went
    assert variant.engine == "gemini"
    assert read(variant).shape == (600, 800, 3)
    options = variant.options
    assert options["model"] == "fake-normal" and options["batch"] is False
    assert options["cost"] == pytest.approx(0.10) and options["correlation"] > 0.9
    lab = cv2.cvtColor(read(variant), cv2.COLOR_BGR2LAB)
    assert np.abs(lab[..., 1:].astype(int) - 128).mean() < 3  # still black and white
    assert AiUsage.objects.get().status == "charged"


def test_colorize_now_keeps_the_answer_as_it_came_beside_the_other_styles(fake, admin_user, mono):
    PhotoVariant.objects.create(
        photo=mono, kind="colorized", engine="zhang2016", image_key="colorized/x.jpg"
    )
    fake.invent = True  # whatever Google draws stays
    ai_edit_jobs.mark(
        admin_user, mono, "colorize", {"hint": "el coche era rojo"}, schedule=Schedule.NOW
    )

    ai_edit_jobs.run_now()

    assert set(
        PhotoVariant.objects.filter(photo=mono, kind="colorized").values_list("engine", flat=True)
    ) == {
        "zhang2016",
        "gemini",
    }
    variant = PhotoVariant.objects.get(photo=mono, engine="gemini")
    original = cv2.imread(str(images.photo_path(mono.file_name)))
    out = cv2.cvtColor(read(variant), cv2.COLOR_BGR2LAB).astype(int)
    assert out[..., 1].mean() > 145  # the colour of the answer
    assert np.abs(high(read(variant)) - high(original)).mean() > 10  # and its detail
    assert variant.options["hint"] == "el coche era rojo"
    request = fake.sent[0]
    assert request.prompt.startswith("Colorea esta fotografía.") and request.history == []
    assert request.prompt.endswith("Datos de color: el coche era rojo")


def test_restore_and_colorize_at_once_is_the_chat_conversation(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", {"also_colorize": True}, schedule=Schedule.NOW)

    ai_edit_jobs.run_now()

    restore, colour = fake.sent
    assert restore.prompt == prompts.RESTORE_TEXT and restore.history == []
    # Step 2: the photo and the first instructions, the model's answer as it came
    # (signature included), then only the second instructions.
    assert colour.prompt == prompts.COLORIZE_STEP_TWO and colour.jpeg == b""
    assert colour.history[0] == {"role": "user", "jpeg": restore.jpeg, "text": restore.prompt}
    assert colour.history[1] == fake.answer(restore).turn
    assert colour.model == restore.model and colour.aspect_ratio == restore.aspect_ratio
    restored = PhotoVariant.objects.get(photo=mono, kind="restored")
    colored = PhotoVariant.objects.get(photo=mono, kind="colorized")
    assert restored.engine == colored.engine == "gemini"
    assert colored.options["source"] == "restored" and colored.options["conversation"] is True
    assert colored.options["restored_at"] == restored.created_at.isoformat()
    assert restored.options["prompt_version"] == colored.options["prompt_version"] == 3
    assert read(colored).shape == read(restored).shape
    assert AiUsage.objects.filter(status="charged").count() == 2


def test_colorizing_a_google_restoration_later_continues_its_conversation(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    restored = PhotoVariant.objects.get(photo=mono, kind="restored")
    assert variant_storage.read_chat(restored.image_key)["prompt"] == prompts.RESTORE_TEXT

    ai_edit_jobs.mark(admin_user, mono, "colorize", {"from_restored": True}, schedule=Schedule.NOW)
    ai_edit_jobs.run_now()

    assert fake.sent[-1].prompt == prompts.COLORIZE_STEP_TWO
    assert len(fake.sent[-1].history) == 2


def test_colorizing_another_restoration_sends_it_with_its_own_instructions(fake, admin_user, mono):
    image = cv2.imread(str(images.photo_path(mono.file_name)))
    key, size = variant_storage.store(framing.encode_jpeg(image), "restored")
    PhotoVariant.objects.create(
        photo=mono, kind="restored", engine="classic", image_key=key, size=size
    )
    ai_edit_jobs.mark(admin_user, mono, "colorize", {"from_restored": True}, schedule=Schedule.NOW)
    ai_edit_jobs.run_now()

    request = fake.sent[-1]
    assert request.history == [] and request.jpeg
    assert request.prompt.startswith("Colorea esta fotografía.")


def test_a_conversation_only_goes_on_with_the_same_model(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    ai_edit_jobs.mark(
        admin_user,
        mono,
        "colorize",
        {"from_restored": True, "quality": "max"},
        schedule=Schedule.NOW,
    )
    ai_edit_jobs.run_now()

    assert fake.sent[-1].model == "fake-max" and fake.sent[-1].history == []


def test_the_conversation_goes_with_the_version_files(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    key = PhotoVariant.objects.get(photo=mono, kind="restored").image_key
    assert variant_storage.chat_path(key).exists()

    images.delete_photo_files(key)

    assert not variant_storage.chat_path(key).exists()


def test_restore_and_colorize_reserves_both_requests_or_none(fake, admin_user, mono, settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.15  # restore (0.10) fits, both (0.20) do not
    ai_edit_jobs.refresh_status(force=True)
    with pytest.raises(colorize_jobs.ColorizeError):
        ai_edit_jobs.mark(
            admin_user, mono, "restore", {"also_colorize": True}, schedule=Schedule.NOW
        )
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.07  # at night: 0.05 fits, both (0.10) do not
    ai_edit_jobs.refresh_status(force=True)
    ai_edit_jobs.mark(admin_user, mono, "restore", {"also_colorize": True}, now=AFTERNOON)

    assert ai_edit_jobs.submit_night(NIGHT) == []  # not one without the other
    assert fake.sent == []
    assert not AiUsage.objects.filter(status="reserved").exists()


def test_at_night_the_colour_goes_in_a_second_batch_the_same_night(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", {"also_colorize": True}, now=AFTERNOON)

    first = ai_edit_jobs.submit_night(NIGHT)

    assert len(first) == 1 and first[0].jobs == 1  # only the restoration
    assert AiUsage.objects.filter(status="reserved").count() == 2  # but both are reserved
    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=1))
    assert PhotoVariant.objects.filter(photo=mono, kind="restored").exists()
    assert AiBatch.objects.count() == 2  # the colour went right after importing
    assert fake.sent[-1].prompt == prompts.COLORIZE_STEP_TWO  # the same conversation
    assert fake.sent[-1].history[1] == fake.answer(fake.sent[0], True).turn

    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=2))

    colored = PhotoVariant.objects.get(photo=mono, kind="colorized")
    assert colored.options["source"] == "restored" and colored.options["batch"] is True
    assert colored.options["conversation"] is True


def test_a_failed_restoration_drops_its_colour_request(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", {"also_colorize": True}, schedule=Schedule.NOW)
    fake.errors = [base.Refused("no")]

    ai_edit_jobs.run_now()

    child = ColorizeJob.objects.get(operation="colorize")
    assert child.status == Status.FAILED and "no se ha coloreado" in child.error
    assert len(fake.sent) == 1
    assert not AiUsage.objects.filter(status="reserved").exists()


def test_the_sheet_shows_the_price_of_both_requests(fake, admin_user, client, mono):
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    assert "Fiel" not in page and "Usar también los detalles de la IA" not in page
    both = ai_edit_jobs.price("normal", "restore_colorize", False)
    assert both == pytest.approx(0.20)  # restore + colorize
    assert ai_edit_jobs.money(both) in page


def high(image):
    light = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[..., 0].astype(np.float32)
    return light - cv2.GaussianBlur(light, (0, 0), 6)


def test_a_restoration_keeps_google_s_answer_as_it_came(fake, admin_user, mono):
    fake.invent = True
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()

    variant = PhotoVariant.objects.get(photo=mono, kind="restored")
    original = cv2.imread(str(images.photo_path(mono.file_name)))
    restored = read(variant)
    assert restored.shape == original.shape  # on the photo's frame and size
    assert np.abs(high(restored) - high(original)).mean() > 10  # the answer's own detail
    assert "mode_detail" not in variant.options and "patched_percent" not in variant.options


def test_google_restores_at_1k_by_default():
    from django.conf import settings as django_settings

    assert django_settings.GEMINI_RESTORE_SIZE == "1K"


def test_only_the_image_and_fixed_instructions_are_sent(fake, admin_user, mono):
    person = Person.objects.create(display_name="Pepita Secreta")
    mono.faces.update(person=person)
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()

    request = fake.sent[0]
    assert "Pepita" not in request.prompt
    assert request.key == f"job-{ColorizeJob.objects.get().pk}"  # no catalogue data in it
    assert b"Exif" not in request.jpeg


def test_now_is_refused_when_it_does_not_fit(fake, admin_user, mono, settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.05
    ai_edit_jobs.refresh_status(force=True)
    with pytest.raises(colorize_jobs.ColorizeError):
        ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    state = ai_edit_jobs.now_state("normal", "restore")
    assert not state["ok"] and "presupuesto" in state["reason"]


def test_a_transient_error_is_retried_up_to_three_times(fake, admin_user, mono):
    fake.errors = [base.Transient("503"), base.Transient("503")]
    job = ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    waits = []

    ai_edit_jobs.run_now(sleep=waits.append)

    job.refresh_from_db()
    assert job.status == Status.DONE and waits == [2, 4]
    assert list(AiUsage.objects.order_by("pk").values_list("status", flat=True)) == [
        "released",
        "released",
        "charged",
    ]


def test_three_transient_errors_fail_the_job(fake, admin_user, mono):
    fake.errors = [base.Transient("x")] * 3
    job = ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now(sleep=lambda s: None)
    job.refresh_from_db()
    assert job.status == Status.FAILED and len(fake.sent) == 3


def test_a_reframed_answer_fails_and_is_charged(fake, admin_user, mono):
    fake.shift = (300, 200)
    job = ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    job.refresh_from_db()
    assert job.status == Status.FAILED and job.error == "La IA cambió el encuadre."
    assert AiUsage.objects.get().status == "charged"


@pytest.mark.parametrize(
    ("error", "reason", "until"),
    [
        (base.QuotaExceeded("429"), "quota", True),
        (base.NoCredit("no credit"), "no_credit", True),
        (base.AuthError("bad key"), "auth", False),
    ],
)
def test_quota_credit_and_key_errors_pause_and_warn_once(
    fake, admin_user, mono, sent, error, reason, until
):
    subscribe(admin_user)
    fake.errors = [error]
    job = ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)

    ai_edit_jobs.run_now()

    job.refresh_from_db()
    assert job.status == Status.QUEUED  # back to the queue
    row = AiProviderStatus.objects.get()
    assert row.paused_reason == reason and (row.paused_until is not None) == until
    assert ai_edit_jobs.run_now() is None  # paused: nothing goes
    assert len(sent) == 1
    ai_edit_jobs._pause(row, error)  # the same situation again: no second warning
    assert len(sent) == 1
    assert AiUsage.objects.get().status == "released"


def test_a_new_key_lifts_the_pause_for_an_invalid_one(fake, admin_user, mono):
    fake.errors = [base.AuthError("bad key")]
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    assert ai_edit_jobs.paused()[0] == "auth"
    ai_edit_jobs.refresh_status(force=True)
    assert ai_edit_jobs.paused()[0] == "auth"  # same key
    fake.api_key = "another-key"
    ai_edit_jobs.refresh_status(force=True)
    assert ai_edit_jobs.paused()[0] == ""


def test_resume_lifts_the_pause(fake, admin_user, client):
    ai_edit_jobs._pause(ai_edit_jobs.status(), base.NoCredit("x"))
    client.force_login(admin_user)
    client.post(reverse("admin_ai_resume"))
    assert ai_edit_jobs.paused()[0] == ""


# --- The night batch ----------------------------------------------------------------------------


def more_photos(photo, count):
    photos = []
    for index in range(count):
        photos.append(
            Photo.objects.create(
                scan=photo.scan,
                file_name=photo.file_name,
                index=index + 1,
                width=photo.width,
                height=photo.height,
                color_mode=photo.color_mode,
            )
        )
    return photos


def test_night_jobs_wait_for_the_batch_hour(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", now=AFTERNOON)
    assert ai_edit_jobs.submit_night(AFTERNOON) == []
    assert ai_edit_jobs.run_now() is None  # not a «now» one
    batches = ai_edit_jobs.submit_night(NIGHT)
    assert len(batches) == 1 and batches[0].jobs == 1
    assert ai_edit_jobs.submit_night(NIGHT + datetime.timedelta(minutes=30)) == []  # once a night


def test_the_batch_takes_what_fits_and_the_rest_waits_with_one_warning(
    fake, admin_user, mono, sent, settings
):
    subscribe(admin_user)
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.12  # two at 0.05
    photos = [mono, *more_photos(mono, 3)]
    for index, photo in enumerate(photos):
        ai_edit_jobs.mark(
            admin_user, photo, "restore", now=AFTERNOON + datetime.timedelta(minutes=index)
        )

    batch = ai_edit_jobs.submit_night(NIGHT)[0]

    assert batch.jobs == 2 and batch.estimated == pytest.approx(0.10)
    assert ai_edit_jobs.queued_night().count() == 2
    assert len(sent) == 1 and "2 fotos esperan" in sent[0][1]["body"]


def test_a_finished_batch_makes_the_versions_and_counts_the_real_cost(fake, admin_user, mono):
    photos = [mono, *more_photos(mono, 1)]
    for photo in photos:
        ai_edit_jobs.mark(admin_user, photo, "restore", now=AFTERNOON)
    batch = ai_edit_jobs.submit_night(NIGHT)[0]
    assert (
        ColorizeJob.objects.filter(
            status=Status.RUNNING, provider_batch=batch.provider_batch
        ).count()
        == 2
    )
    ai_edit_jobs.recover_interrupted()  # a restart: the batch keeps going
    assert ColorizeJob.objects.filter(status=Status.RUNNING).count() == 2

    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=1))

    batch.refresh_from_db()
    assert batch.state == "succeeded" and batch.done == 2 and batch.real == pytest.approx(0.10)
    for photo in photos:
        variant = PhotoVariant.objects.get(photo=photo, kind="restored")
        assert variant.engine == "gemini" and variant.options["batch"] is True
    assert not ai_edit_jobs.paused()[0]


def test_a_batch_that_costs_more_than_twice_pauses_the_engine(fake, admin_user, mono, sent):
    subscribe(admin_user)
    fake.extra_cost = 0.20
    ai_edit_jobs.mark(admin_user, mono, "restore", now=AFTERNOON)
    ai_edit_jobs.submit_night(NIGHT)

    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=1))

    assert ai_edit_jobs.paused()[0] == "anomaly"
    assert len(sent) == 1


def test_a_batch_that_does_not_finish_in_time_is_cancelled_and_its_jobs_wait(
    fake, admin_user, mono, settings
):
    settings.GEMINI_BATCH_TIMEOUT_HOURS = 36
    fake.state = base.RUNNING
    job = ai_edit_jobs.mark(admin_user, mono, "restore", now=AFTERNOON)
    batch = ai_edit_jobs.submit_night(NIGHT)[0]
    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=2))
    job.refresh_from_db()
    assert job.status == Status.RUNNING

    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=37))

    job.refresh_from_db()
    batch.refresh_from_db()
    assert fake.cancelled == [batch.provider_batch] and batch.state == "cancelled"
    assert job.status == Status.QUEUED and job.provider_batch == ""
    assert AiUsage.objects.get().status == "released"


def test_a_refused_answer_fails_the_job(fake, admin_user, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", now=AFTERNOON)
    batch = ai_edit_jobs.submit_night(NIGHT)[0]
    key = fake.batches[batch.provider_batch][0].key
    fake.fetch_batch = lambda batch_id: {key: base.Result(error=base.Refused("IMAGE_SAFETY"))}

    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=1))

    job = ColorizeJob.objects.get()
    assert job.status == Status.FAILED and "IMAGE_SAFETY" in job.error


def test_a_cancelled_job_waiting_releases_nothing_and_is_not_sent(fake, admin_user, mono):
    job = ai_edit_jobs.mark(admin_user, mono, "restore", now=AFTERNOON)
    colorize_jobs.cancel(job, admin_user)
    assert ai_edit_jobs.submit_night(NIGHT) == []


def test_a_batch_marks_photos_for_the_night_only(fake, admin_user, client, mono):
    photos = [mono, *more_photos(mono, 2)]
    client.force_login(admin_user)
    sheet = client.get(
        reverse("admin_restore_batch_sheet"), {"ids": ",".join(str(p.pk) for p in photos)}
    ).content.decode()
    assert "IA de Google · de pago" in sheet and "3 fotos · unos 0,15 $" in sheet

    client.post(
        reverse("admin_restore_batch"),
        {"ids": ",".join(str(p.pk) for p in photos), "mode": "gemini", "quality": "max"},
    )

    jobs = ColorizeJob.objects.filter(engine="gemini")
    assert jobs.count() == 3 and set(jobs.values_list("schedule", flat=True)) == {"night"}
    assert {job.options["quality"] for job in jobs} == {"max"}


def test_a_batch_can_restore_and_colorize_the_black_and_white_ones_the_same_night(
    fake, admin_user, client, mono
):
    other, colour = more_photos(mono, 2)
    Photo.objects.filter(pk=colour.pk).update(color_mode=Photo.ColorMode.COLOR)
    colour.refresh_from_db()
    photos = [mono, other, colour]
    ids = ",".join(str(p.pk) for p in photos)
    client.force_login(admin_user)
    sheet = client.get(reverse("admin_restore_batch_sheet"), {"ids": ids}).content.decode()
    assert "Restaurar y colorear a la vez" in sheet
    assert "3 fotos · unos 0,15 $" in sheet and "3 fotos · unos 0,25 $" in sheet
    assert "Se colorean las 2 fotos en blanco y negro o sepia" in sheet

    client.post(
        reverse("admin_restore_batch"), {"ids": ids, "mode": "gemini", "also_colorize": "1"}
    )

    jobs = ColorizeJob.objects.filter(engine="gemini")
    assert jobs.filter(operation="restore").count() == 3
    assert jobs.filter(operation="colorize").count() == 2  # not the colour photo
    ColorizeJob.objects.update(marked_at=AFTERNOON)
    assert ai_edit_jobs.submit_night(NIGHT)[0].jobs == 3
    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=1))
    second = AiBatch.objects.order_by("pk").last()
    assert second.jobs == 2  # the colour, that same night, in the same conversations
    assert all(request.history for request in fake.batches[second.provider_batch])
    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=2))
    assert PhotoVariant.objects.filter(kind="colorized", engine="gemini").count() == 2


def test_a_batch_says_how_many_fit_this_month(fake, admin_user, mono, settings):
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.10
    ai_edit_jobs.refresh_status(force=True)
    estimate = ai_edit_jobs.batch_estimate(5, "restore")
    assert estimate["fit"] == 2 and estimate["total_text"] == "0,25 $"


# --- The morning summary --------------------------------------------------------------------------


def test_the_morning_summary_says_what_was_made_and_spent(fake, admin_user, mono, sent, settings):
    from catalog.services import restore_ai_jobs

    settings.NOTIFY_QUIET_HOURS = "22-9"
    subscribe(admin_user)
    ai_edit_jobs.mark(admin_user, mono, "restore", now=AFTERNOON)
    ai_edit_jobs.submit_night(NIGHT)
    ai_edit_jobs.poll_batches(NIGHT + datetime.timedelta(hours=1))
    ColorizeJob.objects.update(finished_at=NIGHT + datetime.timedelta(hours=1))  # that night

    restore_ai_jobs.send_morning_summary(datetime.datetime(2026, 12, 8, 10, 0, tzinfo=MADRID))

    payload = sent[-1][1]
    assert "1 foto con IA de Google" in payload["title"]
    assert "1 con IA de Google (0,05 $)" in payload["body"]


# --- Pages ----------------------------------------------------------------------------------------


def test_the_versions_say_they_were_made_with_google_ai(fake, admin_user, alice, client, mono):
    ai_edit_jobs.mark(admin_user, mono, "restore", {"also_colorize": True}, schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    client.force_login(alice)
    page = client.get(reverse("photo_detail", args=[mono.pk]) + "?v=restored").content.decode()
    assert "Hecha con IA de Google: puede no ser exacta." in page
    page = client.get(reverse("photo_detail", args=[mono.pk]) + "?v=color").content.decode()
    assert "Hecha con IA de Google: puede no ser exacta." in page
    gallery = client.get(reverse("gallery") + "?color=restored_gemini").content.decode()
    assert f"/photos/{mono.pk}/" in gallery


def test_a_waiting_photo_says_so_and_can_go_now(fake, admin_user, client, mono):
    job = ai_edit_jobs.mark(admin_user, mono, "colorize", now=AFTERNOON)
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    assert "Se hará esta noche con IA de Google." in page and "Hacer ahora" in page

    client.post(reverse("ai_edit_now", args=[job.pk]))

    job.refresh_from_db()
    assert job.schedule == Schedule.NOW


def test_the_colorize_sheet_offers_the_style_with_its_price(fake, admin_user, client, mono):
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[mono.pk])).content.decode()
    assert 'value="gemini"' in page and "Colorear esta noche" in page

    client.post(
        reverse("colorize_box", args=[mono.pk]),
        {"engine": "gemini", "schedule": "night", "hint": "ojos azules"},
    )

    job = ColorizeJob.objects.get(engine="gemini")
    assert job.operation == "colorize" and job.options["hint"] == "ojos azules"


def test_administration_shows_the_budget_and_the_status(fake, admin_user, alice, client):
    ai_budget.charge(
        ai_budget.reserve(
            model="fake-normal", operation="restore", size="2K", batched=False, estimate=1.25
        )
    )
    client.force_login(admin_user)
    page = client.get(reverse("admin_ai")).content.decode()
    assert "Presupuesto del mes" in page and "1,25 $" in page and "3,75 $" in page
    assert "Comprobar conexión" in page
    home = client.get(reverse("admin_home")).content.decode()
    assert "IA de pago" in home and "1,25 $ de 5,00 $ este mes" in home
    client.force_login(alice)
    assert client.get(reverse("admin_ai")).status_code == 403


def test_checking_the_connection_is_done_by_the_worker(fake, admin_user, client):
    client.force_login(admin_user)
    client.post(reverse("admin_ai_check"))
    row = ai_edit_jobs.refresh_status()
    assert row.check_ok and "fake-normal" not in row.check_message


# --- Trials ---------------------------------------------------------------------------------------


def test_trials_take_at_most_ten_photos_and_respect_the_budget(fake, mono, settings):
    with pytest.raises(colorize_jobs.ColorizeError):
        ai_edit_jobs.run_trial(list(range(11)))
    settings.GEMINI_MONTHLY_BUDGET_USD = 0.15
    trials = ai_edit_jobs.run_trial([mono.pk])
    assert [bool(t.image_key) for t in trials] == [True, False]  # the second does not fit
    assert "Presupuesto" in trials[1].error


def test_a_restoration_saved_from_a_trial_colorizes_as_step_two(fake, admin_user, client, mono):
    trial = ai_edit_jobs.run_trial([mono.pk], models=["fake-normal"])[0]
    assert variant_storage.read_chat(trial.image_key)["model"] == "fake-normal"
    ai_edit_jobs.save_trial(admin_user, trial)

    ai_edit_jobs.mark(admin_user, mono, "colorize", {"from_restored": True}, schedule=Schedule.NOW)
    ai_edit_jobs.run_now()

    assert fake.sent[-1].prompt == prompts.COLORIZE_STEP_TWO
    assert fake.sent[-1].history[1] == fake.answer(fake.sent[0]).turn


def test_a_trial_can_be_kept_as_the_version(fake, admin_user, client, mono):
    trial = ai_edit_jobs.run_trial([mono.pk], models=["fake-normal"])[0]
    client.force_login(admin_user)
    page = client.get(reverse("admin_ai")).content.decode()
    assert "Guardar como versión" in page

    client.post(reverse("admin_ai_trial_save", args=[trial.pk]))

    variant = PhotoVariant.objects.get(photo=mono, kind="restored")
    assert variant.engine == "gemini" and variant.image_key == trial.image_key
    trial.refresh_from_db()
    assert trial.saved_variant == variant


def test_old_trials_go_but_not_a_kept_one(fake, admin_user, mono):
    kept, other = ai_edit_jobs.run_trial([mono.pk])
    ai_edit_jobs.save_trial(admin_user, kept)
    later = datetime.datetime.now(tz=MADRID) + datetime.timedelta(days=8)
    assert ai_edit_jobs.purge_trials(later) >= 2
    assert not AiTrial.objects.exists()
    from catalog.models import FileCleanup

    cleaned = set(FileCleanup.objects.values_list("name", flat=True))
    assert kept.image_key not in cleaned and other.image_key in cleaned


def test_catalogue_work_never_starts_from_a_version(fake, admin_user, mono):
    """Faces and embeddings come from the original (photo.file_name), never a variant."""
    ai_edit_jobs.mark(admin_user, mono, "restore", schedule=Schedule.NOW)
    ai_edit_jobs.run_now()
    variant = PhotoVariant.objects.get(photo=mono)
    mono.refresh_from_db()
    assert variant.image_key != mono.file_name
    assert colorize.engine_label("gemini") == "IA de Google"
