from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from tests.videos.conftest import SYNTHETIC_STYLE, make_job
from videos.models import VideoJob
from videos.services import queue

pytestmark = pytest.mark.django_db

Status = VideoJob.Status


def _enqueue(user, **fields):
    return queue.enqueue(
        user=user,
        source_type=VideoJob.SourceType.PERSON,
        style=SYNTHETIC_STYLE,
        title="Vídeo",
        **fields,
    )


def test_manual_jobs_run_before_automatic_ones_and_fifo_otherwise(alice, bob):
    now = timezone.now()
    auto_old = make_job(origin=VideoJob.Origin.AUTO, created_at=now - timedelta(hours=2))
    manual_new = make_job(alice, created_at=now)
    manual_old = make_job(bob, created_at=now - timedelta(hours=1))
    auto_new = make_job(origin=VideoJob.Origin.AUTO, created_at=now - timedelta(minutes=5))

    assert list(queue.queued()) == [manual_old, manual_new, auto_old, auto_new]

    first = queue.claim_next()
    assert first == manual_old
    assert first.status == Status.RUNNING and first.started_at


def test_never_two_jobs_running(alice, bob):
    make_job(alice)
    make_job(bob)
    assert queue.claim_next() is not None
    assert queue.claim_next() is None
    assert VideoJob.objects.filter(status=Status.RUNNING).count() == 1


def test_claim_next_with_empty_queue():
    assert queue.claim_next() is None
    assert queue.run_next() is None


def test_one_manual_job_per_user(alice, bob):
    _enqueue(alice)
    with pytest.raises(queue.VideoQueueError):
        _enqueue(alice)
    _enqueue(bob)  # other users are not affected
    # Automatic jobs have no user and no limit here.
    queue.enqueue(
        origin=VideoJob.Origin.AUTO,
        source_type=VideoJob.SourceType.EVENT_TYPE,
        style=SYNTHETIC_STYLE,
        title="Navidades",
    )
    queue.enqueue(
        origin=VideoJob.Origin.AUTO,
        source_type=VideoJob.SourceType.EVENT_TYPE,
        style=SYNTHETIC_STYLE,
        title="Cumpleaños",
    )


def test_a_finished_job_frees_the_user_slot(alice):
    job = _enqueue(alice)
    VideoJob.objects.filter(pk=job.pk).update(status=Status.DONE)
    assert _enqueue(alice).status == Status.QUEUED


def test_cancel_queued_job(alice):
    job = make_job(alice)
    queue.cancel(job, alice)
    assert job.status == Status.CANCELLED and job.finished_at
    assert queue.claim_next() is None


def test_cancel_running_job_asks_the_worker(alice):
    job = make_job(alice)
    queue.claim_next()
    queue.cancel(job, alice)
    assert job.status == Status.RUNNING and job.cancel_requested


def test_cancel_permissions(alice, bob, admin_user):
    job = make_job(alice)
    with pytest.raises(PermissionDenied):
        queue.cancel(job, bob)
    queue.cancel(job, admin_user)
    assert job.status == Status.CANCELLED

    auto = make_job(origin=VideoJob.Origin.AUTO)
    with pytest.raises(PermissionDenied):
        queue.cancel(auto, alice)
    assert queue.can_cancel(admin_user, auto)


def test_recover_interrupted_jobs(alice):
    job = make_job(alice)
    queue.claim_next()
    assert queue.recover_interrupted() == 1
    job.refresh_from_db()
    assert job.status == Status.FAILED and job.error
    assert queue.recover_interrupted() == 0
