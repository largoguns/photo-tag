"""Restoring with AI (docs/spec/restore-ai.md): steps offered, the night queue and «now»,
heavy jobs, one restored version per photo, permissions, the morning summary and the
pages. The pipeline runs with stand-ins for the models."""

import datetime
from zoneinfo import ZoneInfo

import cv2
import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import (
    ColorizeJob,
    Face,
    Photo,
    PhotoVariant,
    RestoreNight,
    RestoreStepBenchmark,
)
from catalog.services import colorize_jobs, restore_ai_jobs, restore_ai_steps, variant_storage
from notifications.models import PushSubscription
from notifications.services import push
from scanner.services import restore_ai
from tests.scanner.test_restore_ai import stand_ins

pytestmark = pytest.mark.django_db
Status = ColorizeJob.Status
Schedule = ColorizeJob.Schedule
MADRID = ZoneInfo("Europe/Madrid")
NIGHT = datetime.datetime(2026, 12, 8, 2, 0, tzinfo=MADRID)
LATER_NIGHT = datetime.datetime(2026, 12, 8, 3, 0, tzinfo=MADRID)
AFTERNOON = datetime.datetime(2026, 12, 8, 17, 0, tzinfo=MADRID)
MORNING = datetime.datetime(2026, 12, 8, 10, 0, tzinfo=MADRID)


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def ai_ready(settings, tmp_path):
    """Every model in the folder and measured within the limits."""
    settings.REMOTE_MODELS_DIR = tmp_path / "models"
    settings.REMOTE_MODELS_DIR.mkdir()
    settings.RESTORE_AI_ENABLED = True
    settings.RESTORE_AI_HOURS = "1-7"
    settings.RESTORE_AI_NIGHTLY_MAX = 60
    settings.RESTORE_AI_FACE_ENGINE = "codeformer"
    for step in restore_ai.STEPS:
        model = restore_ai.model_for(step)
        model.path.write_bytes(step.encode())
        RestoreStepBenchmark.objects.create(
            step=step, model_version=model.version(), seconds=60, memory_mb=1500
        )
    return settings


@pytest.fixture(autouse=True)
def fake_models(monkeypatch):
    real = restore_ai.restore_ai

    def with_stand_ins(image, options, faces=(), color_photo=True, runners=None, check=None):
        return real(image, options, faces, color_photo, runners=stand_ins(), check=check)

    monkeypatch.setattr(restore_ai, "restore_ai", with_stand_ins)


@pytest.fixture
def vapid(settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    settings.NOTIFY_QUIET_HOURS = "22-9"


@pytest.fixture
def sent(monkeypatch, vapid):
    calls = []
    monkeypatch.setattr(push, "send", lambda sub, payload: calls.append((sub, payload)) or True)
    return calls


def subscribe(user):
    return PushSubscription.objects.create(
        user=user, endpoint=f"https://push.example.com/{user.username}", p256dh="k", auth="a"
    )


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
            )
        )
    return photos


# --- Steps offered --------------------------------------------------------------------------


def test_every_measured_step_within_the_limits_is_offered(ai_ready, admin_user, alice):
    assert restore_ai_steps.offered() == ["damage", "detail", "faces"]
    assert restore_ai_steps.can_use(admin_user)
    assert not restore_ai_steps.can_use(alice)


def test_a_step_without_model_or_over_the_limits_is_not_offered(ai_ready):
    restore_ai.ESRGAN.path.unlink()
    RestoreStepBenchmark.objects.filter(step="faces").update(memory_mb=99_999)

    assert restore_ai_steps.offered() == ["damage"]
    assert restore_ai_steps.status("detail")["warning"] == "Falta el modelo."


def test_without_any_step_there_is_no_ai_mode(ai_ready, admin_user):
    RestoreStepBenchmark.objects.all().delete()  # not measured yet
    assert restore_ai_steps.offered() == [] and not restore_ai_steps.can_use(admin_user)
    assert restore_ai_steps.pending() == ["damage", "detail", "faces"]


def test_the_sheet_says_which_steps_are_not_offered_yet_and_why(
    ai_ready, admin_user, client, photo
):
    RestoreStepBenchmark.objects.filter(step__in=["detail", "faces"]).delete()  # measuring

    assert restore_ai_steps.unavailable() == [
        {"step": "detail", "label": "Detalle y grano", "reason": "se mide esta noche"},
        {"step": "faces", "label": "Mejorar caras", "reason": "se mide esta noche"},
    ]
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert "Aún no disponible:" in page
    assert "Detalle y grano (se mide esta noche) · Mejorar caras (se mide esta noche)" in page

    restore_ai.ESRGAN.path.unlink()
    RestoreStepBenchmark.objects.create(
        step="faces", model_version=restore_ai.CODEFORMER.version(), seconds=99_999
    )
    reasons = {row["step"]: row["reason"] for row in restore_ai_steps.unavailable()}
    assert reasons == {"detail": "falta el modelo", "faces": "no cabe en el NAS"}


def test_with_every_step_offered_the_sheet_has_no_notice(ai_ready, admin_user, client, photo):
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert restore_ai_steps.unavailable() == [] and "Aún no disponible:" not in page


def test_the_ai_mode_can_be_turned_off(ai_ready, admin_user):
    ai_ready.RESTORE_AI_ENABLED = False
    assert not restore_ai_steps.can_use(admin_user)


def test_estimates_use_the_measurements(ai_ready):
    # 2 damaged areas × 60 s + 60 s of detail + 2 faces × 60 s
    assert restore_ai_steps.photo_seconds() == 300
    assert restore_ai_steps.estimate() == "unos 5 min"
    # 6 h of window / 5 min = 72 a night, but at most 60
    assert restore_ai_steps.per_night() == 60
    assert restore_ai_steps.nights(150) == 3
    assert restore_ai_steps.nights_text(150) == "unas 3 noches"


# --- The night queue and «now» -------------------------------------------------------------


def test_night_jobs_only_run_inside_the_hours(ai_ready, admin_user, photo):
    job = restore_ai_jobs.mark(admin_user, photo)

    assert job.schedule == Schedule.NIGHT and job.engine == "ai" and job.marked_at
    assert restore_ai_jobs.claim_next(AFTERNOON) is None
    assert restore_ai_jobs.claim_next(NIGHT) == job


def test_night_jobs_go_in_the_order_they_were_marked_up_to_the_nightly_max(
    ai_ready, admin_user, photo
):
    ai_ready.RESTORE_AI_NIGHTLY_MAX = 2
    photos = [photo, *more_photos(photo, 2)]
    jobs = [restore_ai_jobs.mark(admin_user, p) for p in photos]
    ColorizeJob.objects.filter(pk=jobs[0].pk).update(marked_at=jobs[2].marked_at)
    ColorizeJob.objects.filter(pk=jobs[2].pk).update(marked_at=jobs[0].marked_at)

    first = restore_ai_jobs.claim_next(NIGHT)
    ColorizeJob.objects.filter(pk=first.pk).update(status=Status.DONE)
    second = restore_ai_jobs.claim_next(LATER_NIGHT)
    ColorizeJob.objects.filter(pk=second.pk).update(status=Status.DONE)

    assert [first, second] == [jobs[2], jobs[1]]
    assert restore_ai_jobs.claim_next(LATER_NIGHT) is None  # the limit of the night
    assert restore_ai_jobs.claim_next(NIGHT + datetime.timedelta(days=1)) == jobs[0]


def test_a_running_job_ends_after_the_window_but_no_other_starts(ai_ready, admin_user, photo):
    first, second = (restore_ai_jobs.mark(admin_user, p) for p in [photo, *more_photos(photo, 1)])
    assert restore_ai_jobs.claim_next(NIGHT) == first

    seven = datetime.datetime(2026, 12, 8, 7, 5, tzinfo=MADRID)
    assert restore_ai_jobs.claim_next(seven) is None  # one running: never two
    ColorizeJob.objects.filter(pk=first.pk).update(status=Status.DONE)
    assert restore_ai_jobs.claim_next(seven) is None  # the window is over
    second.refresh_from_db()
    assert second.status == Status.QUEUED


def test_now_runs_at_any_time_and_before_any_night_job(ai_ready, admin_user, photo):
    night_photo, now_photo = more_photos(photo, 2)
    restore_ai_jobs.mark(admin_user, night_photo)
    now = restore_ai_jobs.mark(admin_user, now_photo, schedule=Schedule.NOW)

    assert restore_ai_jobs.claim_next(AFTERNOON) == now
    ColorizeJob.objects.filter(pk=now.pk).update(status=Status.DONE)
    restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)
    assert restore_ai_jobs.claim_next(NIGHT).photo == photo


def test_now_on_a_marked_photo_does_not_duplicate_it(ai_ready, admin_user, photo):
    marked = restore_ai_jobs.mark(admin_user, photo)

    again = restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)
    assert again == marked and again.schedule == Schedule.NOW
    assert ColorizeJob.objects.filter(photo=photo, engine="ai").count() == 1

    other = restore_ai_jobs.mark(admin_user, more_photos(photo, 1)[0])
    restore_ai_jobs.restore_now(admin_user, other)
    other.refresh_from_db()
    assert other.schedule == Schedule.NOW


def test_previews_go_first(ai_ready, admin_user, photo):
    restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)
    preview = colorize_jobs.enqueue_preview(admin_user, photo, {}, colorize_jobs.AI_ENGINE)
    assert restore_ai_jobs.claim_next(AFTERNOON) == preview


def test_an_ai_job_never_runs_beside_a_video_and_videos_wait_for_it(
    ai_ready, admin_user, alice, photo
):
    from tests.videos.conftest import make_job
    from videos.models import VideoJob
    from videos.services import queue as video_queue

    job = restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)
    video = make_job(alice)
    VideoJob.objects.filter(pk=video.pk).update(status=VideoJob.Status.RUNNING)
    assert restore_ai_jobs.claim_next(AFTERNOON) is None

    VideoJob.objects.filter(pk=video.pk).update(status=VideoJob.Status.DONE)
    assert restore_ai_jobs.claim_next(AFTERNOON) == job
    make_job(alice)
    assert video_queue.claim_next() is None


def test_classic_previews_never_wait_for_an_ai_job(ai_ready, admin_user, alice, photo):
    running = restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)
    ColorizeJob.objects.filter(pk=running.pk).update(status=Status.RUNNING)

    preview = colorize_jobs.enqueue_preview(alice, photo, {})
    assert colorize_jobs.claim_next(colorize_jobs.RESTORING) == preview


# --- Running and the variant --------------------------------------------------------------


def run(job, now=AFTERNOON):
    assert restore_ai_jobs.claim_next(now) == job
    colorize_jobs.run(job)
    job.refresh_from_db()
    assert job.status == Status.DONE, job.error
    return job.variant


def test_an_ai_restoration_makes_a_variant_with_what_it_did(ai_ready, admin_user, photo):
    faces_before = list(Face.objects.filter(photo=photo).values_list("pk", "x", "y", "w", "h"))
    job = restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)

    variant = run(job)

    assert variant.kind == PhotoVariant.Kind.RESTORED and variant.engine == "ai"
    image = cv2.imread(str(variant_storage.path(variant.image_key)))
    assert image.shape[:2] == (photo.height, photo.width)
    assert variant.options["mode"] == "ai" and variant.options["face_engine"] == "codeformer"
    assert variant.options["faces_restored"] == 2 and "faces" in variant.options["steps"]
    assert set(variant.options["models"]) <= {"damage", "detail", "faces"}
    # Faces, embeddings and suggestions stay those of the original: nothing new or moved.
    assert (
        list(Face.objects.filter(photo=photo).values_list("pk", "x", "y", "w", "h")) == faces_before
    )
    assert not Face.objects.filter(photo=photo, embedding__isnull=False).exists()


def test_one_restored_version_per_photo(ai_ready, admin_user, photo):
    classic = colorize_jobs.enqueue_restore(admin_user, photo)
    assert colorize_jobs.run_next_restore() == classic

    variant = run(restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW))

    assert list(PhotoVariant.objects.filter(photo=photo, kind="restored")) == [variant]
    again = colorize_jobs.enqueue_restore(admin_user, photo)
    colorize_jobs.run_next_restore()
    again.refresh_from_db()
    restored = PhotoVariant.objects.filter(photo=photo, kind="restored")
    assert [v.engine for v in restored] == ["classic"]


def test_the_ai_preview_is_a_512_crop(ai_ready, admin_user, client, photo):
    preview = colorize_jobs.enqueue_preview(admin_user, photo, {}, colorize_jobs.AI_ENGINE)
    run_preview = restore_ai_jobs.claim_next(AFTERNOON)
    assert run_preview == preview
    colorize_jobs.run(preview)
    preview.refresh_from_db()

    assert preview.status == Status.DONE, preview.error
    after = cv2.imread(str(variant_storage.path(preview.options["after"])))
    assert after.shape[:2] == (512, 512)
    client.force_login(admin_user)
    response = client.get(reverse("restore_preview", args=[photo.pk]) + f"?job={preview.pk}")
    assert b'width="512"' in response.content or b"512" in response.content


def test_now_tells_whoever_asked_when_it_is_ready(ai_ready, admin_user, photo, sent):
    subscribe(admin_user)
    restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW)

    assert restore_ai_jobs.run_next(AFTERNOON) is not None

    assert len(sent) == 1
    payload = sent[0][1]
    assert payload["kind"] == "restore" and payload["url"].endswith(f"/photos/{photo.pk}/")


# --- Permissions ----------------------------------------------------------------------------


def test_only_administrators_mark_and_ask_now(ai_ready, alice, admin_user, client, photo):
    client.force_login(alice)
    url = reverse("restore_box", args=[photo.pk])

    assert client.post(url, {"mode": "ai", "schedule": "night"}).status_code == 403
    job = restore_ai_jobs.mark(admin_user, photo)
    assert client.post(reverse("restore_now", args=[job.pk])).status_code == 403
    assert client.post(reverse("restore_cancel", args=[job.pk])).status_code == 403

    page = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    # Restoring is the administrators' work: not even its progress (fix-photo-view-ui).
    assert "IA en el NAS · de noche" not in page and "Se restaurará esta noche." not in page
    assert "Restaurar ahora" not in page


def test_an_administrator_marks_from_the_sheet(ai_ready, admin_user, client, photo):
    client.force_login(admin_user)
    page = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert "IA en el NAS · de noche" in page and "Restaurar esta noche" in page
    assert "Restaurar ahora (unos 5 min)" in page

    response = client.post(
        reverse("restore_box", args=[photo.pk]),
        {
            "mode": "ai",
            "schedule": "night",
            "ai_preset": "custom",
            "ai_damage": "on",
            "ai_detail": "high",
            "ai_faces": "on",
            "ai_fidelity": "0.9",
        },
    )

    assert response.status_code == 302
    job = restore_ai_jobs.active(photo)
    assert job.schedule == Schedule.NIGHT
    assert job.options["detail"] == "high" and job.options["fidelity"] == 0.9
    assert job.options["color"] is False
    page = client.get(reverse("photo_detail", args=[photo.pk])).content.decode()
    assert "Se restaurará esta noche." in page and "Quitar de la cola" in page

    client.post(reverse("restore_now", args=[job.pk]))
    job.refresh_from_db()
    assert job.schedule == Schedule.NOW
    client.post(reverse("restore_cancel", args=[job.pk]))
    job.refresh_from_db()
    assert job.status == Status.CANCELLED


def test_collaborators_see_the_ai_version_with_its_warnings(
    ai_ready, admin_user, alice, client, photo
):
    run(restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW))
    client.force_login(alice)

    page = client.get(reverse("photo_detail", args=[photo.pk]) + "?v=restored").content.decode()

    assert "Restaurada con IA" in page and "Caras reconstruidas: pueden no ser exactas." in page
    assert "2 caras reconstruidas" in page


# --- Batches, gallery and Administration ----------------------------------------------------


def test_a_batch_marks_photos_for_the_night(ai_ready, admin_user, client, photo):
    photos = [photo, *more_photos(photo, 2)]
    restore_ai_jobs.mark(admin_user, photos[0])
    client.force_login(admin_user)
    ids = ",".join(str(p.pk) for p in photos)

    sheet = client.get(reverse("admin_restore_batch_sheet") + "?ids=" + ids).content.decode()
    assert "Marcar para restaurar de noche" in sheet and "esta noche" in sheet
    response = client.post(
        reverse("admin_restore_batch"), {"mode": "ai", "ai_preset": "auto", "ids": ids}
    )

    assert response.status_code == 302
    assert restore_ai_jobs.queued_night().count() == 3
    sheet = client.get(reverse("admin_restore_batch_sheet") + "?ids=" + ids).content.decode()
    assert "Todas estas fotos ya están restauradas con IA o en la cola." in sheet


def test_gallery_filters_for_the_queue_and_last_night(ai_ready, admin_user, alice, client, photo):
    other = more_photos(photo, 1)[0]
    restore_ai_jobs.mark(admin_user, other)
    run(restore_ai_jobs.mark(admin_user, photo, schedule=Schedule.NOW))
    client.force_login(admin_user)

    def ids(color):
        response = client.get(reverse("gallery") + f"?color={color}")
        return {pk for block in response.context["blocks"] for pk in block.ids}

    assert ids("restore_queue") == {other.pk}
    assert ids("restored_tonight") == set()  # made this afternoon, not last night
    assert ids("restored_ai") == {photo.pk}
    client.force_login(alice)
    assert ids("restored_ai") == {photo.pk}
    assert other.pk in ids("restore_queue")  # not an administrator: the filter is ignored


def test_administration_shows_the_steps_and_the_queue(ai_ready, admin_user, client, photo):
    Photo.objects.filter(pk=photo.pk).update(needs_restore=True)
    client.force_login(admin_user)

    page = client.get(reverse("admin_colorize")).content.decode()

    assert "Restaurar con IA" in page and "Reparar arañazos y roturas" in page
    assert "Marcar todas las Para restaurar" in page
    client.post(reverse("admin_restore_batch"), {"all": "1", "mode": "ai", "ai_preset": "auto"})
    assert restore_ai_jobs.active(photo).schedule == Schedule.NIGHT


# --- The morning summary --------------------------------------------------------------------


def test_one_summary_per_night_with_the_photos_and_the_failures(
    ai_ready, admin_user, superadmin, alice, photo, sent
):
    for user in (admin_user, superadmin, alice):
        subscribe(user)
    first, second, third = (
        restore_ai_jobs.mark(admin_user, p) for p in [photo, *more_photos(photo, 2)]
    )
    for job, status in ((first, Status.DONE), (second, Status.DONE), (third, Status.FAILED)):
        ColorizeJob.objects.filter(pk=job.pk).update(status=status, started_at=NIGHT)

    assert restore_ai_jobs.send_morning_summary(NIGHT) == 0  # still the night
    assert restore_ai_jobs.send_morning_summary(MORNING.replace(hour=8)) == 0  # quiet hours
    assert restore_ai_jobs.send_morning_summary(MORNING) == 2  # the two administrators
    assert restore_ai_jobs.send_morning_summary(MORNING.replace(hour=12)) == 0  # once

    payload = sent[0][1]
    assert payload["kind"] == "restore"
    assert payload["title"] == "🪄 Esta noche se restauraron 2 fotos"
    assert payload["body"] == "1 no se pudo restaurar."
    assert payload["url"].endswith("?color=restored_tonight")
    assert {sub.user for sub, _p in sent} == {admin_user, superadmin}


def test_a_night_without_restorations_says_nothing(ai_ready, admin_user, sent):
    subscribe(admin_user)
    assert restore_ai_jobs.send_morning_summary(MORNING) == 0
    assert not sent and RestoreNight.objects.get().notified_at
