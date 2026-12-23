"""What the tests of the visits share (docs/spec/visits.md)."""

import datetime
import json

from django.urls import reverse

from catalog.models import (
    Face,
    LifePrecision,
    Person,
    PersonNickname,
    Photo,
    Relationship,
    Scan,
    Visit,
    VisitPhoto,
)
from catalog.services import visits
from catalog.services.names import name_key

SESSION = "session-0001"


def person(name, nickname="", birth=None, sex="", **extra):
    if birth:
        extra |= {"birth_date": datetime.date(birth, 1, 1), "birth_precision": LifePrecision.YEAR}
    found = Person.objects.create(display_name=name, sex=sex, **extra)
    if nickname:
        PersonNickname.objects.create(person=found, text=nickname, text_key=name_key(nickname))
    return found


def parent(of, who):
    return Relationship.objects.create(person_from=who, person_to=of, kind="parent")


def photo(index, year=None, faces=(), **extra):
    """An 800x600 photo without files. faces: [(person or None, x)]."""
    scan, _created = Scan.objects.get_or_create(
        sha256="v" * 64, defaults={"reviewed": True, "file_name": "visits.jpg"}
    )
    if year:
        extra |= {"date_value": datetime.date(year, 1, 1), "date_precision": "year"}
    found = Photo.objects.create(
        scan=scan, file_name=f"visit_{index}.jpg", index=index, width=800, height=600, **extra
    )
    for who, x in faces:
        Face.objects.create(photo=found, person=who, x=x, y=100, w=80, h=100, score=0.9)
    return found


def ready(user, who, photos, status=Visit.Status.READY, **extra):
    visit = Visit.objects.create(interviewee=who, created_by=user, status=status, **extra)
    for order, item in enumerate(photos):
        gaps = visits.gaps_of(item)
        VisitPhoto.objects.create(
            visit=visit,
            photo=item,
            order=order,
            gaps=gaps,
            questions=visits.questions_for(item, who, gaps),
        )
    return visit


def send_chunk(client, visit, index, take=0, data=b"audio", session=SESSION, kind="audio/webm"):
    url = reverse("visit_chunk", args=[visit.pk, index])
    return client.post(f"{url}?take={take}&session={session}", data=data, content_type=kind)


def finish_data(**extra):
    return {
        "session": SESSION,
        "chunks": 2,
        "takes": [{"index": 0, "start": 0, "end": 20}],
        "segments": [],
        "marks": [],
        "started_at": "2026-12-23T10:00:00Z",
        "ended_at": "2026-12-23T10:25:00Z",
        **extra,
    }


def send_finish(client, visit, **extra):
    return client.post(
        reverse("visit_finish", args=[visit.pk]),
        data=json.dumps(finish_data(**extra)),
        content_type="application/json",
    )
