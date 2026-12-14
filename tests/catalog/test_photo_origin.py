"""How each photo came in (docs/spec/admin-stats.md, 1) and the gallery's «Origen» and
«Subidas por» filters."""

import pytest
from django.http import QueryDict
from django.urls import reverse
from django.utils import translation

from catalog.models import Photo, PhotoAddition, Scan, Upload
from catalog.services import gallery, photo_origin
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

_counter = iter(range(1, 100000))


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def make_scan(kinds=(), source="", user=None, photos=1):
    """A reviewed scan with uploads of `kinds` (the first one counts) and its photos."""
    n = next(_counter)
    scan = Scan.objects.create(
        reviewed=True, sha256=f"{n:064x}", file_name=f"s{n}.jpg", source=source, uploaded_by=user
    )
    for i, kind in enumerate(kinds):
        Upload.objects.create(
            user=user,
            original_name="x.jpg",
            stored_name=f"u{n}-{i}.jpg",
            kind=kind,
            sha256=f"{n:064x}",
            size=1,
            scan=scan,
            status=Upload.Status.PROCESSED,
        )
    for index in range(photos):
        Photo.objects.create(
            scan=scan, file_name=f"p{n}_{index}.jpg", index=index, width=400, height=300
        )
    photo_origin.assign(scan, *photo_origin.detect_scan(scan))  # as the pipeline does
    return scan


def origin_of(scan):
    return photo_origin.origin(scan.photos.first())


def annotated(scan):
    return photo_origin.with_origin(Photo.objects.filter(scan=scan)).get().origin


# --- origin() / with_origin() -------------------------------------------------------------


@pytest.mark.parametrize(
    ("kinds", "source", "expected"),
    [
        ((), "", "scan"),
        ((Upload.Kind.SCAN,), "", "scan"),
        ((Upload.Kind.SINGLE,), "", "single"),
        ((Upload.Kind.MOBILE_SINGLE,), "", "mobile"),
        ((Upload.Kind.MOBILE_PAGE,), "", "mobile"),
        ((), "mobile", "mobile"),
        ((Upload.Kind.SINGLE, Upload.Kind.SCAN), "", "single"),  # the first upload counts
    ],
)
def test_the_origin_of_a_photo(kinds, source, expected):
    scan = make_scan(kinds, source)
    assert origin_of(scan) == expected
    assert annotated(scan) == expected


def test_a_photo_added_by_hand_takes_its_scans_origin(admin_user):
    scan = make_scan((Upload.Kind.MOBILE_PAGE,))
    added = Photo.objects.create(scan=scan, file_name="added.jpg", index=5, width=10, height=10)
    PhotoAddition.objects.create(scan=scan, crop={}, requested_by=admin_user, photo=added)
    assert photo_origin.origin(added) == "mobile"
    assert photo_origin.with_origin(Photo.objects.filter(pk=added.pk)).get().origin == "mobile"


def test_the_annotation_does_not_multiply_queries(django_assert_max_num_queries):
    for i in range(50):
        make_scan((Upload.Kind.SINGLE,) if i % 2 else (), photos=2)
    with django_assert_max_num_queries(1):
        origins = [p.origin for p in photo_origin.with_origin(Photo.objects.all())]
    assert len(origins) == 100 and set(origins) == {"scan", "single"}


# --- Gallery ------------------------------------------------------------------------------


@pytest.fixture
def mixed():
    maria, pablo = make_user("maria"), make_user("pablo")
    return {
        "scan": make_scan((), photos=3),  # the scanner folder, no uploader
        "mobile": make_scan((Upload.Kind.MOBILE_PAGE,), user=maria, photos=2),
        "single": make_scan((Upload.Kind.SINGLE,), user=pablo, photos=1),
        "maria": maria,
        "pablo": pablo,
    }


def query(text):
    return QueryDict(text)


def ids(queryset):
    return set(queryset.values_list("pk", flat=True))


def test_filtering_by_several_origins(mixed, alice):
    found = ids(gallery.gallery_queryset(query("origin=mobile&origin=single"), alice))
    expected = ids(Photo.objects.filter(scan__in=[mixed["mobile"], mixed["single"]]))
    assert found == expected


def test_the_counters_apply_the_other_filters(mixed, alice):
    Photo.objects.filter(scan=mixed["scan"]).update(status=Photo.Status.CATALOGED)
    Photo.objects.filter(scan=mixed["mobile"]).update(status=Photo.Status.PENDING)
    data = gallery.origin_filter(query("status=cataloged&origin=mobile"), alice)
    counts = {o["key"]: o["count"] for o in data["origins"]}
    assert counts == {"scan": 3, "mobile": 0, "single": 0}
    assert [o["key"] for o in data["origins"] if o["chosen"]] == ["mobile"]
    everything = {o["key"]: o["count"] for o in gallery.origin_filter(query(""), alice)["origins"]}
    assert everything == {"scan": 3, "mobile": 2, "single": 1}


def test_uploader_scanner_is_the_scans_with_no_user(mixed, alice):
    found = ids(gallery.gallery_queryset(query("uploader=scanner"), alice))
    assert found == ids(Photo.objects.filter(scan=mixed["scan"]))
    by_maria = ids(gallery.gallery_queryset(query(f"uploader={mixed['maria'].pk}"), alice))
    assert by_maria == ids(Photo.objects.filter(scan=mixed["mobile"]))


def test_the_uploaders_offered(mixed):
    options = photo_origin.uploader_options()
    assert options[-1] == ("scanner", "Carpeta del escáner")
    assert {value for value, _label in options[:-1]} == {
        str(mixed["maria"].pk),
        str(mixed["pablo"].pk),
    }


def test_navigation_keeps_the_filter(mixed, alice):
    photos = list(Photo.objects.filter(scan=mixed["mobile"]).order_by("-pk"))
    previous, following = gallery.neighbours(photos[0], "origin=mobile", alice)
    assert {previous, following} - {None} == {photos[1].pk}


def test_the_page_shows_the_filter_the_chips_and_the_marks(client, mixed, alice):
    client.force_login(alice)
    html = client.get(reverse("gallery"), {"origin": "mobile"}).content.decode()
    assert 'name="origin" value="mobile" checked' in html
    assert "Escaneadas" in html and "Subidas a mano" in html and "Carpeta del escáner" in html
    assert 'class="chips gallery-active-chips"' in html
    chip = html.split('class="chips gallery-active-chips"', 1)[1].split("</ul>", 1)[0]
    assert "Con el móvil" in chip and 'href="?"' in chip  # removing it leaves no filter
    assert html.count('class="jitem-origin origin-mobile"') == 2
    plain = client.get(reverse("gallery")).content.decode()
    assert "jitem-origin" not in plain  # off by default
    assert "gallery-active-chips" not in plain


def test_the_uploader_chip_removes_only_it(client, mixed, alice):
    client.force_login(alice)
    html = client.get(
        reverse("gallery"), {"origin": "mobile", "uploader": str(mixed["maria"].pk)}
    ).content.decode()
    chip = html.split('class="chips gallery-active-chips"', 1)[1].split("</ul>", 1)[0]
    assert "Subidas por maria" in chip
    assert 'href="?origin=mobile"' in chip
