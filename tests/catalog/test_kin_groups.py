"""«Personas» «Por familia»: the people grouped by kinship degree to the viewer
(persons-by-kinship.md)."""

import re
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import ASYMMETRIC_KINDS, Person, Relationship
from catalog.models import RelationshipKind as K
from catalog.services import kin_groups, vetoes

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def person(name, sex="", honorific=""):
    return Person.objects.create(
        display_name=name, sex=sex, sex_source="manual" if sex else "", honorific=honorific
    )


def link(person_from, person_to, kind):
    if kind not in ASYMMETRIC_KINDS:  # symmetric pairs are stored ordered
        person_from, person_to = sorted((person_from, person_to), key=lambda p: p.pk)
    Relationship.objects.create(person_from=person_from, person_to=person_to, kind=kind)


@pytest.fixture
def tree(db):
    """V's family: parents, a sister and a half-brother, grandparents, an aunt by an
    explicit «uncle» edge and an uncle through a grandmother, a cousin, a great-grandfather
    with his daughter's line down to a second cousin; V's partner and her mother, the
    sister's partner, a stepfather, an ex-partner; La Tata, friend of Abuela Ana; and a
    stranger."""
    p = SimpleNamespace()
    p.v = person("Vera", "female")
    p.mom, p.dad = person("Marta", "female"), person("Diego", "male")
    p.sis, p.half = person("Sara", "female"), person("Hugo", "male")
    p.gma = person("Ana", "female", honorific="Abuela")
    p.gpa = person("Pepe", "male", honorific="Abuelo")
    p.aunt = person("Carmen", "female")
    p.uncle = person("Luis", "male")
    p.cousin = person("Lola", "female")
    p.ggpa = person("Ramón", "male")
    p.great_aunt = person("Rosa", "female")
    p.moms_cousin = person("Elena", "female")
    p.second_cousin = person("Iván", "male")
    p.partner, p.partners_mom = person("Paula", "female"), person("Pilar", "female")
    p.sis_partner = person("Carlos", "male")
    p.stepdad = person("Tomás", "male")
    p.ex = person("Javier", "male")
    p.tata = person("Tata", "female")
    p.stranger = person("Zoe", "female")
    for parent in (p.mom, p.dad):
        link(parent, p.v, K.PARENT)
        link(parent, p.sis, K.PARENT)
    link(p.dad, p.half, K.PARENT)
    for grandparent in (p.gma, p.gpa):
        link(grandparent, p.mom, K.PARENT)
    link(p.aunt, p.v, K.UNCLE)  # explicit only: not in the tree otherwise
    link(p.gma, p.uncle, K.PARENT)
    link(p.uncle, p.cousin, K.PARENT)
    link(p.ggpa, p.gma, K.PARENT)
    link(p.ggpa, p.great_aunt, K.PARENT)
    link(p.great_aunt, p.moms_cousin, K.PARENT)
    link(p.moms_cousin, p.second_cousin, K.PARENT)
    link(p.v, p.partner, K.PARTNER)
    link(p.partners_mom, p.partner, K.PARENT)
    link(p.sis, p.sis_partner, K.PARTNER)
    link(p.stepdad, p.v, K.STEP_PARENT)
    link(p.v, p.ex, K.EX_PARTNER)
    link(p.tata, p.gma, K.FRIEND)
    return p


def everyone():
    return list(Person.objects.all())


def by_group(groups):
    return {
        group.key: [(row[0].display_name, str(row[1])) for row in group.rows] for group in groups
    }


def test_the_blood_degrees(tree):
    edges = kin_groups.blood_edges(kin_groups.kinship.Graph.load())
    degree = kin_groups.degrees(edges, tree.v.pk)

    assert degree[tree.mom.pk] == 1
    assert degree[tree.sis.pk] == 2 and degree[tree.half.pk] == 2  # through the shared parent
    assert degree[tree.gma.pk] == 2
    assert degree[tree.aunt.pk] == 3 and degree[tree.uncle.pk] == 3  # either route
    assert degree[tree.cousin.pk] == 4
    assert degree[tree.ggpa.pk] == 3 and degree[tree.great_aunt.pk] == 4
    assert degree[tree.second_cousin.pk] == 6
    assert tree.partner.pk not in degree and tree.stepdad.pk not in degree  # not blood


def test_the_groups_and_their_labels(tree):
    groups = by_group(kin_groups.groups_for(tree.v, everyone()))

    assert list(groups) == ["g1", "g2", "g3", "g4", "far", "pol", "soc", "none"]
    assert groups["g1"] == [("Diego", "Padre"), ("Marta", "Madre")]
    assert groups["g2"] == [
        ("Ana", "Abuela"),
        ("Pepe", "Abuelo"),
        ("Hugo", "Hermano"),
        ("Sara", "Hermana"),
    ]  # «Abuela Ana», «Abuelo Pepe», Hugo, Sara: alphabetical by shown name
    assert groups["g3"] == [("Carmen", "Tía"), ("Luis", "Tío"), ("Ramón", "Familiar · 3.º grado")]
    assert groups["g4"] == [("Lola", "Prima"), ("Rosa", "Familiar · 4.º grado")]
    assert groups["far"] == [("Elena", "Familiar · 5.º grado"), ("Iván", "Familiar · 6.º grado")]
    assert groups["pol"] == [
        ("Carlos", "Cuñado"),
        ("Javier", "Expareja"),
        ("Paula", "Pareja"),
        ("Pilar", "Suegra"),
        ("Tomás", "Padrastro"),
    ]
    assert groups["soc"] == [("Tata", "Amiga de Abuela Ana")]
    assert groups["none"] == [("Zoe", "")]
    names = [name for rows in groups.values() for name, _label in rows]
    assert "Vera" not in names  # the viewer is not listed


def test_raising_someone_reads_as_crio_a(tree):
    link(tree.tata, tree.aunt, K.GUARDIAN)
    Relationship.objects.filter(kind=K.FRIEND).delete()

    groups = by_group(kin_groups.groups_for(tree.v, everyone()))

    assert groups["soc"] == [("Tata", "Crio a Carmen")]


def test_empty_groups_are_left_out(tree):
    groups = kin_groups.groups_for(tree.v, [tree.mom, tree.stranger])

    assert [group.key for group in groups] == ["g1", "none"]


def test_vetoed_people_are_absent_and_not_used_for_deductions(tree, alice):
    vetoes.veto(alice, tree.gma)
    hidden = vetoes.vetoed_ids(alice)
    people = list(vetoes.hide(Person.objects.all(), alice))

    groups = by_group(kin_groups.groups_for(tree.v, people, hidden=hidden))

    names = [name for rows in groups.values() for name, _label in rows]
    assert "Ana" not in names
    # Luis and Lola were family only through her; La Tata, her friend, loses her anchor.
    blood = [name for key in ("g1", "g2", "g3", "g4", "far") for name, _ in groups.get(key, [])]
    assert "Luis" not in blood and "Lola" not in blood
    assert ("Tata", "") in groups["none"]


# --- The page ----------------------------------------------------------------------------


@pytest.fixture
def me(tree, alice):
    Person.objects.filter(pk=tree.v.pk).update(user=alice)
    return alice


def page(client, **params):
    return client.get(reverse("persons"), params).content.decode()


def test_the_choice_is_saved_and_used(client, tree, me):
    client.force_login(me)

    assert "kin-group" not in page(client)  # A–Z by default
    content = page(client, view="family")
    me.refresh_from_db()
    assert me.persons_view == "family"
    assert 'id="kin-g1"' in content and "Parentesco contigo, Vera, según el árbol" in content
    assert 'id="kin-g1"' in page(client)  # remembered
    assert re.search(r'aria-controls="kin-far"[^>]*data-kin-group="far"', page(client))
    assert '<div id="kin-far" hidden>' in page(client)  # folded by default
    assert '<span class="kin-chip">Madre</span>' in page(client)
    page(client, view="alpha")
    me.refresh_from_db()
    assert me.persons_view == "alpha"


def test_without_a_person_it_is_a_to_z_with_a_note(client, alice):
    client.force_login(alice)
    content = page(client, view="family")

    assert "kin-group" not in content
    assert (
        'aria-disabled="true" title="Indica quién eres en tu perfil para ver tu familia"' in content
    )
    assert "Para ordenar por familia, indica en tu perfil quién eres" in content
    assert reverse("profile") in content


def test_the_search_keeps_the_groups(client, tree, me):
    client.force_login(me)
    content = page(client, view="family", q="ca")

    assert "Carmen" in content and "Carlos" in content  # by the start of a word, as A–Z
    assert 'id="kin-g3"' in content and 'id="kin-pol"' in content
    assert "Lola" not in content and "Zoe" not in content
    assert 'id="kin-none"' not in content  # empty groups hidden
    assert "Nadie con ese nombre." in page(client, view="family", q="zzz")


def test_only_the_people_out_of_the_tree_are_paginated(client, tree, me, monkeypatch):
    from catalog import views

    monkeypatch.setattr(views, "PERSONS_PAGE_SIZE", 2)
    for name in ("Xavi", "Yago"):
        person(name)
    client.force_login(me)

    first = page(client, view="family")
    rest = first.split('id="kin-none"', 1)[1]
    assert rest.split("</ul>", 1)[0].count('class="person-card"') == 2
    assert 'class="kin-group-count">3<' in first  # the total, not the page
    assert "Página 1 de 2" in rest
    assert first.split('id="kin-g2"', 1)[1].split("</ul>", 1)[0].count('class="person-card"') == 4


def test_the_other_tabs_do_not_change(client, tree, me):
    me.persons_view = "family"
    me.save(update_fields=["persons_view"])
    Person.objects.create(display_name="Toby", is_pet=True)
    client.force_login(me)

    pets = page(client, type="pets")
    assert "kin-group" not in pets and "Toby" in pets and 'id="persons-view"' not in pets
    birthdays = client.get(reverse("persons"), {"filter": "birthdays"})
    assert birthdays.status_code == 200 and "kin-group" not in birthdays.content.decode()
