from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _


class ExportRequest(models.Model):
    """An export job requested from the web and executed by the worker."""

    class Status(models.TextChoices):
        PENDING = "pending", _("Pendiente")
        RUNNING = "running", _("En curso")
        DONE = "done", _("Completada")
        FAILED = "failed", _("Fallida")

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    requested_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    exported_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self):
        return gettext("Exportación %(id)s (%(status)s)") % {
            "id": self.pk,
            "status": self.get_status_display(),
        }


class BackupRun(models.Model):
    """One database dump and its copy outside the NAS (docs/spec/remote-backup.md)."""

    KEEP = 60  # runs kept

    class Trigger(models.TextChoices):
        SCHEDULED = "scheduled", _("Programada")
        MANUAL = "manual", _("Pedida desde la web")
        COMMAND = "command", _("Comando")

    class Result(models.TextChoices):
        OK = "ok", _("Correcta")
        FAILED = "failed", _("Fallida")
        SKIPPED = "skipped", _("Sin destino")

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    trigger = models.CharField(max_length=10, choices=Trigger.choices, default=Trigger.SCHEDULED)
    file_name = models.CharField(max_length=100, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    local_status = models.CharField(max_length=10, choices=Result.choices, default=Result.OK)
    remote_status = models.CharField(max_length=10, choices=Result.choices, default=Result.SKIPPED)
    # The web container does not get the rclone variables: what it shows comes from here.
    remote = models.CharField(max_length=255, blank=True)
    remote_count = models.PositiveSmallIntegerField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    remote_deleted = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True)  # trimmed, without secrets
    alerted_at = models.DateTimeField(null=True, blank=True)  # push to the superadmins

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.file_name or gettext("Copia %(id)s") % {"id": self.pk}

    @classmethod
    def prune(cls):
        old = cls.objects.values_list("pk", flat=True)[cls.KEEP :]
        cls.objects.filter(pk__in=list(old)).delete()


class BackupRequest(models.Model):
    """A backup or a connection test asked from Administration and run by the worker,
    the only container with the rclone configuration."""

    class Kind(models.TextChoices):
        BACKUP = "backup", _("Copia")
        CHECK = "check", _("Prueba de conexión")
        # The archive in Drive (docs/spec/drive-storage.md).
        LOCAL_COPY = "localcopy", _("Copia a los discos")
        RESTORE_TEST = "restore", _("Prueba de restauración")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pendiente")
        RUNNING = "running", _("En curso")
        DONE = "done", _("Completada")
        FAILED = "failed", _("Fallida")

    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    requested_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} {self.pk}"

    @property
    def active(self):
        return self.status in (self.Status.PENDING, self.Status.RUNNING)


# --- Archive in Google Drive (docs/spec/drive-storage.md) -------------------------------


class LocalCopyRun(models.Model):
    """One nightly copy of the archive, the dumps and the videos to the USB disks."""

    KEEP = 60

    class Status(models.TextChoices):
        RUNNING = "running", _("En curso")
        OK = "ok", _("Correcta")
        FAILED = "failed", _("Fallida")
        REFUSED = "refused", _("No hecha por seguridad")

    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    files = models.PositiveIntegerField(default=0)
    bytes = models.PositiveBigIntegerField(default=0)
    trash_removed = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return gettext("Copia a los discos %(id)s") % {"id": self.pk}

    @classmethod
    def prune(cls):
        old = cls.objects.values_list("pk", flat=True)[cls.KEEP :]
        cls.objects.filter(pk__in=list(old)).delete()


class StorageCheckRun(models.Model):
    """The weekly comparison with Drive and the monthly restore test."""

    KEEP = 40

    class Kind(models.TextChoices):
        CRYPTCHECK = "cryptcheck", _("Comprobación semanal")
        RESTORE = "restore", _("Prueba de restauración")

    kind = models.CharField(max_length=10, choices=Kind.choices)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(default=False)
    checked = models.PositiveIntegerField(default=0)
    differences = models.PositiveIntegerField(default=0)
    details = models.JSONField(default=list, blank=True)  # first differing paths
    error = models.TextField(blank=True)  # without secrets

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} {self.pk}"

    @classmethod
    def prune(cls):
        for kind in cls.Kind.values:
            old = cls.objects.filter(kind=kind).values_list("pk", flat=True)[cls.KEEP :]
            cls.objects.filter(pk__in=list(old)).delete()


class StorageStatus(models.Model):
    """What the worker last saw of the mount, the SSD and the Google account (one row).

    The web gets neither the rclone variables nor the remote control: Administration
    shows what is here.
    """

    checked_at = models.DateTimeField(null=True, blank=True)
    mounted = models.BooleanField(default=False)
    rc_ok = models.BooleanField(default=False)
    uploads_pending = models.PositiveIntegerField(default=0)
    pending_since = models.DateTimeField(null=True, blank=True)
    upload_errors = models.PositiveIntegerField(default=0)
    error_checks = models.PositiveSmallIntegerField(default=0)  # checks in a row with errors
    cache_used = models.PositiveBigIntegerField(null=True, blank=True)
    cache_max = models.PositiveBigIntegerField(null=True, blank=True)
    ssd_used = models.PositiveBigIntegerField(null=True, blank=True)
    ssd_total = models.PositiveBigIntegerField(null=True, blank=True)
    account_checked_at = models.DateTimeField(null=True, blank=True)
    account_used = models.PositiveBigIntegerField(null=True, blank=True)
    account_total = models.PositiveBigIntegerField(null=True, blank=True)
    local_copy_enabled = models.BooleanField(default=False)
    error = models.TextField(blank=True)

    def __str__(self):
        return gettext("Estado del archivo")

    @classmethod
    def load(cls):
        status, _created = cls.objects.get_or_create(pk=1)
        return status


class StorageAlert(models.Model):
    """A situation the superadmins are told about once, until it is solved."""

    key = models.CharField(max_length=40, db_index=True)
    active = models.BooleanField(default=True, db_index=True)
    message = models.TextField(blank=True)  # Spanish, without secrets; translated on push
    raised_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-raised_at", "-id"]

    def __str__(self):
        return self.key
