from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.services import audit
from catalog.models import Face, Person, Photo, Proposal
from catalog.services import event_people, person_details, relationships, vetoes


@transaction.atomic
def _move_stories(source, target):
    """Stories told by or mentioning `source` now are `target`'s (voice-stories.md)."""
    from catalog.models import PhotoStory, Visit

    PhotoStory.objects.filter(told_by=source).update(told_by=target)
    Visit.objects.filter(interviewee=source).update(interviewee=target)
    for story in PhotoStory.objects.filter(persons=source):
        story.persons.remove(source)
        story.persons.add(target)
    _move_anecdotes(source, target)


def _move_anecdotes(source, target):
    """Anecdotes told by or about `source` now are `target`'s (anecdotes.md)."""
    from catalog.models import Anecdote

    Anecdote.objects.filter(told_by=source).update(told_by=target)
    for anecdote in Anecdote.objects.filter(protagonists=source):
        anecdote.protagonists.remove(source)
        anecdote.protagonists.add(target)


def merge_persons(admin, source, target):
    """Merge `source` into `target`: faces, proposals, relationships and user link move to
    the target."""
    if source.pk == target.pk:
        raise ValidationError(_("No se puede fusionar una persona consigo misma."))
    source = Person.objects.select_for_update().get(pk=source.pk)
    target = Person.objects.select_for_update().get(pk=target.pk)
    if source.merged_into_id or target.merged_into_id:
        raise ValidationError(_("Solo se pueden fusionar personas activas."))

    photo_ids = set(Face.objects.filter(person=source).values_list("photo_id", flat=True))
    Face.objects.filter(person=source).update(person=target)
    Proposal.objects.filter(person=source).update(person=target)
    relationships.move_to(source, target)
    person_details.move_to(source, target)
    vetoes.move_on_merge(source, target)
    event_people.merge(source, target)
    _move_stories(source, target)
    Photo.objects.filter(pk__in=photo_ids).update(catalog_changed_at=timezone.now())

    if source.user_id and not target.user_id:
        target.user_id = source.user_id
        source.user = None
        source.save(update_fields=["user"])
    if source.notes and source.notes not in target.notes:
        target.notes = "\n".join(filter(None, [target.notes, source.notes]))
    target.is_provisional = False
    target.save()

    source.merged_into = target
    source.user = None
    source.save(update_fields=["merged_into", "user"])
    audit.log(admin, "person.merge", target, source_id=source.pk, source_name=source.display_name)
    return target


def photo_count(person):
    return (
        Photo.objects.visible()
        .filter(faces__person=person, faces__status=Face.Status.ACTIVE)
        .distinct()
        .count()
    )


@transaction.atomic
def rename_person(admin, person, name):
    """Give `person` a new display name (normalized)."""
    from catalog.services.names import normalize_name

    new = normalize_name(name)
    if not new:
        raise ValidationError(_("El nombre no puede estar vacío."))
    old = person.display_name
    if new == old:
        return person
    # Names repeat in a family (a grandmother and her granddaughter, both Ana): it is
    # allowed, and the view only warns (voting.people_named).
    person.display_name = new
    person.save(update_fields=["display_name"])
    # A catalog change of every photo where they appear.
    photo_ids = Face.objects.filter(person=person).values_list("photo_id", flat=True)
    Photo.objects.filter(pk__in=set(photo_ids)).update(catalog_changed_at=timezone.now())
    # «Boda de Luis y Ana» follows the new name (docs/spec/events.md).
    event_people.refresh_for(person)
    audit.log(admin, "person.rename", person, old=old, new=new)
    return person
