"""The gallery's filters: the params in their new form (`normalize`), OR inside a block and
AND across blocks, the panel's counts and the desktop panel itself
(docs/spec/gallery-filters-desktop-redesign.md)."""

import datetime
import re

import pytest
from django.http import QueryDict
from django.urls import reverse
from django.utils import translation

from catalog.middleware import versions_for
from catalog.models import Face, Location, Person, Photo, PhotoStory, PhotoVariant, Proposal, Scan
from catalog.services import gallery, vetoes
from catalog.templatetags import catalog_tags as gallery_tags
from catalog.templatetags.catalog_tags import thousands
from tests.conftest import make_user

Mode = Photo.ColorMode
Status = Photo.Status


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def norm(text, user=None):
    return dict(gallery.normalize(QueryDict(text), user).lists())


def ids(queryset):
    return set(queryset.values_list("pk", flat=True))


def found(text, user):
    return ids(gallery.gallery_queryset(QueryDict(text), user))


@pytest.fixture
def four(db):
    """2 tones × 2 states: sepia/grayscale, pending/cataloged."""
    scan = Scan.objects.create(reviewed=True, sha256="b" * 64, file_name="four.jpg")
    photos = []
    for index, (mode, status) in enumerate(
        [
            (Mode.SEPIA, Status.PENDING),
            (Mode.SEPIA, Status.CATALOGED),
            (Mode.GRAYSCALE, Status.PENDING),
            (Mode.GRAYSCALE, Status.CATALOGED),
        ]
    ):
        photos.append(
            Photo.objects.create(
                scan=scan,
                file_name=f"four_{index}.jpg",
                index=index,
                width=800,
                height=600,
                color_mode=mode,
                status=status,
                date_value=datetime.date(1985, 1, 1),
                date_precision=Photo.DatePrecision.YEAR,
            )
        )
    return photos


# --- normalize ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "old, new",
    [
        ("status=pending", {"status": ["pending"]}),
        ("status=cataloged", {"status": ["cataloged"]}),
        ("status=questions", {"status": ["questions"]}),
        ("status=in_progress", {"status": ["pending"]}),
        ("mine=1", {"status": ["mine"]}),
        ("stories=1", {"has": ["stories"]}),
        ("then_now=1", {"has": ["then_now"]}),
        ("color=color", {"tone": ["color"]}),
        ("color=sepia", {"tone": ["sepia"]}),
        ("color=grayscale", {"tone": ["grayscale"]}),
        ("color=tinted", {"tone": ["tinted"]}),
        ("color=colorized", {"has": ["colorized"]}),
        ("color=restored", {"has": ["restored"]}),
        ("color=restored_ai", {"has": ["restored"], "engine": ["ai"]}),
        ("color=restored_gemini", {"has": ["restored"], "engine": ["gemini"]}),
        ("color=restored_external", {"has": ["restored"], "engine": ["external"]}),
        ("color=colorized_gemini", {"has": ["colorized"], "engine": ["gemini"]}),
        ("color=colorized_external", {"has": ["colorized"], "engine": ["external"]}),
        ("color=to_restore", {"work": ["to_restore"]}),
        ("color=to_edit_outside", {"work": ["to_edit_outside"]}),
        ("color=restore_queue", {"work": ["restore_queue"]}),
        ("color=restored_tonight", {"work": ["restored_tonight"]}),
        ("uploader=5&uploader=scanner", {"uploader": ["5", "scanner"]}),
        ("location=3&location=4", {"location": ["3", "4"]}),
        ("status=pending&mine=1", {"status": ["pending", "mine"]}),
        ("color=purple&status=nope&decade=19x0", {}),
    ],
)
def test_normalize_turns_the_old_params_into_the_new_ones(db, old, new, admin_user):
    assert norm(old, admin_user) == new


def test_every_origin_is_the_same_as_none(db):
    assert norm("origin=scan&origin=mobile&origin=single") == {}
    assert norm("origin=scan&origin=mobile") == {"origin": ["scan", "mobile"]}


def test_every_tone_is_none_only_without_unknown_photos(four):
    every = "tone=color&tone=sepia&tone=grayscale&tone=tinted"
    assert norm(every) == {}
    four[0].color_mode = Mode.UNKNOWN
    four[0].save()
    assert norm(every)["tone"] == ["color", "sepia", "grayscale", "tinted"]


def test_an_engine_without_colour_or_restored_is_ignored(db):
    assert norm("engine=gemini") == {}
    assert norm("has=stories&engine=gemini") == {"has": ["stories"]}
    assert norm("has=restored&engine=gemini") == {"has": ["restored"], "engine": ["gemini"]}


def test_work_is_for_administrators_only(db, alice, admin_user):
    assert norm("work=to_restore&color=restore_queue", alice) == {}
    assert norm("work=to_restore", admin_user) == {"work": ["to_restore"]}


def test_the_phone_colour_sheet_replaces_what_it_shows(db):
    # One option of «Modo de color» replaces the tones, versions and engines, not «Historias».
    assert norm("tone=color&tone=sepia&color=grayscale") == {"tone": ["grayscale"]}
    assert norm("has=stories&has=colorized&engine=ai&color=restored") == {
        "has": ["stories", "restored"]
    }


def test_normalize_is_idempotent(db, admin_user):
    first = gallery.normalize(QueryDict("mine=1&color=restored_ai&person=3&anchor=2"), admin_user)
    assert dict(gallery.normalize(first, admin_user).lists()) == dict(first.lists())
    assert dict(first.lists()) == {
        "person": ["3"],
        "anchor": ["2"],
        "status": ["mine"],
        "has": ["restored"],
        "engine": ["ai"],
    }


# --- gallery_queryset ---------------------------------------------------------------------


def test_or_inside_a_block_and_across_blocks(four, alice):
    sepia_pending, sepia_cataloged, gray_pending, gray_cataloged = four
    assert found("tone=sepia&tone=grayscale", alice) == ids(Photo.objects.all())
    assert found("status=pending&status=cataloged", alice) == ids(Photo.objects.all())
    assert found("tone=sepia", alice) == {sepia_pending.pk, sepia_cataloged.pk}
    assert found("tone=sepia&status=pending", alice) == {sepia_pending.pk}
    assert found("tone=sepia&status=pending&status=cataloged", alice) == {
        sepia_pending.pk,
        sepia_cataloged.pk,
    }


def test_several_places_and_several_uploaders(four, alice):
    madrid = Location.objects.create(name="Madrid", name_key="madrid")
    gandia = Location.objects.create(name="Playa de Gandía", name_key="playa de gandia")
    Photo.objects.filter(pk=four[0].pk).update(location=madrid)
    Photo.objects.filter(pk=four[1].pk).update(location=gandia)
    assert found(f"location={madrid.pk}&location={gandia.pk}", alice) == {four[0].pk, four[1].pk}
    maria, pablo = make_user("maria"), make_user("pablo")
    other = Scan.objects.create(
        reviewed=True, sha256="c" * 64, file_name="o.jpg", uploaded_by=maria
    )
    Photo.objects.filter(pk=four[2].pk).update(scan=other)
    third = Scan.objects.create(
        reviewed=True, sha256="d" * 64, file_name="t.jpg", uploaded_by=pablo
    )
    Photo.objects.filter(pk=four[3].pk).update(scan=third)
    assert found(f"uploader={maria.pk}&uploader={pablo.pk}", alice) == {four[2].pk, four[3].pk}
    assert found(f"uploader={maria.pk}&uploader=scanner", alice) == {
        four[0].pk,
        four[1].pk,
        four[2].pk,
    }


def test_status_mine_is_the_photos_waiting_for_my_vote(four, alice, bob):
    Proposal.objects.create(
        photo=four[1], kind=Proposal.Kind.DATE, author=bob, value={"year": 1990}
    )
    assert found("status=mine", alice) == {four[1].pk}
    assert found("status=mine&status=pending", alice) == {four[0].pk, four[1].pk, four[2].pk}


def test_has_and_engine(four, alice):
    sepia_pending, sepia_cataloged, gray_pending, gray_cataloged = four
    PhotoVariant.objects.create(
        photo=sepia_pending, kind="restored", engine="gemini", image_key="1"
    )
    PhotoVariant.objects.create(
        photo=sepia_cataloged, kind="colorized", engine="gemini", image_key="2"
    )
    PhotoVariant.objects.create(photo=gray_pending, kind="restored", engine="ai", image_key="3")
    PhotoVariant.objects.create(
        photo=gray_cataloged, kind="colorized", engine="external", image_key="4"
    )
    PhotoStory.objects.create(photo=gray_pending, status=PhotoStory.Status.READY)
    assert found("has=restored&has=colorized&engine=gemini", alice) == {
        sepia_pending.pk,
        sepia_cataloged.pk,
    }
    assert found("has=restored&engine=ai", alice) == {gray_pending.pk}
    assert found("has=colorized", alice) == {sepia_cataloged.pk, gray_cataloged.pk}
    assert found("has=stories&has=colorized&engine=external", alice) == {
        gray_pending.pk,
        gray_cataloged.pk,
    }
    assert found("engine=gemini", alice) == ids(Photo.objects.all())  # ignored


# --- facet_counts -------------------------------------------------------------------------


def test_an_option_counts_without_its_own_block_and_with_the_others(four, alice):
    counts = gallery.facet_counts(QueryDict("tone=sepia"), alice)
    assert counts["tone"] == {"color": 0, "sepia": 2, "grayscale": 2, "tinted": 0}
    assert counts["status"]["pending"] == 1 and counts["status"]["cataloged"] == 1
    counts = gallery.facet_counts(QueryDict("tone=sepia&status=pending"), alice)
    assert counts["tone"]["sepia"] == 1 and counts["tone"]["grayscale"] == 1
    assert counts["status"]["pending"] == 1 and counts["status"]["cataloged"] == 1
    assert counts["origin"]["scan"] == 1
    assert counts[gallery.WORK] == {}  # not an administrator


# --- Old links ----------------------------------------------------------------------------


def shown(client, query):
    response = client.get(reverse("gallery") + "?" + query)
    return {pk for block in response.context["blocks"] for pk in block.ids}


def test_the_old_links_show_the_same_photos_as_the_new_params(client, four, alice, bob):
    Proposal.objects.create(
        photo=four[1], kind=Proposal.Kind.DATE, author=bob, value={"year": 1990}
    )
    PhotoVariant.objects.create(photo=four[2], kind="restored", engine="ai", image_key="3")
    PhotoStory.objects.create(photo=four[3], status=PhotoStory.Status.READY)
    client.force_login(alice)
    for old, new in [
        ("mine=1", "status=mine"),
        ("color=restored_ai", "has=restored&engine=ai"),
        ("stories=1", "has=stories"),
    ]:
        assert shown(client, old) == shown(client, new)
        assert shown(client, old) != shown(client, "")


# --- The desktop panel --------------------------------------------------------------------


def panel_of(client, query=""):
    content = client.get(reverse("gallery") + "?" + query).content.decode()
    return content, content.split('class="gallery-filters"', 1)[1].split("</aside>", 1)[0]


def test_the_toggles_show_only_the_icon(client, four, alice):
    client.force_login(alice)
    _content, panel = panel_of(client, "status=pending")
    tiles = re.findall(r'<label class="filter-tile[^"]*"[^>]*>(.*?)</label>', panel, re.S)
    assert len(tiles) == 3 + 4 + 4 + 4 + 4  # Origen, Estado, Le falta, Tiene, Tono
    for tile in tiles:
        assert re.sub(r"<[^>]+>", "", tile).strip() == ""  # no visible number nor label
        assert "filter-count" not in tile
    assert 'name="status" value="pending" checked aria-label="Por catalogar, 2 fotos"' in panel
    assert 'title="Por catalogar · 2 fotos"' in panel  # the name and the count on hover
    assert 'aria-label="Sepia, 1 foto"' in panel  # honours «Por catalogar»


def test_the_toggle_counts_are_in_full_and_zero_is_dimmed(client, four, alice):
    client.force_login(alice)
    with translation.override("es"):
        assert gallery_tags.photo_count(3120) == "3.120 fotos"
    _content, panel = panel_of(client)
    tile = re.search(r'<label class="filter-tile([^"]*)"[^>]*>\s*<input[^>]*value="tinted"', panel)
    assert "is-empty" in tile.group(1)
    assert 'aria-label="Monocromo tintado, 0 fotos"' in panel


def test_the_header_total_follows_a_boosted_filter_change(client, four, alice):
    client.force_login(alice)
    response = client.get(reverse("gallery") + "?status=pending", HTTP_HX_REQUEST="true")
    body = response.content.decode()
    assert '<p class="muted gallery-count">2 fotos</p>' in body
    assert body.index('id="gallery-body"') < body.index("gallery-count")


@pytest.fixture
def uploaders(four):
    """María (linked to a person with a face), Pablo (no person) and the scanner."""
    maria, pablo = make_user("maria", display_name="María"), make_user("pablo")
    person = Person.objects.create(display_name="María", user=maria)
    face = Face.objects.create(photo=four[0], x=10, y=10, w=50, h=50, score=0.9, person=person)
    for index, user in ((2, maria), (3, pablo)):
        scan = Scan.objects.create(
            reviewed=True, sha256=str(index) * 64, file_name=f"u{index}.jpg", uploaded_by=user
        )
        Photo.objects.filter(pk=four[index].pk).update(scan=scan)
    return maria, pablo, person, face


def test_origin_filter_gives_each_uploader_their_face(uploaders, alice):
    maria, pablo, _person, face = uploaders
    entries = {
        e["value"]: e for e in gallery.origin_filter(QueryDict(""), alice)["uploader_entries"]
    }
    assert entries[str(maria.pk)]["face_id"] == face.pk
    assert entries[str(pablo.pk)]["face_id"] is None
    assert entries[str(pablo.pk)]["initial"] == "P"
    assert entries["scanner"]["face_id"] is None


def test_the_uploader_buttons_show_the_face_or_the_initial(client, uploaders, alice):
    maria, pablo, _person, face = uploaders
    client.force_login(alice)
    _content, panel = panel_of(client)
    avatars = dict(
        re.findall(
            r'<label class="filter-avatar[^"]*"[^>]*>\s*<input[^>]*value="(\w+)"'
            r"[^>]*>(.*?)</label>",
            panel,
            re.S,
        )
    )
    assert reverse("face_image", args=[face.pk]) in avatars[str(maria.pk)]
    assert 'alt=""' in avatars[str(maria.pk)]
    assert "<img" not in avatars[str(pablo.pk)] and ">P</span>" in avatars[str(pablo.pk)]
    assert 'aria-label="María · 1 foto"' in panel
    assert "document_scanner" in avatars["scanner"] or "<svg" in avatars["scanner"]


def test_a_vetoed_uploader_face_carries_the_vetoing_user_version(client, uploaders, alice):
    _maria, _pablo, person, face = uploaders
    vetoes.veto(alice, person)
    client.force_login(alice)
    content, _panel = panel_of(client)
    url = f"{reverse('face_image', args=[face.pk])}?v={versions_for([face.pk], alice)[face.pk]}"
    assert url in content
    assert (
        versions_for([face.pk], alice)[face.pk]
        != versions_for([face.pk], make_user("eva"))[face.pk]
    )


def test_origin_has_the_info_list_instead_of_the_paragraph(client, four, alice):
    client.force_login(alice)
    content, panel = panel_of(client)
    assert "fotos en papel escaneadas" not in content and "Subidas a mano" not in content
    assert "data-filter-info" in panel and 'id="filter-origin-help"' in panel
    help_list = panel.split('id="filter-origin-help"', 1)[1].split("</dl>", 1)[0]
    assert help_list.count("<dt>") == 3 and "A mano" in help_list
    assert 'title="Escaneadas · 4 fotos"' in panel
    assert 'Origen <span class="filter-block-summary">· todas</span>' in panel


def test_decades_have_four_digits(client, four, alice):
    client.force_login(alice)
    content, panel = panel_of(client, "decade=1980")
    assert ">1980</a>" in panel and "1980s" not in content
    assert '<p title="4 fotos · 1980">4 fotos · 1980</p>' in content


def test_coloured_or_restored_shows_the_engines(client, four, alice):
    PhotoVariant.objects.create(photo=four[0], kind="colorized", engine="gemini", image_key="1")
    client.force_login(alice)
    assert "Hecha con" not in panel_of(client)[1]
    _content, panel = panel_of(client, "has=colorized")
    assert "Hecha con" in panel and "IA de Google" in panel
    assert "En el NAS" not in panel  # no variant made on the NAS


def test_places_are_searchable_and_chosen_ones_show_as_chips(client, four, alice):
    places = []
    for index, name in enumerate(["Madrid", "Toledo", "Benidorm", "Playa de Gandía"]):
        place = Location.objects.create(name=name, name_key=name.lower())
        Photo.objects.filter(pk=four[index].pk).update(location=place)
        places.append(place)
    client.force_login(alice)
    _content, panel = panel_of(client)
    assert "Buscar entre 4 lugares" in panel
    assert panel.count("data-top") == 3
    _content, panel = panel_of(client, f"location={places[3].pk}")
    chosen = panel.split('aria-labelledby="filter-location-title"', 1)[1].split("<input", 1)[0]
    assert "Playa de Gandía" in chosen and "Quitar «Playa de Gandía»" in chosen


def test_counts_use_the_spanish_thousands_separator():
    assert thousands(1102) == "1.102"
    assert thousands(37) == "37"


# --- The phone's sheets -------------------------------------------------------------------


def chip(content, sheet):
    return content.split(f'data-open-sheet="sheet-{sheet}"', 1)[1].split("</button>", 1)[0]


def test_the_phone_chips_read_the_normalised_params(client, four, alice):
    client.force_login(alice)
    content = client.get(reverse("gallery"), {"status": "pending"}).content.decode()
    assert "Por catalogar" in chip(content, "status")
    sheet = content.split('id="sheet-status"', 1)[1].split("</dialog>", 1)[0]
    assert re.search(r'href="\?status=pending"\s+aria-current="true"', sheet)
    content = client.get(reverse("gallery"), {"color": "sepia"}).content.decode()
    assert "Sepia" in chip(content, "color")
    content = client.get(reverse("gallery") + "?tone=sepia").content.decode()  # from desktop
    assert "Sepia" in chip(content, "color")
    content = client.get(reverse("gallery") + "?tone=sepia&tone=grayscale").content.decode()
    assert "Varios" in chip(content, "color")
    content = client.get(reverse("gallery") + "?status=mine").content.decode()
    bar = content.split('<nav class="filter-bar"', 1)[1].split("</nav>", 1)[0]
    mine = bar.split("Pendientes de mi voto", 1)[0].rsplit("<a ", 1)[1]
    assert 'aria-pressed="true"' in mine and 'href="?"' in mine
