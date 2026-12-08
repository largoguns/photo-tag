"""Fuse again the phone batches that failed, while their shots are kept
(docs/spec/mobile-scan.md): e.g. after improving the detection of the print."""

from django.core.management.base import BaseCommand

from catalog.models import MobileScanBatch, Upload


class Command(BaseCommand):
    help = "Put the failed phone batches (with their shots still kept) back in the queue."

    def add_arguments(self, parser):
        parser.add_argument("ids", nargs="*", type=int, help="Batch ids (all failed if none)")

    def handle(self, *args, ids, **options):
        batches = MobileScanBatch.objects.filter(
            status=MobileScanBatch.Status.FAILED, shots_deleted_at__isnull=True
        ).exclude(shots_path="")
        if ids:
            batches = batches.filter(pk__in=ids)
        count = 0
        for batch in batches:
            Upload.objects.filter(pk=batch.upload_id).update(status=Upload.Status.PENDING)
            MobileScanBatch.objects.filter(pk=batch.pk).update(
                status=MobileScanBatch.Status.RECEIVED, error=""
            )
            count += 1
        self.stdout.write(f"{count} batches back in the queue; the worker fuses them in seconds.")
