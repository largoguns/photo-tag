import datetime

from django.conf import settings
from django.db import models
from django.utils import formats, timezone
from django.utils.translation import get_language, gettext, pgettext
from django.utils.translation import gettext_lazy as _


class Scan(models.Model):
    sha256 = models.CharField(max_length=64, unique=True)
    file_name = models.CharField(_("fichero"), max_length=255)
    processed_at = models.DateTimeField(_("procesado"), default=timezone.now)
    needs_review = models.BooleanField(_("requiere revisión"), default=False, db_index=True)
    # Codes such as {"code": "photo_count", "count": 7}; translated when displayed.
    review_reasons = models.JSONField(default=list, blank=True)
    reviewed = models.BooleanField(_("revisado"), default=False)
    # Asked from the web; the worker re-runs the cropping (like process_scans --force).
    reprocess_requested = models.BooleanField(default=False)
    # Size of the original scan; filled when its preview for the crop editor is made.
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_scans",
        verbose_name=_("subido por"),
    )
    # «mobile»: made from the shots of a phone (docs/spec/mobile-scan.md), with how many.
    source = models.CharField(max_length=10, blank=True)
    shots = models.PositiveSmallIntegerField(null=True, blank=True)

    # How its photos came in (docs/spec/admin-stats.md, 1), set when it is processed from
    # its file (catalog.services.photo_origin.detect) or fixed by hand by an administrator.
    class Origin(models.TextChoices):
        SCAN = "scan", _("Escaneada")
        MOBILE = "mobile", _("Con el móvil")
        SINGLE = "single", _("Subida a mano")

    origin = models.CharField(
        _("origen"), max_length=10, choices=Origin.choices, default=Origin.SCAN, db_index=True
    )
    # Why: "scanner", "kind:single", "exif:DJI FC3582", "mobile", "manual"… Never more EXIF.
    origin_reason = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["-processed_at", "-id"]

    def __str__(self):
        return self.file_name

    def review_reason_labels(self):
        return [review_reason_label(reason) for reason in self.review_reasons]

    def review_reason_chips(self):
        """The warnings as chips for the review queue: the label up to its colon, with the
        whole sentence for the tooltip."""
        labels = self.review_reason_labels()
        return [{"short": label.split(":")[0].strip(), "full": label} for label in labels]


def review_reason_label(reason):
    if not isinstance(reason, dict):
        return str(reason)  # free text stored by older versions
    code = reason.get("code")
    if code == "photo_count":
        return gettext("Se han detectado %(count)s fotos") % {"count": reason.get("count")}
    if code == "aspect_ratio":
        return gettext("Relación de aspecto anómala")
    if code == "overlap":
        return gettext("Recortes solapados")
    if code == "orientation":
        return gettext("Orientación dudosa: comprueba si alguna foto está girada")
    if code == "split":
        return gettext("Fotos pegadas separadas automáticamente: comprueba los recortes")
    if code == "duplicate":
        return gettext("Posible duplicado de la foto %(photo)s") % {"photo": reason.get("photo")}
    # The lid left in the corners of a crop (docs/spec/rounded-corners.md).
    if code == "corners_large":
        return gettext("Hay mucho fondo dentro del recorte: revisa el recorte")
    if code == "corners_face":
        return gettext("Una esquina rellenada toca una cara: revísala")
    # Scanned with the phone (docs/spec/mobile-scan.md).
    if code == "mobile_unsplit":
        return gettext("No se han podido separar las fotos de la página")
    if code == "mobile_glare":
        return gettext("Queda brillo sin quitar en el %(percent)s %% de la foto") % {
            "percent": reason.get("percent")
        }
    return str(code)


class PhotoQuerySet(models.QuerySet):
    def active(self):
        """Not discarded, whether or not its scan has been reviewed: for the worker and
        the administration, which also handle the photos waiting in the review queue."""
        return self.filter(discarded=False)

    def visible(self):
        """Photos in the catalogue: not discarded and from a scan an administrator has
        accepted in the review queue (docs/spec/administration.md)."""
        return self.filter(discarded=False, scan__reviewed=True)

    # Accepted events (PhotoEvent): through a subquery, so a photo never comes twice.
    def with_event(self, event_type, description):
        """Photos with this event: the type and the description (any case and spacing)."""
        events = PhotoEvent.objects.filter(
            event_type=event_type, description_key=event_key(description)
        )
        return self.filter(pk__in=events.values("photo_id"))

    def with_event_type(self, event_type):
        return self.filter(
            pk__in=PhotoEvent.objects.filter(event_type=event_type).values("photo_id")
        )

    def with_event_types(self, event_types):
        """Photos with every one of these types («Vacaciones» and «Cumpleaños»)."""
        photos = self
        for event_type in event_types:
            photos = photos.with_event_type(event_type)
        return photos

    def with_any_event(self):
        return self.filter(pk__in=PhotoEvent.objects.values("photo_id"))


class PhotoManager(models.Manager.from_queryset(PhotoQuerySet)):
    def get_queryset(self):
        # The scene fingerprint is only read by the suggestions index, never by the pages.
        return super().get_queryset().defer("scene_embedding", "scene_v2", "background_v2")


class Photo(models.Model):
    class Status(models.TextChoices):
        # «Por catalogar» also covers the old «En curso» (change-photo-status-merge.md).
        PENDING = "pending", _("Por catalogar")
        CATALOGED = "cataloged", _("Catalogada")

    class DatePrecision(models.TextChoices):
        EXACT = "exact", _("Fecha exacta")
        YEAR = "year", _("Año")
        DECADE = "decade", _("Década")

    class ColorMode(models.TextChoices):
        COLOR = "color", _("Color")
        SEPIA = "sepia", _("Sepia")
        TINTED = "tinted", _("Monocromo tintado")
        GRAYSCALE = "grayscale", _("Blanco y negro")
        UNKNOWN = "unknown", _("Desconocido")

    scan = models.ForeignKey(Scan, on_delete=models.CASCADE, related_name="photos")
    file_name = models.CharField(_("fichero"), max_length=255)
    index = models.PositiveSmallIntegerField(_("índice"))
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    angle = models.FloatField(_("ángulo"), default=0)
    # Rotated rectangle in scan pixels, used to match photos when a scan is reprocessed.
    crop_rect = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    discarded = models.BooleanField(_("recorte descartado"), default=False, db_index=True)
    # Clockwise degrees (0/90/180/270) already applied to the file, and still to apply.
    rotation = models.PositiveSmallIntegerField(_("giro aplicado"), default=0)
    pending_rotation = models.PositiveSmallIntegerField(_("giro pendiente"), default=0)
    # Crop requested from the editor ({cx, cy, w, h, angle} in scan pixels), applied by
    # the worker. Once applied, crop_manual keeps it when the scan is reprocessed.
    pending_crop = models.JSONField(null=True, blank=True)
    crop_manual = models.BooleanField(_("recorte manual"), default=False)
    # Perspective crop: 4 scan points (TL, TR, BR, BL of the unturned photo), or None.
    crop_quad = models.JSONField(null=True, blank=True)

    # The scanner lid left in the rounded corners of the crop (rounded-corners.md): left as
    # it is (default) or filled with the local AI, only when asked. «Recortar» is no longer
    # offered; it stays so older photos can be read.
    class CornersMode(models.TextChoices):
        FILL = "fill", _("Rellenar")
        CROP = "crop", _("Recortar")
        KEEP = "keep", _("Dejar como están")

    corners_mode = models.CharField(
        _("esquinas"), max_length=4, choices=CornersMode.choices, default=CornersMode.KEEP
    )
    # {"radius", "rounded", "area", "filled_with": "lama"|"pending"|"telea" (older)|None,
    # "pending": True while LaMa is missing, "version"} or {}
    # without gaps; "large" when they were too many to fill, "shrink" in crop mode and
    # "full_rect", the crop before shrinking it.
    corners = models.JSONField(default=dict, blank=True)
    # Bumped whenever the image file changes (rotation, crop): busts browser caches.
    image_version = models.PositiveIntegerField(default=0)
    # Placeholder while the image loads (docs/spec/ui.md, «Imágenes»): its average colour
    # (#rrggbb, toned down) and a 16 px WebP preview as a data URI (empty with vetoed
    # faces). The worker makes them from the 400 px thumbnail for `ph_version`.
    ph_color = models.CharField(max_length=7, blank=True, editable=False)
    ph_hint = models.TextField(blank=True, editable=False)
    ph_version = models.PositiveIntegerField(null=True, blank=True, editable=False)

    # The version every screen shows (docs/spec/display.md): the newest colour one, else the
    # restored one, else the original. Written only by catalog/services/display.py.
    class DisplayKind(models.TextChoices):
        COLOR = "color", _("Color")
        RESTORED = "restored", _("Restaurada")
        ORIGINAL = "original", _("Original")

    display_kind = models.CharField(
        max_length=10, choices=DisplayKind.choices, default=DisplayKind.ORIGINAL, editable=False
    )
    display_variant = models.ForeignKey(
        "PhotoVariant",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        editable=False,
    )
    display_stamp = models.CharField(max_length=60, blank=True, editable=False)
    # Perceptual hash (dHash, 64 bits as hex) to spot re-scans and recompressed copies.
    phash = models.CharField(max_length=16, blank=True, db_index=True)
    duplicate_of = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="possible_duplicates",
        verbose_name=_("posible duplicado de"),
    )
    # Another photo of the same scan that the last manual crop covers almost entirely (a
    # photo the detection split in two): the photo view suggests deleting it. Help only.
    crop_covers = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name=_("recorte que cubre a"),
    )
    # Scene fingerprint (MobileNetV2, 1280 float16, L2-normalized) and what the paper print
    # looks like (colour, tone, shape, border, size). Only used for suggestions (spec 3.7).
    scene_embedding = models.BinaryField(null=True, blank=True, editable=False)
    print_features = models.JSONField(null=True, blank=True, editable=False)
    # DINOv2-small fingerprints (docs/spec/event-matching.md, 1.1): the whole scene (CLS
    # token) and the background without people (mean of the patches off the people), 384
    # float16 each, L2-normalised; `background_v2` stays empty when too little is left.
    scene_v2 = models.BinaryField(null=True, blank=True, editable=False)
    background_v2 = models.BinaryField(null=True, blank=True, editable=False)
    # Variance of the Laplacian on a 400 px wide copy (higher = sharper). Memory videos.
    sharpness = models.FloatField(null=True, blank=True, editable=False)
    # Colour mode (docs/spec/colorize.md). Empty metrics mean "not classified yet".
    color_mode = models.CharField(
        _("modo de color"),
        max_length=10,
        choices=ColorMode.choices,
        default=ColorMode.UNKNOWN,
        db_index=True,
    )
    color_metrics = models.JSONField(null=True, blank=True, editable=False)
    color_mode_manual = models.BooleanField(_("modo de color corregido a mano"), default=False)
    # Faded, with a cast or many specks (docs/spec/restore.md, «Detección automática»).
    needs_restore = models.BooleanField(_("para restaurar"), default=False, db_index=True)

    # Accepted cataloging values (set only by the voting service). The events are in
    # PhotoEvent (`photo.events`): a photo may have several (docs/spec/multiple-events.md).
    date_precision = models.CharField(max_length=10, choices=DatePrecision.choices, blank=True)
    date_value = models.DateField(null=True, blank=True)
    location = models.ForeignKey(
        "Location", null=True, blank=True, on_delete=models.PROTECT, related_name="photos"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    catalog_changed_at = models.DateTimeField(null=True, blank=True)

    objects = PhotoManager()

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["scan", "index"], name="unique_photo_index_per_scan")
        ]

    def __str__(self):
        return gettext("Foto %(id)s") % {"id": self.pk}

    @property
    def in_catalog(self):
        """Like `Photo.objects.visible()`: not discarded and its scan accepted."""
        return not self.discarded and self.scan.reviewed

    @property
    def decade(self):
        return self.date_value.year // 10 * 10 if self.date_value else None

    def date_label(self):
        if not self.date_value:
            return ""
        if self.date_precision == self.DatePrecision.DECADE:
            return gettext("Década de %(decade)s") % {"decade": self.decade}
        if self.date_precision == self.DatePrecision.YEAR:
            return str(self.date_value.year)
        return formats.date_format(self.date_value, "SHORT_DATE_FORMAT")

    def date_short(self):
        """The date in a few characters, for the immersive view: «12 jun 1985», «1985» or
        «años 80» («12 Jun 1985», «1980s» in English)."""
        if not self.date_value:
            return ""
        if self.date_precision == self.DatePrecision.DECADE:
            return short_decade(self.decade)
        if self.date_precision == self.DatePrecision.YEAR:
            return str(self.date_value.year)
        # Translators: Django date format of a short date: «12 jun 1985» (b: lower-case month
        # abbreviation, M: capitalised), see https://docs.djangoproject.com/en/stable/ref/templates/builtins/#date
        return formats.date_format(self.date_value, pgettext("short date format", "j b Y"))

    def date_long(self):
        """The date in words, for the title of the short one: «12 de junio de 1985»."""
        if not self.date_value:
            return ""
        if self.date_precision == self.DatePrecision.EXACT:
            return formats.date_format(self.date_value, "DATE_FORMAT")
        return self.date_label()

    def thumb_width(self, size):
        return min(size, self.width)


class PhotoAddition(models.Model):
    """A photo an administrator marked by hand on a scan because the detection missed it
    (docs/spec/scanner.md, «Añadir una foto a mano»). The web records it; the worker cuts
    the photo from the original and creates it."""

    scan = models.ForeignKey(Scan, on_delete=models.CASCADE, related_name="additions")
    # Scan pixels: a rectangle {cx, cy, w, h, angle} or a perspective crop {quad}.
    crop = models.JSONField()
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True)
    photo = models.ForeignKey(
        Photo, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    error = models.CharField(max_length=200, blank=True)
    # «Rellenar esquinas redondeadas con IA», ticked in the editor.
    corners_fill = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.scan} +{self.pk}"


class PhotoStory(models.Model):
    """The story of a photo told by voice (or written) by someone of the family
    (docs/spec/voice-stories.md). Not voted: it is the testimony of whoever tells it."""

    class Status(models.TextChoices):
        PROCESSING = "processing", _("Procesando")
        READY = "ready", _("Lista")
        FAILED = "failed", _("Con error")
        # Cut from a visit (docs/spec/visits.md) and not accepted in its review yet: in no
        # list, for anyone, until then.
        DRAFT = "draft", _("Por revisar")

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="stories")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="photo_stories",
    )
    # Someone of the catalogue who tells it, recorded by the author (a grandmother).
    told_by = models.ForeignKey(
        "Person", null=True, blank=True, on_delete=models.SET_NULL, related_name="told_stories"
    )
    audio_key = models.CharField(max_length=200, blank=True)  # stories/<uuid>.m4a
    # The file received, waiting in STORIES_INCOMING_DIR for the worker (kept on failure,
    # so it can be retried).
    incoming_name = models.CharField(max_length=200, blank=True)
    duration_seconds = models.FloatField(null=True, blank=True)
    text = models.TextField(blank=True)
    persons = models.ManyToManyField("Person", blank=True, related_name="mentioned_in_stories")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PROCESSING)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    ready_at = models.DateTimeField(null=True, blank=True, db_index=True)  # for the digests

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.photo} · {self.pk}"

    @property
    def has_audio(self):
        return bool(self.audio_key or self.incoming_name)


class LifePrecision(models.TextChoices):
    """Precision of a person's birth or death date (docs/spec/life-dates.md)."""

    DAY = "day", _("Día")
    MONTH = "month", _("Mes")
    YEAR = "year", _("Año")
    DECADE = "decade", _("Década")


class NowPhoto(models.Model):
    """A photo taken today from the same spot as an old one, aligned with it to compare
    them (docs/spec/then-and-now.md). Belongs to the old photo: not catalogued."""

    class Alignment(models.TextChoices):
        AUTO = "auto", _("Automática")
        MANUAL = "manual", _("A mano")
        NONE = "none", _("Sin alinear")

    class Status(models.TextChoices):
        PROCESSING = "processing", _("Procesando")
        READY = "ready", _("Lista")
        FAILED = "failed", _("Con error")

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="now_photos")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    taken_at = models.DateField(null=True, blank=True)  # EXIF date, else the upload's
    incoming_name = models.CharField(max_length=200, blank=True)  # waiting for the worker
    original_key = models.CharField(max_length=200, blank=True)  # now/<uuid>.jpg (no EXIF)
    aligned_key = models.CharField(max_length=200, blank=True)  # same size as the old photo
    share_key = models.CharField(max_length=200, blank=True)  # both side by side, labelled
    video_key = models.CharField(max_length=200, blank=True)  # 6–8 s wipe and fade
    homography = models.JSONField(null=True, blank=True)  # now photo → old photo (3×3)
    alignment = models.CharField(max_length=8, choices=Alignment.choices, blank=True)
    # 4 + 4 points marked by hand (old photo, now photo), waiting to be applied.
    manual_points = models.JSONField(null=True, blank=True)
    latitude = models.FloatField(null=True, blank=True)  # from the EXIF; never kept in files
    longitude = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PROCESSING)
    error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-taken_at", "-created_at", "-id"]

    def __str__(self):
        return f"{self.photo} · {self.pk}"


class LifeDateReview(models.Model):
    """A photo whose date does not fit who is in it, marked as reviewed by an
    administrator (docs/spec/life-dates.md, «Fechas incoherentes»)."""

    photo = models.OneToOneField(Photo, on_delete=models.CASCADE, related_name="life_review")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return str(self.photo)


class FaceAge(models.Model):
    """Apparent age of a face, estimated once by the optional age model (life-dates.md)."""

    face = models.OneToOneField("Face", on_delete=models.CASCADE, related_name="apparent_age")
    low = models.PositiveSmallIntegerField()
    high = models.PositiveSmallIntegerField()
    confidence = models.FloatField()
    model_version = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.face_id}: {self.low}-{self.high}"


class PersonQuerySet(models.QuerySet):
    def active(self):
        return self.filter(merged_into__isnull=True)


class Person(models.Model):
    display_name = models.CharField(_("nombre a mostrar"), max_length=150, db_index=True)
    # Goes before the name: "Tito" (services.person_details).
    honorific = models.CharField(_("honorífico"), max_length=50, blank=True)
    # A pet (spec 5.16): no face suggestions (the model is for human faces), no family
    # tree, only «Mascota de» relationships.
    is_pet = models.BooleanField(_("mascota"), default=False)

    class Sex(models.TextChoices):
        FEMALE = "female", _("Femenino")
        MALE = "male", _("Masculino")

    # "" = «Sin indicar»: the generic relationship labels are used (family-tree.md).
    sex = models.CharField(_("sexo"), max_length=6, choices=Sex.choices, blank=True)
    # Where `sex` came from: "manual" | "honorific" | "names" | "ai" (an AI suggestion,
    # never applied: `known_sex` ignores it). A manual one is never overwritten.
    sex_source = models.CharField(max_length=10, blank=True)
    notes = models.TextField(_("notas"), blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_persons",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # True while the person only exists because of an open proposal.
    is_provisional = models.BooleanField(default=False)
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="merged_persons"
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="person",
    )
    # Face chosen as main photo; when empty or no longer valid, the largest face is used.
    avatar_face = models.ForeignKey(
        "Face", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Life dates (docs/spec/life-dates.md), accepted by vote: the start of the period
    # (1 January of a year, of a decade…) and its precision.
    birth_date = models.DateField(_("nacimiento"), null=True, blank=True)
    birth_precision = models.CharField(max_length=10, choices=LifePrecision.choices, blank=True)
    death_date = models.DateField(_("fallecimiento"), null=True, blank=True)
    death_precision = models.CharField(max_length=10, choices=LifePrecision.choices, blank=True)
    # «Mantener» in «Limpiar personas» (docs/spec/delete-persons.md): never a candidate again.
    keep = models.BooleanField(_("mantener"), default=False)
    keep_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    keep_at = models.DateTimeField(null=True, blank=True)

    objects = PersonQuerySet.as_manager()

    class Meta:
        ordering = ["display_name", "id"]

    def __str__(self):
        return self.shown_name

    def save(self, *args, **kwargs):
        if self._state.adding and not self.sex and self.sex_source != "manual":
            from catalog.services import person_sex  # the service imports the models

            person_sex.fill(self)  # «Tita Toñi», «María José»… (family-tree.md)
        super().save(*args, **kwargs)

    @property
    def known_sex(self):
        """The sex used for labels: an AI suggestion does not count until reviewed."""
        return "" if self.sex_source == "ai" else self.sex

    @property
    def shown_name(self):
        """Name shown everywhere in the interface: honorific + name ("Tito Paco").

        Name matching uses `display_name` alone.
        """
        return f"{self.honorific} {self.display_name}" if self.honorific else self.display_name

    def resolved(self):
        """Follow merges to the surviving person."""
        person = self
        seen = set()
        while person.merged_into_id and person.pk not in seen:
            seen.add(person.pk)
            person = person.merged_into
        return person


class PersonVeto(models.Model):
    """A person a user does not want to see (docs/spec/vetoes.md).

    Only for that user: the person leaves the tree, lists, quiz and videos, and their
    faces are blurred in every image served to them. Nobody else is affected.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vetoes"
    )
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="vetoes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["user", "person"], name="unique_person_veto")
        ]

    def __str__(self):
        return f"{self.user} ✕ {self.person}"


class Face(models.Model):
    class Source(models.TextChoices):
        AUTO = "auto", _("Automática")
        MANUAL = "manual", _("Manual")

    class Status(models.TextChoices):
        ACTIVE = "active", _("Activa")
        PROPOSED = "proposed", _("Propuesta")  # drawn manually, add_face proposal still open
        REMOVED = "removed", _("Falso positivo")
        REJECTED = "rejected", _("Rechazada")

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="faces")
    x = models.PositiveIntegerField()
    y = models.PositiveIntegerField()
    w = models.PositiveIntegerField()
    h = models.PositiveIntegerField()
    score = models.FloatField(null=True, blank=True)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.AUTO)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_faces",
    )
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="faces"
    )
    # SFace feature vector (128 float32, L2-normalized); computed by the worker.
    embedding = models.BinaryField(null=True, blank=True, editable=False)
    # The clothes under a named face (event-matching.md, 1.1): DINOv2 CLS of the box under
    # the chin (384 float16) and its mean Lab colour; only faces wider than 40 px.
    clothing_embedding = models.BinaryField(null=True, blank=True, editable=False)
    clothing_color = models.JSONField(null=True, blank=True, editable=False)
    # The face's «look» (photo-date-estimate.md, 2): DINOv2 CLS of the face with a 60 %
    # margin (hair, neck), 384 float16, L2-normalised; keeps age, hairstyle and glasses.
    # look_version: the model it came from ("skip:…" when the face is not usable).
    look_embedding = models.BinaryField(null=True, blank=True, editable=False)
    look_version = models.CharField(max_length=60, blank=True, default="", editable=False)
    # YuNet's 5 points (eyes, nose tip, mouth corners) as [[x, y], ...] in photo pixels,
    # computed with the embedding: null = not computed yet, [] = not found. Memory videos.
    landmarks = models.JSONField(null=True, blank=True, editable=False)
    # Variance of the Laplacian of the aligned 112x112 face (higher = sharper).
    sharpness = models.FloatField(null=True, blank=True, editable=False)
    # A face without a name nobody will catalogue (docs/spec/delete-persons.md): never
    # suggested, counts as resolved. A name accepted for it clears the flag.
    ignored = models.BooleanField(default=False, db_index=True)
    ignored_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    ignored_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["photo", "x", "id"]

    def __str__(self):
        return gettext("Cara %(id)s de %(photo)s") % {"id": self.pk, "photo": self.photo}

    @property
    def is_visible(self):
        return self.status in (self.Status.ACTIVE, self.Status.PROPOSED)

    def as_percent(self):
        """Box as percentages of the photo size, for CSS overlays."""
        pw, ph = self.photo.width, self.photo.height
        return {
            "left": 100 * self.x / pw,
            "top": 100 * self.y / ph,
            "width": 100 * self.w / pw,
            "height": 100 * self.h / ph,
        }


class EventTypeQuerySet(models.QuerySet):
    def enabled(self):
        return self.filter(active=True, is_provisional=False)


class EventType(models.Model):
    name = models.CharField(_("nombre"), max_length=100, unique=True)
    # Optional English name for the interface.
    name_en = models.CharField(_("nombre en inglés"), max_length=100, blank=True)
    # Created by a user's "Other…" proposal; permanent once that proposal is accepted.
    is_provisional = models.BooleanField(_("pendiente de votación"), default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_event_types",
        verbose_name=_("propuesto por"),
    )
    active = models.BooleanField(_("activo"), default=True)
    order = models.PositiveSmallIntegerField(_("orden"), default=0)
    # Automatic theme videos of the type (docs/spec/videos.md, 9): off for catch-all types
    # («Misceláneo»); by hand they can still be made, and its events still get theirs.
    auto_theme_videos = models.BooleanField(
        _("Hacer vídeos automáticos de este tipo"),
        default=True,
        help_text=_(
            "Si se desmarca, no se hacen vídeos automáticos de esta temática (sí a mano, y "
            "los de sus eventos siguen como siempre)."
        ),
    )

    # A catch-all type («Misceláneo», photo-suggestions.md): its events are not specific,
    # and accepting a specific event on a photo whose only event is one replaces it.
    is_catch_all = models.BooleanField(
        _("Tipo cajón de sastre"),
        default=False,
        help_text=_(
            "Como «Misceláneo»: sus eventos no son concretos y, al aceptar un evento concreto "
            "en una foto que solo tiene uno de este tipo, lo sustituye."
        ),
    )

    class Subjects(models.IntegerChoices):
        NONE = 0, _("Ninguna (descripción libre)")
        ONE = 1, _("Una persona")
        TWO = 2, _("Dos personas")

    # Events of somebody (docs/spec/events.md): the description is made from the persons
    # chosen («Cumpleaños de Carmen», «Boda de Luis y Ana»), never typed.
    subjects = models.PositiveSmallIntegerField(
        _("protagonistas"),
        choices=Subjects.choices,
        default=Subjects.NONE,
        help_text=_("Si el evento es de una o dos personas, se eligen en lugar de escribirlo."),
    )

    objects = EventTypeQuerySet.as_manager()

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.localized_name

    @property
    def localized_name(self):
        if self.name_en and (get_language() or "").startswith("en"):
            return self.name_en
        return self.name


def event_key(description):
    """What makes two descriptions the same event: no surrounding spaces, any case."""
    return " ".join((description or "").split()).casefold()


class PhotoEvent(models.Model):
    """An accepted event of a photo (docs/spec/multiple-events.md): a photo has from 0 to
    PHOTO_MAX_EVENTS of them, one per type except for types with protagonists."""

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="events")
    event_type = models.ForeignKey(EventType, on_delete=models.PROTECT, related_name="photo_events")
    description = models.CharField(max_length=255, blank=True)
    # event_key(description), kept so lookups match the same way on SQLite and PostgreSQL.
    description_key = models.CharField(max_length=255, blank=True, db_index=True)
    proposal = models.ForeignKey(
        "Proposal", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    accepted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["event_type__order", "accepted_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["photo", "event_type", "description_key"], name="unique_photo_event"
            )
        ]

    def __str__(self):
        return (
            f"{self.event_type} — {self.description}" if self.description else str(self.event_type)
        )

    def save(self, *args, **kwargs):
        self.description_key = event_key(self.description)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "description" in update_fields:
            kwargs["update_fields"] = {*update_fields, "description_key"}
        super().save(*args, **kwargs)


class FaceCandidateSkip(models.Model):
    """«No es <persona>» on a person's page (fix-face-candidates-quality.md, 6): that face
    is never offered for that person again, to anyone."""

    person = models.ForeignKey("Person", on_delete=models.CASCADE, related_name="+")
    face = models.ForeignKey("Face", on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["person", "face"], name="unique_face_candidate_skip")
        ]

    def __str__(self):
        return f"{self.face_id} ≠ {self.person_id}"


class EventCandidateSkip(models.Model):
    """«No son de este evento» on an event's page (docs/spec/event-matching.md, 3.2): the
    photo is not suggested to that event again."""

    event_type = models.ForeignKey(EventType, on_delete=models.CASCADE, related_name="+")
    description_key = models.CharField(max_length=255, blank=True)
    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="+")
    skipped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["event_type", "description_key", "photo"], name="unique_event_skip"
            )
        ]

    def __str__(self):
        return f"{self.photo_id} ∉ {self.event_type_id}:{self.description_key}"


class PhotoEventPerson(models.Model):
    """A protagonist of an accepted event of a photo, in order («Luis» y «Ana»)."""

    photo_event = models.ForeignKey(PhotoEvent, on_delete=models.CASCADE, related_name="people")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="event_roles")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["photo_event", "position"]
        constraints = [
            models.UniqueConstraint(
                fields=["photo_event", "position"], name="unique_event_person_position"
            )
        ]

    def __str__(self):
        return f"{self.photo_event_id} · {self.person}"


class EventLinkSkip(models.Model):
    """«Dejar así» in «Eventos sin protagonistas»: an old free-text event an administrator
    reviewed and left without protagonists («Cumpleaños de la abuela»: nobody knows who)."""

    event_type = models.ForeignKey(EventType, on_delete=models.CASCADE, related_name="+")
    description_key = models.CharField(max_length=255)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["event_type", "description_key"], name="unique_event_link_skip"
            )
        ]

    def __str__(self):
        return f"{self.event_type} — {self.description_key}"


class LocationQuerySet(models.QuerySet):
    def enabled(self):
        return self.filter(active=True, is_provisional=False, merged_into__isnull=True)


class Location(models.Model):
    """A place where photos were taken, as free text ("Casa de Los Tarantos")."""

    name = models.CharField(_("nombre"), max_length=150)
    # Accent- and case-insensitive key (services.names.name_key): one location per key.
    name_key = models.CharField(max_length=150, unique=True)
    active = models.BooleanField(_("activa"), default=True)
    # Created by a proposal; permanent once that proposal is accepted.
    is_provisional = models.BooleanField(_("pendiente de votación"), default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_locations",
        verbose_name=_("propuesta por"),
    )
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="merged_locations"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # Map (spec section 5.15): free text town and a point set by an administrator.
    locality = models.CharField(_("localidad"), max_length=150, blank=True)
    latitude = models.FloatField(_("latitud"), null=True, blank=True)
    longitude = models.FloatField(_("longitud"), null=True, blank=True)

    objects = LocationQuerySet.as_manager()

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name

    @property
    def is_placed(self):
        """On the map: it has a point."""
        return self.latitude is not None and self.longitude is not None

    def resolved(self):
        """Follow merges to the surviving location."""
        location = self
        seen = set()
        while location.merged_into_id and location.pk not in seen:
            seen.add(location.pk)
            location = location.merged_into
        return location


class Proposal(models.Model):
    class Kind(models.TextChoices):
        FACE_IDENTITY = "face_identity", _("Identidad de cara")
        EVENT = "event", _("Evento")
        DATE = "date", _("Fecha")
        LOCATION = "location", _("Ubicación")
        ADD_FACE = "add_face", _("Nueva cara")
        REMOVE_FACE = "remove_face", _("Falso positivo")
        # About a person, not a photo (docs/spec/life-dates.md): `person` is who, no photo.
        PERSON_BIRTH = "person_birth", _("Fecha de nacimiento")
        PERSON_DEATH = "person_death", _("Fecha de fallecimiento")

    class Status(models.TextChoices):
        OPEN = "open", _("Abierta")
        ACCEPTED = "accepted", _("Aceptada")
        REJECTED = "rejected", _("Rechazada")
        SUPERSEDED = "superseded", _("Sustituida")
        # Its person was deleted (docs/spec/delete-persons.md); its votes stay as history.
        CANCELLED = "cancelled", _("Anulada")

    class EventAction(models.TextChoices):
        ADD = "add", _("Añadir")
        REPLACE = "replace", _("Cambiar")
        REMOVE = "remove", _("Quitar")

    # Empty only in proposals about a person (their birth or death date).
    photo = models.ForeignKey(
        Photo, null=True, blank=True, on_delete=models.CASCADE, related_name="proposals"
    )
    face = models.ForeignKey(
        Face, null=True, blank=True, on_delete=models.CASCADE, related_name="proposals"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    # Kind-specific payload (event description, date parts, face box...).
    value = models.JSONField(default=dict, blank=True)
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="proposals"
    )
    event_type = models.ForeignKey(
        EventType, null=True, blank=True, on_delete=models.PROTECT, related_name="proposals"
    )
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.PROTECT, related_name="proposals"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="proposals"
    )
    created_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.OPEN, db_index=True
    )
    # Event proposals (docs/spec/multiple-events.md): add an event, change one or remove one.
    event_action = models.CharField(
        max_length=10, choices=EventAction.choices, default=EventAction.ADD
    )
    target_event = models.ForeignKey(
        PhotoEvent, null=True, blank=True, on_delete=models.SET_NULL, related_name="proposals"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="forced_decisions",
        help_text=_("Administrador que forzó la decisión, si la hubo."),
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} #{self.pk} ({self.get_status_display()})"

    @property
    def is_open(self):
        return self.status == self.Status.OPEN

    @property
    def about_person(self):
        """A person's birth or death date: there is no photo."""
        return self.kind in (self.Kind.PERSON_BIRTH, self.Kind.PERSON_DEATH)

    @property
    def in_review(self):
        """A new event type or location: an administrator decides it, not the votes."""
        if self.kind == self.Kind.EVENT and self.event_type_id:
            return self.event_type.is_provisional
        if self.kind == self.Kind.LOCATION and self.location_id:
            return self.location.is_provisional
        return False

    def event_label(self):
        """«Boda — Boda de Luis y Ana»: the event of an event proposal, without its action."""
        name = str(self.event_type) if self.event_type else self.value.get("event_name", "?")
        description = self.value.get("description")
        return f"{name} — {description}" if description else name

    def label(self):
        """Human readable value in the active language."""
        if self.kind == self.Kind.FACE_IDENTITY:
            return self.person.shown_name if self.person else gettext("(persona eliminada)")
        if self.kind == self.Kind.EVENT:
            event = self.event_label()
            if self.event_action == self.EventAction.REMOVE:
                return gettext("Quitar el evento %(event)s") % {"event": event}
            if self.event_action == self.EventAction.REPLACE:
                return gettext("Cambiar el evento por %(event)s") % {"event": event}
            return event
        if self.kind == self.Kind.DATE:
            return date_label(self.value)
        if self.kind in (self.Kind.PERSON_BIRTH, self.Kind.PERSON_DEATH):
            from catalog.services import life_dates

            return life_dates.value_label(self.value)
        if self.kind == self.Kind.LOCATION:
            return self.location.name if self.location else self.value.get("location_name", "?")
        if self.kind == self.Kind.ADD_FACE:
            return gettext("Añadir esta cara")
        if self.kind == self.Kind.REMOVE_FACE:
            return gettext("No es una cara")
        return ""


def short_decade(decade):
    """«años 80» in Spanish, «1980s» in English: each language says how many digits of the
    year it keeps, so both texts can be translated with the same placeholder."""
    # Translators: how many digits of the decade's year the short decade keeps: 2 for
    # «años 80», 4 for «1980s».
    digits = pgettext("short decade digits", "2")
    digits = int(digits) if digits.isdigit() and int(digits) > 0 else 2
    # Translators: a short decade; %(year)s is the decade's year with the digits above.
    return gettext("años %(year)s") % {"year": str(decade)[-digits:]}


def date_label(value):
    precision = value.get("precision")
    if precision == Photo.DatePrecision.DECADE:
        return gettext("Década de %(decade)s") % {"decade": value.get("year")}
    if precision == Photo.DatePrecision.YEAR:
        return str(value.get("year"))
    if precision == Photo.DatePrecision.EXACT:
        day = datetime.date(value["year"], value["month"], value["day"])
        return formats.date_format(day, "SHORT_DATE_FORMAT")
    return ""


class Vote(models.Model):
    UP = 1
    DOWN = -1
    VALUE_CHOICES = [(UP, _("A favor")), (DOWN, _("En contra"))]

    proposal = models.ForeignKey(Proposal, on_delete=models.CASCADE, related_name="votes")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="votes"
    )
    value = models.SmallIntegerField(choices=VALUE_CHOICES)
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["proposal", "user"], name="unique_vote_per_user")
        ]

    def __str__(self):
        return f"{self.user} {'+1' if self.value > 0 else '-1'} #{self.proposal_id}"


class CatalogSettings(models.Model):
    """Singleton with thresholds editable from the administration screen."""

    vote_min_approvals = models.PositiveSmallIntegerField(_("votos mínimos"), default=2)
    vote_approval_ratio = models.FloatField(_("proporción mínima a favor"), default=0.66)
    # Sharpness below which a face is not used for «Puede que aparezca en» (the 20th
    # percentile of accepted faces, measured by `face_candidates_eval --write-sharpness`;
    # the FACE_CANDIDATE_MIN_SHARPNESS setting wins over it). None: not measured yet.
    face_candidate_min_sharpness = models.FloatField(null=True, blank=True)
    # Share of «alta» date estimates within ±1 year in `date_estimate_eval --write`
    # (photo-date-estimate.md, 4): «Proponer <año>» is primary only from 0.7. None: not run.
    date_estimate_high_hits = models.FloatField(null=True, blank=True)

    class Meta:
        verbose_name = _("ajustes")

    def __str__(self):
        return gettext("Ajustes del catálogo")

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(
            pk=1,
            defaults={
                "vote_min_approvals": settings.VOTE_MIN_APPROVALS,
                "vote_approval_ratio": settings.VOTE_APPROVAL_RATIO,
            },
        )
        return obj


class Upload(models.Model):
    """An image uploaded from the web, waiting in the inbox for the worker."""

    class Kind(models.TextChoices):
        SCAN = "scan", _("Escaneo con varias fotos")
        SINGLE = "single", _("Foto suelta")
        # docs/spec/mobile-scan.md: several shots fused by the worker.
        MOBILE_SINGLE = "mobile_single", _("Foto suelta con el móvil")
        MOBILE_PAGE = "mobile_page", _("Página de álbum con el móvil")

    class Status(models.TextChoices):
        PENDING = "pending", _("En cola")
        PROCESSED = "processed", _("Procesada")
        DUPLICATE = "duplicate", _("Ya estaba subida")
        FAILED = "failed", _("Error al procesar")

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="uploads"
    )
    original_name = models.CharField(max_length=255)
    stored_name = models.CharField(max_length=255, unique=True)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.SCAN)
    sha256 = models.CharField(max_length=64, db_index=True)
    size = models.PositiveBigIntegerField()
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    scan = models.ForeignKey(
        Scan, null=True, blank=True, on_delete=models.SET_NULL, related_name="uploads"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # What the worker did differently from what was asked: "camera_single" (a file from a
    # camera) or "small_single" (too small to be a scanned page), uploaded as a scan and
    # treated as a single photo (its kind is changed too).
    notice = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.original_name

    def notice_text(self):
        if self.notice == "camera_single":
            return _("Se ha tratado como foto suelta: el archivo viene de una cámara")
        if self.notice == "small_single":
            return _("Se ha tratado como foto suelta: es demasiado pequeña para ser un escaneo")
        return ""


class FileCleanup(models.Model):
    """Files to remove (or move) after a deletion in the web.

    The web container cannot write photos or scans: it deletes the database rows
    and leaves these tasks for the worker.
    """

    class Kind(models.TextChoices):
        PHOTO = "photo", "photo"  # photo JPG and its thumbnails, by file name
        PREVIEW = "preview", "preview"  # scan preview, by sha256
        ORIGINAL = "original", "original"  # scans/processed/<name> → scans/deleted/
        VIDEO = "video", "video"  # memory video or thumbnail, by storage key
        STORY = "story", "story"  # audio of a voice story, by storage key
        NOW = "now", "now"  # file of a «then and now» photo (and its thumbnails), by key
        VISIT = "visit", "visit"  # full recording of a visit, by storage key

    kind = models.CharField(max_length=10, choices=Kind.choices)
    name = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.kind}:{self.name}"


# ---------------------------------------------------------------------------
# Colorized versions of monochrome photos (docs/spec/colorize.md, 3.3 and 3.4)
# ---------------------------------------------------------------------------


class PhotoVariant(models.Model):
    """A regenerable derivative of a photo (never the original), e.g. its colorized version.

    The image lives in the photos volume under `image_key` (catalog/services/
    variant_storage.py), with thumbnails like a photo's.
    """

    class Kind(models.TextChoices):
        COLORIZED = "colorized", _("Coloreada")
        RESTORED = "restored", _("Restaurada")  # docs/spec/restore.md

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="variants")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.COLORIZED)
    engine = models.CharField(_("motor"), max_length=30)
    options = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="photo_variants",
    )
    created_at = models.DateTimeField(default=timezone.now)
    image_key = models.CharField(max_length=255)
    # The image as the engine gave it, before the eyes were corrected (eye-color.md, 3):
    # every correction starts from it. Empty while no correction was applied.
    raw_key = models.CharField(max_length=255, blank=True)
    size = models.PositiveBigIntegerField(default=0)  # image plus thumbnails, in bytes

    class Meta:
        ordering = ["photo_id", "kind", "engine"]
        constraints = [
            models.UniqueConstraint(
                fields=["photo", "kind", "engine"], name="unique_variant_per_photo_kind_engine"
            )
        ]

    def __str__(self):
        return f"{self.photo_id}:{self.kind}:{self.engine}"


class MissingThumbnail(models.Model):
    """A photo or variant with a thumbnail missing: the worker makes them again
    (catalog/services/thumbnails.py). Until then the views serve the other size."""

    photo = models.ForeignKey(
        Photo, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    variant = models.ForeignKey(
        PhotoVariant, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["photo"], condition=models.Q(photo__isnull=False), name="one_missing_photo"
            ),
            models.UniqueConstraint(
                fields=["variant"],
                condition=models.Q(variant__isnull=False),
                name="one_missing_variant",
            ),
        ]

    def __str__(self):
        return f"photo={self.photo_id} variant={self.variant_id}"


class ColorizeEngineBenchmark(models.Model):
    """How long a colorize engine takes and how much memory it uses on this machine
    (docs/spec/colorize-engines.md, «Control de recursos»): one row per measurement; the
    latest of the engine's current model version decides whether it is offered."""

    engine = models.CharField(max_length=40, db_index=True)
    model_version = models.CharField(max_length=80)
    seconds = models.FloatField(null=True, blank=True)
    memory_mb = models.FloatField(null=True, blank=True)
    error = models.TextField(blank=True)
    measured_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-measured_at", "-pk"]

    def __str__(self):
        return f"{self.engine} {self.seconds} s {self.memory_mb} MB"


class RestoreStepBenchmark(models.Model):
    """How long a step of the AI restoration takes and how much memory it uses on this
    machine (docs/spec/restore-ai.md, «Recursos y tiempos»), like ColorizeEngineBenchmark."""

    step = models.CharField(max_length=20, db_index=True)
    model_version = models.CharField(max_length=80)
    seconds = models.FloatField(null=True, blank=True)
    memory_mb = models.FloatField(null=True, blank=True)
    error = models.TextField(blank=True)
    measured_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-measured_at", "-pk"]

    def __str__(self):
        return f"{self.step} {self.seconds} s {self.memory_mb} MB"


class RestoreNight(models.Model):
    """One night of the AI restore queue, for the administrators' morning summary."""

    started_at = models.DateTimeField(unique=True)  # start of the night window
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"restore night {self.started_at:%Y-%m-%d}"


class AiProviderStatus(models.Model):
    """The paid AI engine as the worker sees it (docs/spec/ai-editing-gemini.md,
    «Disponibilidad sin exponer la clave»): the key lives only in the worker, which writes
    here whether it is configured, its models and prices, and whether it is paused; `web`
    decides what to offer from this row. It is also the lock of the budget."""

    class Pause(models.TextChoices):
        QUOTA = "quota", _("Tope de Google alcanzado")
        NO_CREDIT = "no_credit", _("Sin saldo")
        AUTH = "auth", _("Clave no válida")
        ANOMALY = "anomaly", _("Coste anómalo de un lote")
        CONFIG = "config", _("Configuración del motor")

    provider = models.CharField(max_length=30, unique=True)
    configured = models.BooleanField(default=False)
    models_info = models.JSONField(default=dict, blank=True)  # {"normal": id, "max": id}
    prices = models.JSONField(default=dict, blank=True)  # quality → operation → now/batch USD
    budget = models.FloatField(default=0)
    paused_reason = models.CharField(max_length=20, choices=Pause.choices, blank=True)
    paused_until = models.DateTimeField(null=True, blank=True)  # None with a reason: until fixed
    paused_message = models.TextField(blank=True)
    key_fingerprint = models.CharField(max_length=16, blank=True)
    seen_models = models.JSONField(default=list, blank=True)  # of the last «Comprobar conexión»
    checked_at = models.DateTimeField(null=True, blank=True)
    check_ok = models.BooleanField(default=False)
    check_message = models.TextField(blank=True)
    check_requested_at = models.DateTimeField(null=True, blank=True)
    # Warnings already sent, so each goes once until the situation changes.
    notified = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "AI provider status"

    def __str__(self):
        return f"{self.provider} configured={self.configured} paused={self.paused_reason}"


class AiBatch(models.Model):
    """A batch of the night queue sent to the provider."""

    class State(models.TextChoices):
        PENDING = "pending", _("En espera")
        RUNNING = "running", _("En curso")
        SUCCEEDED = "succeeded", _("Terminado")
        FAILED = "failed", _("Falló")
        CANCELLED = "cancelled", _("Cancelado")
        EXPIRED = "expired", _("Caducado")

    provider = models.CharField(max_length=30)
    provider_batch = models.CharField(max_length=200, unique=True)
    model = models.CharField(max_length=80)
    state = models.CharField(max_length=12, choices=State.choices, default=State.PENDING)
    jobs = models.PositiveIntegerField(default=0)
    done = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    estimated = models.FloatField(default=0)
    real = models.FloatField(null=True, blank=True)
    error = models.TextField(blank=True)
    submitted_at = models.DateTimeField(default=timezone.now)
    polled_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-submitted_at", "-pk"]

    def __str__(self):
        return f"{self.provider} batch {self.provider_batch} ({self.state})"

    @property
    def is_open(self):
        return self.state in (self.State.PENDING, self.State.RUNNING)


class AiTrial(models.Model):
    """A result of `ai_edit_trial` (docs/spec/ai-editing-gemini.md, «Comparar antes de
    lanzar el lote»): not a version until someone keeps it; gone after a week."""

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="ai_trials")
    provider = models.CharField(max_length=30)
    model = models.CharField(max_length=80)
    operation = models.CharField(max_length=20)
    image_key = models.CharField(max_length=255, blank=True)
    options = models.JSONField(default=dict, blank=True)
    cost = models.FloatField(null=True, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    saved_variant = models.ForeignKey(
        PhotoVariant, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"trial {self.photo_id} {self.model} {self.operation}"


class AiUsage(models.Model):
    """One request to the paid AI engine and what it costs (docs/spec/ai-editing-gemini.md,
    «Presupuesto»): reserved before sending, charged with the real cost (or the estimate)
    when it answered, released when nothing was charged."""

    class Status(models.TextChoices):
        RESERVED = "reserved", _("Reservado")
        CHARGED = "charged", _("Cobrado")
        RELEASED = "released", _("Liberado")

    job = models.ForeignKey(
        "ColorizeJob", null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_usage"
    )
    trial = models.ForeignKey(
        AiTrial, null=True, blank=True, on_delete=models.SET_NULL, related_name="usage"
    )
    batch = models.ForeignKey(
        AiBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="usage"
    )
    photo_id_ref = models.PositiveIntegerField(null=True, blank=True)  # survives a deleted job
    provider = models.CharField(max_length=30)
    model = models.CharField(max_length=80)
    operation = models.CharField(max_length=20)
    size = models.CharField(max_length=4)
    batched = models.BooleanField(default=False)
    estimated = models.FloatField()
    real = models.FloatField(null=True, blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.RESERVED, db_index=True
    )
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.provider} {self.operation} {self.estimated} ({self.status})"

    @property
    def amount(self):
        """What counts in the budget: the real cost if known, else the estimate."""
        return self.real if self.real is not None else self.estimated


class ColorizeBatch(models.Model):
    """The monochrome photos of an event or a selection, colorized a few at a time.

    The worker queues them on behalf of their creator as room frees up, never beyond the
    per-user limit of active jobs (docs/spec/colorize.md, 4.3 and section 12).
    """

    class Status(models.TextChoices):
        ACTIVE = "active", _("En curso")
        DONE = "done", _("Terminado")
        CANCELLED = "cancelled", _("Cancelado")

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="colorize_batches",
    )
    label = models.CharField(max_length=255)
    # «colorize» or «restore» (docs/spec/restore.md, «En lote»).
    operation = models.CharField(max_length=16, default="colorize")
    engine = models.CharField(_("motor"), max_length=30)
    options = models.JSONField(default=dict, blank=True)
    pending = models.JSONField(default=list, blank=True)  # photo ids still to queue, in order
    total = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    status = models.CharField(
        _("estado"), max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.label


class ColorizeJob(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Coloreándose")
        DONE = "done", _("Terminada")
        FAILED = "failed", _("Error")
        CANCELLED = "cancelled", _("Cancelada")

    class Operation(models.TextChoices):
        COLORIZE = "colorize", _("Colorear")
        # Restoring (docs/spec/restore.md): the same queue rules, its own turn.
        RESTORE = "restore", _("Restaurar")
        RESTORE_PREVIEW = "restore_preview", _("Vista previa de la restauración")

    class Schedule(models.TextChoices):
        # Restoring with AI (docs/spec/restore-ai.md): at night by default, or right away.
        NIGHT = "night", _("Esta noche")
        NOW = "now", _("Ahora")

    ACTIVE_STATUSES = (Status.QUEUED, Status.RUNNING)

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="colorize_jobs")
    operation = models.CharField(
        max_length=16, choices=Operation.choices, default=Operation.COLORIZE, db_index=True
    )
    engine = models.CharField(_("motor"), max_length=30)
    options = models.JSONField(default=dict, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="colorize_jobs",
    )
    status = models.CharField(
        _("estado"), max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True
    )
    cancel_requested = models.BooleanField(default=False)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # The result (there is no federated StoredObject; docs/spec/colorize.md, section 12).
    variant = models.ForeignKey(
        PhotoVariant, null=True, blank=True, on_delete=models.SET_NULL, related_name="jobs"
    )
    batch = models.ForeignKey(
        ColorizeBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="jobs"
    )
    # Only AI restorations (engine «ai») and the paid AI engine («gemini»): when it runs and
    # when it was marked (the order of the night queue).
    schedule = models.CharField(max_length=8, choices=Schedule.choices, blank=True)
    marked_at = models.DateTimeField(null=True, blank=True)
    # The paid AI engine (docs/spec/ai-editing-gemini.md): the provider's batch it went in
    # and its key inside it.
    provider_batch = models.CharField(max_length=200, blank=True, db_index=True)
    provider_request_key = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"colorize {self.photo_id} ({self.status})"

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES


# ---------------------------------------------------------------------------
# Relationships between persons (spec section 5.12)
# ---------------------------------------------------------------------------


class RelationshipKind(models.TextChoices):
    """Relationship types. Labels read from `person_from`: "<from> is <label> of <to>"."""

    PARENT = "parent", _("Progenitor")
    GRANDPARENT = "grandparent", _("Abuelo")
    UNCLE = "uncle", _("Tío")
    PARENT_IN_LAW = "parent_in_law", _("Suegro")
    SIBLING = "sibling", _("Hermano")
    COUSIN = "cousin", _("Primo")
    SIBLING_IN_LAW = "sibling_in_law", _("Cuñado")
    PARTNER = "partner", _("Pareja")
    EX_PARTNER = "ex_partner", _("Expareja")
    GODPARENT = "godparent", _("Padrino")
    FRIEND = "friend", _("Amigo")
    COMPADRE = "compadre", _("Compadre")
    NEIGHBOR = "neighbor", _("Vecino")
    COWORKER = "coworker", _("Compañero de trabajo")
    CLASSMATE = "classmate", _("Compañero de clase")
    ACTIVITY_MATE = "activity_mate", _("Compañero de actividad")
    # person_from owns person_to, a pet (spec 5.16).
    OWNER = "owner", _("Dueño")
    # person_from is the partner of a parent of person_to, not a parent (family-tree.md).
    STEP_PARENT = "step_parent", _("Padrastro")
    # person_from raised person_to or had them in their care without being a parent.
    GUARDIAN = "guardian", _("Lo crio")


ASYMMETRIC_KINDS = (
    RelationshipKind.PARENT,
    RelationshipKind.GRANDPARENT,
    RelationshipKind.UNCLE,
    RelationshipKind.PARENT_IN_LAW,
    RelationshipKind.GODPARENT,
    RelationshipKind.OWNER,
    RelationshipKind.STEP_PARENT,
    RelationshipKind.GUARDIAN,
)


def _canonical_constraints(prefix):
    """Stored once per pair: never with oneself, and symmetric kinds with from < to."""
    return [
        models.CheckConstraint(
            condition=~models.Q(person_from=models.F("person_to")),
            name=f"{prefix}_not_self",
        ),
        models.CheckConstraint(
            condition=models.Q(kind__in=ASYMMETRIC_KINDS)
            | models.Q(person_from__lt=models.F("person_to")),
            name=f"{prefix}_symmetric_ordered",
        ),
    ]


class Relationship(models.Model):
    """A relationship between two persons, stored once in canonical form (services.kinship).

    Any collaborator adds or removes it directly (no vote); changes are audited.
    """

    Kind = RelationshipKind

    person_from = models.ForeignKey(
        Person, on_delete=models.CASCADE, related_name="relationships_from"
    )
    person_to = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="relationships_to")
    kind = models.CharField(max_length=20, choices=RelationshipKind.choices)
    # Only for activity mates: "Fútbol", "Coro".
    activity = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_relationships",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["person_from", "person_to", "kind"], name="unique_relationship"
            ),
            *_canonical_constraints("relationship"),
        ]

    def __str__(self):
        return relationship_label(self)


def relationship_label(obj):
    """'Ana, progenitor de Luis' / 'Ana y Luis: primo' (+ activity), in the active language."""
    role = str(RelationshipKind(obj.kind).label).lower()
    if obj.kind in ASYMMETRIC_KINDS:
        from catalog.services import kinship  # kinship imports the models

        # «Ana, madre de Luis»: the role of person_from, gendered as the label says.
        upper = kinship.role_of_other(obj.kind, False)
        sex = kinship.label_sex(upper, obj.person_from.known_sex, obj.person_to.known_sex)
        role = str(kinship.role_label(upper, sex)).lower()
    names = {"from": obj.person_from.shown_name, "to": obj.person_to.shown_name, "role": role}
    if obj.kind in ASYMMETRIC_KINDS:
        text = gettext("%(from)s, %(role)s de %(to)s") % names
    else:
        text = gettext("%(from)s y %(to)s: %(role)s") % names
    return f"{text} ({obj.activity})" if obj.activity else text


# ---------------------------------------------------------------------------
# Honorific and nicknames (spec section 5.13)
# ---------------------------------------------------------------------------


class PersonNickname(models.Model):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="nicknames")
    text = models.CharField(_("apodo"), max_length=100)
    # services.names.name_key(text): no two equal nicknames on the same person.
    text_key = models.CharField(max_length=100)
    # 1 to 3 emojis that stand for it (quiz «Emojis», spec 5.14); empty if none.
    emoji = models.CharField(_("emoji"), max_length=32, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_nicknames",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["text", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["person", "text_key"], name="unique_nickname_per_person"
            )
        ]

    def __str__(self):
        return self.text


# ---------------------------------------------------------------------------
# Questions between users while cataloging (spec section 5.17)
# ---------------------------------------------------------------------------


class Question(models.Model):
    """A doubt about a photo («¿quién es la cara 3?»), to everyone or to some users.

    Not a chat: it has a topic, answers in a thread and is resolved by its author (or an
    administrator). An answer to a resolved question opens it again.
    """

    class Topic(models.TextChoices):
        FACE = "face", _("Cara")
        EVENT = "event", _("Evento")
        DATE = "date", _("Fecha")
        LOCATION = "location", _("Ubicación")
        GENERAL = "general", _("General")

    class Status(models.TextChoices):
        OPEN = "open", _("Abierta")
        RESOLVED = "resolved", _("Resuelta")

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="questions")
    face = models.ForeignKey(
        Face, null=True, blank=True, on_delete=models.SET_NULL, related_name="questions"
    )
    topic = models.CharField(max_length=10, choices=Topic.choices, default=Topic.GENERAL)
    text = models.TextField(_("pregunta"), max_length=1000)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="questions_asked"
    )
    # Nobody chosen: it is for everyone.
    recipients = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="questions_received"
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True
    )
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="questions_resolved",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-updated_at", "-id"]

    def __str__(self):
        return f"{self.get_topic_display()} · {self.photo}"

    @property
    def is_open(self):
        return self.status == self.Status.OPEN

    def topic_label(self):
        """«Cara 3», «Evento», «General»…"""
        if self.topic == self.Topic.FACE and self.face_id:
            return _("Cara %(number)s") % {"number": self.face_number()}
        return self.get_topic_display()

    def face_number(self):
        """The number the photo page shows for the face (visible faces, left to right,
        as presenters.photo_workspace numbers them)."""
        face = self.face
        number = getattr(face, "number", None)
        if number is None:
            visible = face.photo.faces.filter(
                status__in=[Face.Status.ACTIVE, Face.Status.PROPOSED]
            ).order_by("x", "id")
            ids = list(visible.values_list("pk", flat=True))
            number = ids.index(face.pk) + 1 if face.pk in ids else "?"
        return number


class Answer(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="answers")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="answers"
    )
    text = models.TextField(_("respuesta"), max_length=1000)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.author} → {self.question_id}"


class Anecdote(models.Model):
    """A short written family anecdote about one to four persons (docs/spec/anecdotes.md),
    played in the quiz with the protagonists' names hidden. Not voted: it is the memory of
    whoever tells it, but anyone can report wrong protagonists."""

    class EraPrecision(models.TextChoices):
        YEAR = "year", _("Año")
        DECADE = "decade", _("Década")

    class QuestionSource(models.TextChoices):
        AI = "ai", _("IA")
        AUTHOR = "author", _("Autor")

    class QuestionStatus(models.TextChoices):
        NONE = "none", _("Sin pregunta")
        PENDING = "pending", _("Pendiente")
        READY = "ready", _("Lista")
        FAILED = "failed", _("Fallida")

    class NarrationStatus(models.TextChoices):
        NONE = "none", _("Sin narrar")
        PROCESSING = "processing", _("Procesándose")
        READY = "ready", _("Lista")
        FAILED = "failed", _("Con error")

    text = models.TextField(_("anécdota"))
    protagonists = models.ManyToManyField(
        Person, related_name="anecdotes", verbose_name=_("protagonistas")
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="anecdotes",
    )
    # The person who told it, when it is not the author (as in voice stories).
    told_by = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="told_anecdotes"
    )
    era_year = models.PositiveSmallIntegerField(null=True, blank=True)
    era_precision = models.CharField(max_length=10, choices=EraPrecision.choices, blank=True)
    photo = models.ForeignKey(
        Photo, null=True, blank=True, on_delete=models.SET_NULL, related_name="anecdotes"
    )
    hidden_from_quiz = models.BooleanField(default=False)
    # The game question, a headline that gives nobody away (docs/spec/
    # anecdote-voice-and-question.md): proposed by Google's AI or written by the author.
    question = models.CharField(_("pregunta del juego"), max_length=90, blank=True)
    question_source = models.CharField(
        max_length=10, choices=QuestionSource.choices, default=QuestionSource.AI
    )
    question_status = models.CharField(
        max_length=10, choices=QuestionStatus.choices, default=QuestionStatus.NONE, db_index=True
    )
    question_text_hash = models.CharField(max_length=64, blank=True)
    question_attempts = models.PositiveSmallIntegerField(default=0)  # requests on that day
    question_attempts_on = models.DateField(null=True, blank=True)
    # What proposed it («openai:groq/openai/gpt-oss-120b»), with which instructions and when.
    question_engine = models.CharField(max_length=120, blank=True)
    question_prompt_version = models.PositiveSmallIntegerField(null=True, blank=True)
    question_generated_at = models.DateTimeField(null=True, blank=True)
    # Its title, outside the game (docs/spec/anecdotes.md, story mode): a short headline
    # proposed by the text AI or written by the author. The question fields stay for the
    # game; the daily attempts are shared.
    title = models.CharField(_("título"), max_length=90, blank=True)
    title_source = models.CharField(
        max_length=10, choices=QuestionSource.choices, default=QuestionSource.AI
    )
    title_status = models.CharField(
        max_length=10, choices=QuestionStatus.choices, default=QuestionStatus.NONE, db_index=True
    )
    title_text_hash = models.CharField(max_length=64, blank=True)
    title_prompt_version = models.PositiveSmallIntegerField(null=True, blank=True)
    # Its tone (docs/spec/anecdote-videos.md, 3.5): the name_key of one of ANECDOTE_MOODS,
    # a music tag that picks the video's song. Guessed by the text AI from the text with
    # everyone hidden (`mood_text_hash`: from which text) or chosen by the author.
    mood = models.CharField(max_length=60, blank=True)
    mood_source = models.CharField(
        max_length=10, choices=QuestionSource.choices, default=QuestionSource.AI
    )
    mood_text_hash = models.CharField(max_length=64, blank=True)
    # The narration (docs/spec/anecdote-videos.md): the processed audio in the archive (as
    # a voice story's), its words with times ([{"w", "s", "e"}]) and the text they were
    # aligned with. A new recording waits in `narration_incoming` (with its words, if web
    # got them) until the worker has processed it; the old one stays until then.
    narration_key = models.CharField(max_length=200, blank=True)
    narration_seconds = models.FloatField(null=True, blank=True)
    narration_status = models.CharField(
        max_length=10,
        choices=NarrationStatus.choices,
        default=NarrationStatus.NONE,
        db_index=True,
    )
    narration_words = models.JSONField(null=True, blank=True)
    # What stt understood, with its punctuation (1.3, «Usar lo que contaste»); the text of
    # an upload waits in `narration_incoming_text` until the worker processes it.
    narration_transcript = models.TextField(blank=True)
    narration_incoming_text = models.TextField(blank=True)
    narration_text_hash = models.CharField(max_length=64, blank=True)
    narration_incoming = models.CharField(max_length=200, blank=True)
    narration_incoming_words = models.JSONField(null=True, blank=True)
    narration_error = models.CharField(max_length=300, blank=True)
    narration_failed_at = models.DateTimeField(null=True, blank=True)
    # Its riddle video (the current one: at most one, docs/spec/anecdote-videos.md, 4).
    video = models.ForeignKey(
        "videos.VideoJob",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return self.text[:60]

    @property
    def is_narrated(self):
        return bool(self.narration_key)

    @property
    def era_label(self):
        """«Hacia 1988» or «Años 80» (empty without an era)."""
        if not self.era_year:
            return ""
        if self.era_precision == self.EraPrecision.DECADE:
            label = short_decade(self.era_year // 10 * 10)
            return label[:1].upper() + label[1:]
        return gettext("Hacia %(year)s") % {"year": self.era_year}


class AnecdoteReport(models.Model):
    """«Los protagonistas no son correctos»: the anecdote leaves the quiz while it is open."""

    class Status(models.TextChoices):
        OPEN = "open", _("Abierto")
        RESOLVED = "resolved", _("Corregido")
        DISMISSED = "dismissed", _("Descartado")

    anecdote = models.ForeignKey(Anecdote, on_delete=models.CASCADE, related_name="reports")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="anecdote_reports"
    )
    reason = models.CharField(_("motivo"), max_length=300)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["anecdote", "user"],
                condition=models.Q(status="open"),
                name="one_open_anecdote_report_per_user",
            )
        ]

    def __str__(self):
        return f"{self.anecdote_id}: {self.reason[:40]}"


class AnecdoteSeen(models.Model):
    """An anecdote a user has seen: played (solved or not), revealed or read on a person's
    page. Unseen ones come first in the quiz; solved ones are shown complete."""

    class Source(models.TextChoices):
        QUIZ = "quiz", _("Quiz")
        PAGE = "page", _("Página de anécdotas")
        PERSON = "person", _("Ficha de persona")
        VIDEO = "video", _("Vídeo")

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="anecdotes_seen"
    )
    anecdote = models.ForeignKey(Anecdote, on_delete=models.CASCADE, related_name="seen_by")
    seen_at = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.QUIZ)
    solved = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "anecdote"], name="unique_anecdote_seen")
        ]

    def __str__(self):
        return f"{self.user_id} → {self.anecdote_id}"


class AnecdoteNarrationUpload(models.Model):
    """A recording uploaded from «Cuéntala» (docs/spec/anecdote-videos.md, 1.1–1.2): waits
    in the incoming folder, with what `stt` understood, until an anecdote is published with
    it or 24 h go by (the nightly cleanup removes it)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="narration_uploads"
    )
    incoming_name = models.CharField(max_length=200)
    seconds = models.FloatField(default=0)
    text = models.TextField(blank=True)
    words = models.JSONField(null=True, blank=True)  # None: stt could not
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.user_id}: {self.incoming_name}"


class AnecdoteGuess(models.Model):
    """Someone guessed an anecdote in the quiz: +1 point to its author, 5 at most."""

    anecdote = models.ForeignKey(Anecdote, on_delete=models.CASCADE, related_name="guesses")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="anecdote_guesses"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["anecdote", "user"], name="unique_anecdote_guess")
        ]

    def __str__(self):
        return f"{self.user_id} guessed {self.anecdote_id}"


class HomeMemory(models.Model):
    """The «Recuerdo del día» shown to a user (docs/spec/home.md): one a day, and never
    the same photo again within 60 days."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="home_memories"
    )
    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="+")
    shown_on = models.DateField()
    # A new «antes y ahora» took the place of the memory that day.
    now_photo = models.ForeignKey(
        NowPhoto, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "shown_on"], name="one_home_memory_a_day")
        ]

    def __str__(self):
        return f"{self.user_id} {self.shown_on}: {self.photo_id}"


class UnnamedFaceGroup(models.Model):
    """A face without a name that looks like others without a name (docs/spec/home.md,
    «Tu siguiente paso»): computed by the worker, read by Inicio."""

    face = models.OneToOneField(Face, on_delete=models.CASCADE, related_name="+")
    photo_count = models.PositiveIntegerField()  # other photos where it seems to be
    computed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-photo_count", "face_id"]

    def __str__(self):
        return f"{self.face_id}: {self.photo_count}"


# ---------------------------------------------------------------------------
# Family sites (docs/spec/family-sites.md)
# ---------------------------------------------------------------------------


class FamilySite(models.Model):
    """A static website for another branch of the family: the photos of the circle of its
    seeds and its tree. Only what the selection computes goes out."""

    class Status(models.TextChoices):
        NEVER = "never", _("Sin generar")
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Generándose")
        DONE = "done", _("Generada")
        FAILED = "failed", _("Error")

    name = models.CharField(_("nombre"), max_length=120)
    slug = models.SlugField(max_length=80, unique=True)
    seeds = models.ManyToManyField(Person, related_name="family_sites")
    include_ex_partners = models.BooleanField(_("incluir exparejas"), default=False)
    cutoff_date = models.DateField(_("fecha de corte"), null=True, blank=True)
    exclude_undated = models.BooleanField(_("excluir también las fotos sin fecha"), default=False)
    secret = models.CharField(max_length=64)  # for the opaque ids of the pages
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="family_sites",
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    photos = models.PositiveIntegerField(default=0)  # of the last generation
    persons = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEVER)
    built_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "pk"]

    def __str__(self):
        return self.name


class FamilySiteExclusion(models.Model):
    """A photo, an event (type and description) or a person left out of a site; kept for
    every generation."""

    class Kind(models.TextChoices):
        PHOTO = "photo", _("Foto")
        EVENT = "event", _("Evento")
        PERSON = "person", _("Persona")

    site = models.ForeignKey(FamilySite, on_delete=models.CASCADE, related_name="exclusions")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    # photo id, person id, or «<event type id>:<description key>».
    object_key = models.CharField(max_length=300)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["site", "kind", "object_key"], name="one_exclusion_per_object"
            )
        ]

    def __str__(self):
        return f"{self.site_id} {self.kind} {self.object_key}"


class FamilySiteBuild(models.Model):
    """One generation of a site by the worker."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Generándose")
        DONE = "done", _("Generada")
        FAILED = "failed", _("Error")

    site = models.ForeignKey(FamilySite, on_delete=models.CASCADE, related_name="builds")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    progress = models.PositiveSmallIntegerField(default=0)  # 0–100
    photos = models.PositiveIntegerField(default=0)
    persons = models.PositiveIntegerField(default=0)
    size = models.PositiveBigIntegerField(default=0)  # of the ZIP, in bytes
    photo_ids = models.JSONField(default=list, blank=True)  # to tell the new ones next time
    error = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.site_id} build {self.status}"


# ---------------------------------------------------------------------------
# Versions made outside (docs/spec/external-versions.md)
# ---------------------------------------------------------------------------


class ExternalUpload(models.Model):
    """Images edited outside PhotoTag (an AI chat) waiting to become the photo's restored
    and colour versions: the worker aligns them with the original and makes a preview;
    nothing is a version until an administrator saves it. Gone after 24 h otherwise."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Procesándose")
        READY = "ready", _("Lista para revisar")
        FAILED = "failed", _("Error")
        SAVED = "saved", _("Guardada")
        DISCARDED = "discarded", _("Descartada")

    class Tool(models.TextChoices):
        GEMINI = "gemini", "Gemini"
        CHATGPT = "chatgpt", "ChatGPT"
        OTHER = "other", _("Otra")

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="external_uploads")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    tool = models.CharField(max_length=10, choices=Tool.choices, default=Tool.GEMINI)
    color_only = models.BooleanField(default=True)
    use_for_both = models.BooleanField(default=False)
    # {"restored": file name, "colorized": file name} in INCOMING_DIR/external/<id>/.
    files = models.JSONField(default=dict, blank=True)
    # {"restored": {key, size, correlation, quality, fit, ...}, "colorized": {...}}.
    results = models.JSONField(default=dict, blank=True)
    notice = models.CharField(max_length=30, blank=True)  # «colour in the restored slot»
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"external upload {self.photo_id} ({self.status})"


# ---------------------------------------------------------------------------
# Scanning with the phone (docs/spec/mobile-scan.md)
# ---------------------------------------------------------------------------


class MobileScanBatch(models.Model):
    """The shots of one print (3 to 5) taken with the phone. The worker fuses them into one
    straightened image without glare, which goes into the inbox as the upload's file."""

    class Status(models.TextChoices):
        RECEIVED = "received", _("Recibida")
        RUNNING = "running", _("Uniendo las tomas")
        FUSED = "fused", _("Unida")
        FAILED = "failed", _("Error")

    upload = models.OneToOneField(Upload, on_delete=models.CASCADE, related_name="mobile_batch")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    kind = models.CharField(max_length=20, choices=Upload.Kind.choices)
    sha256 = models.CharField(max_length=64, unique=True)  # of the shots, concatenated
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RECEIVED)
    shots_received = models.PositiveSmallIntegerField(default=0)
    shots_used = models.PositiveSmallIntegerField(default=0)
    shots_path = models.CharField(max_length=255, blank=True)  # while the shots are kept
    shots_deleted_at = models.DateTimeField(null=True, blank=True)
    glare_percent = models.FloatField(default=0)  # unresolved glare, share of the photo
    warnings = models.JSONField(default=list, blank=True)  # codes, translated when shown
    error = models.CharField(max_length=40, blank=True)  # code, translated when shown
    seconds = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"mobile batch {self.pk} ({self.status})"


class DeletedPerson(models.Model):
    """A deleted person, kept DELETED_PERSON_KEEP_DAYS to be recovered from the bin
    (docs/spec/delete-persons.md). The person is really gone: `snapshot` keeps what is
    needed to create it again and link back whatever still exists."""

    name = models.CharField(max_length=210)
    snapshot = models.JSONField(default=dict)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    deleted_at = models.DateTimeField(default=timezone.now)
    restored_at = models.DateTimeField(null=True, blank=True)
    restored_person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-deleted_at", "-pk"]

    def __str__(self):
        return self.name


# ---------------------------------------------------------------------------
# Feature usage (docs/spec/feature-usage.md)
# ---------------------------------------------------------------------------


class FeatureUsage(models.Model):
    """One user's use of one feature on one day: the first and last time and how many
    times. Never what photo, text or search; kept USAGE_DETAIL_DAYS."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    feature = models.CharField(max_length=40)
    day = models.DateField()
    count = models.PositiveIntegerField(default=1)
    first_at = models.DateTimeField(default=timezone.now)
    last_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "feature", "day"], name="feature_usage_once")
        ]
        indexes = [models.Index(fields=["feature", "day"]), models.Index(fields=["day"])]

    def __str__(self):
        return f"{self.feature} {self.day} ×{self.count}"


class FeatureUsageMonthly(models.Model):
    """Monthly totals of FeatureUsage once its detail is older than USAGE_DETAIL_DAYS."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    feature = models.CharField(max_length=40)
    month = models.DateField()  # first day of the month
    days = models.PositiveIntegerField(default=0)
    uses = models.PositiveIntegerField(default=0)
    last_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "feature", "month"], name="feature_usage_monthly_once"
            )
        ]
        indexes = [models.Index(fields=["feature", "month"])]

    def __str__(self):
        return f"{self.feature} {self.month:%Y-%m}"


class UsageQuestion(models.Model):
    """«¿Has probado …?»: asked once per user and feature, to someone who never used it."""

    class Answer(models.TextChoices):
        PENDING = "", _("Sin responder todavía")
        UNKNOWN = "unknown", _("No sabía que existía")
        NOT_NEEDED = "not_needed", _("No me hace falta")
        CONFUSING = "confusing", _("No entiendo cómo funciona")
        OTHER = "other", _("Otra cosa")
        DISMISSED = "dismissed", _("Sin respuesta")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    feature = models.CharField(max_length=40)
    asked_at = models.DateTimeField(default=timezone.now)
    answer = models.CharField(max_length=12, choices=Answer.choices, default="", blank=True)
    text = models.CharField(max_length=200, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    used_after = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-asked_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["user", "feature"], name="usage_question_once")
        ]

    def __str__(self):
        return f"{self.feature} → {self.answer or '…'}"


# ---------------------------------------------------------------------------
# Eye colour (docs/spec/eye-color.md)
# ---------------------------------------------------------------------------


class PersonEyeColor(models.Model):
    """The eye colour of a person: measured on their colour photos or chosen by hand. The
    coloured versions take it after the engine (scanner/services/eye_color.py)."""

    class Label(models.TextChoices):
        DARK_BROWN = "dark_brown", _("Marrón oscuro")
        BROWN = "brown", _("Marrón")
        HAZEL = "hazel", _("Avellana")
        GREEN = "green", _("Verde")
        BLUE = "blue", _("Azul")
        GRAY = "gray", _("Gris")

    class Source(models.TextChoices):
        AUTO = "auto", _("Automático")
        MANUAL = "manual", _("A mano")

    person = models.OneToOneField(Person, on_delete=models.CASCADE, related_name="eye_color")
    # OpenCV's 8-bit Lab (0–255; a and b centred on 128).
    l = models.FloatField(null=True, blank=True)  # noqa: E741
    a = models.FloatField(null=True, blank=True)
    b = models.FloatField(null=True, blank=True)
    label = models.CharField(max_length=12, choices=Label.choices, blank=True)
    source = models.CharField(max_length=8, choices=Source.choices, default=Source.AUTO)
    samples = models.PositiveIntegerField(default=0)
    spread = models.FloatField(null=True, blank=True)
    confident = models.BooleanField(default=False)
    disabled = models.BooleanField(_("no corregir los ojos de esta persona"), default=False)
    # The automatic value, kept while a manual one is in use («Volver al automático»).
    auto = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.person_id}: {self.label or '-'} ({self.source})"

    @property
    def has_color(self):
        return self.l is not None and self.a is not None and self.b is not None

    @property
    def lab(self):
        return (self.l, self.a, self.b) if self.has_color else None


class EyeSample(models.Model):
    """One face measured for the eye colour of its person, kept even when discarded so it
    is not measured again."""

    face = models.OneToOneField(Face, on_delete=models.CASCADE, related_name="eye_sample")
    # The person of the face when it was measured: a face given to someone else counts
    # for its new person (and makes both references be calculated again).
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="eye_samples"
    )
    l = models.FloatField(null=True, blank=True)  # noqa: E741
    a = models.FloatField(null=True, blank=True)
    b = models.FloatField(null=True, blank=True)
    weight = models.FloatField(default=0)
    radius = models.FloatField(default=0)  # iris radius in photo pixels (the larger eye)
    taken_on = models.DateField(null=True, blank=True)
    # Box of both eyes in photo pixels [x, y, w, h], for the crops of the person's page.
    eyes_box = models.JSONField(null=True, blank=True)
    image_version = models.PositiveIntegerField(default=0)
    rejected_reason = models.CharField(max_length=30, blank=True)
    note = models.CharField(max_length=60, blank=True)
    measured_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-weight", "pk"]

    def __str__(self):
        return f"face {self.face_id}: {self.rejected_reason or 'ok'}"


class EyeCrop(models.Model):
    """The strip with both eyes and brows of a face, for the eye games (docs/spec/
    quiz-eyes.md, 1). One per active face with a person, usable or not, so it is not
    measured again; the strip lives in the local thumbnails (scanner/services/eye_crops)."""

    face = models.OneToOneField(Face, on_delete=models.CASCADE, related_name="eye_crop")
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="eye_crops"
    )
    box = models.JSONField(null=True, blank=True)  # 4 corners [[x, y], …], original pixels
    image_key = models.CharField(max_length=120, blank=True)
    width_px = models.PositiveIntegerField(default=0)
    openness = models.FloatField(default=0)
    sharpness = models.FloatField(default=0)
    age = models.PositiveSmallIntegerField(null=True, blank=True)
    is_child = models.BooleanField(default=False)
    usable = models.BooleanField(default=False, db_index=True)
    rejected_reason = models.CharField(max_length=20, blank=True)
    version = models.PositiveSmallIntegerField(default=0)
    image_version = models.PositiveIntegerField(default=0)  # of the photo it was cut from
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"face {self.face_id}: {self.rejected_reason or 'ok'}"


class EyeFixBatch(models.Model):
    """A batch of eye corrections of coloured versions (docs/spec/eye-color.md, 7)."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("En marcha")
        PAUSED = "paused", _("En pausa")
        DONE = "done", _("Terminado")
        CANCELLED = "cancelled", _("Cancelado")
        FAILED = "failed", _("Falló")

    OPEN_STATUSES = (Status.QUEUED, Status.RUNNING, Status.PAUSED)

    scope = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    total = models.PositiveIntegerField(default=0)
    done_count = models.PositiveIntegerField(default=0)
    changed_faces = models.PositiveIntegerField(default=0)
    skipped_faces = models.PositiveIntegerField(default=0)
    errors = models.PositiveIntegerField(default=0)
    # What the batch is undoing: «Deshacer todo el lote» runs as jobs of the same batch.
    undoing = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"eye batch {self.pk} {self.status}"

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES


class EyeFixJob(models.Model):
    """One version to correct: from the «Ojos» tool (with a preview), from a batch or
    after a version is saved (applied directly). Only the worker writes the images."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("En cola")
        RUNNING = "running", _("Calculando")
        PREVIEW = "preview", _("Vista previa")
        APPLIED = "applied", _("Aplicado")
        DISCARDED = "discarded", _("Descartado")
        FAILED = "failed", _("Falló")

    class Action(models.TextChoices):
        FIX = "fix", "fix"
        REMOVE = "remove", "remove"  # «Quitar ajustes»: back to the engine's image
        UNDO = "undo", "undo"  # «Deshacer» of a batch: back to the image before it

    variant = models.ForeignKey(PhotoVariant, on_delete=models.CASCADE, related_name="eye_jobs")
    batch = models.ForeignKey(
        EyeFixBatch, null=True, blank=True, on_delete=models.CASCADE, related_name="jobs"
    )
    action = models.CharField(max_length=8, choices=Action.choices, default=Action.FIX)
    faces = models.JSONField(default=list, blank=True)
    save_reference = models.JSONField(default=list, blank=True)
    # Batches and versions just saved are applied without a preview; the tool's jobs wait
    # for «Aplicar» (apply_requested).
    apply_directly = models.BooleanField(default=False)
    apply_requested = models.BooleanField(default=False)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.QUEUED, db_index=True
    )
    preview_key = models.CharField(max_length=255, blank=True)
    report = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"eye job {self.pk} {self.action} {self.status}"


class EyeMeasureRun(models.Model):
    """«Medir de nuevo todas las caras» from Administration: the worker runs it and tells
    whoever asked."""

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"eye measure {self.pk}"


class TextAiRequest(models.Model):
    """A request to the text engine asked from `web` and answered by the worker, which holds
    the key (docs/spec/events.md, «Sugerencias de la IA»). Deleted after a day."""

    class Kind(models.TextChoices):
        EVENT_TYPE = "event_type", "event_type"  # «Sugerir con IA» in the event type form
        EVENT_TYPE_NAME_EN = "event_type_name_en", "event_type_name_en"  # a new type's English

    class Status(models.TextChoices):
        PENDING = "pending", "pending"
        DONE = "done", "done"
        FAILED = "failed", "failed"

    kind = models.CharField(max_length=30, choices=Kind.choices)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    result = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=300, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self):
        return f"text AI {self.kind} {self.pk}"


class CornerRecovery(models.Model):
    """A photo cropped inwards whose whole print can be recovered from its scan, with its
    corners filled (docs/spec/rounded-corners.md, 5): proposed by `corners_recover`,
    applied or discarded in Administración → «Recuperar bordes»."""

    class Status(models.TextChoices):
        PENDING = "pending", "pending"
        APPLIED = "applied", "applied"
        DISCARDED = "discarded", "discarded"

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="corner_recoveries")
    rect = models.JSONField()  # the whole print on the scan ({cx, cy, w, h, angle})
    gaps = models.JSONField(default=dict, blank=True)  # Gaps.info() of the whole print
    gain = models.FloatField(default=0)  # share of image gained («+6 %»)
    preview_key = models.CharField(max_length=100, blank=True)  # file in CORNERS_PREVIEWS_DIR
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-gain", "pk"]

    def __str__(self):
        return f"corner recovery {self.pk} of photo {self.photo_id}"


# ---------------------------------------------------------------------------
# Visits: guided interviews with the phone (docs/spec/visits.md)
# ---------------------------------------------------------------------------


class Visit(models.Model):
    """A visit to someone of the family to look at photos on the phone while it records.
    The audio is kept on purpose: it is the point of the feature."""

    class Status(models.TextChoices):
        DRAFT = "draft", _("Borrador")
        READY = "ready", _("Preparada")
        RECORDING = "recording", _("Subiendo la grabación")
        UPLOADED = "uploaded", _("Subida")
        PROCESSING = "processing", _("Procesando")
        REVIEW = "review", _("Por revisar")
        DONE = "done", _("Terminada")
        FAILED = "failed", _("Con error")

    # Only empty if the person was deleted later: the recording outlives them.
    interviewee = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="visits"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="visits"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    priorities = models.JSONField(default=list, blank=True)  # chips of «Priorizar»
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    audio_key = models.CharField(max_length=200, blank=True)  # visits/<uuid>.m4a
    duration_seconds = models.FloatField(null=True, blank=True)
    error = models.CharField(max_length=300, blank=True)
    # What the phone sent with «finish»: number of chunks and the takes (a recording is cut
    # in several when it is paused or the app goes to the background).
    upload_info = models.JSONField(default=dict, blank=True)
    # Waiting for the transcription or the text engine: not before this.
    retry_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    notified_at = models.DateTimeField(null=True, blank=True)  # «lista para revisar»

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"visit {self.pk} ({self.status})"

    @property
    def when(self):
        return self.started_at or self.created_at


class VisitPhoto(models.Model):
    class Extraction(models.TextChoices):
        PENDING = "pending", "pending"
        DONE = "done", "done"
        OFF = "off", "off"  # no engine, or nothing was said
        BLOCKED = "blocked", "blocked"  # a name would have left: nothing was sent
        FAILED = "failed", "failed"  # the engine's answer could not be used

    visit = models.ForeignKey(Visit, on_delete=models.CASCADE, related_name="photos")
    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="visit_photos")
    order = models.PositiveSmallIntegerField(default=0)
    questions = models.JSONField(default=list, blank=True)
    gaps = models.JSONField(default=dict, blank=True)  # what was missing when prepared
    # [[start_s, end_s], …] in recorded seconds: several if they went back to the photo.
    segments = models.JSONField(default=list, blank=True)
    transcript = models.TextField(blank=True)
    transcribed = models.BooleanField(default=False)
    speech_seconds = models.FloatField(default=0)
    story = models.ForeignKey(
        PhotoStory, null=True, blank=True, on_delete=models.SET_NULL, related_name="visit_photos"
    )
    save_story = models.BooleanField(default=False)  # «Guardar como anécdota»
    extraction = models.CharField(
        max_length=8, choices=Extraction.choices, default=Extraction.PENDING
    )
    # {token: original}: never in a prompt, a log or an error (catalog/services/name_mask.py).
    mask_map = models.JSONField(default=dict, blank=True)
    # Last version of the photo on screen during the visit («» if they never switched): the
    # review opens with it (docs/spec/display.md).
    shown_kind = models.CharField(
        max_length=10, choices=Photo.DisplayKind.choices, blank=True, default=""
    )

    class Meta:
        ordering = ["order", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["visit", "photo"], name="unique_visit_photo")
        ]

    def __str__(self):
        return f"visit {self.visit_id} photo {self.photo_id}"


class VisitMark(models.Model):
    """«Momento importante», a face they zoomed into (whom they were talking about), or
    another version of the photo on screen (what they were looking at)."""

    class Kind(models.TextChoices):
        MOMENT = "moment", "moment"
        FACE = "face", "face"
        VERSION = "version", "version"

    visit = models.ForeignKey(Visit, on_delete=models.CASCADE, related_name="marks")
    at_seconds = models.FloatField()
    photo = models.ForeignKey(Photo, null=True, blank=True, on_delete=models.CASCADE)
    face = models.ForeignKey(Face, null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.MOMENT)
    # Of a «version» mark: the version on screen from that moment.
    shown_kind = models.CharField(
        max_length=10, choices=Photo.DisplayKind.choices, blank=True, default=""
    )

    class Meta:
        ordering = ["at_seconds", "pk"]

    def __str__(self):
        return f"visit {self.visit_id} @ {self.at_seconds}"


class VisitSuggestion(models.Model):
    class Kind(models.TextChoices):
        FACE_NAME = "face_name", _("Cara")
        RELATIONSHIP = "relationship", _("Parentesco")
        DATE = "date", _("Fecha")
        PLACE = "place", _("Lugar")
        EVENT = "event", _("Evento")
        NEW_PERSON = "new_person", _("Persona")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pendiente")
        ACCEPTED = "accepted", _("Aceptada")
        REJECTED = "rejected", _("Descartada")
        SENT = "sent", _("Enviada")

    visit_photo = models.ForeignKey(
        VisitPhoto, on_delete=models.CASCADE, related_name="suggestions"
    )
    kind = models.CharField(max_length=12, choices=Kind.choices)
    payload = models.JSONField(default=dict, blank=True)
    quote = models.TextField(blank=True)  # the sentence it came from
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    proposal = models.ForeignKey(
        Proposal, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    error = models.CharField(max_length=300, blank=True)  # why it could not be sent

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.kind} ({self.status}) of {self.visit_photo_id}"
