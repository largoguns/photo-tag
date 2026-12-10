"""Each person's eye colour and what the coloured versions owe it (docs/spec/eye-color.md).

- Samples: the irises of a person's faces on original colour photos (`measure_pending`),
  one EyeSample per face, kept also when discarded.
- References: one PersonEyeColor per person, from their samples (`refresh_reference`), or
  chosen by hand (`set_manual`).
- What a coloured version needs: `targets` (what to put in each face), `pending_variants`
  (versions to correct) and `plan_scope` (what a batch would do, without image work).

The image work is scanner/services/eye_color.py; the jobs that write images,
catalog/services/eye_fix_jobs.py.
"""

import logging

import cv2
import numpy as np
from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from catalog.models import (
    EyeSample,
    Face,
    Person,
    PersonEyeColor,
    Photo,
    PhotoVariant,
)
from scanner.services import eye_color, face_mesh, images

logger = logging.getLogger(__name__)

# options["eye_fix_version"]. 2: a light iris is darkened towards the reference's L too.
# 3: the white of the eye and real highlights keep their light, the pupil is left alone
# and the edge is feathered outwards. Older versions are corrected again (from the
# engine's image). 4: a lighter fleck inside the iris is darkened too (only what touches
# the circle's edge or reaches a highlight's lightness keeps its light), and so is iris
# under a pupil placed a little off.
VERSION = 4

# Reasons a batch skips a face, besides those of eye_color (no image work needed).
MANUAL = "manual"


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------


def references(person_ids=None):
    """{person_id: PersonEyeColor}."""
    rows = PersonEyeColor.objects.all()
    if person_ids is not None:
        rows = rows.filter(person_id__in=list(person_ids))
    return {row.person_id: row for row in rows}


def usable(row):
    """A reference the automatic correction may use."""
    return row is not None and row.has_color and row.confident and not row.disabled


def state(row):
    """«confident», «doubtful», «manual», «none» or «disabled» (the module's chips)."""
    if row is None or not row.has_color:
        return "disabled" if row is not None and row.disabled else "none"
    if row.disabled:
        return "disabled"
    if row.source == PersonEyeColor.Source.MANUAL:
        return "manual"
    return "confident" if row.confident else "doubtful"


def _valid_samples(person):
    """The person's valid samples, on faces still theirs, active, on colour photos."""
    return (
        EyeSample.objects.filter(
            person=person,
            face__person=person,
            face__status=Face.Status.ACTIVE,
            face__photo__color_mode=Photo.ColorMode.COLOR,
            face__photo__discarded=False,
            rejected_reason="",
            l__isnull=False,
        )
        .select_related("face")
        .order_by("-weight", "pk")
    )


def refresh_reference(person, today=None):
    """Calculate the automatic reference of a person again. A manual one stays in use:
    only its stored automatic value changes."""
    rows = list(_valid_samples(person))
    samples = [
        eye_color.Sample((s.l, s.a, s.b), s.weight, s.radius, s.taken_on, key=s.pk) for s in rows
    ]
    result = eye_color.reference(samples, today=today)
    auto = {}
    if result.lab is not None:
        auto = {
            "l": result.lab[0],
            "a": result.lab[1],
            "b": result.lab[2],
            "label": result.label,
            "samples": result.samples,
            "spread": result.spread,
            "confident": result.confident,
        }
    with transaction.atomic():
        row, _created = PersonEyeColor.objects.select_for_update().get_or_create(person=person)
        row.auto = auto
        if row.source == PersonEyeColor.Source.AUTO:
            row.l, row.a, row.b = result.lab if result.lab else (None, None, None)
            row.label = result.label
            row.samples = result.samples
            row.spread = result.spread
            row.confident = result.confident
        row.updated_at = timezone.now()
        row.save()
    return row


def set_manual(person, lab, user=None):
    """«Cambiar» / «Elegir color»: a colour chosen by hand, always confident."""
    from accounts.services import audit

    lab = tuple(float(v) for v in lab)
    with transaction.atomic():
        row, _created = PersonEyeColor.objects.select_for_update().get_or_create(person=person)
        row.l, row.a, row.b = lab
        row.label = eye_color.label_for(lab)
        row.source = PersonEyeColor.Source.MANUAL
        row.confident = True
        row.updated_at = timezone.now()
        row.save()
    if user is not None:
        audit.log(user, "eye_color.manual", person, label=row.label)
    return row


def set_automatic(person, user=None):
    """«Volver al automático»."""
    from accounts.services import audit

    with transaction.atomic():
        row, _created = PersonEyeColor.objects.select_for_update().get_or_create(person=person)
        auto = row.auto or {}
        row.source = PersonEyeColor.Source.AUTO
        row.l, row.a, row.b = auto.get("l"), auto.get("a"), auto.get("b")
        row.label = auto.get("label", "")
        row.samples = auto.get("samples", 0)
        row.spread = auto.get("spread")
        row.confident = bool(auto.get("confident"))
        row.updated_at = timezone.now()
        row.save()
    if user is not None:
        audit.log(user, "eye_color.auto", person)
    return row


def set_disabled(person, disabled, user=None):
    from accounts.services import audit

    row, _created = PersonEyeColor.objects.get_or_create(person=person)
    row.disabled = bool(disabled)
    row.updated_at = timezone.now()
    row.save(update_fields=["disabled", "updated_at"])
    if user is not None:
        audit.log(user, "eye_color.disabled", person, disabled=row.disabled)
    return row


# ---------------------------------------------------------------------------
# Samples
# ---------------------------------------------------------------------------


def _sample_candidates():
    """Faces to measure: active, with a (human) person, on visible colour photos, with
    YuNet's eyes, not measured yet (or measured for another person or image)."""
    return (
        Face.objects.filter(
            status=Face.Status.ACTIVE,
            person__isnull=False,
            person__is_pet=False,
            photo__color_mode=Photo.ColorMode.COLOR,
            photo__discarded=False,
            photo__scan__reviewed=True,
            landmarks__isnull=False,
        )
        .exclude(landmarks=[])
        .filter(
            Q(eye_sample__isnull=True)
            | ~Q(eye_sample__person_id=F("person_id"))
            | ~Q(eye_sample__image_version=F("photo__image_version"))
        )
        .select_related("photo", "person")
        .order_by("photo_id", "pk")
    )


def _baby(person, taken_on, years):
    age = eye_color.age_at(person.birth_date, taken_on)
    return age is not None and age < years


def measure_pending(limit=None, today=None):
    """Measure the faces not measured yet; return the ids of the persons whose samples
    changed. Each photo is read once."""
    faces = list(_sample_candidates()[:limit] if limit else _sample_candidates())
    persons = set()
    by_photo = {}
    for face in faces:
        by_photo.setdefault(face.photo_id, []).append(face)
    for photo_faces in by_photo.values():
        photo = photo_faces[0].photo
        image = cv2.imread(str(images.photo_path(photo.file_name)), cv2.IMREAD_COLOR)
        lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB) if image is not None else None
        for face in photo_faces:
            previous = EyeSample.objects.filter(face=face).values_list("person_id", flat=True)
            persons.update(p for p in previous if p)
            persons.add(face.person_id)
            _measure_one(face, photo, image, lab, today)
    return persons


def _measure_one(face, photo, image, lab, today=None):
    values = {
        "person": face.person,
        "taken_on": photo.date_value,
        "image_version": photo.image_version,
        "measured_at": timezone.now(),
        "l": None,
        "a": None,
        "b": None,
        "weight": 0,
        "radius": 0,
        "eyes_box": None,
        "note": "",
        "rejected_reason": "",
    }
    if image is None:
        values["rejected_reason"] = "no_image"
    elif _baby(face.person, photo.date_value, eye_color.BABY_SAMPLE_YEARS):
        values["rejected_reason"] = eye_color.BABY
    else:
        box = eye_color.FaceBox.of(face)
        try:
            points = face_mesh.points_for_face(image, box)
            measure = eye_color.measure_face(image, box, points, lab=lab)
        except Exception:
            logger.exception("event=eye_sample_failed face=%s", face.pk)
            measure = eye_color.Measure(None, reason=eye_color.ERROR)
        if measure.lab is None:
            values["rejected_reason"] = measure.reason
        else:
            values.update(
                l=measure.lab[0],
                a=measure.lab[1],
                b=measure.lab[2],
                radius=measure.radius,
                eyes_box=measure.eyes_box,
                note=measure.note,
                weight=eye_color.sample_weight(
                    measure.radius, face.sharpness, photo.date_value, measure.cast_weight, today
                ),
            )
    EyeSample.objects.update_or_create(face=face, defaults=values)


def measure_and_refresh(limit=None, all_persons=False):
    """Measure what is missing and calculate the references of the persons affected (or
    of everybody with samples). Returns {person_id: PersonEyeColor}."""
    changed = measure_pending(limit)
    if all_persons:
        changed |= set(EyeSample.objects.exclude(person=None).values_list("person_id", flat=True))
    rows = {}
    for person in Person.objects.filter(pk__in=changed):
        rows[person.pk] = refresh_reference(person)
    if changed:
        logger.info("event=eye_references_refreshed persons=%s", len(rows))
    return rows


def samples_for_page(person, count=8):
    """The samples used, the heaviest first (the crops of the person's page)."""
    return list(_valid_samples(person).exclude(eyes_box=None)[:count])


# ---------------------------------------------------------------------------
# What to put in each face of a version
# ---------------------------------------------------------------------------


def version_faces(photo):
    return list(
        Face.objects.filter(photo=photo, status=Face.Status.ACTIVE)
        .select_related("person")
        .order_by("x", "pk")
    )


def _person_of(face):
    person = face.person
    return person.resolved() if person is not None and person.merged_into_id else person


def reference_reason(person, row, photo):
    """Why the automatic correction leaves a face alone, or ""."""
    if person is None or row is None or not row.has_color:
        return eye_color.NO_REFERENCE
    if row.disabled:
        return eye_color.DISABLED
    if not row.confident:
        return eye_color.NOT_CONFIDENT
    if _baby(person, photo.date_value, eye_color.BABY_FIX_YEARS):
        return eye_color.BABY
    return ""


def targets(photo, shape=None, plan=None, refs=None, previous=None, redo_manual=False):
    """[eye_color.Target] of the active faces of `photo`, left to right.

    `plan`: {face_id: {mode, lab, intensity, circles}} from the «Ojos» tool. Without one,
    each face gets its person's reference, except those corrected by hand in `previous`
    (the version's eye_fix), which keep their colour unless `redo_manual`.
    """
    faces = version_faces(photo)
    height, width = shape[:2] if shape is not None else (photo.height, photo.width)
    scale = (width / max(1, photo.width), height / max(1, photo.height))
    persons = {face.pk: _person_of(face) for face in faces}
    if refs is None:
        refs = references({p.pk for p in persons.values() if p is not None})
    previous = {e.get("face_id"): e for e in (previous or []) if isinstance(e, dict)}
    result = []
    for face in faces:
        person = persons[face.pk]
        target = eye_color.Target(
            face.pk, person.pk if person else None, eye_color.FaceBox.of(face, scale)
        )
        wanted = (plan or {}).get(face.pk)
        if wanted is None and not redo_manual and (previous.get(face.pk) or {}).get("manual"):
            wanted = previous[face.pk]
        if wanted is not None:
            _apply_plan(target, wanted, refs.get(target.person_id), scale)
        else:
            row = refs.get(target.person_id)
            target.reason = reference_reason(person, row, photo)
            if not target.reason:
                target.lab = row.lab
        result.append(target)
    return result


def _apply_plan(target, wanted, row, scale):
    mode = wanted.get("mode", "reference")
    target.mode = mode
    target.intensity = min(1.2, max(0.5, float(wanted.get("intensity") or 1.0)))
    circles = wanted.get("circles") or []
    if circles:
        target.circles = [
            {"x": c["x"] * scale[0], "y": c["y"] * scale[1], "r": c["r"] * scale[0]}
            for c in circles
        ]
    if mode == "skip":
        return
    if mode == "color" and wanted.get("lab"):
        target.lab = eye_color.picked_reference(wanted["lab"])
        target.manual = True
    elif row is not None and row.has_color and not row.disabled:
        target.lab = row.lab
        target.manual = bool(circles)
    else:
        target.reason = eye_color.NO_REFERENCE
    if circles:
        target.manual = True
        # The report keeps the circles in photo pixels, as they were asked.
        target.circles_photo = circles


def report_entries(report, targets_list):
    """The circles of the report in photo pixels (the image may be a scaled copy)."""
    by_face = {t.face_id: t for t in targets_list}
    for entry in report:
        target = by_face.get(entry.get("face_id"))
        circles = getattr(target, "circles_photo", None) if target else None
        if circles:
            entry["circles"] = circles
    return report


def correct(image, photo, plan=None, previous=None, redo_manual=False, mesh=None):
    """(image, report) of a coloured image of `photo`."""
    wanted = targets(photo, image.shape, plan, previous=previous, redo_manual=redo_manual)
    fixed, report = eye_color.fix(image, wanted, mesh=mesh)
    return fixed, report_entries(report, wanted)


def fix_on_save(photo, data):
    """A coloured version about to be saved (colorize_jobs._save_variant): its eyes
    corrected. Returns (data to save, engine's data or None, options to add). A failure
    never stops the version: it is saved as the engine made it."""
    from scanner.services import colorize

    if not settings.EYE_COLOR_FIX:
        return data, None, {}
    try:
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("unreadable image")
        fixed, report = correct(image, photo)
    except Exception as exc:
        logger.exception("event=eye_fix_failed photo=%s", photo.pk)
        return data, None, {"eye_fix": [], "eye_fix_version": VERSION, "eye_fix_error": str(exc)}
    options = {"eye_fix": report, "eye_fix_version": VERSION}
    if fixed is image:
        return data, None, options
    return colorize.encode_jpeg(fixed), data, options


# ---------------------------------------------------------------------------
# Versions to correct
# ---------------------------------------------------------------------------

# Reasons that depend on the face's image, not on the reference: they stay until the
# reference changes.
IMAGE_REASONS = (
    eye_color.TOO_SMALL,
    eye_color.CLOSED,
    eye_color.NO_MESH,
    eye_color.ALREADY_CLOSE_REASON,
)


def face_needs(entry, person_id, row, reason):
    """Whether a face of a version needs correcting: `entry` is its report (or None),
    `reason` why the reference cannot be used now ("" = usable)."""
    if reason:
        return False
    if entry is None:
        return True
    if entry.get("manual"):
        return False
    if entry.get("person_id") != person_id or entry.get("mode", "reference") != "reference":
        return True
    used = entry.get("lab")
    if used is None:
        return True  # it was left alone for lack of a reference, which now exists
    return eye_color.delta_e(used, row.lab) > eye_color.REFERENCE_CHANGED


def _variant_faces(variants):
    photo_ids = {v.photo_id for v in variants}
    faces = {}
    for face in (
        Face.objects.filter(photo_id__in=photo_ids, status=Face.Status.ACTIVE)
        .select_related("person", "photo")
        .order_by("x", "pk")
    ):
        faces.setdefault(face.photo_id, []).append(face)
    return faces


def _colorized(scope_filter=None):
    variants = PhotoVariant.objects.filter(kind=PhotoVariant.Kind.COLORIZED).select_related("photo")
    if scope_filter is not None:
        variants = variants.filter(scope_filter)
    return list(variants.order_by("pk"))


def analyse(variants, redo=False, redo_manual=False, refs=None):
    """For each version: (variant, faces to correct, {reason: faces skipped}, needs it).

    Without `redo`, a version needs it when some face is pending; with it, when some face
    can be corrected at all (from the engine's image)."""
    faces_by_photo = _variant_faces(variants)
    persons = {
        _person_of(f).pk
        for faces in faces_by_photo.values()
        for f in faces
        if f.person_id is not None
    }
    refs = references(persons) if refs is None else refs
    rows = []
    for variant in variants:
        options = variant.options or {}
        if options.get("eye_fix_removed") and not redo:
            continue
        report = {e.get("face_id"): e for e in options.get("eye_fix") or [] if isinstance(e, dict)}
        outdated = bool(report) and (options.get("eye_fix_version") or 0) < VERSION
        to_fix, skipped = 0, {}
        for face in faces_by_photo.get(variant.photo_id, []):
            person = _person_of(face)
            person_id = person.pk if person else None
            row = refs.get(person_id)
            entry = report.get(face.pk)
            if entry and entry.get("manual") and not redo_manual:
                skipped[MANUAL] = skipped.get(MANUAL, 0) + 1
                continue
            reason = reference_reason(person, row, face.photo)
            if reason:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            stale = outdated or face_needs(entry, person_id, row, "")
            if entry and entry.get("reason") in IMAGE_REASONS and not stale:
                # The image did not allow it with this same reference: it still won't.
                skipped[entry["reason"]] = skipped.get(entry["reason"], 0) + 1
            elif stale or redo:
                to_fix += 1
        rows.append((variant, to_fix, skipped, to_fix > 0))
    return rows


def pending_variants():
    """The coloured versions with eyes to correct: a face with a person whose reference
    is usable that was never corrected, or was with a reference that has changed. The
    module's summary, its chip in «Requiere atención» and the nightly job all use this."""
    return [variant for variant, _faces, _skipped, needs in analyse(_colorized()) if needs]


def pending_count():
    return len(pending_variants())


def scope_filter(scope):
    """Q of the versions of a batch's scope: all, persons, an event or chosen photos."""
    kind = (scope or {}).get("type", "all")
    if kind == "persons":
        ids = [int(i) for i in scope.get("persons") or []]
        return Q(photo__faces__person_id__in=ids, photo__faces__status=Face.Status.ACTIVE)
    if kind == "event":
        from catalog.models import PhotoEvent

        event = scope.get("event") or {}
        photos = PhotoEvent.objects.filter(
            event_type_id=event.get("type"), description=event.get("description", "")
        ).values("photo_id")
        return Q(photo_id__in=photos)
    if kind == "photos":
        return Q(photo_id__in=[int(i) for i in scope.get("photos") or []])
    if kind == "variants":
        return Q(pk__in=[int(i) for i in scope.get("variants") or []])
    return None


def plan_scope(scope, options=None):
    """«Calcular»: versions and faces a batch would touch and the faces it would skip,
    by reason. Reads only the database: nothing changes."""
    options = options or {}
    redo = bool(options.get("redo"))
    redo_manual = redo and bool(options.get("redo_manual"))
    variants = _colorized(scope_filter(scope))
    variants = list({v.pk: v for v in variants}.values())
    rows = analyse(variants, redo=redo, redo_manual=redo_manual)
    chosen = [(v, faces) for v, faces, _s, needs in rows if needs]
    skipped = {}
    for _variant, _faces, reasons, _needs in rows:
        for reason, count in reasons.items():
            skipped[reason] = skipped.get(reason, 0) + count
    return {
        "variants": [v.pk for v, _f in chosen],
        "versions": len(chosen),
        "faces": sum(faces for _v, faces in chosen),
        "skipped": skipped,
        "skipped_total": sum(skipped.values()),
    }


def is_corrected(variant):
    entries = (variant.options or {}).get("eye_fix") or []
    return any(isinstance(e, dict) and e.get("applied") for e in entries)


def corrected_names(variant):
    """Shown names of the persons whose eyes this version has corrected."""
    ids = [
        e.get("person_id")
        for e in (variant.options or {}).get("eye_fix") or []
        if isinstance(e, dict) and e.get("applied") and e.get("person_id")
    ]
    persons = {p.pk: p for p in Person.objects.filter(pk__in=ids)}
    names = []
    for pk in ids:
        if pk in persons and persons[pk].shown_name not in names:
            names.append(persons[pk].shown_name)
    return names


def summary():
    """The module's numbers: persons by state and coloured versions."""
    from django.db.models import Count

    rows = references()
    persons = (
        Person.objects.active()
        .filter(is_pet=False, faces__status=Face.Status.ACTIVE)
        .annotate(n=Count("faces"))
        .values_list("pk", flat=True)
    )
    states = {"confident": 0, "doubtful": 0, "manual": 0, "none": 0, "disabled": 0}
    for pk in persons:
        states[state(rows.get(pk))] += 1
    variants = _colorized()
    pending = {v.pk for v, _f, _s, needs in analyse(variants, refs=rows) if needs}
    corrected = sum(1 for v in variants if is_corrected(v))
    total = len(variants)
    return {
        "persons": states,
        "total": total,
        "corrected": corrected,
        "pending": len(pending),
        "nothing": max(0, total - corrected - len(pending)),
    }


def affected_versions(rows=None):
    """{person_id: number of coloured versions where the person appears}."""
    from django.db.models import Count

    counts = (
        PhotoVariant.objects.filter(
            kind=PhotoVariant.Kind.COLORIZED,
            photo__faces__status=Face.Status.ACTIVE,
            photo__faces__person__isnull=False,
        )
        .values("photo__faces__person_id")
        .annotate(n=Count("pk", distinct=True))
    )
    return {row["photo__faces__person_id"]: row["n"] for row in counts}
