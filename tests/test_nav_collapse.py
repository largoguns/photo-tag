"""The desktop drawer folded into a rail by the user (nav-drawer-collapse.md)."""

import re

import pytest
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import reverse
from django.utils import translation

from catalog.context_processors import navigation

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def body_class(content):
    return content.split("<body", 1)[1].split(">", 1)[0].split('class="', 1)[1].split('"', 1)[0]


def toggle(content):
    if "data-nav-toggle" not in content:
        return None
    return content.split('class="nav-toggle"', 1)[1].split("</button>", 1)[0]


def nav(content):
    return content.split('<nav class="nav-bar"', 1)[1].split("</nav>", 1)[0]


def home(client, collapsed):
    if collapsed:
        client.cookies["nav_collapsed"] = "1"
    return client.get(reverse("home")).content.decode()


@pytest.mark.parametrize(("cookie", "expected"), [("1", True), ("0", False), (None, False)])
def test_the_context_reads_the_cookie(alice, cookie, expected):
    request = RequestFactory().get("/")
    request.user = alice
    if cookie is not None:
        request.COOKIES["nav_collapsed"] = cookie

    assert navigation(request)["nav_collapsed"] is expected


def test_with_the_cookie_the_rail_is_rendered_with_the_expand_button(client, alice):
    client.force_login(alice)
    content = home(client, collapsed=True)

    assert {"nav-compact", "nav-collapsed"} <= set(body_class(content).split())
    button = toggle(content)
    assert 'aria-expanded="false"' in button and 'aria-label="Expandir menú"' in button
    assert 'aria-controls="nav-bar"' in button and 'id="nav-bar"' in content
    assert 'data-collapse-label="Contraer menú"' in button


def test_without_it_the_drawer_with_the_collapse_button(client, alice):
    client.force_login(alice)
    content = home(client, collapsed=False)

    assert "nav-compact" not in body_class(content) and "nav-collapsed" not in body_class(content)
    button = toggle(content)
    assert 'aria-expanded="true"' in button and 'aria-label="Contraer menú"' in button
    assert "left_panel_close" in button and "left_panel_open" in button


@pytest.mark.parametrize("collapsed", [True, False])
def test_a_page_that_forces_the_rail_has_no_toggle(rf, alice, collapsed):
    request = rf.get("/")
    request.user = alice
    if collapsed:
        request.COOKIES["nav_collapsed"] = "1"
    page = Template(
        '{% extends "base.html" %}{% block nav_compact %} nav-compact{% endblock %}'
    ).render(Context({"request": request, "user": alice, **navigation(request)}))

    assert body_class(page).split() == ["has-nav", "nav-compact"]
    # The button is in the markup, hidden by CSS: only shown with the drawer or the
    # user's rail (body:not(.nav-compact), body.nav-collapsed).
    from django.conf import settings

    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    assert ".nav-toggle { display: none; }" in css
    assert (
        "body.has-nav:not(.nav-compact) .nav-toggle, body.has-nav.nav-collapsed .nav-toggle "
        "{ display: grid; }"
    ) in css


def test_the_rail_keeps_every_item_with_its_full_label(client, alice):
    client.force_login(alice)
    items = nav(home(client, collapsed=True))

    for label in ("Inicio", "Galería", "Personas", "Árbol", "Mapa"):
        assert f'title="{label}"' in items
    for label in ("Juegos", "Preguntas", "Novedades"):
        assert re.search(rf'<a class="nav-item nav-extra" [^>]*title="{label}"', items)
    assert 'title="Administración"' not in items and 'title="Escanear"' not in items


def test_administrators_also_get_their_items(client, admin_user, settings):
    settings.SCANNER_URL = "http://scanner.test"
    client.force_login(admin_user)
    items = nav(home(client, collapsed=True))

    for label in ("Administración", "Escanear"):
        assert re.search(rf'<a class="nav-item nav-extra" [^>]*title="{label}"', items)
    assert reverse("nav_admin_alerts") in items
