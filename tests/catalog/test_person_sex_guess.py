"""Deducing the sex from the treatment and the first name (people.md, «Sexo»)."""

from io import StringIO

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command

from catalog.models import Person
from catalog.services import person_sex, text_ai

pytestmark = pytest.mark.django_db


def guess(name, honorific=""):
    return person_sex.guess(Person(display_name=name, honorific=honorific))[:2]


@pytest.mark.parametrize(
    ("name", "honorific", "expected"),
    [
        ("Tita Toñi", "", ("female", "honorific")),
        ("Toñi", "Tita", ("female", "honorific")),
        ("Tito Paco", "", ("male", "honorific")),
        ("Paco", "Tito", ("male", "honorific")),
        ("Ana", "Doña", ("female", "honorific")),
        ("Abuelo Pepe", "", ("male", "honorific")),
        ("María José García", "", ("female", "names")),
        ("José María", "", ("male", "names")),
        ("Manolo", "", ("male", "names")),
        ("Toñi", "", ("female", "names")),
        ("Charo Ruiz", "", ("female", "names")),
        ("Trinidad", "", ("", "")),
        ("Rosario", "", ("", "")),
        ("Xqzt", "", ("", "")),
        ("", "", ("", "")),
    ],
)
def test_guess(name, honorific, expected):
    assert guess(name, honorific) == expected


def test_accents_and_case_do_not_matter():
    assert guess("LUCÍA") == guess("lucia") == ("female", "names")
    assert guess("Begoña") == guess("Begona") == ("female", "names")
    assert guess("Ángel") == ("male", "names")


def test_a_new_person_gets_it_on_saving_unless_given():
    assert (Person.objects.create(display_name="Carmen").sex_source) == "names"
    manual = Person.objects.create(display_name="Carmen", sex_source="manual")
    given = Person.objects.create(display_name="Carmen", sex="male", sex_source="manual")

    assert manual.sex == "" and given.sex == "male"


def test_the_names_list_is_small_and_attributed():
    assert person_sex.NAMES_CSV.stat().st_size < 1_000_000
    assert "INE" in person_sex.NAMES_CSV.read_text(encoding="utf-8").splitlines()[0]


def make(name, sex="", source=""):
    person = Person.objects.create(display_name=name)
    Person.objects.filter(pk=person.pk).update(sex=sex, sex_source=source)
    return person


def test_the_command_only_reports_without_apply():
    ana, tito = make("Ana"), make("Tito Paco")
    make("Trinidad")
    out = StringIO()

    call_command("person_sex_guess", stdout=out)

    ana.refresh_from_db(), tito.refresh_from_db()
    assert ana.sex == tito.sex == ""
    assert "Would deduce: 1 by the treatment, 1 by the name." in out.getvalue()
    assert "Undecided: 1" in out.getvalue() and "Trinidad" in out.getvalue()


def test_the_command_applies_and_never_touches_a_manual_one():
    ana, by_hand, unset = make("Ana"), make("Pedro", "female", "manual"), make("Luis", "", "manual")
    suggested = make("Lola", "male", "ai")

    call_command("person_sex_guess", "--apply", stdout=StringIO())

    for person in (ana, by_hand, unset, suggested):
        person.refresh_from_db()
    assert (ana.sex, ana.sex_source) == ("female", "names")
    assert (by_hand.sex, by_hand.sex_source) == ("female", "manual")
    assert (unset.sex, unset.sex_source) == ("", "manual")
    assert (suggested.sex, suggested.sex_source) == ("female", "names")  # a rule wins


# --- Optional AI ---------------------------------------------------------------------------


class FakeGemini:
    name = "gemini"
    model = "fake"

    def __init__(self):
        self.sent = []

    def text(self, system, user_text):
        self.sent.append(user_text)
        return '{"xqzt": "female", "wrrd": "unknown"}', 1, 1, {}

    def cost(self, tokens_in, tokens_out):
        return 0


@pytest.fixture
def engine():
    from scanner.services import text_ai as engines

    fake = FakeGemini()
    engines.use_engine(fake)
    yield fake
    engines.use_engine(None)


def test_without_person_sex_ai_nothing_calls_the_text_ai(settings, engine, monkeypatch):
    settings.PERSON_SEX_AI = ""
    monkeypatch.setattr(text_ai, "ask", lambda *a, **k: pytest.fail("text_ai called"))
    make("Xqzt Pérez")

    call_command("person_sex_guess", "--apply", stdout=StringIO())

    assert engine.sent == []


def test_another_engine_is_refused(settings):
    settings.PERSON_SEX_AI = "openai"

    with pytest.raises(ImproperlyConfigured):
        call_command("person_sex_guess", "--apply", stdout=StringIO())


def test_gemini_is_refused_unless_it_is_the_text_engine(settings):
    from scanner.services import text_ai as engines

    settings.PERSON_SEX_AI = "gemini"
    other = FakeGemini()
    other.name = "openai"
    engines.use_engine(other)
    try:
        with pytest.raises(ImproperlyConfigured):
            person_sex.ai_engine()
    finally:
        engines.use_engine(None)


def test_gemini_gets_only_first_names_and_its_answers_are_suggestions(
    settings, engine, monkeypatch
):
    settings.PERSON_SEX_AI = "gemini"
    asked = []

    def ask(used, system, user_text, operation, *args):
        asked.append((used, operation))
        text, *_tokens = used.text(system, user_text)
        return text_ai.Answer(text=text, engine="gemini:fake", seconds=0)

    monkeypatch.setattr(text_ai, "ask", ask)
    xqzt, wrrd = make("Xqzt Pérez García"), make("Wrrd")

    call_command("person_sex_guess", "--apply", stdout=StringIO())

    assert engine.sent == ['["wrrd", "xqzt"]']  # no surnames, nothing else
    assert asked == [(engine, "person_sex")]
    xqzt.refresh_from_db(), wrrd.refresh_from_db()
    assert (xqzt.sex, xqzt.sex_source, xqzt.known_sex) == ("female", "ai", "")
    assert wrrd.sex == ""
