"""The main screens render for a collaborator and for an administrator, and every class the
desktop layout's templates use is in app.css (docs/spec/desktop-layout.md). A commit that
leaves out a route, a template piece or the stylesheet fails here instead of in production."""

import re

import pytest
from django.conf import settings as django_settings
from django.urls import reverse

from catalog.models import Face, Person, Photo, Scan
from tests.conftest import make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def screens(photo):
    person = Person.objects.create(display_name="Rosa")
    Face.objects.filter(photo=photo).update(person=person)
    # Something in the review queue: another scan, not reviewed yet, with the same image.
    waiting = Scan.objects.create(reviewed=False, sha256="b" * 64, file_name="scan2.jpg")
    Photo.objects.create(
        scan=waiting, file_name=photo.file_name, index=0, width=photo.width, height=photo.height
    )
    return [
        ("home", reverse("home")),
        ("gallery", reverse("gallery")),
        ("photo", reverse("photo_detail", args=[photo.pk])),
        ("photo-edit", reverse("photo_detail", args=[photo.pk]) + "?edit=1"),
        ("person", reverse("person_detail", args=[person.pk])),
        ("tree", reverse("tree")),
        ("tree-panel", reverse("tree_person_panel", args=[person.pk])),
        ("quiz", reverse("quiz_home")),
        ("search", reverse("global_search") + "?q=Ros"),
        ("review-queue", reverse("admin_review_queue")),
    ]


ADMIN_ONLY = {"review-queue"}


@pytest.mark.parametrize("role", ["collaborator", "admin"])
def test_the_main_screens_render(client, screens, role):
    """Any NoReverseMatch or template error is raised by the test client."""
    client.force_login(make_user(f"screens_{role}", role=role))
    for name, url in screens:
        response = client.get(url)
        if name in ADMIN_ONLY and role != "admin":
            assert response.status_code == 403, name
            continue
        assert response.status_code == 200, (name, response.status_code)
        # Fragments, and «Ver» (the immersive view, without the shell), have no side bar.
        if name not in ("tree-panel", "search", "photo"):
            content = response.content.decode()
            assert 'class="nav-brand' in content or "nav-brand" in content, name
    client.force_login(make_user(f"screens_{role}_admin_alerts", role="admin"))
    assert client.get(reverse("nav_admin_alerts")).status_code == 200


# Classes introduced by the desktop layout, and the templates that use them.
DESKTOP_TEMPLATES = [
    "base.html",
    "catalog/home.html",
    "catalog/gallery.html",
    "catalog/photo.html",
    "catalog/_photo_workspace.html",
    "catalog/_photo_edit_toolbar.html",
    "catalog/_photo_view_immersive.html",
    "catalog/_photo_version_sheet.html",
    "catalog/_photo_improve_menu.html",
    "catalog/person_detail.html",
    "catalog/tree.html",
    "catalog/_tree_panel.html",
    "catalog/admin/review_queue.html",
    "gamification/quiz_play.html",
]
DESKTOP_CLASSES = [
    "nav-brand",
    "nav-extra",
    "nav-section",
    "sheet-side",
    "sheet-wide",
    "photo-strip",
    "photo-tabs",
    "gallery-filters",
    "desk-only",
    # The person page (person-page-redesign.md).
    "mobile-only",
    "person-actions",
    "person-meta",
    "person-more",
    "person-chips",
    "person-avatar-badge",
    "person-pet-switch",
]
DESKTOP_PREFIXES = (
    "nav-",
    "sheet-",
    "detail-",
    "photo-strip",
    "photo-tab",
    "gallery-filter",
    # «Ver | Editar» (photo-view-edit-redesign.md)
    "photo-toolbar",
    "toolbar-",
    "tool",
    "mode-switch",
    "incomplete-",
    "edit-dot",
    "immersive-separator",
    "version-",
    "improve-",
)


def _template_text(name):
    for folder in django_settings.TEMPLATES[0]["DIRS"]:
        path = folder / name
        if path.is_file():
            return path.read_text()
    raise AssertionError(f"template {name} not found")


def _classes(text):
    found = set()
    for value in re.findall(r'class="([^"]*)"', text):
        value = re.sub(r"{%.*?%}|{{.*?}}", " ", value)
        found.update(token for token in value.split() if re.fullmatch(r"[a-z][\w-]*", token))
    return found


def test_the_desktop_classes_are_in_the_stylesheet():
    css = (django_settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    used = set(DESKTOP_CLASSES)
    for name in DESKTOP_TEMPLATES:
        used |= {c for c in _classes(_template_text(name)) if c.startswith(DESKTOP_PREFIXES)}
    missing = sorted(c for c in used if not re.search(rf"\.{re.escape(c)}(?![\w-])", css))
    assert not missing, f"classes used by the desktop templates but not in app.css: {missing}"


def test_the_avatar_menu_sits_at_the_foot_of_the_folded_rail_too():
    """With the folded rail (photo editing, review queue) the avatar must not jump back to
    the top right: it stays at the foot of the side bar, like the drawer's user card."""
    css = (django_settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    for shell in ("body.has-nav:not(.nav-compact)", "body.has-nav.nav-compact"):
        rule = re.search(rf"{re.escape(shell)} \.top-app-bar > \.user-menu \{{([^}}]*)\}}", css)
        assert rule and "position: fixed" in rule.group(1) and "bottom: 0" in rule.group(1), shell


def test_the_desktop_scripts_are_in_app_js():
    js = (django_settings.BASE_DIR / "static" / "js" / "app.js").read_text()
    for hook in ("global-search", "photo-tab", "sessionStorage", "menu-host"):
        assert hook in js, hook


def test_the_tabs_are_applied_after_the_htmx_settle():
    """HTMX gives the swapped elements with an id the classes of the new HTML once settled,
    so a tab marked «active» on afterSwap loses it and the side panel goes blank (after
    proposing a person as a collaborator, voting…). The tabs are applied after the settle."""
    js = (django_settings.BASE_DIR / "static" / "js" / "app.js").read_text()
    for init in ("initPhotoTabs", "initPersonTabs"):
        assert f'addEventListener("htmx:afterSettle", {init})' in js, init
        assert f'addEventListener("htmx:afterSwap", {init})' not in js, init


@pytest.mark.parametrize(
    ("route", "item"),
    [
        ("admin_archive", "admin_home"),
        ("user_list", "admin_home"),
        ("video_admin", "admin_home"),
        ("admin_review_queue", "scan"),
        ("gallery", "gallery"),
        ("events", "gallery"),
        ("anecdote_list", "gallery"),
    ],
)
def test_the_left_menu_lights_the_section_of_every_screen(client, settings, route, item):
    """desktop-layout.md 1.1: the item of the section is active on its inner screens too
    (an administration screen lights «Administración», the review queue «Escanear»)."""
    settings.SCANNER_URL = "http://scanner.local"
    client.force_login(make_user("menu_admin", role="admin"))
    content = client.get(reverse(route)).content.decode()
    nav = content.split('<nav class="nav-bar"', 1)[1].split("</nav>", 1)[0]
    lit = re.findall(r'<a class="nav-item[^"]*" href="([^"]+)" aria-current="page"', nav)
    assert lit == [reverse(item)], lit


@pytest.mark.parametrize("screen", ["photo", "review_queue"])
def test_the_image_screens_keep_the_same_left_menu(screen):
    """The photo and the review queue show the drawer like every other screen, not the
    folded rail of icons (which looked like the old menu)."""
    name = {"photo": "catalog/photo.html", "review_queue": "catalog/admin/review_queue.html"}
    text = (django_settings.BASE_DIR / "templates" / name[screen]).read_text()
    assert "nav-compact" not in text


def test_the_photo_stage_fits_the_window_whatever_its_header_takes():
    """The editor's photo is as tall as the window lets it once the header, the toolbar,
    the notices and the strip are in: app.js measures them (--stage-chrome) instead of a
    fixed guess that left the page scrolling."""
    css = (django_settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    js = (django_settings.BASE_DIR / "static" / "js" / "app.js").read_text()
    assert css.count("var(--stage-chrome") == 2 and "var(--top-bar-h) - 13rem" not in css
    assert '"--stage-chrome"' in js
