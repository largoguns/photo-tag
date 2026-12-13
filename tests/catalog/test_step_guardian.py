"""Stepparents, stepsiblings and «Lo crio / Criado por» (family-tree.md)."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import translation

from catalog.models import Person, Relationship
from catalog.services import kinship, relationships, tree_layout
from catalog.services.persons import merge_persons
from tests.catalog.test_tree_golden import _ends, _strokes

pytestmark = pytest.mark.django_db

K = Relationship.Kind


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def people(*names):
    return [Person.objects.create(display_name=name) for name in names]


# --- Deductions ---------------------------------------------------------------------------


def test_the_partner_of_a_progenitor_is_a_deduced_stepparent():
    # 1 partner of 2; 2 parent of 3.
    graph = kinship.Graph([(1, 2, K.PARTNER), (2, 3, K.PARENT)])

    assert graph.deduced(3)[1] == "step_parent"
    assert graph.deduced(1)[3] == "step_child"


def test_an_ex_partner_is_no_deduced_stepparent():
    graph = kinship.Graph([(1, 2, K.EX_PARTNER), (2, 3, K.PARENT)])

    assert 1 not in graph.deduced(3)


def test_a_progenitor_is_never_a_stepparent():
    graph = kinship.Graph([(1, 2, K.PARTNER), (2, 3, K.PARENT), (1, 3, K.PARENT)])

    assert 1 not in graph.deduced(3)


def test_the_children_of_a_stepparent_are_stepsiblings_and_half_siblings_stay_siblings():
    # 1 and 2 partners; 2 has 3 from before; 1 has 4 from before; 1 and 2 have 5 together.
    graph = kinship.Graph(
        [
            (1, 2, K.PARTNER),
            (2, 3, K.PARENT),
            (1, 4, K.PARENT),
            (1, 5, K.PARENT),
            (2, 5, K.PARENT),
        ]
    )

    assert graph.deduced(3)[4] == "step_sibling"
    assert graph.deduced(4)[3] == "step_sibling"
    assert graph.deduced(3)[5] == "sibling"  # half-sibling
    assert graph.deduced(4)[5] == "sibling"


def test_nothing_is_deduced_beyond_stepsiblings():
    # 3's stepparent 1 has a sister 6 with a child 7: no step-aunt, no step-cousin.
    graph = kinship.Graph(
        [(1, 2, K.PARTNER), (2, 3, K.PARENT), (8, 1, K.PARENT), (8, 6, K.PARENT), (6, 7, K.PARENT)]
    )

    assert 6 not in graph.deduced(3)
    assert 7 not in graph.deduced(3)


def test_guardian_adds_no_parents_nor_siblings():
    # 1 raised 3; 1 has a child 2.
    graph = kinship.Graph([(1, 3, K.GUARDIAN), (1, 2, K.PARENT)])

    assert graph.deduced(3) == {}
    assert graph.parents[3] == set()


# --- Saving and validating -----------------------------------------------------------------


def test_proposing_an_already_deduced_stepparent_says_so(alice):
    x, y, z = people("X", "Y", "Z")
    relationships.add(alice, x, "partner", other=y)
    relationships.add(alice, z, "parent", other=y)

    with pytest.raises(ValidationError, match="ya se deduce"):
        relationships.add(alice, z, "step_parent", other=x)


def test_progenitor_replaces_an_explicit_stepparent(alice):
    x, z = people("X", "Z")
    relationships.add(alice, z, "step_parent", other=x)

    relationships.add(alice, z, "parent", other=x)  # an adoption

    assert list(Relationship.objects.values_list("kind", flat=True)) == [K.PARENT]


def test_progenitor_is_allowed_over_a_deduced_stepparent(alice):
    x, y, z = people("X", "Y", "Z")
    relationships.add(alice, x, "partner", other=y)
    relationships.add(alice, z, "parent", other=y)

    relationships.add(alice, z, "parent", other=x)

    assert "step_parent" not in kinship.Graph.load().deduced(z.pk).values()


def test_a_stepparent_cannot_be_their_progenitor_nor_their_descendant(alice):
    grandpa, dad, kid = people("Abuelo", "Padre", "Hijo")
    relationships.add(alice, kid, "parent", other=dad)
    relationships.add(alice, dad, "parent", other=grandpa)

    with pytest.raises(ValidationError, match="Ya es su progenitor"):
        relationships.add(alice, kid, "step_parent", other=dad)
    with pytest.raises(ValidationError, match="antepasado"):
        relationships.add(alice, grandpa, "step_parent", other=kid)


def test_lo_crio_coexists_with_tio_and_takes_no_progenitor_slot(alice):
    abuela, madre, padre, tia, luis = people("Abuela", "Madre", "Padre", "Tía", "Luis")
    relationships.add(alice, madre, "parent", other=abuela)
    relationships.add(alice, tia, "parent", other=abuela)
    relationships.add(alice, luis, "parent", other=madre)
    relationships.add(alice, luis, "parent", other=padre)

    relationships.add(alice, luis, "guardian", other=tia)  # Tía raised Luis

    graph = kinship.Graph.load()
    assert graph.deduced(luis.pk)[tia.pk] == "uncle"  # still his aunt
    roles = {(r.person.pk, r.role) for r in kinship.relations_for(luis)}
    assert {(tia.pk, "uncle"), (tia.pk, "guardian")} <= roles
    otro = Person.objects.create(display_name="Otro")
    with pytest.raises(ValidationError, match="dos progenitores"):
        relationships.add(alice, luis, "parent", other=otro)


def test_lo_crio_is_refused_for_their_own_progenitor(alice):
    madre, luis = people("Madre", "Luis")
    relationships.add(alice, luis, "parent", other=madre)

    with pytest.raises(ValidationError, match="Ya es su progenitor"):
        relationships.add(alice, luis, "guardian", other=madre)


def test_lo_crio_makes_no_ancestry_cycle(alice):
    a, b = people("A", "B")
    relationships.add(alice, b, "guardian", other=a)
    relationships.add(alice, a, "guardian", other=b)  # both raised each other: allowed

    assert kinship.Graph.load().ancestors(a.pk) == set()


def test_labels_on_both_pages(alice):
    carmen, luis = people("Carmen", "Luis")
    relationships.add(alice, luis, "guardian", other=carmen)

    on_luis = {r.person.pk: str(r.label) for r in kinship.relations_for(luis)}
    on_carmen = {r.person.pk: str(r.label) for r in kinship.relations_for(carmen)}

    assert on_luis[carmen.pk] == "Lo crio"
    assert on_carmen[luis.pk] == "Criado por"
    assert kinship.tree_of(K.GUARDIAN) == kinship.FAMILY


def test_merging_keeps_the_progenitor_over_a_stepparent_and_one_guardian(alice):
    x, x_copy, z, w = people("X", "X bis", "Z", "W")
    relationships.add(alice, z, "step_parent", other=x)
    relationships.add(alice, z, "parent", other=x_copy)
    relationships.add(alice, w, "guardian", other=x)
    relationships.add(alice, w, "guardian", other=x_copy)

    merge_persons(alice, x_copy, x)

    kinds = sorted(Relationship.objects.values_list("person_to", "kind"))
    assert kinds == sorted([(z.pk, K.PARENT), (w.pk, K.GUARDIAN)])


# --- Tree ------------------------------------------------------------------------------------


def tree_graph():
    """1+2 partners; 3 is 2's child from before (1's stepchild); 4 is their child; 5 raised
    4 and is nobody's relative; 6 is 1's mother."""
    return kinship.Graph(
        [
            (1, 2, K.PARTNER),
            (2, 3, K.PARENT),
            (1, 4, K.PARENT),
            (2, 4, K.PARENT),
            (5, 4, K.GUARDIAN),
            (6, 1, K.PARENT),
        ]
    )


def test_a_stepchild_hangs_from_their_progenitor_only():
    layout = tree_layout.family_tree(tree_graph(), 1)
    x = {n.person_id: n.x for n in layout.nodes}
    parent_lines = [e.d for e in layout.edges if e.style == "parent"]

    three = [d for d in parent_lines if _ends(d)[1] == (x[3], layout.node(3).y - 28)]
    assert len(three) == 1 and _ends(three[0])[0][0] == x[2]  # from 2, not the couple
    assert layout.node(3).level == 1


def test_the_lo_crio_line_is_dotted_and_moves_nobody():
    with_steps = tree_layout.family_tree(tree_graph(), 1)
    without = tree_layout.family_tree(tree_graph(), 1, steps=False)

    guardian = [e for e in with_steps.edges if e.style == "guardian"]
    assert len(guardian) == 1 and guardian[0].icon_x is not None
    levels = {n.person_id: n.level for n in with_steps.nodes}
    assert levels[4] == 1 and levels[5] == 0  # in the row above the one they raised
    for node in without.nodes:
        assert levels[node.person_id] == node.level
    five = with_steps.node(5)
    assert five.unlinked and five.note == "guardian"
    styles = [e.style for e in with_steps.edges]
    assert styles.index("guardian") > max(i for i, s in enumerate(styles) if s == "parent")


def test_the_line_never_crosses_a_node():
    # 5 raised 7, two rows down: the line goes round the row in between.
    graph = kinship.Graph(
        [(5, 6, K.PARENT), (6, 7, K.PARENT), (5, 7, K.GUARDIAN), (5, 8, K.PARENT)]
    )
    layout = tree_layout.family_tree(graph, 7)
    edge = next(e for e in layout.edges if e.style == "guardian")
    middle_row = [n for n in layout.nodes if n.level == -1]
    for node in middle_row:
        for kind, at, low, high in _strokes(edge.d):
            if kind == "V" and low < node.y < high:  # down past the row in between
                assert abs(node.x - at) >= tree_layout.CLEAR_X


def test_the_filter_hides_stepchildren_and_guardians():
    layout = tree_layout.family_tree(tree_graph(), 1, steps=False)
    ids = {n.person_id for n in layout.nodes}

    assert 3 not in ids and 5 not in ids
    assert not [e for e in layout.edges if e.style in ("step", "guardian")]


def test_an_explicit_stepparent_without_partner_gets_a_dotted_line():
    graph = kinship.Graph([(1, 2, K.STEP_PARENT), (3, 1, K.PARENT)])
    layout = tree_layout.family_tree(graph, 1)

    assert [e.style for e in layout.edges].count("step") == 1
    assert layout.node(2).note == "step_child"


def test_tree_page_shows_lo_crio_and_the_filter(client, alice):
    abuela, amiga, tia, yo = people("Abuela", "Amiga", "Tía", "Yo")
    relationships.add(alice, tia, "parent", other=abuela)
    relationships.add(alice, yo, "uncle", other=tia)
    relationships.add(alice, tia, "guardian", other=amiga)
    client.force_login(alice)

    content = client.get(reverse("tree"), {"person": tia.pk}).content.decode()
    listing = client.get(reverse("tree"), {"person": tia.pk, "view": "list"}).content.decode()

    assert "Hijastros y quien los crio" in content
    assert "edge-guardian" in content and "i-favorite" in content
    assert "La crio" in listing  # «Tía»: a woman, by the treatment
