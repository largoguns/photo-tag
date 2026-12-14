"""The Administration home (docs/spec/admin-home-redesign.md): blocks by area, each with
its rows, and the «Requiere atención» alerts. The template only walks these lists.

Every count is the one the old cards used; the expensive ones (thumbnails, archive) read
their stored state. A row the user cannot use is left out, and so is an empty block."""

from dataclasses import dataclass, field

from django.conf import settings
from django.db import connection
from django.db.models import Count, Sum
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, npgettext

WORK = "work"  # amber: something to review or decide
INFO = "info"  # blue: state of the system or plain information


@dataclass
class Badge:
    text: str
    tone: str = WORK


@dataclass
class Row:
    name: str
    icon: str
    detail: str
    url: str | None  # None: not a link (thumbnails)
    badges: list = field(default_factory=list)

    @property
    def label(self):
        """Accessible name of the link: the name and its badges."""
        return ", ".join([self.name, *(badge.text for badge in self.badges)])


@dataclass
class Block:
    key: str
    title: str
    icon: str
    subtitle: str
    rows: list


@dataclass
class Alert:
    text: str
    url: str | None
    block: str
    tone: str = WORK


def _counts(**querysets):
    """{name: count} of several querysets in a single query."""
    parts, params = [], []
    for name, queryset in querysets.items():
        sql, values = queryset.values("pk").query.sql_with_params()
        parts.append(f"(SELECT COUNT(*) FROM ({sql}) AS {name}_rows)")
        params.extend(values)
    with connection.cursor() as cursor:
        cursor.execute("SELECT " + ", ".join(parts), params)
        return dict(zip(querysets, cursor.fetchone(), strict=True))


def build(user):
    """(alerts, blocks) for `user`, an administrator."""
    from catalog.admin_views import _videos_suspended, ai_paid_card
    from catalog.models import (
        CatalogSettings,
        ColorizeBatch,
        EventType,
        Location,
        MissingThumbnail,
        PhotoVariant,
        Scan,
    )
    from catalog.services import (
        anecdotes,
        event_people,
        geo,
        life_dates,
        person_deletion,
        person_details,
    )
    from videos.music_views import music_counts

    alerts = []
    blocks = []
    counts = _counts(
        review=Scan.objects.filter(reviewed=False),
        anecdotes=anecdotes.for_administrators(),
        event_types=EventType.objects.filter(is_provisional=True),
        locations=Location.objects.filter(is_provisional=True, merged_into__isnull=True),
        unplaced=geo.unplaced(),
        candidates=person_deletion.candidates(),
        thumbnails=MissingThumbnail.objects.all(),
        batches=ColorizeBatch.objects.filter(status=ColorizeBatch.Status.ACTIVE),
    )

    def alert(block, text, url, tone=WORK):
        alerts.append(Alert(text, url, block, tone))

    # --- Revisión -----------------------------------------------------------------------
    rows = []
    if settings.SCANNER_URL:
        rows.append(
            Row(
                _("Escanear"),
                "scanner",
                _("Escáner de red: coloca las fotos y pulsa"),
                reverse("scan"),
            )
        )
    review = counts["review"]
    row = Row(
        _("Cola de revisión"),
        "inbox",
        _("Escaneos con recortes por confirmar"),
        reverse("admin_review_queue"),
    )
    if review:
        row.badges.append(
            Badge(
                ngettext("%(count)s pendiente", "%(count)s pendientes", review) % {"count": review}
            )
        )
        alert(
            "review",
            (
                ngettext("%(count)s escaneo por revisar", "%(count)s escaneos por revisar", review)
                % {"count": review}
            ),
            row.url,
        )
    rows.append(row)

    incoherent = len(life_dates.incoherent_photos())
    row = Row(
        _("Fechas incoherentes"),
        "event_busy",
        _("Fechas que no encajan con quién sale"),
        reverse("admin_incoherent_dates"),
    )
    if incoherent:
        row.badges.append(
            Badge(ngettext("%(count)s foto", "%(count)s fotos", incoherent) % {"count": incoherent})
        )
        alert(
            "review",
            (
                ngettext("%(count)s fecha incoherente", "%(count)s fechas incoherentes", incoherent)
                % {"count": incoherent}
            ),
            row.url,
        )
    rows.append(row)

    unlinked = event_people.unlinked_count()
    row = Row(
        _("Eventos sin protagonistas"),
        "person_search",
        _("«Cumpleaños de María» → María"),
        reverse("admin_unlinked_events"),
    )
    if unlinked:
        row.badges.append(
            Badge(
                ngettext("%(count)s por enlazar", "%(count)s por enlazar", unlinked)
                % {"count": unlinked}
            )
        )
        alert(
            "review",
            (
                ngettext(
                    "%(count)s evento sin protagonistas",
                    "%(count)s eventos sin protagonistas",
                    unlinked,
                )
                % {"count": unlinked}
            ),
            row.url,
        )
    rows.append(row)

    honorifics = len(person_details.honorifics_in_names())
    row = Row(
        _("Tratamientos en el nombre"),
        "badge",
        _("«Abuela Ana» → tratamiento + nombre"),
        reverse("admin_honorifics"),
    )
    if honorifics:
        row.badges.append(
            Badge(
                ngettext("%(count)s por separar", "%(count)s por separar", honorifics)
                % {"count": honorifics}
            )
        )
        alert(
            "review",
            (
                ngettext(
                    "%(count)s nombre con tratamiento",
                    "%(count)s nombres con tratamiento",
                    honorifics,
                )
                % {"count": honorifics}
            ),
            row.url,
        )
    rows.append(row)

    to_decide = counts["anecdotes"]
    row = Row(
        _("Anécdotas con avisos"),
        "report",
        _("Protagonistas discutidos"),
        reverse("admin_anecdotes"),
    )
    if to_decide:
        row.badges.append(
            Badge(
                ngettext("%(count)s por decidir", "%(count)s por decidir", to_decide)
                % {"count": to_decide}
            )
        )
        alert(
            "review",
            (
                ngettext(
                    "%(count)s anécdota por decidir", "%(count)s anécdotas por decidir", to_decide
                )
                % {"count": to_decide}
            ),
            row.url,
        )
    rows.append(row)
    blocks.append(
        Block("review", _("Revisión"), "fact_check", _("Lo que entra y lo que no encaja"), rows)
    )

    # --- Catálogo -----------------------------------------------------------------------
    rows = []
    event_types = counts["event_types"]
    row = Row(_("Tipos de evento"), "label", _("Catálogo editable"), reverse("admin_event_types"))
    if event_types:
        row.badges.append(
            Badge(
                ngettext("%(count)s por revisar", "%(count)s por revisar", event_types)
                % {"count": event_types}
            )
        )
        alert(
            "catalog",
            (
                ngettext(
                    "%(count)s tipo de evento por revisar",
                    "%(count)s tipos de evento por revisar",
                    event_types,
                )
                % {"count": event_types}
            ),
            row.url,
        )
    rows.append(row)

    locations = counts["locations"]
    unplaced = counts["unplaced"]
    row = Row(
        _("Ubicaciones"),
        "location_on",
        _("Renombrar, fusionar y situar en el mapa"),
        reverse("admin_locations"),
    )
    if locations:
        row.badges.append(
            Badge(
                ngettext("%(count)s por revisar", "%(count)s por revisar", locations)
                % {"count": locations}
            )
        )
        alert(
            "catalog",
            (
                ngettext(
                    "%(count)s ubicación por revisar",
                    "%(count)s ubicaciones por revisar",
                    locations,
                )
                % {"count": locations}
            ),
            row.url,
        )
    if unplaced:
        row.badges.append(
            Badge(
                (
                    ngettext("%(count)s sin situar", "%(count)s sin situar", unplaced)
                    % {"count": unplaced}
                ),
                INFO,
            )
        )
    rows.append(row)

    rows.append(
        Row(_("Fusionar personas"), "merge", _("Unificar duplicados"), reverse("admin_merge"))
    )
    candidates = counts["candidates"]
    row = Row(
        _("Limpiar personas"),
        "person_remove",
        _("Con 1 o 2 fotos y sin relaciones · papelera"),
        reverse("admin_people_cleanup"),
    )
    if candidates:
        row.badges.append(
            Badge(
                (
                    ngettext("%(count)s candidata", "%(count)s candidatas", candidates)
                    % {"count": candidates}
                ),
                INFO,
            )
        )
    rows.append(row)

    thresholds = CatalogSettings.load()
    rows.append(
        Row(
            _("Umbrales de votación"),
            "tune",
            _("%(votes)s votos · %(ratio)s")
            % {
                "votes": thresholds.vote_min_approvals,
                "ratio": thresholds.vote_approval_ratio,
            },
            reverse("admin_thresholds"),
        )
    )
    blocks.append(
        Block("catalog", _("Catálogo"), "category", _("Las piezas con las que se cataloga"), rows)
    )

    # --- Imagen e IA --------------------------------------------------------------------
    rows = []
    variants = PhotoVariant.objects.aggregate(count=Count("pk"), size=Sum("size"))
    row = Row(
        _("Coloreado y restauración"),
        "palette",
        (
            ngettext("%(count)s versión", "%(count)s versiones", variants["count"])
            % {"count": variants["count"]}
        )
        + " · "
        + filesizeformat(variants["size"] or 0),
        reverse("admin_colorize"),
    )
    if counts["batches"]:
        row.badges.append(
            Badge(
                (
                    ngettext(
                        "%(count)s lote en curso",
                        "%(count)s lotes en curso",
                        counts["batches"],
                    )
                    % {"count": counts["batches"]}
                ),
                INFO,
            )
        )
    rows.append(row)

    # Eye colour (docs/spec/eye-color.md, 7): versions with eyes to correct.
    from catalog.services import eye_colors

    eye_pending = eye_colors.pending_count()
    row = Row(
        _("Color de ojos"),
        "visibility",
        (
            ngettext(
                "%(count)s versión por corregir", "%(count)s versiones por corregir", eye_pending
            )
            % {"count": eye_pending}
        )
        if eye_pending
        else _("Todo al día"),
        reverse("admin_eye_color"),
    )
    # No «Requiere atención» chip: the eyes are corrected only when an administrator
    # decides, so versions not corrected are not a task (docs/spec/eye-color.md, 7).
    rows.append(row)

    ai_paid = ai_paid_card()
    if ai_paid:
        from catalog.templatetags.catalog_tags import usd

        row = Row(
            _("IA de pago"),
            "star_shine",
            _("%(spent)s de %(budget)s este mes")
            % {"spent": usd(ai_paid["spent"]), "budget": usd(ai_paid["budget"])},
            reverse("admin_ai"),
        )
        if ai_paid["paused"]:
            row.badges.append(Badge(_("En pausa")))
            alert("image", _("IA de pago en pausa"), row.url, INFO)
        rows.append(row)

    # «Recuperar bordes» (docs/spec/rounded-corners.md, 5): only with proposals.
    from catalog.models import CornerRecovery

    recoveries = CornerRecovery.objects.filter(
        status=CornerRecovery.Status.PENDING, photo__discarded=False
    ).count()
    if recoveries:
        rows.append(
            Row(
                _("Recuperar bordes"),
                "rounded_corner",
                ngettext(
                    "%(count)s foto se puede ampliar al recorte completo",
                    "%(count)s fotos se pueden ampliar al recorte completo",
                    recoveries,
                )
                % {"count": recoveries},
                reverse("admin_corners"),
            )
        )

    missing = counts["thumbnails"]
    row = Row(
        _("Miniaturas"),
        "image",
        (
            ngettext(
                "%(count)s foto sin miniaturas: se está generando",
                "%(count)s fotos sin miniaturas: se están generando",
                missing,
            )
            % {"count": missing}
        )
        if missing
        else _("Todas generadas"),
        None,
    )
    if missing:
        alert(
            "image",
            (
                ngettext("%(count)s foto sin miniaturas", "%(count)s fotos sin miniaturas", missing)
                % {"count": missing}
            ),
            None,
            INFO,
        )
    rows.append(row)
    blocks.append(
        Block("image", _("Imagen e IA"), "wand_stars", _("Restaurar, colorear y versiones"), rows)
    )

    # --- Vídeos y música ----------------------------------------------------------------
    rows = []
    row = Row(_("Vídeos"), "movie", _("Cola, vídeos automáticos y espacio"), reverse("video_admin"))
    if _videos_suspended():
        row.badges.append(Badge(_("En pausa")))
        alert("media", _("Vídeos en pausa: disco casi lleno"), row.url, INFO)
    rows.append(row)

    music = music_counts()
    row = Row(
        _("Música"),
        "music_note",
        (
            ngettext(
                "%(count)s canción etiquetada", "%(count)s canciones etiquetadas", music["ready"]
            )
            % {"count": music["ready"]}
        ),
        reverse("music_admin"),
    )
    if music["failed"]:
        row.badges.append(
            Badge(
                npgettext("songs", "%(count)s con error", "%(count)s con error", music["failed"])
                % {"count": music["failed"]}
            )
        )
        alert(
            "media",
            (
                ngettext(
                    "%(count)s canción con error", "%(count)s canciones con error", music["failed"]
                )
                % {"count": music["failed"]}
            ),
            row.url,
        )
    rows.append(row)
    blocks.append(Block("media", _("Vídeos y música"), "movie", _("Recuerdos en movimiento"), rows))

    # --- Compartir ----------------------------------------------------------------------
    blocks.append(
        Block(
            "share",
            _("Compartir"),
            "share",
            _("Fuera de PhotoTag"),
            [
                Row(
                    _("Webs para la familia"),
                    "public",
                    _("Fotos y árbol de otra rama"),
                    reverse("family_sites"),
                )
            ],
        )
    )

    # --- Sistema: feature usage for administrators; archive, users and audit for the
    # superadmin --------------------------------------------------------------------------
    from catalog.services import feature_usage

    candidates = feature_usage.candidates_count()
    row = Row(
        _("Uso de funcionalidades"),
        "monitoring",
        _("Qué se usa, quién y por qué no"),
        reverse("usage_panel"),
    )
    if candidates:
        row.badges.append(
            Badge(
                ngettext(
                    "%(count)s candidata a retirar", "%(count)s candidatas a retirar", candidates
                )
                % {"count": candidates},
                INFO,
            )
        )
    usage_row = row
    stats_row = Row(
        _("Origen y colaboración"),
        "groups",
        _("Cuántas fotos entran por cada vía y quién colabora"),
        reverse("admin_stats"),
    )
    if user.is_superadmin:
        archive_alerts = archive_alert_texts()
        row = Row(
            _("Archivo y copias"),
            "cloud_sync",
            archive_alerts[0] if archive_alerts else archive_status_line(),
            reverse("admin_archive"),
        )
        if archive_alerts:
            row.badges.append(
                Badge(
                    ngettext("%(count)s aviso", "%(count)s avisos", len(archive_alerts))
                    % {"count": len(archive_alerts)}
                )
            )
        for text in archive_alerts:
            alert("system", text, row.url, INFO)
        rows = [
            row,
            usage_row,
            stats_row,
            Row(
                _("Usuarios"),
                "manage_accounts",
                _("Altas, roles y contraseñas"),
                reverse("user_list"),
            ),
            Row(
                _("Auditoría"),
                "history",
                _("Todo lo que ha hecho cada usuario"),
                reverse("audit"),
            ),
        ]
        blocks.append(
            Block(
                "system",
                _("Sistema"),
                "admin_panel_settings",
                _("Copias, usuarios, auditoría y uso"),
                rows,
            )
        )
    else:
        blocks.append(
            Block(
                "system",
                _("Sistema"),
                "admin_panel_settings",
                _("Cómo se usa PhotoTag"),
                [usage_row, stats_row],
            )
        )

    return alerts, [block for block in blocks if block.rows]


def archive_alert_texts():
    """The archive's active alerts and a failed database backup, as one line each."""
    from exporter.models import BackupRun
    from exporter.services import storage_alerts

    texts = [storage_alerts.text(entry.key) for entry in storage_alerts.active()]
    latest = BackupRun.objects.first()
    if latest is not None and latest.local_status == BackupRun.Result.FAILED:
        texts.append(_("La última copia local ha fallado"))
    if latest is not None and latest.remote_status == BackupRun.Result.FAILED:
        texts.append(_("La última copia externa ha fallado"))
    return texts


def archive_status_line():
    """«Drive al día · copia en los discos: hoy 04:00» when there is nothing to tell."""
    from exporter.models import LocalCopyRun, StorageStatus

    parts = []
    if settings.STORAGE_ENABLED:
        status = StorageStatus.objects.filter(pk=1).first()
        if status is None or not status.checked_at:
            parts.append(_("Drive sin comprobar"))
        elif status.uploads_pending:
            parts.append(
                ngettext(
                    "%(count)s fichero por subir",
                    "%(count)s ficheros por subir",
                    status.uploads_pending,
                )
                % {"count": status.uploads_pending}
            )
        else:
            parts.append(_("Drive al día"))
    last = LocalCopyRun.objects.filter(status=LocalCopyRun.Status.OK).only("started_at").first()
    if last is not None:
        when = timezone.localtime(last.started_at)
        if when.date() == timezone.localdate():
            day = _("hoy %(time)s") % {"time": date_format(when, "H:i")}
        else:
            day = date_format(when, "SHORT_DATETIME_FORMAT")
        parts.append(_("copia en los discos: %(when)s") % {"when": day})
    return " · ".join(parts) or _("Copias de la base de datos y archivo")
