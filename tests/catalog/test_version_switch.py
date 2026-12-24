"""Every large photo has its version switch, the technical screens keep the original and no
template decides by itself (docs/spec/display.md)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import reverse
from django.utils import translation

from catalog.models import (
    Anecdote,
    Face,
    NowPhoto,
    Person,
    Photo,
    Visit,
    VisitPhoto,
)
from catalog.services import display
from catalog.templatetags import catalog_tags
from tests.catalog.test_display import add_variant, originals

pytestmark = pytest.mark.django_db

TEMPLATES = Path(settings.BASE_DIR) / "templates"


@pytest.fixture(autouse=True)
def spanish(monkeypatch):
    monkeypatch.setattr(display, "_aspect_fits", {})
    with translation.override("es"):
        yield


def with_versions(photo, *kinds):
    for kind in kinds:
        add_variant(photo, kind)
    display.refresh(photo)
    return Photo.objects.select_related("display_variant").get(pk=photo.pk)


@pytest.fixture
def versions(photo):
    return with_versions(photo, "restored", "colorized")


def draw(photo, user, **options):
    return catalog_tags.photo_full({"user": user, "image_key": ""}, photo, **options)


def switches(html):
    """The opening tag of every element with a version switch."""
    return re.findall(r"<\w+[^>]*data-version-switch[^>]*>", html)


def pills(html):
    return [tag for tag in re.findall(r"<button[^>]*data-version-next[^>]*>", html)]


# --- The tag -------------------------------------------------------------------------------


def test_the_large_photo_says_where_every_version_is(versions, alice):
    html = draw(versions, alice)
    [wrapper], [pill] = switches(html), pills(html)
    assert f'data-photo-id="{versions.pk}"' in wrapper and 'data-kind="color"' in wrapper
    assert 'data-kinds="color restored original"' in wrapper
    for kind in display.KINDS:
        url = display.url(versions, 1600, kind, key="")
        assert f'data-src-{kind}="{url}"' in wrapper
        assert f'data-srcset-{kind}="' in wrapper and f'data-full-{kind}="' in wrapper
    assert 'aria-label="Versión: Color. Cambiar a Restaurada"' in pill and "hidden" not in pill
    assert f'src="{display.url(versions, 1600, "color", key="")}"' in html.split("<img", 1)[1]


def test_no_pill_with_a_single_version(photo, alice):
    html = draw(photo, alice)
    assert " hidden>" in pills(html)[0]
    assert 'data-kinds="original"' in switches(html)[0]


def test_the_versions_that_do_not_fit_are_not_offered(photo, alice):
    add_variant(photo, "colorized", size=(600, 600))
    photo = with_versions(photo, "restored")
    assert 'data-kinds="restored original"' in switches(draw(photo, alice))[0]


def test_it_opens_with_the_preference_or_with_the_kind_asked_for(versions, alice):
    assert 'data-kind="restored"' in switches(draw(versions, alice, kind="restored"))[0]
    assert "data-version-given" in switches(draw(versions, alice, kind="restored"))[0]
    assert "data-version-given" not in switches(draw(versions, alice, kind=""))[0]
    assert 'data-kind="original"' in switches(draw(versions, originals(alice)))[0]


def test_the_pill_is_beside_the_link_never_inside(versions, alice):
    for options in ({"href": "/x/"}, {"zoom": True}):
        html = draw(versions, alice, link_class="here", **options)
        end = html.index("</a>") if "href" in options else html.index("</button>")
        assert html.index("data-version-next") > end


def test_without_switch_the_data_is_still_there(versions, alice):
    html = draw(versions, alice, switch=False)
    assert switches(html) and not pills(html)


# --- The screens (guard) -------------------------------------------------------------------


@pytest.fixture
def client_(client, alice):
    client.force_login(alice)
    return client


def body(response):
    assert response.status_code == 200
    return response.content.decode()


def test_the_photo_page_and_its_viewer(client_, versions):
    html = body(client_.get(reverse("photo_detail", args=[versions.pk]), {"edit": "1"}))
    [frame] = switches(html)
    assert 'id="photo-frame"' in frame and 'data-kinds="color restored original"' in frame
    # Its own control, not a second one; the viewer has the pill, which app.js fills in.
    assert 'class="segmented color-switch"' in html
    viewer = html.split('id="photo-viewer"', 1)[1].split("</dialog>", 1)[0]
    assert len(pills(html)) == len(pills(viewer)) == 1


def test_the_immersive_view(client_, versions):
    html = body(client_.get(reverse("photo_detail", args=[versions.pk])))
    if 'id="photo-immersive"' not in html:
        pytest.fail("the photo does not open in the immersive view")
    [content] = switches(html)
    assert "data-viewer-content" in content and "color-switch compact" in html


def test_the_comparison_has_one_per_side(versions, alice):
    def side(photo, face=None):
        return SimpleNamespace(photo=photo, face=face, people=[], events=[], date="", location="")

    request = RequestFactory().get("/")
    request.user = alice
    html = render_to_string("catalog/_compare_side.html", {"side": side(versions)}, request)
    assert len(switches(html)) == len(pills(html)) == 1
    assert "data-compare-zoom" in html
    face = versions.faces.first()
    html = render_to_string("catalog/_compare_side.html", {"side": side(versions, face)}, request)
    # A face has no pill; the photo it opens full screen does (its versions are here).
    assert len(switches(html)) == 1 and not pills(html)


def test_the_date_estimate(client_, versions):
    html = body(client_.get(reverse("photo_date_estimate", args=[versions.pk])))
    assert len(switches(html)) >= 1 and len(pills(html)) == len(switches(html))


@pytest.mark.parametrize("kind", ["question", "face", "photo"])
def test_the_next_step(versions, alice, kind):
    face = versions.faces.first()
    step = SimpleNamespace(
        kind=kind,
        photo=versions,
        face=face,
        box={"left": 1, "top": 1, "width": 5, "height": 5},
        count=2,
        missing="Falta la fecha",
        question=SimpleNamespace(photo=versions, text="¿Quién es?"),
    )
    request = RequestFactory().get("/")
    request.user = alice
    html = render_to_string("catalog/home/_next_step.html", {"step": step}, request)
    assert len(switches(html)) == len(pills(html)) == 1
    assert f'href="{reverse("photo_detail", args=[versions.pk])}' in html
    if kind == "face":
        frame = html.split('class="step-face-frame"', 1)[1]
        assert frame.index("<img") < frame.index("step-face-box") < frame.index("</a>")
        assert f"?edit=1&amp;face={face.pk}" in html


def test_the_memory_of_the_day(versions, alice):
    request = RequestFactory().get("/")
    request.user = alice
    for portrait in (False, True):
        memory = SimpleNamespace(
            photo=versions, portrait=portrait, focal="10% 20%", title="Boda", when="1980",
            all_names="Ana", url="/events/1/", now_photo=None, first=False, people=[], who="",
        )  # fmt: skip
        html = render_to_string("catalog/home/_memory.html", {"memory": memory}, request)
        assert len(switches(html)) == len(pills(html)) == 1
        assert 'href="/events/1/"' in html and "object-position: 10% 20%" in html


def test_then_and_now(client_, versions):
    now = NowPhoto.objects.create(
        photo=versions, status="ready", aligned_key="ab/cdefghijklmnop.jpg"
    )
    html = body(client_.get(reverse("now_view", args=[versions.pk]), {"now": now.pk}))
    [stage] = switches(html)
    assert "comparator-stage" in stage and len(pills(html)) == 1
    before = html.split('class="comparator-side before"', 1)[1].split("</figure>", 1)[0]
    after = html.split('class="comparator-side after"', 1)[1].split("</figure>", 1)[0]
    assert "data-version-img" in before and "data-version-img" not in after


def test_the_photo_of_an_anecdote(versions, alice):
    request = RequestFactory().get("/")
    request.user = alice
    anecdote = Anecdote.objects.create(author=alice, text="Aquel día", photo=versions)
    anecdote.complete, anecdote.shown_text = True, "Aquel día"
    html = render_to_string("catalog/anecdotes/_card.html", {"anecdote": anecdote}, request)
    assert len(switches(html)) == len(pills(html)) == 1
    reveal = SimpleNamespace(
        photo=versions, text="x", told_by=None, author=None, protagonists=[], video=None
    )
    context = {"question": SimpleNamespace(headline="", era="", story="x"), "reveal": reveal}
    html = render_to_string("gamification/_quiz_anecdote.html", context, request)
    assert len(switches(html)) == len(pills(html)) == 1


@pytest.fixture
def visit(versions, alice):
    who = Person.objects.create(display_name="Papá")
    found = Visit.objects.create(interviewee=who, created_by=alice, status=Visit.Status.READY)
    VisitPhoto.objects.create(visit=found, photo=versions, order=0, questions=["¿Quién es?"])
    return found


def test_preparing_a_visit(client_, visit, versions):
    Visit.objects.filter(pk=visit.pk).update(status=Visit.Status.DRAFT)
    html = body(client_.get(reverse("visit_new")))
    assert len(switches(html)) == len(pills(html)) == 1
    picker = body(client_.get(reverse("visit_picker", args=[visit.pk])))
    assert not switches(picker)  # a grid


def test_the_phone_of_a_visit(client_, visit, versions):
    response = client_.get(reverse("visit_detail", args=[visit.pk]))
    mode = body(response).split("data-visit-mode", 1)[1]
    assert len(pills(mode)) == 1
    [data] = response.context["data"]["photos"]
    assert data["kind"] == "color"
    assert [version["kind"] for version in data["versions"]] == list(display.KINDS)
    for version in data["versions"]:
        assert f"/image/1600/{version['kind']}/" in version["src"]


def test_the_review_of_a_visit_opens_with_the_version_they_saw(client_, visit, versions):
    Visit.objects.filter(pk=visit.pk).update(status=Visit.Status.REVIEW)
    visit.photos.update(shown_kind="restored", segments=[[0, 30]])
    html = body(client_.get(reverse("visit_review", args=[visit.pk])))
    [wrapper] = switches(html)
    assert 'data-kind="restored"' in wrapper and "data-version-given" in wrapper
    assert len(pills(html)) == 1


# The templates with a large photo, and the tag that draws it. A new screen with a large
# photo goes here, and in the tests above.
LARGE = {
    "catalog/_photo_workspace.html": "version_data",
    "catalog/_photo_view_immersive.html": "version_data",
    "catalog/_compare_side.html": "photo_full",
    "catalog/_date_estimate_sheet.html": "photo_full",
    "catalog/home/_next_step.html": "photo_full",
    "catalog/home/_memory.html": "photo_full",
    "catalog/now_view.html": "photo_versions",
    "catalog/anecdotes/_card.html": "photo_full",
    "gamification/_quiz_anecdote.html": "photo_full",
    "visits/_prepare.html": "photo_full",
    "visits/_review.html": "photo_full",
    "visits/phone.html": "version_pill",
}


@pytest.mark.parametrize(("name", "tag"), LARGE.items())
def test_the_large_photos_use_the_tag(name, tag):
    assert f"{{% {tag}" in (TEMPLATES / name).read_text()


def test_no_other_large_photo_goes_without_its_switch():
    """The 1600 size, except on the technical screens (always the original), is only for
    the tags that bring the switch."""
    found = [
        f"{path.relative_to(TEMPLATES)}: {tag}"
        for path in TEMPLATES.rglob("*.html")
        for tag in re.findall(r"\{% (?:photo_src|photo_img) [\w.]+ 1600[^%]*%\}", path.read_text())
        if '"original"' not in tag
    ]
    assert found == []


# --- Templates never build the address ----------------------------------------------------


def test_no_template_builds_the_address_of_a_photo():
    wrong = []
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text()
        if re.search(r"\?v=\{\{[^}]*image_version", text) or re.search(
            r"url '(photo_image|photo_image_kind|color_image|restored_image)'", text
        ):
            wrong.append(str(path.relative_to(TEMPLATES)))
    assert wrong == [], "use {% photo_img %}, {% photo_src %} or {% photo_full %}"


ORIGINAL = [
    "catalog/admin/corners.html",
    "catalog/admin/review_queue.html",
    "scanner/_scan_panel.html",
    "scanner/upload.html",
    "catalog/_scan_additions.html",
    "catalog/_ai_chat_panel.html",
    "catalog/_colorize_sheet.html",
    "catalog/now_align.html",
    "catalog/now_new.html",
]


@pytest.mark.parametrize("name", ORIGINAL)
def test_the_technical_screens_ask_for_the_original(name):
    tags = re.findall(r"\{% photo_(?:src|img) [^%]*%\}", (TEMPLATES / name).read_text())
    assert tags and all('"original"' in tag for tag in tags)


def test_the_original_is_served_there(client, versions, admin_user):
    client.force_login(admin_user)
    context = {"photo": versions, "user": admin_user, "image_key": ""}
    url = catalog_tags.photo_src(context, versions, 400, "original")
    response = client.get(url)
    assert response["Content-Location"] == url and "/original/" in url


# --- Small images --------------------------------------------------------------------------


def test_the_gallery_shows_the_best_version_without_a_switch(client_, versions):
    html = body(client_.get(reverse("gallery"), {"block": "0"}, headers={"HX-Request": "true"}))
    assert display.url(versions, 400, key="") in html
    assert not switches(html)


def test_the_faces_are_not_large_photos(versions):
    assert Face.objects.filter(photo=versions).exists()
    text = (TEMPLATES / "catalog" / "_compare_side.html").read_text()
    assert "switch=False" in text.split("{% else %}")[0]


# --- Mi perfil -----------------------------------------------------------------------------


def test_the_preference_is_in_the_profile(client_, alice):
    html = body(client_.get(reverse("profile")))
    assert "Mostrar siempre las fotos originales" in html
    for sent, wanted in (({"prefer_original": "1"}, True), ({}, False)):
        client_.post(reverse("profile"), {"save_photos": "1", **sent})
        alice.refresh_from_db()
        assert alice.prefer_original is wanted
