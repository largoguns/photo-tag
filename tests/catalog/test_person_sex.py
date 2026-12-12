"""Sex of persons and gendered relationship labels (family-tree.md)."""

import pytest
from django.urls import reverse
from django.utils import translation

from accounts.models import AuditLog
from catalog.models import Person, Relationship
from catalog.services import kinship, relationships

pytestmark = pytest.mark.django_db

F, M = "female", "male"


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def person(name, sex="", source="manual"):
    """A person with exactly this sex: without one, the deduction on saving is undone."""
    created = Person.objects.create(display_name=name, sex=sex, sex_source=source if sex else "")
    if not sex:
        Person.objects.filter(pk=created.pk).update(sex="", sex_source="")
        created.sex = created.sex_source = ""
    return created


# --- role_label -----------------------------------------------------------------------------

FORMS = {
    "parent": ("Madre", "Padre", "Progenitor"),
    "child": ("Hija", "Hijo", "Hijo"),
    "grandparent": ("Abuela", "Abuelo", "Abuelo"),
    "grandchild": ("Nieta", "Nieto", "Nieto"),
    "uncle": ("Tía", "Tío", "Tío"),
    "nephew": ("Sobrina", "Sobrino", "Sobrino"),
    "parent_in_law": ("Suegra", "Suegro", "Suegro"),
    "child_in_law": ("Nuera", "Yerno", "Hijo político"),
    "sibling": ("Hermana", "Hermano", "Hermano"),
    "cousin": ("Prima", "Primo", "Primo"),
    "sibling_in_law": ("Cuñada", "Cuñado", "Cuñado"),
    "partner": ("Pareja", "Pareja", "Pareja"),
    "ex_partner": ("Expareja", "Expareja", "Expareja"),
    "godparent": ("Madrina", "Padrino", "Padrino"),
    "godchild": ("Ahijada", "Ahijado", "Ahijado"),
    "step_parent": ("Madrastra", "Padrastro", "Padrastro"),
    "step_child": ("Hijastra", "Hijastro", "Hijastro"),
    "step_sibling": ("Hermanastra", "Hermanastro", "Hermanastro"),
    "guardian": ("La crio", "Lo crio", "Lo crio"),
    "ward": ("Criada por", "Criado por", "Criado por"),
    "friend": ("Amiga", "Amigo", "Amigo"),
    "compadre": ("Comadre", "Compadre", "Compadre"),
    "neighbor": ("Vecina", "Vecino", "Vecino"),
    "coworker": ("Compañera de trabajo", "Compañero de trabajo", "Compañero de trabajo"),
    "classmate": ("Compañera de clase", "Compañero de clase", "Compañero de clase"),
    "activity_mate": (
        "Compañera de actividad",
        "Compañero de actividad",
        "Compañero de actividad",
    ),
    "owner": ("Dueña", "Dueño", "Dueño"),
}


@pytest.mark.parametrize("role", FORMS)
def test_role_label_forms(role):
    female, male, generic = FORMS[role]

    assert str(kinship.role_label(role, F)) == female
    assert str(kinship.role_label(role, M)) == male
    assert str(kinship.role_label(role)) == generic


def test_every_role_has_its_forms():
    assert set(FORMS) | {"pet"} == set(kinship.ROLE_LABELS)


def test_gendered_forms_are_translated():
    with translation.override("en"):
        assert str(kinship.role_label("parent", F)) == "Mother"
        assert str(kinship.role_label("child_in_law", M)) == "Son-in-law"
        assert str(kinship.role_label("guardian", F)) == "Raised her"


def test_lo_crio_follows_the_person_raised(alice):
    carmen, luis, lola = person("Carmen", F), person("Luis", M), person("Lola", F)
    relationships.add(alice, luis, "guardian", other=carmen)
    relationships.add(alice, lola, "guardian", other=carmen)

    on_luis = {r.person.pk: str(r.label) for r in kinship.relations_for(luis)}
    on_lola = {r.person.pk: str(r.label) for r in kinship.relations_for(lola)}
    on_carmen = {r.person.pk: str(r.label) for r in kinship.relations_for(carmen)}

    assert on_luis[carmen.pk] == "Lo crio"
    assert on_lola[carmen.pk] == "La crio"
    assert on_carmen == {luis.pk: "Criado por", lola.pk: "Criada por"}


# --- Person page ------------------------------------------------------------------------------


def test_person_page_shows_gendered_labels_and_generic_without_sex(client, alice):
    carmen, luis, ana = person("Carmen", F), person("Luis", M), person("Ana")
    abuela = person("Rosa", F)
    relationships.add(alice, luis, "uncle", other=carmen)
    relationships.add(alice, carmen, "guardian", other=abuela)
    relationships.add(alice, luis, "parent", other=ana)
    client.force_login(alice)

    on_luis = client.get(reverse("person_detail", args=[luis.pk])).content.decode()
    on_rosa = client.get(reverse("person_detail", args=[abuela.pk])).content.decode()

    assert '<span class="relation-role">Tía</span>' in on_luis
    assert '<span class="relation-role">Progenitor</span>' in on_luis  # Ana: no sex
    assert '<span class="relation-role">Criada por</span>' in on_rosa


def test_the_role_picker_carries_the_gendered_forms(client, alice):
    luis = person("Luis", M)
    client.force_login(alice)

    content = client.get(reverse("person_detail", args=[luis.pk])).content.decode()

    assert 'data-subject-sex="male"' in content
    assert 'data-generic="Progenitor" data-female="Madre" data-male="Padre"' in content
    assert (
        'value="guardian" data-generic="Lo crio"' in content and 'data-agrees="subject"' in content
    )


def test_tree_labels_are_gendered(client, alice):
    madre, hijo = person("Madre", F), person("Hijo", M)
    relationships.add(alice, hijo, "parent", other=madre)
    client.force_login(alice)

    listing = client.get(reverse("tree"), {"person": hijo.pk, "view": "list"}).content.decode()

    assert '<span class="relation-role">Madre</span>' in listing


def test_relationship_text_is_gendered():
    ana, luis = person("Ana", F), person("Luis", M)
    rel = Relationship.objects.create(person_from=ana, person_to=luis, kind="parent")

    assert str(rel) == "Ana, madre de Luis"


# --- Setting it by hand -----------------------------------------------------------------------


def test_a_manual_change_is_audited_and_becomes_manual(client, alice):
    ana = person("Ana", F, source="names")
    client.force_login(alice)

    client.post(reverse("set_sex", args=[ana.pk]), {"sex": "male"})

    ana.refresh_from_db()
    assert (ana.sex, ana.sex_source) == ("male", "manual")
    entry = AuditLog.objects.get(action="person.sex")
    assert entry.user == alice and entry.details == {"old": "female", "new": "male"}


def test_unset_is_manual_too_and_bad_values_are_refused(client, alice):
    ana = person("Ana", F, source="names")
    client.force_login(alice)

    client.post(reverse("set_sex", args=[ana.pk]), {"sex": ""})
    client.post(reverse("set_sex", args=[ana.pk]), {"sex": "other"})

    ana.refresh_from_db()
    assert (ana.sex, ana.sex_source) == ("", "manual")


def test_the_page_shows_the_control_and_the_deduced_hint(client, alice):
    ana = person("Ana", F, source="names")
    perro = Person.objects.create(display_name="Toby", is_pet=True)
    client.force_login(alice)

    content = client.get(reverse("person_detail", args=[ana.pk])).content.decode()
    pet = client.get(reverse("person_detail", args=[perro.pk])).content.decode()

    assert 'value="female" checked' in content
    assert "Deducido por el nombre" in content
    assert "Hembra" in pet and "Macho" in pet


def test_an_ai_suggestion_is_not_applied(client, alice):
    ana = person("Ana", F, source="ai")
    luis = person("Luis", M)
    relationships.add(alice, luis, "parent", other=ana)

    on_luis = {r.person.pk: str(r.label) for r in kinship.relations_for(luis)}

    assert ana.known_sex == "" and on_luis[ana.pk] == "Progenitor"


# --- Administration ---------------------------------------------------------------------------


def test_admin_list_of_persons_without_sex(client, admin_user):
    ana, rosa = person("Ana"), person("Rosa", F, source="ai")
    person("Luis", M)
    client.force_login(admin_user)

    content = client.get(reverse("admin_people_cleanup"), {"tab": "sex"}).content.decode()

    assert "Ana" in content and "Rosa" in content and "Luis" not in content
    assert "La IA propone: Femenino" in content

    client.post(reverse("admin_person_sex", args=[ana.pk]), {"sex": "female"})
    client.post(reverse("admin_person_sex", args=[rosa.pk]), {"sex": "skip"})
    content = client.get(reverse("admin_people_cleanup"), {"tab": "sex"}).content.decode()

    ana.refresh_from_db()
    assert (ana.sex, ana.sex_source) == ("female", "manual")
    assert "Rosa" not in content  # skipped for this session


def test_merging_keeps_a_sex_set_by_hand(alice):
    from catalog.services.persons import merge_persons

    target, source = person("Ana", F, source="names"), person("Ana bis", M)

    merge_persons(alice, source, target)

    target.refresh_from_db()
    assert (target.sex, target.sex_source) == ("male", "manual")
