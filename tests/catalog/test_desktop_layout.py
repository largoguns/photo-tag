"""Desktop layout (docs/spec/desktop-layout.md): phase 2 (the gallery filter panel and
summary, the filmstrip and the photo panel in tabs) and phase 3 (the person page)."""

from django.http import QueryDict
from django.urls import reverse

from catalog import presenters
from catalog.models import EventType, Face, Person, Photo, Relationship, RelationshipKind
from catalog.services import gallery, kinship, vetoes
from catalog.templatetags.catalog_tags import qs_with
from tests.catalog.test_gallery_navigation import photos, spanish, url  # noqa: F401
from tests.helpers import add_event


def test_strip_follows_the_walk_and_says_where_the_photo_is(photos, alice):  # noqa: F811
    a, b, c, d = photos  # gallery order: b, a, d, c
    around = gallery.strip(a, "", alice)
    assert (around.before, around.after) == ([b.pk], [d.pk, c.pk])
    assert (around.number, around.total) == (2, 4)
    assert gallery.strip(a, "", alice, around=1).after == [d.pk]


def test_strip_with_filters_and_a_photo_that_no_longer_passes(photos, alice):  # noqa: F811
    a, b, c, d = photos
    Photo.objects.filter(pk=a.pk).update(status=Photo.Status.CATALOGED)
    around = gallery.strip(a, "status=pending", alice)
    assert (around.before, around.after) == ([b.pk], [d.pk, c.pk])
    assert (around.number, around.total) == (None, 3)


def test_photo_page_has_the_strip_the_tabs_and_the_stage_head(client, photos, alice):  # noqa: F811
    a, b, c, d = photos
    client.force_login(alice)
    content = client.get(*url(a, edit="1")).content.decode()
    strip = content.split('class="photo-strip"', 1)[1].split("</nav>", 1)[0]
    assert strip.count("<li>") == 4 and strip.count('aria-current="page"') == 1
    assert "Foto 2 de 4" in content
    assert content.count('role="tab"') == 4 and content.count('role="tabpanel"') == 4
    for name in ("info", "versions", "stories", "activity"):
        assert f'id="photo-tabpanel-{name}"' in content
    # The cataloguing panels are still all there, inside their tab.
    info = content.split('id="photo-tabpanel-info"', 1)[1].split("</section>", 1)[0]
    assert 'id="event-panel"' in info and 'id="date-panel"' in info
    assert "nav-compact" not in content.split("<body", 1)[1].split(">", 1)[0]


def test_gallery_has_the_filter_panel_with_counts_and_a_summary(client, alice, photos):  # noqa: F811
    a, b, c, d = photos
    boda = EventType.objects.get(name="Boda")
    boda.subjects = EventType.Subjects.NONE
    boda.save()
    add_event(a, boda, "Boda de Rocío")
    add_event(b, boda, "Boda de Rocío")
    client.force_login(alice)
    content = client.get(reverse("gallery"), {"event": boda.pk}).content.decode()
    panel = content.split('class="gallery-filters"', 1)[1].split("</aside>", 1)[0]
    assert "Boda" in panel and '<span class="option-count">2</span>' in panel
    assert f'value="{boda.pk}" checked' in panel
    assert "data-autosubmit" in panel and "Limpiar" in panel
    assert '<p title="2 fotos · Boda">2 fotos · Boda</p>' in content


def test_qs_with_adds_one_more_value():
    params = QueryDict("person=1&anchor=4&decade=1980")
    assert qs_with(params, "person", 7) == "?person=1&person=7&decade=1980"
    assert qs_with(params, "person", 1) == "?person=1&decade=1980"


def _face(photo, person):
    return Face.objects.create(photo=photo, x=10, y=10, w=50, h=50, person=person)


def test_often_with_counts_shared_photos_and_leaves_out_vetoed_people(photos, alice):  # noqa: F811
    a, b, c, d = photos
    rosa, luis, ana = (Person.objects.create(display_name=n) for n in ("Rosa", "Luis", "Ana"))
    for item in (a, b, c):
        _face(item, rosa)
    _face(a, luis)
    _face(b, luis)
    _face(c, ana)
    _face(d, ana)  # not with Rosa: does not count
    rows = presenters.often_with(rosa, alice)
    assert [(p.display_name, n) for p, n, _avatar in rows] == [("Luis", 2), ("Ana", 1)]
    vetoes.veto(alice, luis)
    assert [p.display_name for p, _n, _avatar in presenters.often_with(rosa, alice)] == ["Ana"]


def test_kinship_to_the_viewer_is_the_inverse_role(alice):
    assert kinship.inverse_role("nephew") == "uncle"
    assert kinship.inverse_role("parent") == "child"
    assert kinship.inverse_role("sibling") == "sibling"
    grandma, me = (
        Person.objects.create(display_name="Rosa"),
        Person.objects.create(display_name="Yo", user=alice),
    )
    Relationship.objects.create(
        person_from=grandma, person_to=me, kind=RelationshipKind.GRANDPARENT
    )
    family = presenters.person_sheet_context(grandma, alice)["family_relations"]
    assert presenters.kinship_to_viewer(family, alice) == "Abuela"
    assert presenters.kinship_to_viewer(family, None) == ""


def test_person_page_has_tabs_side_column_and_photos_by_decade(client, alice, photos):  # noqa: F811
    a, b, c, d = photos
    rosa, luis = (
        Person.objects.create(display_name="Rosa"),
        Person.objects.create(display_name="Luis"),
    )
    Relationship.objects.create(person_from=rosa, person_to=luis, kind=RelationshipKind.PARENT)
    for item in (a, b, d):
        _face(item, rosa)
    _face(a, luis)
    client.force_login(alice)
    content = client.get(reverse("person_detail", args=[rosa.pk])).content.decode()
    tabs = content.split('class="person-tabs"', 1)[1].split("</div>", 1)[0]
    # «Familia» (phone only) and no «Línea de tiempo»: no events nor stories to show.
    assert tabs.count('role="tab"') == 4
    for name in ("photos", "family", "videos", "anecdotes"):
        assert f'data-person-tab-button="{name}"' in tabs
    side = content.split('class="person-side"', 1)[1].split("</aside>", 1)[0]
    assert "Familia" in side and "Luis" in side and "Hijo" in side
    assert "Sale a menudo con" in side and '<span class="chip-count"' in side
    grid = content.split('class="person-photos"', 1)[1].split("</section>", 1)[0]
    heads = [grid.index(h) for h in ("Años 00", "Años 90", "Años 80")]
    assert heads == sorted(heads)
    assert "1980–2000" in content  # the years of their photos
    # Every section is still there, in the mobile order.
    order = [
        content.index(m)
        for m in (
            'data-person-tab="family"',
            'person-anecdotes"',
            'person-videos"',
            'class="person-side"',
            'class="person-photos"',
        )
    ]
    assert order == sorted(order)


def test_tree_side_panel_starts_on_the_user_and_loads_a_selected_person(client, alice, photos):  # noqa: F811
    a, b, c, d = photos
    me = Person.objects.create(display_name="Yo", user=alice)
    rosa = Person.objects.create(display_name="Rosa")
    Relationship.objects.create(person_from=rosa, person_to=me, kind=RelationshipKind.PARENT)
    for item in (a, b):
        _face(item, rosa)
    client.force_login(alice)
    content = client.get(reverse("tree"), {"person": rosa.pk}).content.decode()
    panel = content.split('class="tree-panel desk-only"', 1)[1].split("</aside>", 1)[0]
    assert "Yo" in panel and "Tú" in panel  # nothing selected yet: the user's own person
    assert "Centrar en mí" in content and "data-pan-zoom-level" in content
    assert f'data-node-id="{rosa.pk}"' in content
    html = client.get(
        reverse("tree_person_panel", args=[rosa.pk]), {"role": "Progenitor"}
    ).content.decode()
    assert "Rosa" in html and "Progenitor" in html and html.count("<li>") == 2
    assert reverse("person_detail", args=[rosa.pk]) + "?sheet=family" in html
    vetoes.veto(alice, rosa)
    assert client.get(reverse("tree_person_panel", args=[rosa.pk])).status_code == 404


def test_the_gallery_summary_stays_and_the_filter_panel_does_not_jump(client, photos, alice):  # noqa: F811
    """Desktop gallery: the page starts where the filter panel stays when scrolling (no gap
    above it that disappears on the first scroll), and the summary (count, size,
    «Seleccionar») stays under the top bar, with the year titles right under it."""
    import re

    from django.conf import settings

    css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text()
    desktop = css.split("/* ---- Gallery (≥ 1200", 1)[1].split("/* ---- Photo (≥ 1200", 1)[0]

    def rule(selector):
        found = re.search(rf"(?m)^\s*{re.escape(selector)} \{{([^}}]*)\}}", desktop)
        assert found, selector
        return found.group(1)

    assert "padding-top: 0" in rule("body.has-nav main:has(.gallery-layout)")
    panel = rule(".gallery-filters")
    assert "top: calc(var(--top-bar-h) + .5rem)" in panel and "margin-top: .5rem" in panel
    summary = rule(".gallery-summary")
    assert "position: sticky" in summary and "top: var(--top-bar-h)" in summary
    assert "padding-top: .5rem" in summary and "background: var(--md-surface)" in summary
    titles = rule(".gallery-main .gallery-section-title")
    assert "top: calc(var(--top-bar-h) + var(--gallery-summary-h))" in titles
    # A long summary is cut with an ellipsis and reads in full on hover.
    client.force_login(alice)
    content = client.get(reverse("gallery")).content.decode()
    summary = r'<div class="gallery-summary section-toolbar">\s*<p title="4 fotos">4 fotos</p>'
    assert re.search(summary, content)
