"""Delete people added by mistake or of no interest, with a 30-day bin, and the list of
candidates of «Limpiar personas» (docs/spec/delete-persons.md).

Deleting really removes the person (and the people merged into it); its faces stay in
their photos without a name, optionally ignored so they are never suggested again. A
snapshot (`DeletedPerson`) keeps what is needed to create it again and link back what
still exists. Points already earned are never touched.
"""

import datetime
import difflib
import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import Truncator
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import (
    ASYMMETRIC_KINDS,
    Anecdote,
    DeletedPerson,
    Face,
    FamilySite,
    FamilySiteExclusion,
    Person,
    PersonNickname,
    Photo,
    PhotoEvent,
    PhotoEventPerson,
    PhotoStory,
    Proposal,
    Relationship,
)
from catalog.services import relationships
from catalog.services.names import name_key

logger = logging.getLogger("catalog")

CANDIDATE_MAX_PHOTOS = 2
PROVISIONAL_STALE_DAYS = 90
LOOKALIKE_RATIO = 0.8


# ---------------------------------------------------------------------------
# What a deletion touches
# ---------------------------------------------------------------------------


def _group(person):
    """The person and every person merged into it (directly or through others)."""
    ids, frontier = {person.pk}, [person.pk]
    while frontier:
        frontier = list(
            Person.objects.filter(merged_into_id__in=frontier)
            .exclude(pk__in=ids)
            .values_list("pk", flat=True)
        )
        ids.update(frontier)
    return ids


def _open_event_proposals(ids):
    """Open event proposals with one of `ids` among their protagonists."""
    return [
        proposal
        for proposal in Proposal.objects.filter(
            kind=Proposal.Kind.EVENT, status=Proposal.Status.OPEN
        )
        if set((proposal.value or {}).get("persons") or []) & ids
    ]


@dataclass
class Impact:
    photos: int = 0
    faces: int = 0
    relations: int = 0
    events: int = 0
    anecdotes: int = 0
    stories: int = 0
    videos: int = 0
    open_proposals: int = 0
    nicknames: int = 0

    def add(self, other):
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))
        return self

    def items(self):
        """[(label, count)] of what is touched, without the zeros, in reading order."""
        from django.utils.translation import ngettext

        rows = [
            (
                self.photos,
                ngettext("Sale en %(count)d foto", "Sale en %(count)d fotos", self.photos),
            ),
            (
                self.relations,
                ngettext("%(count)d relación", "%(count)d relaciones", self.relations),
            ),
            (self.events, ngettext("%(count)d evento", "%(count)d eventos", self.events)),
            (self.anecdotes, ngettext("%(count)d anécdota", "%(count)d anécdotas", self.anecdotes)),
            (self.stories, ngettext("%(count)d historia", "%(count)d historias", self.stories)),
            (self.videos, ngettext("%(count)d vídeo", "%(count)d vídeos", self.videos)),
            (self.nicknames, ngettext("%(count)d apodo", "%(count)d apodos", self.nicknames)),
            (
                self.open_proposals,
                ngettext(
                    "%(count)d propuesta abierta (se anulará)",
                    "%(count)d propuestas abiertas (se anularán)",
                    self.open_proposals,
                ),
            ),
        ]
        return [text % {"count": count} for count, text in rows if count]


def impact(person):
    from videos.models import VideoJob

    ids = _group(person)
    faces = Face.objects.filter(person_id__in=ids)
    return Impact(
        photos=Photo.objects.visible()
        .filter(faces__person_id__in=ids, faces__status=Face.Status.ACTIVE)
        .distinct()
        .count(),
        faces=faces.count(),
        relations=Relationship.objects.filter(
            Q(person_from_id__in=ids) | Q(person_to_id__in=ids)
        ).count(),
        events=PhotoEventPerson.objects.filter(person_id__in=ids)
        .values("photo_event_id")
        .distinct()
        .count(),
        anecdotes=Anecdote.objects.filter(Q(protagonists__in=ids) | Q(told_by_id__in=ids))
        .distinct()
        .count(),
        stories=PhotoStory.objects.filter(Q(persons__in=ids) | Q(told_by_id__in=ids))
        .distinct()
        .count(),
        videos=VideoJob.objects.filter(person_id__in=ids).count(),
        open_proposals=Proposal.objects.filter(
            person_id__in=ids, status=Proposal.Status.OPEN
        ).count()
        + len(_open_event_proposals(ids)),
        nicknames=PersonNickname.objects.filter(person_id__in=ids).count(),
    )


@dataclass
class Blocker:
    text: str
    url: str = ""


def blockers(person):
    """What has to be solved before the person can go: a linked user, anecdotes where it
    is the only protagonist, websites where it is the only seed."""
    ids = _group(person)
    found = []
    for member in Person.objects.filter(pk__in=ids, user__isnull=False).select_related("user"):
        found.append(
            Blocker(
                _("Es la persona de %(user)s. Desvincúlala primero desde Usuarios.")
                % {"user": member.user.get_full_name() or member.user.get_username()},
                reverse("user_edit", args=[member.user_id]),
            )
        )
    alone = (
        Anecdote.objects.filter(pk__in=Anecdote.objects.filter(protagonists__in=ids).values("pk"))
        .annotate(count=Count("protagonists", distinct=True))
        .filter(count=1)
    )
    for anecdote in alone:
        found.append(
            Blocker(
                _(
                    "Es la única protagonista de la anécdota «%(title)s»: cambia sus "
                    "protagonistas o bórrala antes."
                )
                % {"title": Truncator(anecdote.text).chars(40)},
                reverse("person_detail", args=[person.pk]) + "#person-anecdotes-title",
            )
        )
    sites = (
        FamilySite.objects.filter(pk__in=FamilySite.objects.filter(seeds__in=ids).values("pk"))
        .annotate(count=Count("seeds", distinct=True))
        .filter(count=1)
    )
    for site in sites:
        found.append(
            Blocker(
                _("Es la única persona de partida de la web «%(name)s».") % {"name": site.name},
                reverse("family_site_edit", args=[site.pk]),
            )
        )
    return found


def lookalikes(person, limit=3):
    """Active people with a name like this one's (to merge instead of deleting)."""
    key = name_key(person.display_name)
    if not key:
        return []
    scored = []
    for other in (
        Person.objects.active().exclude(pk=person.pk).only("id", "display_name", "honorific")
    ):
        other_key = name_key(other.display_name)
        ratio = difflib.SequenceMatcher(None, key, other_key).ratio()
        if other_key == key or key in other_key or other_key in key or ratio >= LOOKALIKE_RATIO:
            scored.append((ratio, other))
    scored.sort(key=lambda item: (-item[0], item[1].pk))
    return [other for _ratio, other in scored[:limit]]


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def _snapshot(person, ids):
    """Everything needed to create the person again and link back what still exists."""
    from catalog.services import avatars

    faces = list(Face.objects.filter(person_id__in=ids).values_list("pk", flat=True))
    relations = [
        {
            "from": None if row.person_from_id in ids else row.person_from_id,
            "to": None if row.person_to_id in ids else row.person_to_id,
            "kind": row.kind,
            "activity": row.activity,
        }
        for row in Relationship.objects.filter(Q(person_from_id__in=ids) | Q(person_to_id__in=ids))
        # A relationship between two of the deleted group goes with them.
        if not (row.person_from_id in ids and row.person_to_id in ids)
    ]
    return {
        "display_name": person.display_name,
        "honorific": person.honorific,
        "is_pet": person.is_pet,
        "notes": person.notes,
        "is_provisional": person.is_provisional,
        "created_by": person.created_by_id,
        "birth": [str(person.birth_date or ""), person.birth_precision],
        "death": [str(person.death_date or ""), person.death_precision],
        "nicknames": [
            [n.text, n.text_key, n.emoji]
            for n in PersonNickname.objects.filter(person_id__in=ids).order_by("pk")
        ],
        "avatar_face": avatars.avatar_face_id(person),
        "faces": faces,
        "relations": relations,
        "events": [
            [row.photo_event_id, row.position]
            for row in PhotoEventPerson.objects.filter(person_id__in=ids)
        ],
        "anecdotes": sorted(
            set(Anecdote.objects.filter(protagonists__in=ids).values_list("pk", flat=True))
        ),
        "told_anecdotes": list(
            Anecdote.objects.filter(told_by_id__in=ids).values_list("pk", flat=True)
        ),
        "stories": sorted(
            set(PhotoStory.objects.filter(persons__in=ids).values_list("pk", flat=True))
        ),
        "told_stories": list(
            PhotoStory.objects.filter(told_by_id__in=ids).values_list("pk", flat=True)
        ),
        "sites": sorted(set(FamilySite.objects.filter(seeds__in=ids).values_list("pk", flat=True))),
    }


@transaction.atomic
def delete(admin, person, ignore_faces=True):
    """Delete `person` (see the module docstring). Returns its DeletedPerson."""
    from catalog.services.voting import refresh_photo_status

    person = Person.objects.select_for_update().get(pk=person.pk)
    if person.merged_into_id:
        raise ValidationError(_("Esa persona ya está fusionada en otra."))
    found = blockers(person)
    if found:
        raise ValidationError([blocker.text for blocker in found])
    ids = _group(person)
    summary = impact(person)
    now = timezone.now()
    snapshot = _snapshot(person, ids)
    snapshot["ignored_faces"] = bool(ignore_faces)
    record = DeletedPerson.objects.create(
        name=person.shown_name, snapshot=snapshot, deleted_by=admin, deleted_at=now
    )

    faces = Face.objects.filter(person_id__in=ids)
    photo_ids = set(faces.values_list("photo_id", flat=True))
    if ignore_faces:
        faces.update(person=None, ignored=True, ignored_by=admin, ignored_at=now)
    else:
        faces.update(person=None)

    # Open proposals about the person are cancelled; their votes stay as history and
    # their authors hear about it in their next summary (decided_at).
    open_proposals = list(Proposal.objects.filter(person_id__in=ids, status=Proposal.Status.OPEN))
    open_proposals += _open_event_proposals(ids)
    for proposal in open_proposals:
        if proposal.photo_id:
            photo_ids.add(proposal.photo_id)
    Proposal.objects.filter(pk__in=[p.pk for p in open_proposals]).update(
        status=Proposal.Status.CANCELLED, decided_at=now
    )

    for anecdote in Anecdote.objects.filter(protagonists__in=ids).distinct():
        anecdote.protagonists.remove(*ids)
    for story in PhotoStory.objects.filter(persons__in=ids).distinct():
        story.persons.remove(*ids)
    for site in FamilySite.objects.filter(seeds__in=ids).distinct():
        site.seeds.remove(*ids)
    FamilySiteExclusion.objects.filter(
        kind=FamilySiteExclusion.Kind.PERSON, object_key__in=[str(pk) for pk in ids]
    ).delete()

    # Merged people first: they point at the person (merged_into would free them).
    # Relationships, event roles, nicknames, vetoes and videos go with the rows (the
    # videos' files through their post_delete signal and FileCleanup).
    Person.objects.filter(pk__in=ids - {person.pk}).delete()
    person.delete()

    Photo.objects.filter(pk__in=photo_ids).update(catalog_changed_at=now)
    for photo in Photo.objects.filter(pk__in=photo_ids):
        refresh_photo_status(photo)
    audit.log(
        admin,
        "person.delete",
        None,
        name=record.name,
        deleted_id=record.pk,
        faces_ignored=bool(ignore_faces),
        impact={key: getattr(summary, key) for key in summary.__dataclass_fields__},
    )
    logger.info("event=person_deleted person=%s faces=%d", record.name, summary.faces)
    return record


@dataclass
class BatchResult:
    deleted: list = field(default_factory=list)
    skipped: list = field(default_factory=list)  # [(person, [blocker texts])]


def batch_impact(people):
    """(total Impact, [(person, blockers)] of those that would be skipped)."""
    total, skipped = Impact(), []
    for person in people:
        found = blockers(person)
        if found:
            skipped.append((person, found))
        else:
            total.add(impact(person))
    return total, skipped


def delete_many(admin, people, ignore_faces=True):
    result = BatchResult()
    for person in people:
        try:
            result.deleted.append(delete(admin, person, ignore_faces))
        except ValidationError as exc:
            result.skipped.append((person, exc.messages))
    return result


# ---------------------------------------------------------------------------
# Bin
# ---------------------------------------------------------------------------


def _date(value):
    return datetime.date.fromisoformat(value) if value else None


@transaction.atomic
def restore(admin, record):
    """Create the person again (new id) and link back what still exists. Returns
    (person, [what could not be linked back])."""
    record = DeletedPerson.objects.select_for_update().get(pk=record.pk)
    if record.restored_at:
        raise ValidationError(_("Esa persona ya se recuperó."))
    data = record.snapshot
    birth, death = data.get("birth") or ["", ""], data.get("death") or ["", ""]
    person = Person.objects.create(
        display_name=data["display_name"],
        honorific=data.get("honorific", ""),
        is_pet=data.get("is_pet", False),
        notes=data.get("notes", ""),
        is_provisional=data.get("is_provisional", False),
        created_by_id=data.get("created_by"),
        birth_date=_date(birth[0]),
        birth_precision=birth[1],
        death_date=_date(death[0]),
        death_precision=death[1],
    )
    missing = []

    for text, key, emoji in data.get("nicknames", []):
        PersonNickname.objects.get_or_create(
            person=person, text_key=key, defaults={"text": text, "emoji": emoji}
        )

    face_ids = data.get("faces", [])
    free = Face.objects.filter(pk__in=face_ids, person__isnull=True)
    linked = set(free.values_list("pk", flat=True))
    photo_ids = set(free.values_list("photo_id", flat=True))
    free.update(person=person, ignored=False, ignored_by=None, ignored_at=None)
    lost_faces = len(face_ids) - len(linked)
    if lost_faces:
        missing.append(
            _("%(count)d caras ya no se pudieron enlazar (son de otra persona o ya no existen).")
            % {"count": lost_faces}
        )
    if data.get("avatar_face") in linked:
        person.avatar_face_id = data["avatar_face"]
        person.save(update_fields=["avatar_face"])

    lost_relations = 0
    for row in data.get("relations", []):
        other = row["to"] if row["from"] is None else row["from"]
        if not Person.objects.filter(pk=other, merged_into__isnull=True).exists():
            lost_relations += 1
            continue
        a = person.pk if row["from"] is None else row["from"]
        b = person.pk if row["to"] is None else row["to"]
        if row["kind"] not in ASYMMETRIC_KINDS:
            a, b = min(a, b), max(a, b)  # stored in canonical order (services.kinship)
        if Relationship.objects.filter(relationships.field_filter(a, b, row["kind"])).exists():
            lost_relations += 1  # the field got another value meanwhile
            continue
        Relationship.objects.create(
            person_from_id=a,
            person_to_id=b,
            kind=row["kind"],
            activity=row.get("activity", ""),
            created_by=admin,
        )
    if lost_relations:
        missing.append(
            _("%(count)d relaciones no se recuperaron: la otra persona ya no está.")
            % {"count": lost_relations}
        )

    lost_events = 0
    for event_id, position in data.get("events", []):
        event = PhotoEvent.objects.filter(pk=event_id).first()
        if event is None:
            lost_events += 1
            continue
        taken = set(event.people.values_list("position", flat=True))
        while position in taken:
            position += 1
        PhotoEventPerson.objects.create(photo_event=event, person=person, position=position)
    if lost_events:
        missing.append(_("%(count)d eventos ya no existen.") % {"count": lost_events})

    for anecdote in Anecdote.objects.filter(pk__in=data.get("anecdotes", [])):
        anecdote.protagonists.add(person)
    Anecdote.objects.filter(pk__in=data.get("told_anecdotes", []), told_by__isnull=True).update(
        told_by=person
    )
    for story in PhotoStory.objects.filter(pk__in=data.get("stories", [])):
        story.persons.add(person)
    PhotoStory.objects.filter(pk__in=data.get("told_stories", []), told_by__isnull=True).update(
        told_by=person
    )
    for site in FamilySite.objects.filter(pk__in=data.get("sites", [])):
        site.seeds.add(person)

    if data.get("ignored_faces") is not None:
        missing.append(_("Las propuestas anuladas no se recuperan."))
    from catalog.services.voting import refresh_photo_status

    now = timezone.now()
    Photo.objects.filter(pk__in=photo_ids).update(catalog_changed_at=now)
    for photo in Photo.objects.filter(pk__in=photo_ids):
        refresh_photo_status(photo)
    record.restored_at = now
    record.restored_person = person
    record.save(update_fields=["restored_at", "restored_person"])
    audit.log(admin, "person.restore", person, name=record.name, deleted_id=record.pk)
    return person, missing


def bin_entries():
    return DeletedPerson.objects.filter(restored_at__isnull=True).select_related("deleted_by")


def purge(now=None):
    """Nightly: snapshots older than DELETED_PERSON_KEEP_DAYS are deleted for good."""
    limit = (now or timezone.now()) - datetime.timedelta(days=settings.DELETED_PERSON_KEEP_DAYS)
    count, _detail = DeletedPerson.objects.filter(deleted_at__lt=limit).delete()
    if count:
        logger.info("event=deleted_persons_purged count=%d", count)
    return count


# ---------------------------------------------------------------------------
# «Limpiar personas»
# ---------------------------------------------------------------------------


def candidates():
    """People that look expendable: 1 or 2 photos, no relations, no linked user, no life
    dates, no anecdotes or stories and not marked «Mantener». Fewest photos and oldest
    first."""
    active_faces = Q(faces__status=Face.Status.ACTIVE, faces__photo__discarded=False)
    return (
        Person.objects.active()
        .filter(keep=False, user__isnull=True, birth_date__isnull=True, death_date__isnull=True)
        .annotate(
            photo_count=Count("faces__photo", filter=active_faces, distinct=True),
            relation_count=Count("relationships_from", distinct=True)
            + Count("relationships_to", distinct=True),
            anecdote_count=Count("anecdotes", distinct=True)
            + Count("told_anecdotes", distinct=True),
            story_count=Count("mentioned_in_stories", distinct=True)
            + Count("told_stories", distinct=True),
        )
        .filter(
            photo_count__gte=1,
            photo_count__lte=CANDIDATE_MAX_PHOTOS,
            relation_count=0,
            anecdote_count=0,
            story_count=0,
        )
        .select_related("created_by")
        .order_by("photo_count", "created_at", "pk")
    )


def candidate_count():
    return candidates().count()


def stale_provisional(now=None):
    """Provisional people created over PROVISIONAL_STALE_DAYS ago: often mistakes."""
    limit = (now or timezone.now()) - datetime.timedelta(days=PROVISIONAL_STALE_DAYS)
    return (
        Person.objects.active()
        .filter(is_provisional=True, created_at__lt=limit, user__isnull=True)
        .select_related("created_by")
        .order_by("created_at", "pk")
    )


def keep(admin, person):
    """«Mantener»: out of the candidates for good."""
    person.keep, person.keep_by, person.keep_at = True, admin, timezone.now()
    person.save(update_fields=["keep", "keep_by", "keep_at"])
    audit.log(admin, "person.keep", person)


# ---------------------------------------------------------------------------
# Ignored faces
# ---------------------------------------------------------------------------


def ignore_face(admin, face):
    """«No sugerir esta cara»: only faces without a name."""
    from catalog.services.voting import refresh_photo_status

    if face.person_id:
        raise ValidationError(_("Esta cara ya tiene nombre."))
    face.ignored, face.ignored_by, face.ignored_at = True, admin, timezone.now()
    face.save(update_fields=["ignored", "ignored_by", "ignored_at"])
    refresh_photo_status(face.photo)
    audit.log(admin, "face.ignore", face.photo, face=face.pk)


def unignore_face(admin, face):
    from catalog.services.voting import refresh_photo_status

    face.ignored, face.ignored_by, face.ignored_at = False, None, None
    face.save(update_fields=["ignored", "ignored_by", "ignored_at"])
    refresh_photo_status(face.photo)
    audit.log(admin, "face.unignore", face.photo, face=face.pk)
