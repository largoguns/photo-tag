"""Event detail page: cover, facts, one action bar and «Administrar ▾»
(docs/spec/event-detail-redesign.md)."""

import itertools
import re

import pytest
from django.urls import reverse
from django.utils import translation

from catalog.event_views import admin_actions
from catalog.models import EventType, Person, Photo, PhotoVariant
from catalog.services import covers, display
from tests.helpers import add_event
from tests.videos.conftest import make_job
from videos.models import VideoJob

pytestmark = pytest.mark.django_db
Mode = Photo.ColorMode
TITLE = "Navidad en casa"


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


_scans = itertools.count(1)


def _copies(source, count, mode=Mode.COLOR, **fields):
    """Photos sharing the stored file of `source`, each from its own scan."""
    from catalog.models import Scan

    photos = []
    for _ in range(count):
        number = next(_scans)
        scan = Scan.objects.create(reviewed=True, sha256=f"{number:064d}", file_name="s.jpg")
        photos.append(
            Photo.objects.create(
                scan=scan,
                file_name=source.file_name,
                index=0,
                width=source.width,
                height=source.height,
                color_mode=mode,
                **fields,
            )
        )
    return photos


def _event(photos, persons=()):
    navidad = EventType.objects.get(name="Navidad")
    for each in photos:
        add_event(each, navidad, TITLE, persons)
    return navidad


def _url(event_type):
    return reverse("event_detail", args=[event_type.pk]) + "?d=Navidad%20en%20casa"


def _page(client, user, event_type):
    client.force_login(user)
    response = client.get(_url(event_type))
    assert response.status_code == 200
    return response.content.decode()


def _cover(html):
    return re.search(r'<div class="detail-cover" data-count="(\d)"[^>]*>(.*?)</div>', html, re.S)


# ---------------------------------------------------------------------------
# Who sees what
# ---------------------------------------------------------------------------


def test_a_collaborator_sees_the_cover_chips_and_create_video_only(client, photo, alice):
    photo.color_mode = Mode.SEPIA
    photo.save(update_fields=["color_mode"])
    navidad = _event([photo])

    html = _page(client, alice, navidad)

    assert 'class="detail-cover"' in html
    assert 'class="chips detail-facts"' in html
    assert reverse("event_type_detail", args=[navidad.pk]) in html
    assert reverse("new_event_video", args=[navidad.pk]) + "?d=Navidad%20en%20casa" in html
    assert 'class="detail-actions"' in html  # no admin: the main action takes the whole row
    assert "Administrar" not in html and "admin-menu" not in html
    assert 'class="photo-mark"' not in html
    assert "data-open-sheet" not in html
    assert "sheet-colorize-batch" not in html and "sheet-restore-batch" not in html


def test_an_administrator_has_the_menu_with_each_available_action(client, photo, admin_user):
    sepia = _copies(photo, 2, mode=Mode.SEPIA)
    navidad = _event([photo, *sepia])

    html = _page(client, admin_user, navidad)

    assert 'class="detail-actions has-admin"' in html
    assert '<details class="admin-menu menu-host">' in html
    assert 'aria-haspopup="menu"' in html and "Administrar el evento" in html
    start = html.index('<details class="admin-menu')
    menu = html[start : html.index("</details>", start)]
    assert 'data-open-sheet="sheet-rename"' in menu and "Tipo, nombre y de quién es" in menu
    assert 'data-open-sheet="sheet-colorize-batch"' in menu and "Colorear 2 monocromas" in menu
    # Every item's sheet is still on the page, and nothing else opens them.
    for sheet in re.findall(r'data-open-sheet="([^"]+)"', html):
        assert f'id="{sheet}"' in html
    assert html.count('data-open-sheet="sheet-colorize-batch"') == 1


def test_no_colorize_item_without_monochrome_photos(client, photo, admin_user):
    navidad = _event([photo, *_copies(photo, 2)])

    html = _page(client, admin_user, navidad)

    assert "sheet-colorize-batch" not in html
    assert 'data-open-sheet="sheet-rename"' in html


def test_admin_actions_only_lists_what_is_available():
    with translation.override("es"):
        nothing = admin_actions(None, {"batch_count": 0}, {"batch_count": 0, "ai_count": 0})
        everything = admin_actions(["Boda"], {"batch_count": 1}, {"batch_count": 0, "ai_count": 3})
    assert nothing == []
    assert [a["key"] for a in everything] == ["rename", "colorize", "restore"]
    assert [a["sheet"] for a in everything] == [
        "sheet-rename",
        "sheet-colorize-batch",
        "sheet-restore-batch",
    ]
    assert everything[1]["title"] == "Colorear 1 monocroma"
    assert everything[2]["title"] == "Restaurar 3 fotos"
    assert {a["tone"] for a in everything} == {"primary", "tertiary", "amber"}


def test_monochrome_marks_only_for_administrators_and_without_a_colour_version(
    client, photo, admin_user, alice
):
    sepia, coloured = _copies(photo, 2, mode=Mode.SEPIA)
    PhotoVariant.objects.create(photo=coloured, kind="colorized", engine="fake", image_key="k")
    navidad = _event([photo, sepia, coloured])

    html = _page(client, admin_user, navidad)
    assert html.count('class="photo-mark"') == 1
    card = html[html.index(f'href="{reverse("photo_detail", args=[sepia.pk])}?') :]
    assert card.index("B/N") < card.index("</li>")
    assert 'class="photo-mark"' not in _page(client, alice, navidad)


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------


def test_one_h1_and_no_page_title(client, photo, alice):
    html = _page(client, alice, _event([photo]))
    assert html.count("<h1") == 1
    assert 'class="page-title"' not in html
    assert 'aria-label="Volver a Eventos"' in html


def test_facts_chips_show_the_protagonists_faces(client, photo, alice):
    luis = Person.objects.create(display_name="Luis")
    ana = Person.objects.create(display_name="Ana")
    face = photo.faces.first()
    face.person = luis
    face.save()
    boda = EventType.objects.get(name="Boda")  # an event of two persons
    add_event(photo, boda, "Boda de Luis y Ana", [luis, ana])
    client.force_login(alice)

    html = client.get(
        reverse("event_detail", args=[boda.pk]) + "?d=Boda%20de%20Luis%20y%20Ana"
    ).content.decode()

    facts = html[html.index('class="chips detail-facts"') :]
    facts = facts[: facts.index("</ul>")]
    assert reverse("person_detail", args=[luis.pk]) in facts
    assert reverse("face_image", args=[face.pk]) in facts
    assert 'class="detail-chip-initial" aria-hidden="true">A<' in facts  # Ana has no face
    assert "1 foto" in facts


def test_videos_section_only_with_videos(client, photo, alice):
    navidad = _event([photo])
    html = _page(client, alice, navidad)
    assert "detail-videos" not in html and "Crea un pase de fotos" not in html

    job = make_job(
        alice,
        source_type=VideoJob.SourceType.EVENT,
        event_type=navidad,
        event_description=TITLE,
        title=TITLE,
    )
    html = _page(client, alice, navidad)
    assert "detail-videos" in html and "· 1</span>" in html
    assert 'class="video-grid video-row"' in html
    assert reverse("video_detail", args=[job.pk]) in html


def test_person_and_type_pages_keep_their_video_cards(client, photo, alice):
    carmen = Person.objects.create(display_name="Carmen")
    navidad = _event([photo])
    person_job = make_job(alice, title="Carmen", person=carmen)
    theme_job = make_job(
        alice, source_type=VideoJob.SourceType.EVENT_TYPE, event_type=navidad, title="Navidades"
    )
    client.force_login(alice)

    html = client.get(reverse("person_detail", args=[carmen.pk])).content.decode()
    assert 'class="video-grid video-row"' in html
    assert reverse("video_detail", args=[person_job.pk]) in html
    html = client.get(reverse("event_type_detail", args=[navidad.pk])).content.decode()
    assert 'class="video-grid video-row"' in html
    assert reverse("video_detail", args=[theme_job.pk]) in html


# ---------------------------------------------------------------------------
# Cover
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("count", "shown"), [(1, 1), (2, 2), (3, 3), (6, 4)])
def test_cover_count_and_at_most_four_images(client, photo, alice, count, shown):
    navidad = _event([photo, *_copies(photo, count - 1)])

    cover = _cover(_page(client, alice, navidad))

    assert cover.group(1) == str(shown)
    assert cover.group(2).count("<img") == shown
    assert 'alt=""' in cover.group(2)
    assert "detail-cover-empty" not in cover.group(2)


def test_cover_without_photos_shows_the_event_icon():
    from django.template.loader import render_to_string

    assert covers.cover_photos([]) == []

    rendered = render_to_string(
        "catalog/_detail_hero.html",
        {"cover_photos": [], "title": "Nada", "back_url": "/", "cover_icon": "event"},
    )
    assert 'data-count="0"' in rendered and "detail-cover-empty" in rendered
    assert "#i-event" in rendered


def test_cover_skips_near_identical_photos(photo, settings):
    settings.VIDEO_DUPLICATE_HAMMING = 4
    twins = _copies(photo, 2, phash="ffffffffffffffff")
    other = _copies(photo, 1, phash="0000000000000000")
    chosen = covers.cover_photos([*twins, *other])
    assert len(chosen) == 2
    assert other[0] in chosen and len(set(chosen) & set(twins)) == 1


def test_cover_picks_the_best_photos_first(photo):
    blurry, sharp = _copies(photo, 2)
    blurry.sharpness, sharp.sharpness = 1.0, 100.0
    chosen = covers.cover_photos([blurry, sharp], limit=1)
    assert chosen == [sharp]


def test_cover_uses_the_colour_version_and_protected_urls(client, photo, alice):
    sepia = _copies(photo, 1, mode=Mode.SEPIA)[0]
    variant = PhotoVariant.objects.create(
        photo=sepia, kind="colorized", engine="fake", image_key="k"
    )
    display.refresh(sepia)
    navidad = _event([photo, sepia])

    images = {image.photo.pk: image for image in covers.cover_images([photo, sepia], alice)}
    assert images[sepia.pk].src.startswith(reverse("photo_image", args=[sepia.pk, "1600"]))
    assert f"c{variant.pk}-" in images[sepia.pk].src
    assert images[photo.pk].src.startswith(reverse("photo_image", args=[photo.pk, "1600"]))

    cover = _cover(_page(client, alice, navidad)).group(2)
    assert display.url(sepia, 400, user=alice) in cover
    assert reverse("photo_image", args=[photo.pk, "400"]) in cover
    client.logout()
    assert client.get(images[photo.pk].src).status_code in (302, 403)
