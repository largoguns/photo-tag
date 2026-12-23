"""Hiding every name before a transcript leaves the NAS (docs/spec/visits.md, 6.3)."""

import re

import pytest

from catalog.models import EventType, Location, Person, PersonNickname
from catalog.services import name_mask
from catalog.services.names import name_key

pytestmark = pytest.mark.django_db


@pytest.fixture
def recogniser():
    """A recogniser that only knows the names it is told."""

    def use(*names):
        def find(text):
            return [m.span() for name in names for m in re.finditer(re.escape(name), text)]

        name_mask.use_recogniser(find)

    use()
    yield use
    name_mask.use_recogniser(None)


@pytest.fixture
def family():
    papa = Person.objects.create(display_name="José García Pérez", sex="male")
    PersonNickname.objects.create(person=papa, text="Papá", text_key=name_key("Papá"))
    carmen = Person.objects.create(display_name="María del Carmen Ruiz", sex="female")
    PersonNickname.objects.create(
        person=carmen, text="Mari Carmen", text_key=name_key("Mari Carmen")
    )
    PersonNickname.objects.create(person=carmen, text="Mari", text_key=name_key("Mari"))
    return papa, carmen


def test_known_names_longest_first(recogniser, family):
    papa, carmen = family
    masker = name_mask.Masker(papa)
    text = masker.mask("Aquí está Mari Carmen con jose garcia perez, y MARI se reía.")
    assert text == f"Aquí está [P{carmen.pk}] con [YO], y [P{carmen.pk}] se reía."
    assert masker.mapping[f"[P{carmen.pk}]"] == "Mari Carmen"
    assert not masker.leaks(text)


def test_unknown_names_by_the_recogniser_keep_one_token(recogniser, family):
    recogniser("Lola", "la tía Encarna")
    masker = name_mask.Masker(family[0])
    text = masker.mask("Esa es Lola, la prima. Lola vino con la tía Encarna.")
    assert text == "Esa es [N1], la prima. [N1] vino con la tía [N2]."
    assert masker.mapping == {"[N1]": "Lola", "[N2]": "Encarna"}


def test_the_safety_net_hides_what_the_recogniser_misses(recogniser, family):
    masker = name_mask.Masker(family[0])
    text = masker.mask("Y entonces vino Hermenegilda con su hermano. Paca se quedó en casa.")
    assert text == "Y entonces vino [N1] con su hermano. [N2] se quedó en casa."


def test_places_dates_ages_and_relationships_stay(recogniser, family):
    Location.objects.create(name="La plaza", name_key="la plaza", locality="Villanueva del Duque")
    EventType.objects.get_or_create(name="Primera comunión")
    original = (
        "Mi padre me llevó a Córdoba en 1969, en Navidad. Yo tenía 17 años. "
        "La boda fue en Villanueva del Duque, por la Primera Comunión de mi hermana."
    )
    assert name_mask.Masker(family[0]).mask(original) == original


def test_kinship_noun_as_a_name(recogniser, family):
    masker = name_mask.Masker(None)
    text = masker.mask("Mi papá era alto. Ese es Papá.")
    assert text == f"Mi papá era alto. Ese es [P{family[0].pk}]."
    assert not masker.leaks(text)


def test_a_name_of_several_people(recogniser):
    first = Person.objects.create(display_name="Ana Ruiz")
    Person.objects.create(display_name="Ana Gómez")
    assert name_mask.Masker(present=[first.pk]).mask("Con Ana.") == f"Con [P{first.pk}]."
    masker = name_mask.Masker()
    assert masker.mask("Con Ana.") == "Con [N1]."
    assert not masker.leaks("Con [N1].")


def test_someone_else_with_a_known_surname(recogniser, family):
    recogniser("Lola Ruiz")
    masker = name_mask.Masker(family[0])
    assert masker.mask("Era Lola Ruiz. Lola cantaba.") == "Era [N1]. [N1] cantaba."
    assert masker.mapping == {"[N1]": "Lola Ruiz"}


def test_leaks(recogniser, family):
    recogniser("Lola")
    masker = name_mask.Masker(family[0])
    masker.mask("Con Lola.")
    assert masker.leaks("Aquí está mari carmen.")
    assert masker.leaks("Y también lola.")
    assert not masker.leaks("Y también [N1] y mi papá.")


def test_a_name_found_later_is_hidden_everywhere(recogniser, family):
    masker = name_mask.Masker(family[0])
    first = masker.mask("Casa de lola.")
    recogniser("Lola")
    message = first + "\n" + masker.mask("Con Lola.")
    assert masker.leaks(message)
    assert masker.finish(message) == "Casa de [N1].\nCon [N1]."


def test_merged_people_are_the_one_that_stays(recogniser):
    kept = Person.objects.create(display_name="Rosario Gil")
    Person.objects.create(display_name="Charo Gil", merged_into=kept)
    assert name_mask.Masker().mask("La Charo Gil.") == f"La [P{kept.pk}]."


def test_unmask():
    mapping = {"[P1]": "Papá", "[N1]": "Lola"}
    assert name_mask.unmask("[N1] y [P1] con [N9]", mapping) == "Lola y Papá con …"


def test_without_the_recogniser_nothing_is_masked(settings, family):
    settings.VISIT_NER_MODEL = "no_such_model"
    name_mask.release()
    with pytest.raises(name_mask.RecogniserMissing):
        name_mask.Masker().mask("Con Lola.")


@pytest.mark.slow
def test_with_the_real_model(family):
    pytest.importorskip("spacy")
    papa, carmen = family
    masker = name_mask.Masker(papa)
    text = masker.mask(
        "Pues mira, esa de la derecha es Lola, la prima Lola, que vivía en Sevilla. Yo tenía "
        "diecisiete años. Estábamos en la boda de Pepe y la Encarni, en la finca de don Anselmo. "
        "Tu madre, Mari Carmen, no había venido todavía. Y Antoñito el del bar nos hizo la foto."
    )
    name_mask.release()
    for name in ("Lola", "Pepe", "Encarni", "Anselmo", "Mari Carmen", "Antoñito"):
        assert name not in text
    for kept in ("Sevilla", "diecisiete años", "boda", "la prima", "Tu madre", f"[P{carmen.pk}]"):
        assert kept in text
    assert not masker.leaks(text)
