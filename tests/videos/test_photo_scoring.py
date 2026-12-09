import pytest
from django.test import override_settings

from catalog.models import Person, Scan
from tests.videos.conftest import make_photo
from videos.services import photos

pytestmark = pytest.mark.django_db


def _annotated(*rows):
    for photo, faces in rows:
        photo.identified_faces = faces
    return [photo for photo, _ in rows]


def test_score_weights_and_normalisation():
    sharp = make_photo(sharpness=100, size=(800, 600))
    faces = make_photo(sharpness=50, size=(800, 600))
    big = make_photo(sharpness=50, size=(1600, 1200))
    rows = _annotated((sharp, 0), (faces, 2), (big, 1))
    scores = photos.score(rows)
    assert scores[sharp.pk] == pytest.approx(0.4 + 0 + 0.2 * 0.25)
    assert scores[faces.pk] == pytest.approx(0.4 * 0.5 + 0.4 + 0.2 * 0.25)
    assert scores[big.pk] == pytest.approx(0.4 * 0.5 + 0.4 * 0.5 + 0.2)


def test_unanalysed_photos_score_without_sharpness():
    row = make_photo(sharpness=None)
    assert photos.score(_annotated((row, 0)))[row.pk] == pytest.approx(0.2)


@override_settings(VIDEO_DUPLICATE_HAMMING=6)
def test_near_identical_photos_keep_only_the_best():
    worse = make_photo(phash="ffffffffffffffff", sharpness=10)
    better = make_photo(phash="fffffffffffffff0", sharpness=90)  # 4 bits away
    other = make_photo(phash="0000000000000000")
    unhashed_a, unhashed_b = make_photo(), make_photo()
    rows = _annotated((worse, 0), (better, 0), (other, 0), (unhashed_a, 0), (unhashed_b, 0))
    kept, dropped = photos.without_duplicates(rows, photos.score(rows))
    assert kept == [better, other, unhashed_a, unhashed_b]  # original order kept
    assert dropped == [worse]


def test_best_in_order_keeps_the_order():
    rows = [make_photo(sharpness=s) for s in (10, 90, 50, 70)]
    scores = photos.score(_annotated(*[(r, 0) for r in rows]))
    assert photos.best_in_order(rows, scores, 2) == [rows[1], rows[3]]


def test_pick_varied_avoids_consecutive_photos_of_the_same_scan():
    scan = Scan.objects.create(reviewed=True, sha256="b" * 64, file_name="album.jpg")
    same_a = make_photo(scan=scan, index=0, sharpness=100)
    same_b = make_photo(scan=scan, index=1, sharpness=90)
    other = make_photo(sharpness=10)
    rows = [same_a, same_b, other]
    scores = photos.score(_annotated(*[(r, 0) for r in rows]))
    assert photos.pick_varied(rows, scores, 2) == [same_a, other]
    # Without alternatives, the same scan is accepted.
    assert photos.pick_varied([same_a, same_b], scores, 2) == [same_a, same_b]


def test_photo_items_carry_the_accepted_date():
    person = Person.objects.create(display_name="Ana")
    exact = make_photo(year=1987, precision="exact", faces=[(1, 1, 50, 50, person)])
    decade = make_photo(year=1970, precision="decade")
    undated = make_photo()
    assert (photos.photo_item(exact).year, photos.photo_item(exact).decade) == (1987, None)
    assert (photos.photo_item(decade).year, photos.photo_item(decade).decade) == (1975, 1970)
    assert photos.photo_item(undated).year is None
