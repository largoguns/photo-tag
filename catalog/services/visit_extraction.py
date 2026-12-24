"""The suggestions of a visit's photo, from what was said about it (docs/spec/visits.md,
6.3): who is in it, how they are related, when and where it was and what they celebrated.

Only text leaves the NAS, and without a single name of the family: name_mask.py puts a
token instead of each one and checks the whole message before it goes. The engine answers
with the same tokens and here they become people again, or «new person» suggestions.
"""

import json
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from catalog.models import (
    AiProviderStatus,
    EventType,
    LifePrecision,
    Person,
    PhotoEvent,
    Relationship,
    VisitMark,
    VisitPhoto,
    VisitSuggestion,
    event_key,
)
from catalog.services import (
    event_people,
    kinship,
    life_dates,
    name_mask,
    relationships,
    text_ai,
    visits,
)
from catalog.services.names import name_key

logger = logging.getLogger("catalog")

Kind = VisitSuggestion.Kind
Extraction = VisitPhoto.Extraction

OPERATION = "visit_extract"
MAX_TOKENS = 3000
MAX_TRANSCRIPT = 14000
MAX_ITEMS = 20
MIN_WORDS = 3
MIN_CONFIDENCE = 0.3
OWN_ROW = "visits"  # the engine's state when it is not the one of TEXT_AI_ENGINE

SYSTEM = """Lees la transcripción de lo que una persona mayor cuenta al ver una foto \
familiar y sacas de ella datos para el álbum. Es una transcripción automática: puede tener \
errores.

Los nombres de las personas están sustituidos por marcas: [YO] es quien habla, [P12] es \
alguien que ya está en el álbum y [N3] es alguien de quien solo se ha oído el nombre (o, a \
veces, el nombre de un sitio). Para referirte a una persona usa SOLO esas marcas, copiadas \
tal cual. Nunca inventes un nombre ni una marca.

Responde SOLO con una lista JSON (vacía, [], si no hay nada claro). Cada elemento:
{"kind": "…", "payload": {…}, "quote": "…", "confidence": 0.0-1.0}

- quote: la frase de la transcripción de la que sale, copiada tal cual con sus marcas.
- kind "face_name": quién es una cara. payload {"face_position": "…", "person": "[…]"}. La \
posición, copiada de la lista de caras.
- kind "relationship": un parentesco o relación que se dice expresamente. payload \
{"a": "[…]", "b": "[…]", "kind": "…"}: «a es kind de b», con kind de la lista de \
parentescos («[N1] es prima mía» → a [N1], b [YO], kind cousin).
- kind "date": cuándo se hizo la foto. payload {"year": 1969, "precision": "year"} \
(precision: "year", "decade", o "exact" con "month" y "day"). Si lo que se dice es una edad, \
no calcules el año: {"age": 17, "person": "[…]"}.
- kind "place": dónde se hizo. payload {"name": "…", "locality": "…"}: el sitio y, si se \
sabe, el pueblo o la ciudad (vacío si no).
- kind "event": qué se celebraba. payload {"event_type_name": "…", "description": "…", \
"persons": ["[…]"]}: el tipo, copiado de la lista; una descripción breve («Boda de [N2]»), y \
de quién era.

Solo lo que se afirma de ESTA foto y que no se sepa ya. Si se duda o se habla de otra cosa, \
no lo pongas."""

CORRECTION = "Responde solo con la lista JSON, con el formato indicado."


class Later(Exception):
    """The engine cannot answer now. `soon`: a passing problem, not a pause or a limit."""

    def __init__(self, soon=False):
        super().__init__("later")
        self.soon = soon


class Invalid(ValueError):
    pass


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


def engine():
    """The one of VISIT_EXTRACTION_ENGINE, or None (off, or without its settings). One and
    no other: what it cannot do now is done later."""
    from scanner.services import text_ai as engines

    choice = settings.VISIT_EXTRACTION_ENGINE
    if choice == "off":
        return None
    if engines._override is not None:
        return engines._override
    if choice == "free":
        if settings.TEXT_AI_BASE_URL and settings.TEXT_AI_API_KEY and settings.TEXT_AI_MODEL:
            from scanner.services.text_ai.openai_compatible import OpenAICompatible

            return OpenAICompatible(max_tokens=MAX_TOKENS)
    elif choice == "gemini":
        if settings.GEMINI_API_KEY:
            return engines.GeminiText(max_tokens=MAX_TOKENS)
    logger.warning("event=visit_extraction_not_configured engine=%s", choice)
    return None


def _status_row():
    """The state of the engine: the text AI's when it is the same one, so a pause counts for
    both; otherwise its own, so one does not stop the other."""
    same = {"free": "openai"}.get(
        settings.VISIT_EXTRACTION_ENGINE, settings.VISIT_EXTRACTION_ENGINE
    )
    if (settings.TEXT_AI_ENGINE or "").strip().lower() == same:
        return text_ai.status_row()
    row, _created = AiProviderStatus.objects.get_or_create(provider=OWN_ROW)
    return row


def _ask(engine_, message):
    row = _status_row()
    try:
        return text_ai.ask(engine_, SYSTEM, message, OPERATION, None, row).text
    except text_ai.Stop as stop:
        if stop.reason == "refused":
            raise Invalid("refused") from None
        if row.provider == OWN_ROW and row.paused_reason and row.paused_until is None:
            # Nobody has a button to resume it: it tries again every day.
            row.paused_until = timezone.now() + timedelta(hours=12)
            row.save(update_fields=["paused_until"])
        raise Later(soon=stop.reason == "transient") from None


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------

ZONES = {"left": "izquierda", "center": "centro", "right": "derecha"}


def positions(photo):
    """{face pk: "izquierda"…}: unique, numbered from the left when a zone has several."""
    faces = visits.visible_faces(photo)
    names = [ZONES[visits.zone(face, photo)] for face in faces]
    if len(faces) == 1:
        names = ["única"]
    result, seen = {}, {}
    for face, name in zip(faces, names, strict=True):
        seen[name] = seen.get(name, 0) + 1
        result[face.pk] = name if names.count(name) == 1 else f"{name} {seen[name]}"
    return result


def _named(person, visit):
    """The token of a person the photo has. Not a word of theirs goes in the message."""
    return name_mask.ME if person.pk == visit.interviewee_id else f"[P{person.pk}]"


def _date_text(photo):
    if photo.date_value is None:
        return "sin fecha"
    if photo.date_precision == LifePrecision.DECADE:
        return f"años {photo.date_value.year // 10 * 10}"
    return str(photo.date_value.year)


def _event_types():
    return [event_type for event_type in EventType.objects.enabled() if not event_type.is_catch_all]


def context(row, masker):
    """The lines about the photo, already masked, and the {token: name} of its people."""
    visit, photo = row.visit, row.photo
    place = positions(photo)
    faces, people = {}, {}
    for face in visits.visible_faces(photo):
        if face.person is not None:
            faces[face.pk] = _named(face.person, visit)
            people[faces[face.pk]] = face.person.shown_name
        else:
            faces[face.pk] = "cara sin nombre"
    lines = ["Quien habla: [YO]"]
    person = visit.interviewee
    if person is not None:
        people[name_mask.ME] = person.shown_name
        if person.known_sex:
            lines[0] += ", hombre" if person.known_sex == "male" else ", mujer"
        if person.birth_date:
            lines[0] += f", nacimiento: {person.birth_date.year}"
    listed = "; ".join(f"{place[pk]}: {who}" for pk, who in faces.items())
    lines.append(f"Caras, de izquierda a derecha: {listed or 'ninguna'}")
    lines.append(f"Fecha: {_date_text(photo)}")
    where = str(photo.location.name) if photo.location_id else ""
    if where and photo.location.locality:
        where += f" ({photo.location.locality})"
    lines.append(f"Lugar: {masker.mask(where) if where else 'sin lugar'}")
    events = [masker.mask(str(event)) for event in photo.events.select_related("event_type")]
    lines.append(f"Evento: {'; '.join(events) or 'sin evento'}")
    looked = []
    for mark in visit.marks.filter(photo=photo, face__isnull=False):
        if mark.face_id in faces:
            text = f"{place[mark.face_id]} ({faces[mark.face_id]})"
            if not looked or looked[-1] != text:
                looked.append(text)
    if looked:
        lines.append(f"Mientras hablaba, acercaron estas caras: {'; '.join(looked)}")
    lines += _versions_seen(row)
    return lines, people


VERSION_NAMES = {"color": "coloreada", "restored": "restaurada", "original": "original"}


def _versions_seen(row):
    """The versions of the photo on screen while they spoke (docs/spec/display.md): a colour
    somebody talks about may be the machine's, not the one of that day."""
    marks = row.visit.marks.filter(photo_id=row.photo_id, kind=VisitMark.Kind.VERSION)
    seen = list(dict.fromkeys([*marks.values_list("shown_kind", flat=True), row.shown_kind]))
    names = [VERSION_NAMES[kind] for kind in seen if kind in VERSION_NAMES]
    if not names or names == ["original"]:
        return []
    return [f"Versión de la foto en pantalla: {', '.join(names)}"]


def build(row, masker):
    """The whole message, or None if a name could be left in it."""
    transcript = masker.mask(row.transcript[:MAX_TRANSCRIPT])
    lines, people = context(row, masker)
    names = ", ".join(event_type.name for event_type in _event_types())
    kinds = ", ".join(
        f"{role} ({str(kinship.ROLE_LABELS[role]).lower()})" for role in kinship.FAMILY_ROLES
    )
    message = "\n".join(
        [
            *lines,
            "",
            f"Tipos de evento: {names}",
            f"Parentescos (kind): {kinds}, friend, neighbor",
            "",
            "Transcripción:",
            transcript,
        ]
    )
    message = masker.finish(message)
    if masker.leaks(message):
        return None
    for token, name in people.items():
        masker.mapping.setdefault(token, name)
    return message


# ---------------------------------------------------------------------------
# What comes back
# ---------------------------------------------------------------------------


def parse(text):
    """The list of an answer; raises Invalid if it is not one."""
    text = str(text or "").strip()
    fenced = re.match(r"^```[a-zA-Z]*\s*(.*?)\s*```$", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        data = json.loads(text)
    except ValueError:
        raise Invalid("json") from None
    if isinstance(data, dict):  # some engines wrap it: {"items": […]}
        lists = [value for value in data.values() if isinstance(value, list)]
        data = lists[0] if len(lists) == 1 else None
    if not isinstance(data, list):
        raise Invalid("json")
    return [item for item in data if isinstance(item, dict)][:MAX_ITEMS]


class Reader:
    """Turns the items of an answer into suggestions, dropping what does not add up."""

    def __init__(self, row, mapping):
        self.row, self.visit, self.photo = row, row.visit, row.photo
        self.mapping = mapping
        self.faces = {name: pk for pk, name in positions(self.photo).items()}
        self.newcomers = []  # tokens of unknown people some suggestion is about

    def person(self, token):
        """{"token", "person"} of a token the mapping knows; Invalid otherwise."""
        token = str(token or "").strip()
        if not name_mask.TOKEN.fullmatch(token) or token not in self.mapping:
            raise Invalid("person")
        pk = name_mask.person_id(token, self.visit)
        if pk is None:
            if not token.startswith("[N"):
                raise Invalid("person")
            return {"token": token, "person": None}
        if not Person.objects.filter(pk=pk).exists():
            raise Invalid("person")
        return {"token": token, "person": pk}

    def words(self, value, limit):
        """A free text with its names back; Invalid if it has a token nobody gave it."""
        value = " ".join(str(value or "").split())
        if any(token not in self.mapping for token in name_mask.TOKEN.findall(value)):
            raise Invalid("token")
        return name_mask.unmask(value, self.mapping)[:limit]

    def face_name(self, data):
        face_id = self.faces.get(" ".join(str(data.get("face_position", "")).lower().split()))
        if face_id is None:
            raise Invalid("face_position")
        who = self.person(data.get("person"))
        face = self.photo.faces.get(pk=face_id)
        if who["person"] is not None and face.person_id == who["person"]:
            raise Invalid("known")
        return {"face": face_id, **who}

    def relationship(self, data):
        a, b = self.person(data.get("a")), self.person(data.get("b"))
        role = str(data.get("kind", "")).strip().lower()
        if a["token"] == b["token"] or role not in kinship.ROLES or role in kinship.PET_ROLES:
            raise Invalid("relationship")
        if role == "activity_mate":
            raise Invalid("relationship")
        if a["person"] and b["person"]:
            ends = kinship.canonical(b["person"], role, a["person"])
            try:
                relationships.validate(*ends)
            except ValidationError:
                raise Invalid("known") from None  # it is there, or it cannot be
            if ends[2] in kinship.FAMILY_KINDS and _related(*ends[:2]):
                raise Invalid("known")  # what the family wrote is not replaced from here
        return {"a": a, "b": b, "role": role}

    def date(self, data):
        if data.get("age") not in (None, ""):
            value = self._year_of_age(data)
        else:
            month, day = data.get("month"), data.get("day")
            precision = data.get("precision") or "year"
            if precision == "exact" and not (month and day):
                precision = "year"
            value = _date_value(precision, data.get("year"), month, day)
        if self.photo.date_value is not None:
            same = life_dates.period(self.photo.date_value, self.photo.date_precision)
            new = life_dates.period(
                life_dates.value_date(value["value"]), value["value"]["precision"]
            )
            if new[0] <= same[0] and same[1] <= new[1]:
                raise Invalid("known")  # the photo's date already says it, or says more
        return value

    def _year_of_age(self, data):
        """17 years old, born in 1952 → 1969."""
        try:
            age = int(data["age"])
        except (TypeError, ValueError):
            raise Invalid("age") from None
        who = self.person(data.get("person") or name_mask.ME)
        person = Person.objects.filter(pk=who["person"]).first() if who["person"] else None
        if person is None or not person.birth_date or not 0 <= age <= 110:
            raise Invalid("age")
        decade = person.birth_precision == LifePrecision.DECADE
        found = _date_value("decade" if decade else "year", person.birth_date.year + age)
        return {**found, "age": age, "person": person.pk}

    def place(self, data):
        name, locality = self.words(data.get("name"), 150), self.words(data.get("locality"), 150)
        if not name and locality:
            name, locality = locality, ""
        if not name:
            raise Invalid("place")
        here = self.photo.location
        if here is not None and name_key(here.name) == name_key(name):
            raise Invalid("known")
        return {"name": name, "locality": locality}

    def event(self, data):
        key = name_key(self.words(data.get("event_type_name"), 100))
        event_type = next((t for t in _event_types() if name_key(t.name) == key), None)
        if event_type is None:
            raise Invalid("event_type")
        described = str(data.get("description") or "")
        description = self.words(described, 255)
        if name_key(description) == key:
            description = ""
        people = []
        if event_people.needs_persons(event_type):
            tokens = data.get("persons") if isinstance(data.get("persons"), list) else []
            tokens = tokens or name_mask.TOKEN.findall(described)
            people = [self.person(token) for token in dict.fromkeys(tokens)]
            if len(people) != event_type.subjects:
                people = [
                    {"token": "", "person": person.pk}
                    for person in event_people.existing(event_type, description)
                ]
            if len(people) != event_type.subjects:
                raise Invalid("protagonists")  # nobody would know whose it was
        known = (
            PhotoEvent.objects.filter(event_type=event_type, description_key=event_key(description))
            .order_by("pk")
            .first()
        )
        if known is not None:
            description = known.description  # written as the family already did
        if any(
            event.event_type_id == event_type.pk
            and (event.description_key == event_key(description) or not description)
            for event in self.photo.events.all()
        ):
            raise Invalid("known")
        return {"event_type": event_type.pk, "description": description, "people": people}

    def read(self, items):
        """[(kind, payload, quote)] of the items that hold."""
        found = []
        for item in items:
            kind, data = item.get("kind"), item.get("payload")
            confidence = item.get("confidence")
            if kind not in ("face_name", "relationship", "date", "place", "event"):
                continue
            if not isinstance(data, dict):
                continue
            if not isinstance(confidence, int | float) or isinstance(confidence, bool):
                confidence = 0.5
            if confidence < MIN_CONFIDENCE:
                continue
            try:
                payload = getattr(self, kind)(data)
            except (Invalid, ValidationError):
                continue
            if any(kind == other[0] and payload == other[1] for other in found):
                continue
            quote = name_mask.unmask(item.get("quote"), self.mapping).strip()[:1000]
            found.append((kind, payload, quote))
            for who in _people_in(kind, payload):
                if who["person"] is None and who["token"] not in self.newcomers:
                    self.newcomers.append(who["token"])
        return found


def _people_in(kind, payload):
    if kind == Kind.FACE_NAME:
        return [payload]
    if kind == Kind.RELATIONSHIP:
        return [payload["a"], payload["b"]]
    return payload.get("people", []) if kind == Kind.EVENT else []


def _related(one, other):
    """Whether the pair already has a family relationship: adding one would replace it."""
    pairs = Relationship.objects.filter(
        person_from__in=(one, other), person_to__in=(one, other), kind__in=kinship.FAMILY_KINDS
    )
    return pairs.exists()


def _date_value(precision, year, month=None, day=None):
    from catalog.services import voting

    if precision not in ("exact", "year", "decade"):
        raise Invalid("precision")
    return {"value": voting.normalize_date(precision, year, month, day)}


# ---------------------------------------------------------------------------
# One photo
# ---------------------------------------------------------------------------


def _save(row, extraction, found=(), newcomers=(), mapping=None):
    with transaction.atomic():
        row.suggestions.all().delete()
        for token in newcomers:
            VisitSuggestion.objects.create(
                visit_photo=row,
                kind=Kind.NEW_PERSON,
                payload={"token": token, "name": mapping[token], "choice": ""},
                quote=next(
                    (
                        quote
                        for kind, payload, quote in found
                        if any(who["token"] == token for who in _people_in(kind, payload))
                    ),
                    "",
                ),
            )
        for kind, payload, quote in found:
            VisitSuggestion.objects.create(visit_photo=row, kind=kind, payload=payload, quote=quote)
        row.extraction, row.mask_map = extraction, mapping or {}
        row.save(update_fields=["extraction", "mask_map"])


def extract(row):
    """The suggestions of a VisitPhoto. Raises Later if the engine cannot answer now, and
    name_mask.RecogniserMissing if the names cannot be hidden: then nothing is sent."""
    engine_ = engine()
    if engine_ is None or len(row.transcript.split()) < MIN_WORDS:
        _save(row, Extraction.OFF)
        return
    present = [f.person_id for f in visits.visible_faces(row.photo) if f.person_id]
    masker = name_mask.Masker(row.visit.interviewee, present)
    message = build(row, masker)
    if message is None:
        logger.warning("event=visit_mask_leak visit=%s", row.visit_id)
        _save(row, Extraction.BLOCKED)
        return
    try:
        try:
            items = parse(_ask(engine_, message))
        except Invalid as exc:
            if str(exc) == "refused":
                raise
            items = parse(_ask(engine_, f"{message}\n\n{CORRECTION}"))
    except Invalid:
        logger.info("event=visit_extract_invalid visit=%s", row.visit_id)
        _save(row, Extraction.FAILED)
        return
    reader = Reader(row, masker.mapping)
    found = reader.read(items)
    _save(row, Extraction.DONE, found, reader.newcomers, masker.mapping)
    logger.info("event=visit_extracted visit=%s suggestions=%s", row.visit_id, len(found))
