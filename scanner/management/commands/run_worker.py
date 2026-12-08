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
    apparent_age,
    colorize_engines,
    colorize_jobs,
    external_versions,
    family_sites,
    home,
    image_cache,
    restore_ai_jobs,
    stories,
    then_now,
    thumbnails,
)
from exporter.services import backup, export, remote_backup
from notifications.services import digest, whats_new
from scanner.management.commands.process_scans import watch_inbox
from scanner.services import (
    deletion,
    embeddings,
    mobile_batches,
    recrop,
    rotation,
    scanning,
    scene,
)
from videos.services import auto as video_auto
from videos.services import music_import
from videos.services import queue as video_queue

logger = logging.getLogger("worker")


def job(func):
    """Run a scheduled job with fresh DB connections and logged failures."""

    @wraps(func)
    def wrapper():
        close_old_connections()
        try:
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


def build_scheduler():
    scheduler = BackgroundScheduler(timezone=settings.TIME_ZONE)
    common = {"max_instances": 1, "coalesce": True}
    scheduler.add_job(
        job(export.run_pending_requests),
        "interval",
        seconds=settings.EXPORT_REQUEST_POLL_SECONDS,
        id="export_requests",
        **common,
    )
    if settings.EXPORT_INTERVAL_HOURS:
        scheduler.add_job(
            job(export.export_pending),
            "interval",
            hours=settings.EXPORT_INTERVAL_HOURS,
            id="periodic_export",
            **common,
        )
    if settings.SCANNER_URL:
        scheduler.add_job(
            job(scanning.run_pending_scan),
            "interval",
            seconds=settings.SCANNER_POLL_SECONDS,
            id="network_scanner",
            **common,
        )
    scheduler.add_job(
        job(rotation.apply_pending_rotations),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_rotations",
        **common,
    )
    scheduler.add_job(
        job(recrop.apply_pending_crops),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_crops",
        **common,
    )
    scheduler.add_job(
        job(then_now.process_pending),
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
        job(stories.process_pending),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="voice_stories",
        **common,
    )
    scheduler.add_job(
        job(recrop.apply_pending_additions),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="photo_additions",
        **common,
    )
    scheduler.add_job(
        job(deletion.run_cleanups),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="file_cleanups",
        **common,
    )
    # Image cache (fix-image-cache): missing thumbnails and derived images.
    scheduler.add_job(
        job(thumbnails.regenerate_pending),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="missing_thumbnails",
        **common,
    )
    scheduler.add_job(
        job(thumbnails.check),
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
    scheduler.add_job(
        job(image_cache.cleanup),
        "cron",
        hour=4,
        minute=20,
        id="image_cache_cleanup",
        **common,
    )
    scheduler.add_job(
        job(deletion.run_reprocess_requests),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="scan_reprocess",
        **common,
    )
    scheduler.add_job(
        job(recrop.make_missing_previews),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="scan_previews",
        **common,
    )
    scheduler.add_job(
        job(embeddings_and_groups),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="face_embeddings",
        **common,
    )
    scheduler.add_job(
        job(scene.compute_missing),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="scene_fingerprints",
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
        job(apparent_age.estimate_faces),
        "interval",
        seconds=settings.EMBEDDING_POLL_SECONDS,
        id="apparent_ages",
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
        seconds=settings.EXPORT_REQUEST_POLL_SECONDS,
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
    # Memory videos: one job at a time in the whole system (max_instances=1).
    scheduler.add_job(
        job(video_queue.run_next),
        "interval",
        seconds=settings.VIDEO_POLL_SECONDS,
        id="video_jobs",
        **common,
    )
    # Automatic videos: inside the night window, one at a time (docs/spec/videos.md, 9).
    scheduler.add_job(
        job(video_auto.tick),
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
        job(colorize_jobs.run_next),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="colorize_jobs",
        **common,
    )
    # Colorize engines measured on this machine (docs/spec/colorize-engines.md): the light
    # ones as soon as the worker starts, every one not measured yet at night.
    scheduler.add_job(
        job(colorize_engines.measure_light),
        "date",
        id="colorize_benchmark_light",
        **common,
    )
    scheduler.add_job(
        job(colorize_engines.measure_pending),
        "cron",
        hour=3,
        minute=15,
        id="colorize_benchmark",
        **common,
    )
    # Restored versions and their previews (docs/spec/restore.md): their own turn, so a
    # preview takes seconds even while a photo is being colorized.
    scheduler.add_job(
        job(colorize_jobs.run_next_restore),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="restore_jobs",
        **common,
    )
    # Restoring with AI (docs/spec/restore-ai.md): a turn of its own, heavy, at night
    # unless asked «now»; the steps not measured yet first, inside the night window.
    scheduler.add_job(
        job(restore_ai_jobs.run_next),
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
        job(ai_edit_jobs.run_now),
        "interval",
        seconds=settings.ROTATION_POLL_SECONDS,
        id="ai_edit_now",
        **common,
    )
    scheduler.add_job(
        job(ai_edit_jobs.tick),
        "interval",
        seconds=60,
        id="ai_edit_tick",
        **common,
    )
    # Websites for the family (docs/spec/family-sites.md): a light queue, one at a time.
    scheduler.add_job(
        job(family_sites.run_next),
        "interval",
        seconds=5,
        id="family_sites",
        **common,
    )
    # Versions made outside (docs/spec/external-versions.md): a light queue.
    scheduler.add_job(
        job(external_versions.run_next),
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
        family_sites.recover_interrupted()
        external_versions.recover_interrupted()
        mobile_batches.recover()
        ai_edit_jobs.refresh_status(force=True)
        scheduler = build_scheduler()
        scheduler.start()
        logger.info("event=worker_started jobs=%s", [j.id for j in scheduler.get_jobs()])
        try:
            watch_inbox()
        finally:
            scheduler.shutdown(wait=False)
