"""Desktop: one header pattern for Galería, Personas and Árbol — the section's tabs in the
top bar and a toolbar row (section-header-consistency.md)."""

import re

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.models import Person

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def get(client, name, **params):
    return client.get(reverse(name), params).content.decode()


def tabs(content):
    return re.findall(r'<nav class="segmented audit-tabs ([^"]*)"', content)


def test_the_three_sections_share_the_tabs_class(client, alice):
    client.force_login(alice)
    person = Person.objects.create(display_name="Ana")

    for content in (
        get(client, "gallery"),
        get(client, "events"),
        get(client, "persons"),
        get(client, "persons", filter="birthdays"),
        get(client, "tree", person=person.pk),
    ):
        assert any("section-tabs" in classes.split() for classes in tabs(content)), tabs(content)


def test_the_persons_tabs_use_icons_not_emoji(client, alice):
    Person.objects.create(display_name="Toby", is_pet=True)
    client.force_login(alice)
    nav = get(client, "persons").split('class="segmented audit-tabs persons-tabs', 1)[1]
    nav = nav.split("</nav>", 1)[0]

    assert "🐾" not in nav and "🎂" not in nav
    assert "#i-pets" in nav and "#i-cake" in nav
    assert 'aria-label="Próximos cumpleaños" title="Próximos cumpleaños"' in nav


def test_the_tree_has_no_visible_title_and_its_tabs_follow_the_swaps(client, alice):
    person = Person.objects.create(display_name="Ana")
    client.force_login(alice)
    content = get(client, "tree", person=person.pk)

    assert '<h1 class="visually-hidden">Árbol genealógico</h1>' in content
    assert "tree-desk-title" not in content
    assert content.count("Árbol genealógico</") == 1  # only the hidden heading
    # Out of #tree-body, refreshed out of band by each of its swaps.
    assert content.index('id="tree-tabs"') < content.index('id="tree-body"')
    assert 'hx-select-oob="#tree-tabs"' in content
    toolbar = content.split('class="tree-desk-head section-toolbar desk-only"', 1)[1]
    assert "Ir a una persona" in toolbar.split("section-toolbar-end", 1)[0]
    assert 'data-pan-zoom-action="in"' in toolbar


def test_persons_searches_live_without_a_buscar_button(client, alice):
    client.force_login(alice)
    content = get(client, "persons")
    form = content.split('<form method="get" class="search section-toolbar-start"', 1)[1]
    form = form.split("</form>", 1)[0]

    outside = re.sub(r"<noscript>.*?</noscript>", "", form, flags=re.S)
    assert "Buscar</button>" not in outside and "<noscript>" in form
    assert 'hx-trigger="input changed delay:250ms, search"' in form
    assert 'hx-target="#persons-results"' in form and 'id="persons-results"' in content
    assert 'id="persons-count"' in content


def test_persons_counts_the_people_of_the_view(client, alice):
    for name in ("Ana", "Luis", "Marta"):
        Person.objects.create(display_name=name)
    client.force_login(alice)

    assert ">3 personas</span>" in get(client, "persons")
    assert ">1 persona</span>" in get(client, "persons", q="Lu")


def test_persons_takes_the_full_width_on_desktop(client, alice):
    from django.conf import settings

    client.force_login(alice)
    assert '<main id="main" class="container persons-page">' in get(client, "persons")
    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    desktop = css.split("/* ---- Sections on desktop", 1)[1]
    full_width = "main.persons-page, main.container.wide.tree-main { max-width: none; "
    assert full_width + "padding-inline: 1.5rem 3.5rem; }" in desktop
    assert "repeat(auto-fill, minmax(11rem, 1fr))" in desktop
    assert (
        ".person-grid.kin-grid { grid-template-columns: repeat(auto-fill, minmax(18rem, 1fr)); }"
        in css
    )
