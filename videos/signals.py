from django.db.models.signals import post_delete
from django.dispatch import receiver

from catalog.models import FileCleanup
from videos.models import VideoJob


@receiver(post_delete, sender=VideoJob)
def queue_video_files(sender, instance, **kwargs):
    """The web mounts the videos volume read-only: the worker removes the files."""
    keys = [key for key in (instance.video_key, instance.thumbnail_key) if key]
    FileCleanup.objects.bulk_create(
        [FileCleanup(kind=FileCleanup.Kind.VIDEO, name=key) for key in keys]
    )
