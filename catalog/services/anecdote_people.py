"""Who is in a narration (docs/spec/anecdote-videos.md, 1.6).

Everything happens in the NAS: names, nicknames and kinship words («mamá», «mi prima»)
are looked up in the catalogue and the narrator's relationships. Only to tell protagonists
from people merely mentioned is the text AI asked, and it only gets labels («[P1]») and
«███», never a name.
"""

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field

from django.utils.translation import gettext as _

from catalog.models import Face, Location, Person, PersonNickname
from catalog.services import anecdotes, kinship, names, vetoes

logger = logging.getLogger("catalog")

PROTAGONIST, MENTIONED, AMBIGUOUS, UNKNOWN = "protagonist", "mentioned", "ambiguous", "unknown"
OPERATION = "anecdote_people"
CLEAR_LEAD = 2.0  # the first candidate needs twice the points of the second
NARRATOR = "narrator"

# Kinship words, from the narrator (1.6 b): longest first when they are matched.
KINSHIP_WORDS = {
    NARRATOR: ["yo", "me", "mi", "mí", "conmigo", "nosotros", "nosotras"],
    "parent": ["mamá", "mama", "mi madre", "papá", "papa", "mi padre", "mis padres"],
    "sibling": ["mi hermano", "mi hermana", "mis hermanos", "mis hermanas"],
    "uncle": ["mi tío", "mi tía", "mis tíos", "el tito", "la tita"],
    "cousin": ["mi primo", "mi prima", "mis primos", "mis primas"],
    "grandparent": [
        "el abuelo",
        "la abuela",
        "mi abuelo",
        "mi abuela",
        "los abuelos",
        "mis abuelos",
        "el yayo",
        "la yaya",
    ],
    "partner": [
        "mi mujer",
        "mi marido",
        "mi esposa",
        "mi esposo",
        "mi novio",
        "mi novia",
        "mi pareja",
    ],
    "child": ["mi hijo", "mi hija", "mis hijos", "mis hijas"],
    "grandchild": ["mi nieto", "mi nieta", "mis nietos", "mis nietas"],
    "nephew": ["mi sobrino", "mi sobrina", "mis sobrinos", "mis sobrinas"],
    "parent_in_law": ["mi suegro", "mi suegra", "mis suegros"],
    "sibling_in_law": ["mi cuñado", "mi cuñada", "mis cuñados"],
}
DIRECT_ROLES = {"parent", "child", "sibling", "partner"}
# Capitalised words that are not people (a sentence may start with them, or they are just
# Spanish words written with a capital).
NOT_NAMES = {
    names.name_key(word)
    for word in (
        "Navidad Nochebuena Nochevieja Reyes Semana Santa Feria Pascua Año Nuevo Domingo "
        "Lunes Martes Miércoles Jueves Viernes Sábado Enero Febrero Marzo Abril Mayo Junio "
        "Julio Agosto Septiembre Octubre Noviembre Diciembre Dios Virgen San Santo Don Doña "
        "Señor Señora Tío Tía Abuelo Abuela Mamá Papá"
    ).split()
}

PROMPT = (
    "En esta anécdota, las personas aparecen como [P1], [P2]… Los protagonistas son quienes "
    "hacen o viven lo que se cuenta; los demás solo se mencionan. Responde solo con un JSON: "
    '{"protagonistas": ["P1", …], "mencionados": ["P3", …]}.'
)


@dataclass
class Candidate:
    person: Person | None
    candidates: list = field(default_factory=list)  # [(Person, score)] when in doubt
    role: str = PROTAGONIST
    evidence: str = ""  # what was said: «Aly», «mamá», «yo»
    score: float = 0.0
    kinship: str = ""  # the kinship word's role ("parent"), or NARRATOR
    spans: list = field(default_factory=list)  # (start, end) in the text

    @property
    def label(self):
        return self.person.shown_name if self.person else self.evidence


@dataclass
class Detection:
    candidates: list
    narrator: Person | None = None
    needs_link: bool = False  # kinship words said but no narrator known («Soy yo»)
    asked_ai: bool = False

    def of_role(self, role):
        return [c for c in self.candidates if c.role == role]


# ---------------------------------------------------------------------------
# a) Names and nicknames
# ---------------------------------------------------------------------------


def _people(user):
    hidden = vetoes.vetoed_ids(user)
    return list(
        Person.objects.active()
        .filter(merged_into__isnull=True, is_provisional=False)
        .exclude(pk__in=hidden)
    )


def _overlaps(span, taken):
    return any(span[0] < end and start < span[1] for start, end in taken)


def _name_mentions(text, people):
    """[(start, end, said, {persons})]: full names first, then nicknames, then first names;
    a word already taken by a longer name is not matched again."""
    full, nick, first = {}, {}, {}
    by_pk = {p.pk: p for p in people}
    for person in people:
        for term in {person.display_name, person.shown_name}:
            if term and term.strip():
                full.setdefault(term.strip(), set()).add(person.pk)
        words = [
            w
            for w in person.display_name.split()
            if names.name_key(w) not in anecdotes.PARTICLES and len(w) > 1
        ]
        if words:
            first.setdefault(words[0], set()).add(person.pk)
    for person_id, text_ in PersonNickname.objects.filter(person_id__in=by_pk).values_list(
        "person_id", "text"
    ):
        if text_ and text_.strip():
            nick.setdefault(text_.strip(), set()).add(person_id)
    taken, found = [], []
    for tier in (full, nick, first):
        # The same written term for several persons («María»): one mention, in doubt.
        keyed = {}
        for term, ids in tier.items():
            keyed.setdefault(names.name_key(term), (term, set()))[1].update(ids)
        for _key, (term, ids) in sorted(keyed.items(), key=lambda kv: (-len(kv[1][0]), kv[0])):
            for span in anecdotes.spans(text, {term}):
                if _overlaps(span, taken):
                    continue
                taken.append(span)
                found.append((span[0], span[1], text[span[0] : span[1]], ids))
    return sorted(found), taken, by_pk


# ---------------------------------------------------------------------------
# b) Kinship words
# ---------------------------------------------------------------------------


def _kinship_mentions(text, taken):
    """[(start, end, said, role)] of the kinship words, not over a name."""
    folded, positions = anecdotes._fold(text)
    phrases = sorted(
        ((phrase, role) for role, words in KINSHIP_WORDS.items() for phrase in words),
        key=lambda pr: -len(pr[0]),
    )
    found = []
    for phrase, role in phrases:
        key = anecdotes._fold(phrase)[0]
        for match in re.finditer(rf"(?<!\w){re.escape(key)}(?!\w)", folded):
            start, end = positions[match.start()], positions[match.end() - 1] + 1
            if _overlaps((start, end), taken):
                continue
            taken.append((start, end))
            found.append((start, end, text[start:end], role))
    return sorted(found)


def _by_role(narrator, graph, hidden):
    """{role: [persons]} of the narrator's relationships (explicit and deduced)."""
    found = {}
    if narrator is None:
        return found
    for relation in kinship.relations_for(narrator, graph=graph, hidden=hidden):
        found.setdefault(relation.role, []).append(relation.person)
    return found


# ---------------------------------------------------------------------------
# Scoring the doubts
# ---------------------------------------------------------------------------


def _closeness(person, anchors, relations_of):
    """3 direct family, 2 family, 1 social, 0 nothing: the best with any anchor."""
    best = 0
    for anchor in anchors:
        for relation in relations_of(anchor):
            if relation.person.pk != person.pk:
                continue
            if relation.tree == kinship.FAMILY:
                best = max(best, 3 if relation.role in DIRECT_ROLES else 2)
            else:
                best = max(best, 1)
    return best


def _photos_together(person, anchors):
    if not anchors:
        return 0
    mine = Face.objects.filter(person=person, status=Face.Status.ACTIVE).values("photo_id")
    return (
        Face.objects.filter(person__in=anchors, status=Face.Status.ACTIVE, photo_id__in=mine)
        .values("photo_id")
        .distinct()
        .count()
    )


def _year_of(text, era_year=None):
    if era_year:
        return int(era_year)
    match = re.search(r"(?<!\d)(19[0-9]{2}|20[0-9]{2})(?!\d)", text)
    return int(match.group(1)) if match else None


def score(person, anchors, relations_of, year=None):
    points = 2.0 * _closeness(person, anchors, relations_of)
    points += min(_photos_together(person, anchors), 20) / 10.0
    if year and person.birth_date:
        points += 1.0 if person.birth_date.year < year else -3.0
    return points


def _choose(persons, anchors, relations_of, year):
    """The clear winner of a doubt, or None; with the ranked candidates."""
    ranked = sorted(
        ((p, score(p, anchors, relations_of, year)) for p in persons),
        key=lambda ps: (-ps[1], ps[0].shown_name),
    )
    if len(ranked) == 1:
        return ranked[0][0], ranked
    (top, top_score), (_second, second_score) = ranked[0], ranked[1]
    if (
        top_score > 0
        and top_score >= CLEAR_LEAD * max(second_score, 0.0)
        and top_score > (second_score)
    ):
        return top, ranked
    return None, ranked


# ---------------------------------------------------------------------------
# d) Unknown names
# ---------------------------------------------------------------------------


def _unknown_names(text, taken):
    """Capitalised words that sound like a person and are nowhere in the catalogue."""
    places = set(Location.objects.values_list("name_key", flat=True))
    found = []
    for match in re.finditer(r"(?<![\w.])([A-ZÁÉÍÓÚÑ][a-záéíóúñü]{2,})", text):
        start, end = match.span(1)
        if _overlaps((start, end), taken):
            continue
        before = text[:start].rstrip()
        if not before or before[-1] in '.!?¡¿:;«"—-':
            continue  # a sentence starts with it
        key = names.name_key(match.group(1))
        if key in NOT_NAMES or key in places or key in anecdotes.COMMON_WORDS:
            continue
        found.append((start, end, match.group(1)))
    return found


# ---------------------------------------------------------------------------
# c) Protagonists or only mentioned
# ---------------------------------------------------------------------------


def _labelled(text, detected):
    """The text with each detected person as «[P1]», and anyone else of the catalogue
    hidden: what the text AI gets. → (text, {label: Candidate})."""
    labels, spans = {}, []
    for candidate in detected:
        if candidate.person is None:
            continue
        label = next((key for key, c in labels.items() if c.person.pk == candidate.person.pk), None)
        if label is None:
            label = f"P{len(labels) + 1}"
            labels[label] = candidate
        spans += [(start, end, f"[{label}]") for start, end in candidate.spans]
    for start, end, value in sorted(spans, reverse=True):
        text = text[:start] + value + text[end:]
    return anecdotes.mask_everyone(text, []), labels


def classify(text, detected):
    """{person pk: PROTAGONIST or MENTIONED} from the text AI, or None (no engine, an
    error or an answer that is not a valid JSON with existing labels)."""
    from catalog.services import text_ai
    from scanner.services import text_ai as engines

    if not detected or not text_ai.available():
        return None
    engine = engines.get_engine()
    if engine is None:
        return None
    labelled, labels = _labelled(text, detected)
    try:
        answer = text_ai.ask(engine, PROMPT, labelled, OPERATION)
    except text_ai.Stop as stop:
        logger.info("event=anecdote_people_ai_skipped reason=%s", stop.reason)
        return None
    return parse(answer.text, labels)


def parse(answer, labels):
    """{person pk: role} of an answer like {"protagonistas": ["P1"], "mencionados": ["P2"]}."""
    raw = str(answer or "").strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        data = json.loads(match.group() if match else raw)
    except (ValueError, AttributeError):
        return None
    if not isinstance(data, dict):
        return None
    roles = {}
    for key, role in (("protagonistas", PROTAGONIST), ("mencionados", MENTIONED)):
        values = data.get(key) or []
        if not isinstance(values, list):
            return None
        for value in values:
            label = str(value).strip().strip("[]")
            if label not in labels:
                return None
            roles.setdefault(labels[label].person.pk, role)
    if not any(role == PROTAGONIST for role in roles.values()):
        return None
    return roles


# ---------------------------------------------------------------------------
# All together
# ---------------------------------------------------------------------------


def narrator_for(user, told_by=None):
    if told_by is not None:
        return told_by
    return getattr(user, "person", None) if user is not None else None


def detect(text, narrator, user, era_year=None):
    """The people of a narration: protagonists, mentioned, in doubt and unknown names."""
    text = text or ""
    people = _people(user)
    mentions, taken, by_pk = _name_mentions(text, people)
    kin = _kinship_mentions(text, taken)
    hidden = vetoes.vetoed_ids(user)
    graph = kinship.Graph.load(hidden=hidden) if (narrator is not None or mentions) else None
    cache = {}

    def relations_of(person):
        if person.pk not in cache:
            cache[person.pk] = kinship.relations_for(person, graph=graph, hidden=hidden)
        return cache[person.pk]

    found = {}  # person pk → Candidate (one per person, every span)
    doubts = []

    def add(person, said, span, how=""):
        candidate = found.get(person.pk)
        if candidate is None:
            candidate = found[person.pk] = Candidate(person=person, evidence=said, kinship=how)
        candidate.spans.append(span)

    # The unambiguous names first: they are the anchors of the doubts.
    for start, end, said, ids in mentions:
        if len(ids) == 1:
            add(by_pk[next(iter(ids))], said, (start, end))
    needs_link = False
    by_role = _by_role(narrator, graph, hidden) if narrator is not None else {}
    for start, end, said, role in kin:
        if narrator is None:
            needs_link = True
            continue
        if role == NARRATOR:
            add(narrator, said, (start, end), NARRATOR)
            continue
        persons = [p for p in by_role.get(role, []) if p.pk in by_pk or p.pk == narrator.pk]
        if said.lower().startswith(("mis ", "los ")) or len(persons) == 0:
            continue  # several of them, or nobody with that role
        if len(persons) == 1:
            add(persons[0], said, (start, end), role)
        else:
            doubts.append((start, end, said, persons, role))
    year = _year_of(text, era_year)
    anchors = [c.person for c in found.values()]
    if narrator is not None and narrator not in anchors:
        anchors.append(narrator)
    for start, end, said, ids in mentions:
        if len(ids) > 1:
            doubts.append((start, end, said, [by_pk[i] for i in ids], ""))
    ambiguous = []
    for start, end, said, persons, role in doubts:
        persons = [p for p in persons if p.pk not in found] or persons
        others = [a for a in anchors if a not in persons]
        chosen, ranked = _choose(persons, others, relations_of, year)
        if chosen is not None:
            add(chosen, said, (start, end), role)
            found[chosen.pk].score = ranked[0][1]
        else:
            ambiguous.append(
                Candidate(
                    person=None,
                    candidates=ranked,
                    role=AMBIGUOUS,
                    evidence=said,
                    kinship=role,
                    spans=[(start, end)],
                )
            )
    detected = sorted(found.values(), key=lambda c: min(s for s, _e in c.spans))
    roles = classify(text, detected)
    for candidate in detected:
        default = PROTAGONIST if roles is None else MENTIONED
        candidate.role = (roles or {}).get(candidate.person.pk, default)
    unknown = [
        Candidate(person=None, role=UNKNOWN, evidence=said, spans=[(start, end)])
        for start, end, said in _unknown_names(text, taken)
    ]
    unique, said_before = [], set()
    for candidate in unknown:
        if candidate.evidence.lower() not in said_before:
            said_before.add(candidate.evidence.lower())
            unique.append(candidate)
    unknown = unique
    return Detection(
        candidates=detected + ambiguous + unknown,
        narrator=narrator,
        needs_link=needs_link,
        asked_ai=roles is not None,
    )


def how_said(candidate, narrator=None):
    """The chip's line: «dijiste "Aly"», «"mamá" → tu madre», «"yo"»."""
    if candidate.kinship == NARRATOR:
        return _("«%(said)s»") % {"said": candidate.evidence}
    if candidate.kinship and candidate.person is not None:
        return _("«%(said)s» → %(relation)s") % {
            "said": candidate.evidence,
            "relation": str(
                kinship.relation_label(candidate.kinship, candidate.person, narrator)
            ).lower(),
        }
    return _("dijiste «%(said)s»") % {"said": candidate.evidence}


def relation_label(person, narrator, relations=None):
    """«tu prima»: the person's relationship with the narrator, for the doubts list."""
    if narrator is None or person.pk == narrator.pk:
        return ""
    for relation in relations if relations is not None else kinship.relations_for(narrator):
        if relation.person.pk == person.pk:
            return relation.label
    return ""


def counts_of(candidates):
    return Counter(c.role for c in candidates)
