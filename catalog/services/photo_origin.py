"""How each photo came in (docs/spec/admin-stats.md, 1): scanned, with the phone or
uploaded by hand. Nothing new is stored: it comes from the scan's uploads and source."""

from django.db.models import Case, CharField, OuterRef, Q, Subquery, Value, When
from django.utils.translation import gettext_lazy as _

SCAN, MOBILE, SINGLE = "scan", "mobile", "single"
ORIGINS = (SCAN, MOBILE, SINGLE)
SCANNER = "scanner"  # «Subidas por»: the scanner folder (no uploader)
MOBILE_SOURCE = "mobile"  # Scan.source of a scan made from the phone's shots

LABELS = {SCAN: _("Escaneadas"), MOBILE: _("Con el móvil"), SINGLE: _("Subidas a mano")}
ICONS = {SCAN: "document_scanner", MOBILE: "mobile", SINGLE: "upload"}


def _kinds():
    from catalog.models import Upload

    return (Upload.Kind.MOBILE_SINGLE, Upload.Kind.MOBILE_PAGE), Upload.Kind.SINGLE


def first_upload_kind(scan_ref):
    """The kind of the first upload of the scan at `scan_ref` (an OuterRef), as a
    Subquery: a scan with several uploads counts by its first one."""
    from catalog.models import Upload

    return Subquery(
        Upload.objects.filter(scan=scan_ref).order_by("created_at", "id").values("kind")[:1]
    )


def origin_case(source_field, kind_field):
    """Case/When on a scan's source and its first upload's kind (annotated as
    `kind_field`): MOBILE, SINGLE or SCAN (a scanner-folder scan, or kind «scan»)."""
    mobile_kinds, single = _kinds()
    return Case(
        When(
            Q(**{source_field: MOBILE_SOURCE}) | Q(**{f"{kind_field}__in": mobile_kinds}),
            then=Value(MOBILE),
        ),
        When(**{kind_field: single}, then=Value(SINGLE)),
        default=Value(SCAN),
        output_field=CharField(),
    )


def with_origin(photos):
    """Photos annotated with `origin`, with no query per photo. Photos added by hand to a
    scan (PhotoAddition) are photos of that scan: they take its origin."""
    return photos.annotate(_upload_kind=first_upload_kind(OuterRef("scan_id"))).annotate(
        origin=origin_case("scan__source", "_upload_kind")
    )


def scans_with_origin(scans):
    """Scans annotated with `origin`, as their photos."""
    return scans.annotate(_upload_kind=first_upload_kind(OuterRef("pk"))).annotate(
        origin=origin_case("source", "_upload_kind")
    )


def origin(photo):
    """The origin of one photo."""
    scan = photo.scan
    if scan.source == MOBILE_SOURCE:
        return MOBILE
    kind = scan.uploads.order_by("created_at", "id").values_list("kind", flat=True).first()
    mobile_kinds, single = _kinds()
    if kind in mobile_kinds:
        return MOBILE
    if kind == single:
        return SINGLE
    return SCAN


def selected_origins(params):
    """The origins chosen in the gallery (?origin=mobile&origin=single), in order."""
    chosen = []
    for value in params.getlist("origin"):
        if value in ORIGINS and value not in chosen:
            chosen.append(value)
    return chosen


def selected_uploader(params):
    """«Subidas por»: a user id (int), SCANNER, or None."""
    value = params.get("uploader", "")
    if value == SCANNER:
        return SCANNER
    return int(value) if value.isdigit() else None


def filter_photos(photos, params):
    """The gallery's «Origen» and «Subidas por» filters on `photos`."""
    from catalog.models import Photo

    origins = selected_origins(params)
    if origins:
        ids = with_origin(Photo.objects.order_by()).filter(origin__in=origins).values("pk")
        photos = photos.filter(pk__in=ids)
    uploader = selected_uploader(params)
    if uploader == SCANNER:
        photos = photos.filter(scan__uploaded_by__isnull=True)
    elif uploader is not None:
        photos = photos.filter(scan__uploaded_by_id=uploader)
    return photos


def counts(photos):
    """{origin: photos} among `photos` (a gallery queryset), in one query."""
    from django.db.models import Count

    from catalog.models import Photo

    rows = (
        with_origin(Photo.objects.filter(pk__in=photos.order_by().values("pk")).order_by())
        .values("origin")
        .annotate(n=Count("pk"))
    )
    found = {row["origin"]: row["n"] for row in rows}
    return {key: found.get(key, 0) for key in ORIGINS}


def uploader_options():
    """[(value, label)] of «Subidas por»: each user who has uploaded something, then
    «Carpeta del escáner» if there are scans with no uploader."""
    from django.contrib.auth import get_user_model

    from catalog.models import Scan

    users = (
        get_user_model()
        .objects.filter(uploaded_scans__isnull=False)
        .distinct()
        .order_by("display_name", "username")
    )
    options = [(str(user.pk), user.get_display_name()) for user in users]
    if Scan.objects.filter(uploaded_by__isnull=True).exists():
        options.append((SCANNER, str(_("Carpeta del escáner"))))
    return options
