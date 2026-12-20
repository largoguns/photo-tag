"""«¿De cuándo es esta foto?»: the faces' look, the estimate, its evaluation and the sheet
(photo-date-estimate.md)."""

import datetime
import re
from io import StringIO

import numpy as np
import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import translation

from catalog.models import CatalogSettings, Face, FaceAge, Person, Photo, Proposal, Scan
from catalog.services import date_estimate, face_look, vetoes
from catalog.services.date_estimate import Reference

pytestmark = pytest.mark.django_db
DIM = 384


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    """No DINOv2 in the tests: looks are written by hand (face_look has its own tests)."""
    monkeypatch.setattr(face_look, "available", lambda: False)


def axis(i):
    vector = np.zeros(DIM, dtype=np.float32)
    vector[i] = 1
    return vector


def look(similarity, other):
    """A look with this cosine to axis(0), the rest along axis(other)."""
    vector = similarity * axis(0) + np.sqrt(max(0.0, 1 - similarity**2)) * axis(other)
    return face_look.to_bytes(vector)


def make_photo(name, year=None, precision=Photo.DatePrecision.YEAR, scan=None, index=0):
    scan = scan or Scan.objects.create(
        reviewed=True, sha256=name.ljust(64, "0"), file_name=f"{name}.jpg"
    )
    photo = Photo.objects.create(
        scan=scan, file_name=f"{name}.jpg", index=index, width=800, height=600
    )
    if year:
        Photo.objects.filter(pk=photo.pk).update(
            date_value=datetime.date(year, 1, 1), date_precision=precision
        )
        photo.refresh_from_db()
    return photo


def make_face(photo, person, similarity=None, other=1, x=100):
    data = look(similarity, other) if similarity is not None else None
    return Face.objects.create(
        photo=photo, person=person, x=x, y=100, w=80, h=100, score=0.95, look_embedding=data
    )


def person(name, born=None, died=None):
    found = Person.objects.create(display_name=name)
    if born:
        found.birth_date, found.birth_precision = datetime.date(born, 1, 1), "year"
    if died:
        found.death_date, found.death_precision = datetime.date(died, 1, 1), "year"
    found.save()
    return found


def with_refs(who, refs, x=100):
    """The photo to date (who's face with the look axis(0)) and their dated photos:
    refs = [(year, similarity)]."""
    for i, (year, similarity) in enumerate(refs):
        make_face(make_photo(f"{who.display_name}{i}", year), who, similarity, other=i + 1)


@pytest.fixture
def mama():
    return person("Mamá", born=1952)


@pytest.fixture
def target(mama):
    photo = make_photo("target")
    make_face(photo, mama, 1.0)
    with_refs(mama, [(1978, 0.9), (1978, 0.85), (1979, 0.8), (1990, 0.35), (1960, 0.32)])
    return photo


# --- 2. The face's look ------------------------------------------------------------------


def test_the_crop_keeps_a_margin_around_the_face():
    image = np.zeros((600, 800, 3), np.uint8)

    found = face_look.crop(image, (100, 100, 100, 100))

    assert found.shape[:2] == (220, 220)  # 60 % on each side
    assert face_look.crop(image, (0, 0, 100, 100)).shape[:2] == (160, 160)  # clamped


def test_the_look_is_384_floats_normalised(monkeypatch):
    monkeypatch.setattr(face_look, "_run", lambda crops: np.ones((len(crops), 257, DIM)) * 3)

    vectors = face_look.embed([np.zeros((50, 50, 3), np.uint8)] * 2)

    assert len(vectors) == 2
    assert vectors[0].shape == (DIM,)
    assert np.isclose(np.linalg.norm(vectors[0]), 1.0)


def test_unusable_faces_get_no_look(monkeypatch, photo):
    monkeypatch.setattr(face_look, "_run", lambda crops: np.ones((len(crops), 257, DIM)))
    good, tiny = photo.faces.order_by("x")
    Face.objects.filter(pk=tiny.pk).update(w=20, h=20)

    done = face_look.compute(list(Face.objects.filter(photo=photo).select_related("photo")))

    good.refresh_from_db()
    tiny.refresh_from_db()
    assert done == 1
    assert len(face_look.from_bytes(good.look_embedding)) == DIM
    assert tiny.look_embedding is None and tiny.look_version.startswith(face_look.SKIP)
    assert tiny not in face_look.candidates()


# --- 3. The estimate ---------------------------------------------------------------------


def test_the_look_estimate_is_the_weighted_median_of_the_top_k():
    refs = [
        Reference(1, 1, year, False, (0, 0, 50, 50), sim)
        for year, sim in [(1978, 0.9), (1978, 0.85), (1979, 0.8), (1990, 0.35), (1960, 0.32)]
    ]

    year, low, high, confidence = date_estimate.look_estimate(refs, 5)

    assert (year, low, high) == (1978, 1977, 1979)
    assert 0 < confidence <= 1
    assert date_estimate.look_estimate(refs[3:], 5)[3] < confidence  # fewer, less alike


def test_the_estimate_from_one_person(target, alice):
    found = date_estimate.estimate(target, alice)

    row = found.people[0]
    assert row.label == "≈ 1977–79"
    assert [ref.year for ref in row.top] == [1978, 1978, 1979]
    assert len(row.references) == 5
    assert found.year == 1978
    assert found.low <= 1978 <= found.high
    assert found.summary == "Por el parecido de Mamá"


def test_the_apparent_age_and_the_birth_are_intersected(target, mama):
    face = target.faces.get()
    FaceAge.objects.create(face=face, low=25, high=32, confidence=0.8, model_version="t")

    row = date_estimate.combine(date_estimate.gather(target, None)).people[0]

    assert row.sources == ("look", "age")
    assert (row.low, row.high) == (1977, 1979)

    FaceAge.objects.filter(face=face).update(low=60, high=75)
    row = date_estimate.combine(date_estimate.gather(target, None)).people[0]
    assert row.disparate and row.sources == ("look",)


def test_the_hard_limits_clip_the_range(target):
    sonia = person("Sonia", born=1980)
    make_face(target, sonia, x=400)

    found = date_estimate.combine(date_estimate.gather(target, None))

    assert found.year >= 1980 and found.low >= 1980
    assert "Sonia nació en 1980" in [clue.text for clue in found.clues]

    Person.objects.filter(pk=sonia.pk).update(
        birth_date=datetime.date(1940, 1, 1),
        death_date=datetime.date(1975, 1, 1),
        death_precision="year",
    )
    found = date_estimate.combine(date_estimate.gather(target, None))
    assert found.high <= 1975
    assert "Sonia falleció en 1975" in [clue.text for clue in found.clues]


def same_moment(*photos):
    """The same scene fingerprint: photos next to each other look like the same moment."""
    scene = np.ones(16, dtype=np.float32) / 4
    Photo.objects.filter(pk__in=[p.pk for p in photos]).update(
        scene_embedding=scene.astype(np.float16).tobytes()
    )


def test_a_photo_of_the_same_moment_next_to_it_weighs_in():
    scan = Scan.objects.create(reviewed=True, sha256="s" * 64, file_name="s.jpg")
    photo = make_photo("a", scan=scan, index=0)
    neighbour = make_photo("b", 1981, scan=scan, index=2)
    make_photo("c", 1960, scan=scan, index=6)  # too far
    same_moment(photo, neighbour)

    found = date_estimate.combine(date_estimate.gather(photo, None))

    assert found.year == 1981
    assert found.clues[0].label == "Mismo escaneo"
    assert "1981" in found.clues[0].text and "comparte carrete" in found.clues[0].text
    assert found.summary == "Por la foto de al lado en el escaneo"


def test_a_neighbour_of_another_moment_is_only_a_clue():
    scan = Scan.objects.create(reviewed=True, sha256="s" * 64, file_name="s.jpg")
    photo = make_photo("a", scan=scan, index=0)
    make_photo("b", 1981, scan=scan, index=1)

    found = date_estimate.combine(date_estimate.gather(photo, None))

    assert not found.found
    assert found.clues[0].text == "La foto de al lado en el escaneo es de 1981"


def test_a_narrow_source_with_little_weight_does_not_win():
    inputs = date_estimate.Inputs(
        photo=None,
        people=[],
        limits=(None, None),
        limit_clues=[],
        scan={"year": 1990, "low": 1990, "high": 1990, "strong": True, "photo_id": 1},
        prints={"low": 1975, "high": 1981, "peak": 1978, "spread": 6},
    )

    found = date_estimate.combine(inputs, date_estimate.params(scan=0.25, print=2.0))

    assert 1976 <= found.year <= 1980


def _prints(count, start=0):
    features = {"colorfulness": 10, "a": 1, "b": 2, "lightness": 50, "contrast": 20}
    for i in range(start, start + count):
        dated = make_photo(f"print{i}", 1976 + i % 5)
        Photo.objects.filter(pk=dated.pk).update(print_features=features)
    return features


def test_print_clues_need_ten_dated_prints():
    photo = make_photo("mine")
    Photo.objects.filter(pk=photo.pk).update(print_features=_prints(9))

    assert date_estimate.gather(photo, None).prints is None

    _prints(1, start=9)
    found = date_estimate.combine(date_estimate.gather(photo, None))
    assert [clue.kind for clue in found.clues] == ["print"]
    assert "Borde y tono como las copias de" in found.clues[0].text


@pytest.mark.parametrize(
    ("width", "agreement", "level"),
    [(2, 1.0, "alta"), (4, 1.0, "media"), (8, 1.0, "baja"), (1, 0.3, "media")],
)
def test_confidence_levels(width, agreement, level):
    assert date_estimate._level(width, agreement) == level
    assert date_estimate._level(1, 1.0, sources=1) == "media"  # nothing to agree with


def test_no_estimate_when_nothing_is_known(mama, alice):
    lonely = make_photo("lonely")
    assert date_estimate.estimate(lonely, alice) is None

    make_face(lonely, mama, 1.0)
    date_estimate.bump()  # as an accepted identity does
    found = date_estimate.estimate(lonely, alice)
    assert not found.found and found.people[0].person == mama


def test_vetoed_people_and_their_photos_are_not_used(target, mama, alice):
    tio = person("Tío")
    make_face(target, tio, 1.0, x=400)
    with_refs(tio, [(1950, 0.9), (1951, 0.9)])
    best = Photo.objects.get(file_name="Mamá0.jpg")
    make_face(best, tio, x=400)  # Mamá's most alike photo also shows the vetoed one
    vetoes.veto(alice, tio)
    alice.refresh_from_db()

    found = date_estimate.estimate(target, alice)

    assert [row.person for row in found.people] == [mama]
    assert best.pk not in {ref.photo_id for ref in found.people[0].references}


def test_an_accepted_change_refreshes_the_cache(target, mama, alice):
    assert date_estimate.estimate(target, alice).year == 1978
    Photo.objects.filter(file_name__startswith="Mamá").update(date_value=datetime.date(1990, 1, 1))
    assert date_estimate.estimate(target, alice).year == 1978  # cached

    date_estimate.bump()

    assert date_estimate.estimate(target, alice).year == 1990


# --- 4. The evaluation -------------------------------------------------------------------


def test_the_evaluation_prints_overall_per_source_and_per_confidence(target, mama):
    # A dated photo of Mamá to leave out: her other dated photos are the references.
    out = StringIO()

    call_command("date_estimate_eval", "--write", stdout=out)

    text = out.getvalue()
    assert "Per source" in text and "Per confidence" in text
    for name in ("look", "age", "scan", "print", "all", "alta", "media", "baja"):
        assert re.search(rf"^{name}\s", text, re.M), name
    assert "Gate:" in text


def test_the_grid_shows_its_progress_and_the_best_settings(target, monkeypatch):
    from catalog.management.commands import date_estimate_eval

    monkeypatch.setitem(date_estimate_eval.GRID, "scan", (0.0, 1.0))
    monkeypatch.setitem(date_estimate_eval.GRID, "print", (1.0, 2.0))
    out = StringIO()

    call_command("date_estimate_eval", "--grid", stdout=out)

    text = out.getvalue()
    assert "12 settings" in text  # 3 TOP_K × 2 × 2: no age nor first-seen data to try
    assert "not tried, no data: age, first_seen" in text
    assert "100%" in text and "best so far" in text
    assert "Best: DATE_EST_TOP_K=" in text


# --- 5. The sheet ------------------------------------------------------------------------


def sheet(client, photo):
    return client.get(reverse("photo_date_estimate", args=[photo.pk])).content.decode()


def test_the_sheet_lists_people_timelines_and_the_pager_by_similarity(client, target, alice):
    sonia = person("Sonia", born=1976)
    make_face(target, sonia, 1.0, x=400)
    with_refs(sonia, [(1978, 0.95), (1979, 0.5)])
    client.force_login(alice)

    content = sheet(client, target)

    assert "¿De cuándo es esta foto?" not in content  # the title is the sheet's
    assert content.count('class="date-row ') == 2
    assert "nació en 1952 · 5 fechadas" in content
    assert "nació en 1976 · 2 fechadas" in content
    assert content.count("data-date-item=") == 5
    rows = re.findall(r'data-date-item="(\d+)" data-row="(\d+)"', content)
    assert rows[0] == ("0", "1")  # Sonia's 0.95 first
    assert 'aria-label="Ver al lado: Sonia en 1978"' in content
    assert "date-point is-top is-shown" in content
    assert "Estimación" in content and "Hacia 1978" in content


def test_both_sides_box_the_face_in_the_persons_colour(client, target, alice):
    client.force_login(alice)

    content = sheet(client, target)

    assert content.count("date-box date-c0") == 1  # left
    assert content.count("date-box is-current date-c0") == 3  # right, one per item
    assert re.search(r"Mamá tenía (unos )?26 años", content)


def test_the_propose_buttons_and_the_gate(client, target, alice):
    same_moment(target, make_photo("next", 1978, scan=target.scan, index=1))  # agrees
    client.force_login(alice)

    content = sheet(client, target)

    decade = re.search(r'class="button( primary)?" data-date-propose="decade"', content)
    year = re.search(r'class="button( primary)?" data-date-propose="year"', content)
    assert decade.group(1) and not year.group(1)  # not measured: the decade is primary
    assert "Proponer década de 1970" in content and "Proponer 1978" in content

    settings = CatalogSettings.load()
    settings.date_estimate_high_hits = 0.8
    settings.save()
    assert date_estimate.estimate(target, alice).confidence == date_estimate.HIGH
    content = sheet(client, target)
    assert 'class="button primary" data-date-propose="year"' in content

    response = client.post(
        reverse("propose_date", args=[target.pk]),
        {"precision": "year", "year": "1978", "panel": "date", "suggested": "1"},
    )
    assert response.status_code in (200, 302)
    proposal = Proposal.objects.get(photo=target, kind=Proposal.Kind.DATE)
    assert proposal.value["precision"] == "year" and proposal.value["year"] == 1978


def test_the_year_is_primary_only_at_alta_with_the_eval_passed(target, alice):
    found = date_estimate.estimate(target, alice)
    found.confidence = date_estimate.HIGH
    assert not date_estimate.year_is_primary(found)

    settings = CatalogSettings.load()
    settings.date_estimate_high_hits = 0.65
    settings.save()
    assert not date_estimate.year_is_primary(found)

    settings.date_estimate_high_hits = 0.75
    settings.save()
    assert date_estimate.year_is_primary(found)
    found.confidence = date_estimate.MEDIUM
    assert not date_estimate.year_is_primary(found)


def test_a_photo_with_that_date_says_so(client, target, alice):
    Photo.objects.filter(pk=target.pk).update(
        date_value=datetime.date(1978, 1, 1), date_precision=Photo.DatePrecision.YEAR
    )
    client.force_login(alice)

    content = sheet(client, target)

    assert "Ya tiene esta fecha" in content
    assert 'data-date-propose="year"' not in content
    assert "aceptada 1978" in content


def test_the_date_panel_button_only_when_there_is_something_to_compare(
    client, target, mama, alice, monkeypatch
):
    from catalog.services import gallery

    # The gallery strip's query is beside the point here (and too deep for an old SQLite).
    monkeypatch.setattr(gallery, "strip", lambda *args, **kwargs: gallery.Strip([], [], None, 0))
    client.force_login(alice)
    url = reverse("photo_detail", args=[target.pk])

    content = client.get(url, {"edit": "1"}).content.decode()
    assert reverse("photo_date_estimate", args=[target.pk]) in content
    assert "¿De cuándo es? Comparar por las personas" in content

    lonely = make_photo("lonely")
    make_face(lonely, person("Nadie"), 1.0)
    content = client.get(reverse("photo_detail", args=[lonely.pk]), {"edit": "1"}).content.decode()
    assert reverse("photo_date_estimate", args=[lonely.pk]) not in content
