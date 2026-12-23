"""Entry point of the `worker` service: scheduler for background jobs + inbox watcher."""

import logging
from functools import wraps

from apscheduler.schedulers.background import BackgroundScheduler
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from catalog.services import (
    ai_edit_jobs,
    anecdote_question,
    apparent_age,
    archive,
    colorize_engines,
    colorize_jobs,
    event_type_ai,
    external_versions,
    eye_fix_jobs,
    face_look,
    family_sites,
    feature_usage,
    home,
    image_cache,
    narration,
    person_deletion,
    placeholders,
    restore_ai_jobs,
    stories,
    text_ai,
    then_now,
    thumbnails,
    visit_processing,
)
from exporter.services import (
    backup,
    local_copy,
    remote_backup,
    storage,
    storage_alerts,
    storage_checks,
)
from notifications.services import digest, whats_new
from notifications.services import visits as visit_notices
from scanner.management.commands.process_scans import watch_inbox
from scanner.models import WorkerHeartbeat
from scanner.services import (
    corner_jobs,
    deletion,
    embeddings,
    eye_crops,
    mobile_batches,
    recrop,
    rotation,
    scanning,
    scene,
    scene_v2,
)
from videos.services import auto as video_auto
from videos.services import music_import
from videos.services import queue as video_queue

logger = logging.getLogger("worker")


def job(func, needs_archive=False):
    """Run a scheduled job with fresh DB connections and logged failures.

    `needs_archive`: the job reads or writes photos or scans, so it waits while the archive
    in Drive is not mounted (docs/spec/drive-storage.md, «Salvaguardas»): it would find
    every file missing, or write under the mount.
    """

    @wraps(func)
    def wrapper():
        close_old_connections()
        try:
            if needs_archive and not archive.available():
                logger.info("event=job_paused job=%s reason=archive_unavailable", func.__name__)
                return
            func()
        except Exception:
            logger.exception("event=job_failed job=%s", func.__name__)
        finally:
            close_old_connections()

    return wrapper


def embeddings_and_groups():
    """New face fingerprints (after a scan), then the faces without a name that repeat
    («Tu siguiente paso» in Inicio, docs/spec/home.md)."""
    if embeddings.compute_missing():
        home.refresh_unnamed_groups()


def monthly_restore_test():
    if settings.STORAGE_ENABLED:
        storage_checks.restore_test()


# How often the buttons of Administration (backup, check, copy) are picked up.
REQUEST_POLL_SECONDS = 15


def build_scheduler():
    scheduler = BackgroundScheduler(timezone=settings.TIME_ZONE)
    common = {"max_instances": 1, "coalesce": True}
    if settings.SCANNER_URL:
        scheduler.add_job(
            job(scanning.run_pending_scan),
            "interval",
            seconds=settings.SCANNER_POLL_SECONDS,
            id="network_scanner",
            **common,
        )
    scheduler.add_job(
        job(rotation.apply_pending_rotations, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_rotations",
        **common,
    )
    scheduler.add_job(
        job(recrop.apply_pending_crops, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_crops",
        **common,
    )
    scheduler.add_job(
        job(corner_jobs.apply_pending_refills, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_corner_refills",
        **common,
    )
    scheduler.add_job(
        job(then_now.process_pending, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="then_and_now",
        **common,
    )
    # Scanning with the phone (docs/spec/mobile-scan.md): one batch after another, then the
    # fused image follows the inbox; the shots are kept MOBILE_SCAN_KEEP_SHOTS_DAYS.
    scheduler.add_job(
        job(mobile_batches.run_pending),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="mobile_scans",
        **common,
    )
    scheduler.add_job(
        job(mobile_batches.purge_shots),
        "cron",
        hour=4,
        minute=25,
        id="mobile_shots_purge",
        **common,
    )
    scheduler.add_job(
        job(stories.process_pending, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="voice_stories",
        **common,
    )
    # The recordings of the visits (docs/spec/visits.md): long, one at a time.
    scheduler.add_job(
        job(visit_processing.process_pending, needs_archive=True),
        "interval",
        seconds=60,
        id="visits",
        **common,
    )
    scheduler.add_job(
        job(visit_notices.notify_ready),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        id="visit_notices",
        **common,
    )
    # Narrated anecdotes (docs/spec/anecdote-videos.md, 1.2): processed like voice stories;
    # the recordings nobody published go after a day.
    scheduler.add_job(
        job(narration.process_pending, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="anecdote_narrations",
        **common,
    )
    scheduler.add_job(
        job(narration.purge_uploads),
        "cron",
        hour=4,
        minute=35,
        id="anecdote_narration_uploads_purge",
        **common,
    )
    scheduler.add_job(
        job(recrop.apply_pending_additions, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_additions",
        **common,
    )
    scheduler.add_job(
        job(deletion.run_cleanups, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="file_cleanups",
        **common,
    )
    # Image cache (fix-image-cache): missing thumbnails and derived images.
    scheduler.add_job(
        job(thumbnails.regenerate_pending, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="missing_thumbnails",
        **common,
    )
    # What each photo shows while it loads (docs/spec/ui.md, «Imágenes»): new photos and
    # changed images now, from the local thumbnails; the ones still missing at night.
    scheduler.add_job(
        job(placeholders.refresh_stale),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_placeholders",
        **common,
    )
    scheduler.add_job(
        job(placeholders.nightly),
        "cron",
        hour=4,
        minute=15,
        id="photo_placeholders_nightly",
        **common,
    )
    scheduler.add_job(
        job(thumbnails.check, needs_archive=True),
        "cron",
        hour=4,
        minute=10,
        id="check_thumbnails",
        **common,
    )
    scheduler.add_job(
        job(home.refresh_unnamed_groups),
        "cron",
        hour=4,
        minute=40,
        id="unnamed_face_groups",
        **common,
    )
    # Feature usage older than USAGE_DETAIL_DAYS becomes monthly totals (feature-usage.md).
    scheduler.add_job(
        job(feature_usage.fold_old_detail),
        "cron",
        hour=4,
        minute=50,
        id="feature_usage_fold",
        **common,
    )
    # Deleted people leave the bin for good after DELETED_PERSON_KEEP_DAYS.
    scheduler.add_job(
        job(person_deletion.purge),
        "cron",
        hour=4,
        minute=45,
        id="deleted_persons_purge",
        **common,
    )
    scheduler.add_job(
        job(image_cache.cleanup),
        "cron",
        hour=4,
        minute=20,
        id="image_cache_cleanup",
        **common,
    )
    scheduler.add_job(
        job(deletion.run_reprocess_requests, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="scan_reprocess",
        **common,
    )
    scheduler.add_job(
        job(recrop.make_missing_previews, needs_archive=True),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="scan_previews",
        **common,
    )
    scheduler.add_job(
        job(embeddings_and_groups, needs_archive=True),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="face_embeddings",
        **common,
    )
    scheduler.add_job(
        job(scene.compute_missing, needs_archive=True),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="scene_fingerprints",
        **common,
    )
    # DINOv2 fingerprints for event matching (docs/spec/event-matching.md, 1.1): a few new
    # photos every pass, and the rest in a batch at night.
    scheduler.add_job(
        job(scene_v2.compute_new, needs_archive=True),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="scene_v2_new",
        **common,
    )
    scheduler.add_job(
        job(scene_v2.nightly, needs_archive=True),
        "cron",
        hour=4,
        minute=40,
        id="scene_v2_nightly",
        **common,
    )
    scheduler.add_job(
        job(digest.send_digests),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        id="push_digests",
        **common,
    )
    # What's new (docs/spec/whats-new.md): right after a deployment (the worker starts)
    # and then every pass, so a release deployed at night goes out after the quiet hours.
    scheduler.add_job(
        job(whats_new.announce),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        next_run_time=timezone.now(),
        id="whats_new",
        **common,
    )
    scheduler.add_job(
        job(digest.send_birthdays),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        id="birthday_notifications",
        **common,
    )
    scheduler.add_job(
        job(apparent_age.estimate_faces, needs_archive=True),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="apparent_ages",
        **common,
    )
    # Faces' «look» to date photos by who is in them (photo-date-estimate.md, 2): new faces
    # every pass, after detection, and the rest at night, at the end of the queue.
    scheduler.add_job(
        job(face_look.compute_new, needs_archive=True),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="face_look_new",
        **common,
    )
    scheduler.add_job(
        job(face_look.nightly, needs_archive=True),
        "cron",
        hour=5,
        minute=10,
        id="face_look_nightly",
        **common,
    )
    scheduler.add_job(
        job(backup.backup_database),
        "cron",
        hour=settings.BACKUP_HOUR,
        minute=0,
        id="daily_backup",
        **common,
    )
    # «Hacer copia ahora» and «Probar conexión» from Administration (remote-backup.md).
    scheduler.add_job(
        job(remote_backup.run_pending_requests),
        "interval",
        seconds=REQUEST_POLL_SECONDS,
        id="backup_requests",
        **common,
    )
    scheduler.add_job(
        job(remote_backup.send_failure_alert),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        id="backup_alerts",
        **common,
    )
    # Archive in Google Drive (docs/spec/drive-storage.md): state of the mount every 5
    # minutes, the nightly copy to the USB disks after the backup, the weekly comparison
    # with Drive and the monthly restore test (first STORAGE_CHECK_WEEKDAY of the month).
    scheduler.add_job(job(storage.check), "interval", minutes=5, id="storage_status", **common)
    scheduler.add_job(
        job(storage_alerts.send_pending),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        id="storage_alerts",
        **common,
    )
    scheduler.add_job(
        job(local_copy.run),
        "cron",
        hour=settings.LOCAL_COPY_HOUR,
        minute=0,
        id="local_copy",
        **common,
    )
    scheduler.add_job(
        job(storage_checks.cryptcheck),
        "cron",
        day_of_week=settings.STORAGE_CHECK_WEEKDAY,
        hour=5,
        minute=0,
        id="storage_cryptcheck",
        **common,
    )
    scheduler.add_job(
        job(monthly_restore_test),
        "cron",
        day="1-7",
        day_of_week=settings.STORAGE_CHECK_WEEKDAY,
        hour=5,
        minute=30,
        id="storage_restore_test",
        **common,
    )
    # Memory videos: one job at a time in the whole system (max_instances=1).
    scheduler.add_job(
        job(video_queue.run_next, needs_archive=True),
        "interval",
        seconds=settings.VIDEO_POLL_SECONDS,
        id="video_jobs",
        **common,
    )
    # Automatic videos: inside the night window, one at a time (docs/spec/videos.md, 9).
    scheduler.add_job(
        job(video_auto.tick, needs_archive=True),
        "interval",
        seconds=settings.VIDEO_AUTO_POLL_SECONDS,
        id="video_auto",
        **common,
    )
    # Tagged music (docs/spec/music-tags.md): imported songs one at a time, linking with
    # Navidrome every 15 minutes and the tag folders each night.
    scheduler.add_job(
        job(music_import.download_next),
        "interval",
        seconds=5,
        id="music_downloads",
        **common,
    )
    scheduler.add_job(
        job(music_import.run_link_job),
        "interval",
        minutes=settings.MUSIC_LINK_POLL_MINUTES,
        id="music_link",
        **common,
    )
    scheduler.add_job(
        job(music_import.run_nightly),
        "cron",
        hour=4,
        minute=30,
        id="music_folders",
        **common,
    )
    # Colorized versions: one at a time (max_instances=1), beside a video job if any.
    scheduler.add_job(
        job(colorize_jobs.run_next, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="colorize_jobs",
        **common,
    )
    # Colorize engines measured on this machine (docs/spec/colorize-engines.md): the light
    # ones as soon as the worker starts, every one not measured yet at night.
    scheduler.add_job(
        job(colorize_engines.measure_light, needs_archive=True),
        "date",
        id="colorize_benchmark_light",
        **common,
    )
    scheduler.add_job(
        job(colorize_engines.measure_pending, needs_archive=True),
        "cron",
        hour=3,
        minute=15,
        id="colorize_benchmark",
        **common,
    )
    # Restored versions and their previews (docs/spec/restore.md): their own turn, so a
    # preview takes seconds even while a photo is being colorized.
    scheduler.add_job(
        job(colorize_jobs.run_next_restore, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="restore_jobs",
        **common,
    )
    # Restoring with AI (docs/spec/restore-ai.md): a turn of its own, heavy, at night
    # unless asked «now»; the steps not measured yet first, inside the night window.
    scheduler.add_job(
        job(restore_ai_jobs.run_next, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="restore_ai_jobs",
        **common,
    )
    scheduler.add_job(
        job(restore_ai_jobs.send_morning_summary),
        "interval",
        minutes=settings.NOTIFY_POLL_MINUTES,
        id="restore_ai_summary",
        **common,
    )
    # Google's AI (docs/spec/ai-editing-gemini.md): «now» requests one at a time, beside
    # anything (Google does the work); every minute the status for web, tonight's batch,
    # the open batches and the old trials.
    scheduler.add_job(
        job(ai_edit_jobs.run_now, needs_archive=True),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="ai_edit_now",
        **common,
    )
    scheduler.add_job(
        job(ai_edit_jobs.tick, needs_archive=True),
        "interval",
        seconds=60,
        id="ai_edit_tick",
        **common,
    )
    # The anecdotes' game questions (docs/spec/anecdote-voice-and-question.md): a few
    # text requests to Google's AI at a time, inside the same budget.
    scheduler.add_job(
        job(anecdote_question.run_pending),
        "interval",
        seconds=20,
        id="anecdote_questions",
        **common,
    )
    # Rounded corners (docs/spec/rounded-corners.md): those left pending without LaMa,
    # filled once it is there; old previews of «Recuperar bordes» deleted.
    scheduler.add_job(
        job(corner_jobs.refill_pending, needs_archive=True),
        "cron",
        hour=3,
        minute=50,
        id="corners_refill",
        **common,
    )
    # Requests to the text engine left by `web` (docs/spec/events.md, «Sugerencias de la
    # IA»): a light query every few seconds, a few per round; old ones deleted at night.
    scheduler.add_job(
        job(event_type_ai.run_pending),
        "interval",
        seconds=settings.TEXT_AI_POLL_SECONDS,
        id="text_ai_requests",
        **common,
    )
    scheduler.add_job(
        job(event_type_ai.cleanup),
        "cron",
        hour=3,
        minute=40,
        id="text_ai_requests_cleanup",
        **common,
    )
    # Websites for the family (docs/spec/family-sites.md): a light queue, one at a time.
    scheduler.add_job(
        job(family_sites.run_next, needs_archive=True),
        "interval",
        seconds=5,
        id="family_sites",
        **common,
    )
    # Eye colour (docs/spec/eye-color.md): the «Ojos» tool's jobs often (milliseconds per
    # face), a batch a few versions per round behind them, «Medir de nuevo» when asked,
    # and at night new samples and references, versions to correct again and old previews.
    scheduler.add_job(
        job(eye_fix_jobs.run_tool_jobs, needs_archive=True),
        "interval",
        seconds=settings.EYE_FIX_POLL_SECONDS,
        id="eye_fix_tool",
        **common,
    )
    scheduler.add_job(
        job(eye_fix_jobs.run_batch_chunk, needs_archive=True),
        "interval",
        seconds=max(settings.EYE_FIX_POLL_SECONDS, 10),
        id="eye_fix_batches",
        **common,
    )
    scheduler.add_job(
        job(eye_fix_jobs.run_measure_requests, needs_archive=True),
        "interval",
        seconds=30,
        id="eye_measure",
        **common,
    )
    scheduler.add_job(
        job(eye_fix_jobs.nightly, needs_archive=True),
        "cron",
        hour=3,
        minute=50,
        id="eye_colors_nightly",
        **common,
    )
    # Eye strips of the eye games (docs/spec/quiz-eyes.md, 1): their person follows the
    # face's every hour (no images read) and the missing strips are cut at night.
    scheduler.add_job(
        job(eye_crops.sync_people), "interval", hours=1, id="eye_crops_people", **common
    )
    scheduler.add_job(
        job(eye_crops.nightly, needs_archive=True),
        "cron",
        hour=4,
        minute=20,
        id="eye_crops_nightly",
        **common,
    )
    # Versions made outside (docs/spec/external-versions.md): a light queue.
    scheduler.add_job(
        job(external_versions.run_next, needs_archive=True),
        "interval",
        seconds=3,
        id="external_versions",
        **common,
    )
    return scheduler


class Command(BaseCommand):
    help = "Run the background worker: scheduled jobs plus `process_scans --watch`."

    def handle(self, *args, **options):
        video_queue.recover_interrupted()
        colorize_jobs.recover_interrupted()
        ai_edit_jobs.recover_interrupted()
        text_ai.warn_configuration()  # a text engine asked for but not configured is said
        family_sites.recover_interrupted()
        external_versions.recover_interrupted()
        eye_fix_jobs.recover_interrupted()
        mobile_batches.recover()
        job(storage.check)()  # the archive's state before anything else uses it
        ai_edit_jobs.refresh_status(force=True)
        WorkerHeartbeat.start()  # /healthz: the worker is up (deploy.sh waits for it)
        scheduler = build_scheduler()
        scheduler.add_job(
            job(WorkerHeartbeat.beat), "interval", seconds=60, id="heartbeat", max_instances=1
        )
        scheduler.start()
        logger.info("event=worker_started jobs=%s", [j.id for j in scheduler.get_jobs()])
        try:
            watch_inbox()
        finally:
            scheduler.shutdown(wait=False)
