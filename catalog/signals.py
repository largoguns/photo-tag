from django.db.models import Q
from django.db.models.signals import post_delete
from django.dispatch import receiver

from catalog.models import FileCleanup, PhotoVariant


def key_in_use(key):
    """A variant image (or its engine original, `raw_key`) still used by some version."""
    return PhotoVariant.objects.filter(Q(image_key=key) | Q(raw_key=key)).exists()


@receiver(post_delete, sender=PhotoVariant)
def queue_variant_files(sender, instance, **kwargs):
    """The web mounts the photos volume read-only: the worker removes the files.

    Two variants may share a file (identical bytes): it stays while one still uses it.
    The engine's original kept for the eye colour (docs/spec/eye-color.md) goes too.
    """
    for key in {instance.image_key, instance.raw_key} - {""}:
        if not key_in_use(key):
            FileCleanup.objects.create(kind=FileCleanup.Kind.PHOTO, name=key)
