"""Websites for the family (docs/spec/family-sites.md): which photos and names go out.

A photo goes in when at least one person of the circle (family_circle.py) is identified
and accepted in it. Only what this module computes goes out: the photos, the names of the
people identified in them (display name only: never honorifics nor nicknames) and the tree
of the circle. Exclusions (photos, events, persons) and the optional cut-off date are kept
with the site and applied on every generation.
"""

import logging
import secrets
from collections import defaultdict
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import (
    Face,
    FamilySite,
    FamilySiteBuild,
    FamilySiteExclusion,
    Person,
    Photo,
    PhotoEvent,
)
from catalog.services import family_circle, kinship

logger = logging.getLogger("catalog")

Kind = FamilySiteExclusion.Kind


class SiteError(Exception):
    pass


def _admin(user):
    if not (user and user.is_authenticated and user.is_catalog_admin):
        raise PermissionDenied


# ---------------------------------------------------------------------------
# Sites and exclusions
# ---------------------------------------------------------------------------


def _unique_slug(name, site=None):
    base = slugify(name)[:60] or "familia"
    slug, index = base, 2
    others = FamilySite.objects.exclude(pk=site.pk) if site else FamilySite.objects.all()
    while others.filter(slug=slug).exists():
        slug = f"{base}-{index}"
        index += 1
    return slug


def save(user, data, site=None):
    """Create or change a site: name, seeds, ex-partners, cut-off date, undated photos."""
    _admin(user)
    name = " ".join(str(data.get("name") or "").split())[:120]
    if not name:
        raise SiteError(_("Ponle un nombre a la web."))
    seed_ids = [int(pk) for pk in data.get("seeds") or [] if str(pk).isdigit()]
    seeds = list(Person.objects.filter(pk__in=seed_ids, merged_into__isnull=True))
    if not seeds:
        raise SiteError(_("Elige al menos una persona semilla."))
    with transaction.atomic():
        creating = site is None
        site = site or FamilySite(created_by=user, secret=secrets.token_hex(32))
        site.name = name
        site.slug = site.slug or _unique_slug(name)
        site.include_ex_partners = bool(data.get("include_ex_partners"))
        site.cutoff_date = data.get("cutoff_date") or None
        site.exclude_undated = bool(data.get("exclude_undated"))
        site.updated_at = timezone.now()
        site.save()
        site.seeds.set(seeds)
    audit.log(
        user,
        "family_site.create" if creating else "family_site.update",
        None,
        site=site.name,
        seeds=[seed.pk for seed in seeds],
    )
    return site


def delete(user, site):
    _admin(user)
    audit.log(user, "family_site.delete", None, site=site.name)
    site.delete()


def event_key(event_type_id, description_key):
    return f"{event_type_id}:{description_key}"


def exclude(user, site, kind, key):
    _admin(user)
    if kind not in Kind.values:
        raise SiteError(_("Exclusión no válida."))
    exclusion, _created = FamilySiteExclusion.objects.get_or_create(
        site=site, kind=kind, object_key=str(key)[:300], defaults={"created_by": user}
    )
    return exclusion


def include_again(user, site, exclusion_id):
    _admin(user)
    FamilySiteExclusion.objects.filter(site=site, pk=exclusion_id).delete()


# ---------------------------------------------------------------------------
# The selection
# ---------------------------------------------------------------------------


@dataclass
class Selection:
    site: FamilySite
    circle: dict  # person id → group (family_circle)
    photos: list  # Photo, oldest first, undated last
    people: dict  # photo id → [person id] identified in it
    persons: dict  # person id → Person, everyone identified in the photos and the circle
    outsiders: dict  # photo id → [person id] not of the circle
    undated: int = 0
    excluded: dict = field(default_factory=dict)  # kind → set of keys
    graph: object = None

    @property
    def photo_ids(self):
        return [photo.pk for photo in self.photos]

    @property
    def named(self):
        """Ids of everyone whose name goes out: those in the photos and the circle."""
        return set(self.persons)


def processed(photos):
    """Photos that are done: not discarded and not waiting to be turned or cropped again."""
    return photos.visible().filter(pending_rotation=0, pending_crop__isnull=True)


def select(site, graph=None):
    """What a site has right now."""
    graph = graph or kinship.Graph.load()
    seeds = list(site.seeds.values_list("pk", flat=True))
    groups = family_circle.circle(seeds, site.include_ex_partners, graph)
    excluded = defaultdict(set)
    for kind, key in site.exclusions.values_list("kind", "object_key"):
        excluded[kind].add(key)
    faces = Face.objects.filter(
        status=Face.Status.ACTIVE,
        person__isnull=False,
        photo__discarded=False,
        photo__scan__reviewed=True,
    ).values_list("photo_id", "person_id")
    people = defaultdict(list)
    for photo_id, person_id in faces:
        if person_id not in people[photo_id]:
            people[photo_id].append(person_id)
    wanted = [pid for pid, persons in people.items() if any(p in groups for p in persons)]
    photos = processed(Photo.objects.filter(pk__in=wanted)).select_related("location")
    if site.cutoff_date:
        from django.db.models import Q

        photos = photos.filter(Q(date_value__lte=site.cutoff_date) | Q(date_value__isnull=True))
    if site.exclude_undated:
        photos = photos.filter(date_value__isnull=False)
    photos = photos.exclude(pk__in=[int(k) for k in excluded[Kind.PHOTO] if k.isdigit()])
    if excluded[Kind.PERSON]:
        banned = {int(k) for k in excluded[Kind.PERSON] if k.isdigit()}
        photos = photos.exclude(pk__in=[pid for pid, ps in people.items() if banned & set(ps)])
    if excluded[Kind.EVENT]:
        events = PhotoEvent.objects.values_list("photo_id", "event_type_id", "description_key")
        out = {
            photo_id
            for photo_id, type_id, key in events
            if event_key(type_id, key) in excluded[Kind.EVENT]
        }
        photos = photos.exclude(pk__in=out)
    photos = sorted(
        photos, key=lambda p: (p.date_value is None, p.date_value or timezone.now().date(), p.pk)
    )
    in_photos = {person for photo in photos for person in people[photo.pk]}
    persons = {
        person.pk: person for person in Person.objects.filter(pk__in=in_photos | set(groups))
    }
    outsiders = {
        photo.pk: [p for p in people[photo.pk] if p not in groups]
        for photo in photos
        if any(p not in groups for p in people[photo.pk])
    }
    return Selection(
        site=site,
        circle=groups,
        photos=photos,
        people={photo.pk: people[photo.pk] for photo in photos},
        persons=persons,
        outsiders=outsiders,
        undated=sum(1 for photo in photos if photo.date_value is None),
        excluded=dict(excluded),
        graph=graph,
    )


def public_name(person):
    """The name that goes out: the display name, never the honorific nor nicknames."""
    return person.display_name


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------

GROUP_LABELS = {
    family_circle.SEED: lambda: _("Semillas"),
    family_circle.ANCESTOR: lambda: _("Ascendientes"),
    family_circle.SIBLING: lambda: _("Hermanos"),
    family_circle.DESCENDANT: lambda: _("Descendientes"),
    family_circle.PARTNER: lambda: _("Parejas"),
}


def last_done(site):
    return site.builds.filter(status=FamilySiteBuild.Status.DONE).first()


def review(site):
    """Everything the review screen shows."""
    from catalog.models import EventType
    from catalog.services.avatars import avatar_faces

    selection = select(site)
    avatars = avatar_faces(selection.persons)
    for person in selection.persons.values():
        person.avatar_id = avatars.get(person.pk)
    circle_groups = []
    for group in family_circle.ORDER:
        members = [
            selection.persons[pid]
            for pid, value in selection.circle.items()
            if value == group and pid in selection.persons
        ]
        if members:
            members.sort(key=lambda person: person.display_name.lower())
            circle_groups.append({"label": GROUP_LABELS[group](), "persons": members})
    outsiders = sorted(
        (
            {
                "photo": photo,
                "names": [selection.persons[p] for p in selection.outsiders[photo.pk]],
            }
            for photo in selection.photos
            if photo.pk in selection.outsiders
        ),
        key=lambda row: (-len(row["names"]), row["photo"].pk),
    )
    done = last_done(site)
    new = []
    if done is not None:
        before = set(done.photo_ids)
        new = [photo for photo in selection.photos if photo.pk not in before]
    events = defaultdict(set)
    for photo_id, type_id, key in PhotoEvent.objects.filter(
        photo_id__in=selection.photo_ids
    ).values_list("photo_id", "event_type_id", "description_key"):
        events[event_key(type_id, key)].add(photo_id)
    types = {
        t.pk: t for t in EventType.objects.filter(pk__in={int(k.split(":")[0]) for k in events})
    }
    event_rows = sorted(
        (
            {
                "key": key,
                "label": _event_label(types.get(int(key.split(":")[0])), key),
                "count": len(ids),
            }
            for key, ids in events.items()
        ),
        key=lambda row: row["label"].lower(),
    )
    exclusions = list(site.exclusions.all())
    names = {Kind.PERSON: {}, Kind.PHOTO: {}, Kind.EVENT: {}}
    person_ids = [int(e.object_key) for e in exclusions if e.kind == Kind.PERSON]
    for person in Person.objects.filter(pk__in=person_ids):
        names[Kind.PERSON][str(person.pk)] = person.display_name
    for exclusion in exclusions:
        if exclusion.kind == Kind.PERSON:
            exclusion.label = names[Kind.PERSON].get(exclusion.object_key, "?")
        elif exclusion.kind == Kind.PHOTO:
            exclusion.label = _("Foto %(id)s") % {"id": exclusion.object_key}
        else:
            type_id = exclusion.object_key.split(":")[0]
            event_type = EventType.objects.filter(pk=type_id).first() if type_id.isdigit() else None
            exclusion.label = _event_label(event_type, exclusion.object_key)
    return {
        "selection": selection,
        "photos": selection.photos,
        "circle_count": len(selection.circle),
        "circle_groups": circle_groups,
        "outsiders": outsiders,
        "names": sorted(selection.persons.values(), key=lambda p: p.display_name.lower()),
        "avatars": avatars,
        "events": event_rows,
        "exclusions": exclusions,
        "new": new if done is not None else [],
        "last_build": site.builds.first(),
        "decades": sorted({p.decade for p in selection.photos if p.decade is not None}),
    }


def _event_label(event_type, key):
    """For the administrator: the type and the description (the description never goes
    out to the site)."""
    description = key.split(":", 1)[1] if ":" in key else ""
    name = str(event_type) if event_type else "?"
    return f"{name} · {description}" if description else name


# ---------------------------------------------------------------------------
# Generating (the worker)
# ---------------------------------------------------------------------------


def request_build(user, site):
    """«Generar web»: the worker makes it (one generation per site at a time)."""
    _admin(user)
    active = site.builds.filter(
        status__in=(FamilySiteBuild.Status.QUEUED, FamilySiteBuild.Status.RUNNING)
    ).first()
    if active is not None:
        return active
    build = FamilySiteBuild.objects.create(site=site, requested_by=user)
    FamilySite.objects.filter(pk=site.pk).update(status=FamilySite.Status.QUEUED)
    return build


def run_next():
    """Worker job (a light queue): the oldest generation asked for."""
    from catalog.services import family_site_build

    if FamilySiteBuild.objects.filter(status=FamilySiteBuild.Status.RUNNING).exists():
        return None
    build = (
        FamilySiteBuild.objects.filter(status=FamilySiteBuild.Status.QUEUED)
        .order_by("created_at", "pk")
        .first()
    )
    if build is None:
        return None
    if not FamilySiteBuild.objects.filter(pk=build.pk, status="queued").update(
        status=FamilySiteBuild.Status.RUNNING, started_at=timezone.now()
    ):
        return None
    site = build.site
    FamilySite.objects.filter(pk=site.pk).update(status=FamilySite.Status.RUNNING)
    try:
        result = family_site_build.generate(site, progress=lambda p: _progress(build, p))
    except Exception as exc:
        logger.exception("event=family_site_failed site=%s", site.pk)
        FamilySiteBuild.objects.filter(pk=build.pk).update(
            status=FamilySiteBuild.Status.FAILED,
            error=str(exc)[:2000] or _("No se pudo generar la web."),
            finished_at=timezone.now(),
        )
        FamilySite.objects.filter(pk=site.pk).update(status=FamilySite.Status.FAILED)
        return build
    now = timezone.now()
    FamilySiteBuild.objects.filter(pk=build.pk).update(
        status=FamilySiteBuild.Status.DONE,
        progress=100,
        photos=len(result["photo_ids"]),
        persons=result["persons"],
        size=result["size"],
        photo_ids=result["photo_ids"],
        finished_at=now,
    )
    FamilySite.objects.filter(pk=site.pk).update(
        status=FamilySite.Status.DONE,
        photos=len(result["photo_ids"]),
        persons=result["persons"],
        built_at=now,
    )
    build.refresh_from_db()
    if build.requested_by_id:
        audit.log(
            build.requested_by,
            "family_site.build",
            None,
            site=site.name,
            photos=build.photos,
            persons=build.persons,
        )
    logger.info("event=family_site_built site=%s photos=%s", site.pk, build.photos)
    return build


def _progress(build, value):
    FamilySiteBuild.objects.filter(pk=build.pk).update(progress=max(0, min(99, int(value))))


def recover_interrupted():
    """At worker start-up: a generation cut by a restart failed (it can be asked again)."""
    running = FamilySiteBuild.objects.filter(status=FamilySiteBuild.Status.RUNNING)
    FamilySite.objects.filter(pk__in=running.values("site_id")).update(
        status=FamilySite.Status.FAILED
    )
    return running.update(
        status=FamilySiteBuild.Status.FAILED,
        error=_("Interrumpido al reiniciar el servicio."),
        finished_at=timezone.now(),
    )
