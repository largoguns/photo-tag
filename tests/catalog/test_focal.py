"""Focal point of a photo cropped to fit a box (catalog/services/focal.py)."""

import pytest

from catalog.models import Face, Person, Photo, Proposal, Scan
from catalog.services import focal, vetoes
from catalog.templatetags.catalog_tags import focal as focal_filter

pytestmark = pytest.mark.django_db


@pytest.fixture
def portrait(db):
    scan = Scan.objects.create(reviewed=True, sha256="f" * 64, file_name="f.jpg")
    return Photo.objects.create(scan=scan, file_name="f0.jpg", index=0, width=600, height=900)


def _face(photo, x, y, w, h, **extra):
    return Face.objects.create(photo=photo, x=x, y=y, w=w, h=h, **extra)


def _inside(point):
    return all(focal.LOW <= value <= focal.HIGH for value in point)


def test_one_face_at_the_top(portrait, alice):
    _face(portrait, 250, 60, 100, 120)
    fx, fy = focal.focal_point(portrait, alice)
    assert fy < 0.3
    assert fx == pytest.approx(0.5)


def test_no_faces(portrait, alice):
    assert focal.focal_point(portrait, alice) == focal.DEFAULT == (0.5, 0.4)


def test_false_positives_and_ignored_faces_do_not_count(portrait, alice):
    _face(portrait, 250, 700, 100, 120, status=Face.Status.REMOVED)
    _face(portrait, 250, 700, 100, 120, ignored=True)
    assert focal.focal_point(portrait, alice) == focal.DEFAULT


def test_faces_spread_over_most_of_the_photo_use_the_largest(portrait, alice):
    _face(portrait, 10, 10, 40, 40)
    _face(portrait, 400, 600, 150, 150)  # the largest, low on the right
    fx, fy = focal.focal_point(portrait, alice)
    assert fx == pytest.approx(475 / 600)
    assert fy == pytest.approx((675 - 37.5) / 900)


def test_identified_faces_count_first(portrait, alice):
    sonia = Person.objects.create(display_name="Sonia")
    _face(portrait, 250, 100, 100, 100, person=sonia)
    _face(portrait, 250, 700, 100, 100)  # a stranger, low
    _fx, fy = focal.focal_point(portrait, alice)
    assert fy < 0.2


def test_a_vetoed_face_is_not_used(portrait, alice):
    sonia = Person.objects.create(display_name="Sonia")
    carmen = Person.objects.create(display_name="Carmen")
    _face(portrait, 250, 50, 100, 100, person=sonia)
    _face(portrait, 250, 700, 150, 150, person=carmen)  # the largest, low
    assert focal.focal_point(portrait, alice)[1] > 0.6
    vetoes.veto(alice, carmen)
    alice.refresh_from_db()
    assert focal.focal_point(portrait, alice)[1] < 0.2  # Sonia, at the top


def test_a_face_proposed_as_a_vetoed_person_is_not_used(portrait, alice, bob):
    carmen = Person.objects.create(display_name="Carmen")
    _face(portrait, 250, 50, 100, 100)
    proposed = _face(portrait, 250, 700, 150, 150)
    Proposal.objects.create(
        kind=Proposal.Kind.FACE_IDENTITY, face=proposed, person=carmen, author=bob
    )
    assert focal.focal_point(portrait, alice)[1] > 0.6
    vetoes.veto(alice, carmen)
    alice.refresh_from_db()
    assert focal.focal_point(portrait, alice)[1] < 0.2


def test_always_inside_the_bounds(portrait, alice):
    _face(portrait, 0, 0, 20, 20)
    assert focal.focal_point(portrait, alice) == (focal.LOW, focal.LOW)
    corner = Photo.objects.create(
        scan=portrait.scan, file_name="f1.jpg", index=1, width=600, height=900
    )
    _face(corner, 580, 880, 20, 20)
    assert _inside(focal.focal_point(corner, alice))
    assert focal.focal_point(corner, alice)[0] == focal.HIGH


def test_css_and_filter(portrait, alice):
    _face(portrait, 250, 60, 100, 120)
    assert focal.css((0.42, 0.18)) == "42% 18%"
    assert focal_filter(portrait, alice) == focal.css(focal.focal_point(portrait, alice))
    focal.annotate([portrait], alice)
    assert focal_filter(portrait, alice) == portrait.focal


def test_many_photos_in_few_queries(portrait, alice, django_assert_max_num_queries):
    others = [
        Photo.objects.create(
            scan=portrait.scan, file_name=f"g{i}.jpg", index=i + 2, width=800, height=600
        )
        for i in range(5)
    ]
    for photo in others:
        _face(photo, 10, 10, 50, 50)
    with django_assert_max_num_queries(2):
        points = focal.focal_points([portrait, *others], alice)
    assert len(points) == 6
