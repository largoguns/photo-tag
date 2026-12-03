from django.db.models.signals import post_delete
from django.dispatch import receiver

from catalog.models import FileCleanup, PhotoVariant


@receiver(post_delete, sender=PhotoVariant)
def queue_variant_files(sender, instance, **kwargs):
    """The web mounts the photos volume read-only: the worker removes the files.

    Two variants may share a file (identical bytes): it stays while one still uses it.
    """
    if (
        instance.image_key
        and not PhotoVariant.objects.filter(image_key=instance.image_key).exists()
    ):
        FileCleanup.objects.create(kind=FileCleanup.Kind.PHOTO, name=instance.image_key)
