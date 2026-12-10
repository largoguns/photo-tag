"""Who is in a narration (docs/spec/anecdote-videos.md, 1.6): names, nicknames and kinship
words found in the NAS; protagonists told from the merely mentioned by the text AI, which
only ever gets labels."""

import pytest
from django.utils import translation

from catalog.models import Face, Person, PersonNickname, PersonVeto, Relationship, RelationshipKind
from catalog.services import anecdote_people, text_ai
from catalog.services.names import name_key
from scanner.services import text_ai as engines
from tests.catalog.test_anecdote_question import TextFake
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

K = RelationshipKind
STORY = (
    "Volvíamos de fiesta Aly, María y yo. Al entrar en la cocina vimos una empanada gigante "
    "que mamá había hecho para la comida de Sonia. Nos sentamos a probarla y no llegó viva "
    "al día siguiente."
)


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture
def family(db):
    """The narrator (linked with «Soy yo»), their mother, Aly, María (a cousin) and Sonia."""
    user = make_user("narrador")
    me = Person.objects.create(display_name="Pedro Lora", user=user)
    mother = Person.objects.create(display_name="Carmen García")
    aly = Person.objects.create(display_name="Alicia Lora")
    PersonNickname.objects.create(person=aly, text="Aly", text_key=name_key("Aly"))
    maria = Person.objects.create(display_name="María Lora")
    sonia = Person.objects.create(display_name="Sonia Pérez")
    Relationship.objects.create(person_from=mother, person_to=me, kind=K.PARENT)
    Relationship.objects.create(person_from=me, person_to=maria, kind=K.COUSIN)
    return {"user": user, "me": me, "mother": mother, "aly": aly, "maria": maria, "sonia": sonia}


@pytest.fixture
def ai():
    engine = TextFake(name="openai", paid=False, model="phototag")
    engines.use_engine(engine)
    text_ai.refresh_status()
    yield engine
    engines.use_engine(None)


def by_role(detection):
    return {
        role: {c.person.pk for c in detection.of_role(role) if c.person}
        for role in (anecdote_people.PROTAGONIST, anecdote_people.MENTIONED)
    }


def test_the_pie_with_the_text_ai(family, ai):
    ai.answers = ['{"protagonistas": ["P1", "P2", "P3"], "mencionados": ["P4", "P5"]}']
    found = anecdote_people.detect(STORY, family["me"], family["user"])
    roles = by_role(found)
    assert roles["protagonist"] == {family["aly"].pk, family["maria"].pk, family["me"].pk}
    assert roles["mentioned"] == {family["mother"].pk, family["sonia"].pk}
    assert found.asked_ai
    # Only labels and «███» reach the AI: no name of the catalogue.
    sent = ai.prompts[0]
    for name in ("Aly", "María", "Sonia", "Pedro", "Carmen", "Alicia", "Lora", "mamá", " yo"):
        assert name not in sent
    assert "[P1]" in sent and "[P5]" in sent
    how = {c.person.pk: anecdote_people.how_said(c) for c in found.candidates if c.person}
    assert how[family["aly"].pk] == "dijiste «Aly»"
    assert how[family["mother"].pk] == "«mamá» → progenitor"
    assert how[family["me"].pk] == "«yo»"


def test_without_the_text_ai_everyone_is_a_protagonist(family):
    found = anecdote_people.detect(STORY, family["me"], family["user"])
    assert not found.asked_ai
    assert len(found.of_role("protagonist")) == 5  # no limit: the author lowers the rest
    assert not found.of_role("mentioned")


def test_an_invalid_json_is_ignored(family, ai):
    ai.answers = ["Los protagonistas son P1 y P2"]
    found = anecdote_people.detect(STORY, family["me"], family["user"])
    assert len(found.of_role("protagonist")) == 5
    assert anecdote_people.parse('{"protagonistas": ["P9"]}', {"P1": None}) is None


def test_two_marias_without_a_clear_lead_are_a_doubt(family):
    Person.objects.create(display_name="María Sánchez")
    found = anecdote_people.detect(
        "Fuimos al río con María y nos bañamos toda la tarde.", None, family["user"]
    )
    doubt = found.of_role("ambiguous")
    assert len(doubt) == 1 and doubt[0].evidence == "María"
    assert {p.display_name for p, _score in doubt[0].candidates} == {"María Lora", "María Sánchez"}


def test_a_cousin_wins_over_a_stranger(family):
    Person.objects.create(display_name="María Sánchez")
    found = anecdote_people.detect(
        "Fuimos al río María y yo, y nos bañamos toda la tarde.", family["me"], family["user"]
    )
    assert family["maria"].pk in by_role(found)["protagonist"]
    assert not found.of_role("ambiguous")


def test_my_sister_with_two_sisters_is_a_doubt(family):
    for name in ("Lucía Lora", "Elena Lora"):
        sister = Person.objects.create(display_name=name)
        Relationship.objects.create(
            person_from=min(family["me"], sister, key=lambda p: p.pk),
            person_to=max(family["me"], sister, key=lambda p: p.pk),
            kind=K.SIBLING,
        )
    found = anecdote_people.detect(
        "Mi hermana se cayó del columpio delante de todo el colegio.", family["me"], family["user"]
    )
    doubt = found.of_role("ambiguous")
    assert len(doubt) == 1 and {p.display_name for p, _s in doubt[0].candidates} == {
        "Lucía Lora",
        "Elena Lora",
    }


def test_without_soy_yo_kinship_words_are_not_resolved(family):
    stranger = make_user("otra")
    found = anecdote_people.detect(STORY, None, stranger)
    assert found.needs_link
    assert family["mother"].pk not in {c.person.pk for c in found.candidates if c.person}


def test_vetoed_persons_never_come_out(family):
    PersonVeto.objects.create(user=family["user"], person=family["sonia"])
    family["user"].veto_version = 1
    family["user"].save()
    found = anecdote_people.detect(STORY, family["me"], family["user"])
    assert family["sonia"].pk not in {c.person.pk for c in found.candidates if c.person}


def test_a_name_not_in_the_catalogue(family):
    found = anecdote_people.detect(
        "Aquel verano vino Toñito a casa y se comió todas las ciruelas.", None, family["user"]
    )
    unknown = found.of_role("unknown")
    assert [c.evidence for c in unknown] == ["Toñito"]


def test_photos_together_break_a_tie(family, photo):
    other = Person.objects.create(display_name="María Sánchez")
    Face.objects.filter(photo=photo).update(status=Face.Status.ACTIVE)
    faces = list(Face.objects.filter(photo=photo))
    faces[0].person, faces[1].person = family["aly"], other
    for face in faces:
        face.save()
    found = anecdote_people.detect(
        "Aly y María rompieron el jarrón del salón jugando al balón.", None, family["user"]
    )
    assert other.pk in by_role(found)["protagonist"]
