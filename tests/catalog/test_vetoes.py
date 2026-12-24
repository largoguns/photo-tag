"""Vetoing a person: only for the user who vetoes (docs/spec/vetoes.md)."""

import io
import zipfile

import numpy as np
import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from PIL import Image

from accounts.models import AuditLog
from catalog.models import Face, Person, PersonVeto, Photo, Proposal, Relationship, Scan
from catalog.models import RelationshipKind as K
from catalog.services import kinship, vetoes
from catalog.services.persons import merge_persons
from tests.conftest import make_user

pytestmark = pytest.mark.django_db


def _relate(a, b, kind):
    if kind not in (K.PARENT, K.OWNER) and a.pk > b.pk:
        a, b = b, a
    return Relationship.objects.create(person_from=a, person_to=b, kind=kind)


@pytest.fixture
def family(db):
    """Luis and his ex Marta, parents of Pablo; Marta's mother Rosa."""
    luis, marta, pablo, rosa = (
        Person.objects.create(display_name=name) for name in ("Luis", "Marta", "Pablo", "Rosa")
    )
    _relate(luis, marta, K.EX_PARTNER)
    _relate(luis, pablo, K.PARENT)
    _relate(marta, pablo, K.PARENT)
    _relate(rosa, marta, K.PARENT)
    return luis, marta, pablo, rosa


@pytest.fixture
def textured(data_dirs, family):
    """A stored 800x600 photo full of detail, with Marta's face and Pablo's."""
    from scanner.services import images

    luis, marta, pablo, rosa = family
    rng = np.random.default_rng(1)
    image = rng.integers(0, 255, (600, 800, 3), dtype=np.uint8)
    file_name = "bbbbbbbbbbbb_00.jpg"
    images.save_photo(image, file_name)
    images.make_thumbnails(file_name)
    scan = Scan.objects.create(reviewed=True, sha256="b" * 64, file_name="scan.jpg")
    photo = Photo.objects.create(scan=scan, file_name=file_name, index=0, width=800, height=600)
    Face.objects.create(photo=photo, x=100, y=100, w=80, h=100, score=0.9, person=marta)
    Face.objects.create(photo=photo, x=560, y=300, w=80, h=100, score=0.9, person=pablo)
    return photo


def _pixels(data):
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), np.float32)


def _content(response):
    return b"".join(response.streaming_content) if response.streaming else response.content


# ---------------------------------------------------------------------------
# Vetoing and lifting
# ---------------------------------------------------------------------------


def test_veto_and_lift_are_audited_and_change_the_image_key(alice, family):
    luis, marta, *_ = family
    assert vetoes.image_key(alice) == "" and vetoes.vetoed_ids(alice) == frozenset()
    assert vetoes.veto(alice, marta) is True
    assert vetoes.veto(alice, marta) is False  # already vetoed
    assert vetoes.vetoed_ids(alice) == {marta.pk}
    assert vetoes.image_key(alice) == "-k1"
    assert vetoes.lift(alice, marta) is True and vetoes.lift(alice, marta) is False
    assert vetoes.vetoed_ids(alice) == frozenset() and vetoes.image_key(alice) == "-k2"
    actions = list(AuditLog.objects.order_by("pk").values_list("action", "target_id"))
    assert actions == [("person.veto", str(marta.pk)), ("person.unveto", str(marta.pk))]


def test_nobody_can_veto_themselves(alice, family):
    luis, *_ = family
    luis.user = alice
    luis.save()
    with pytest.raises(ValidationError):
        vetoes.veto(alice, luis)


def test_vetoes_follow_a_merge(alice, bob, admin_user, family):
    luis, marta, pablo, rosa = family
    copy = Person.objects.create(display_name="Marta G.")
    vetoes.veto(alice, copy)
    vetoes.veto(bob, copy)
    vetoes.veto(bob, marta)
    merge_persons(admin_user, copy, marta)
    assert set(PersonVeto.objects.values_list("user__username", "person_id")) == {
        ("alice", marta.pk),
        ("bob", marta.pk),
    }


def test_only_the_user_who_vetoes(alice, bob, family):
    luis, marta, *_ = family
    vetoes.veto(alice, marta)
    assert vetoes.vetoed_ids(bob) == frozenset()
    assert list(vetoes.hide(Person.objects.all(), bob)) == list(Person.objects.all())
    assert marta not in vetoes.hide(Person.objects.all(), alice)


# ---------------------------------------------------------------------------
# Blurred faces
# ---------------------------------------------------------------------------


def test_faces_to_blur_accepted_and_proposed(alice, family, textured):
    luis, marta, pablo, rosa = family
    vetoes.veto(alice, marta)
    assert vetoes.faces_to_blur(alice, textured) == [(100, 100, 80, 100)]
    unknown = Face.objects.create(photo=textured, x=300, y=50, w=60, h=60, score=0.9)
    Proposal.objects.create(
        photo=textured,
        face=unknown,
        kind=Proposal.Kind.FACE_IDENTITY,
        person=marta,
        author=make_user("someone"),
    )
    assert sorted(vetoes.faces_to_blur(alice, textured)) == [(100, 100, 80, 100), (300, 50, 60, 60)]


@pytest.mark.parametrize("size", ["400", "1600", "full"])
def test_the_vetoed_face_is_blurred_and_nothing_else(client, alice, bob, family, textured, size):
    luis, marta, *_ = family
    vetoes.veto(alice, marta)
    url = reverse("photo_image", args=[textured.pk, size])
    client.force_login(bob)
    original = _pixels(_content(client.get(url)))
    client.force_login(alice)
    response = client.get(url)
    assert response["Cache-Control"] == "private, max-age=300"  # no ?v=: short cache
    blurred = _pixels(_content(response))
    assert blurred.shape == original.shape
    scale = original.shape[1] / 800
    face = (slice(int(120 * scale), int(180 * scale)), slice(int(115 * scale), int(165 * scale)))
    pablo = (slice(int(320 * scale), int(380 * scale)), slice(int(575 * scale), int(625 * scale)))
    assert np.abs(blurred[face] - original[face]).mean() > 10  # noise became a smooth patch
    assert blurred[face].std() < original[face].std() / 3
    assert np.abs(blurred[pablo] - original[pablo]).mean() < 8  # only JPEG differences


def test_face_crops_downloads_and_zip_are_blurred(client, alice, bob, family, textured):
    luis, marta, pablo, rosa = family
    vetoes.veto(alice, marta)
    marta_face = textured.faces.get(person=marta)
    client.force_login(bob)
    crop = _pixels(_content(client.get(reverse("face_image", args=[marta_face.pk]))))
    single = _content(client.get(reverse("download_photos") + f"?ids={textured.pk}"))
    client.force_login(alice)
    assert (
        np.abs(
            _pixels(_content(client.get(reverse("face_image", args=[marta_face.pk])))) - crop
        ).mean()
        > 30
    )
    blurred = _content(client.get(reverse("download_photos") + f"?ids={textured.pk}"))
    assert blurred != single and _pixels(blurred).shape == (600, 800, 3)

    other = Photo.objects.create(
        scan=textured.scan, file_name=textured.file_name, index=1, width=800, height=600
    )
    archive = zipfile.ZipFile(
        io.BytesIO(
            _content(client.get(reverse("download_photos") + f"?ids={textured.pk},{other.pk}"))
        )
    )
    files = [archive.read(name) for name in archive.namelist()]
    assert files[0] == blurred or np.abs(_pixels(files[0]) - _pixels(blurred)).mean() < 1
    assert files[1] == single  # no vetoed face: the file as it is


def test_image_urls_carry_the_veto_key(client, alice, family, textured):
    luis, marta, *_ = family
    client.force_login(alice)
    url = reverse("photo_image_kind", args=[textured.pk, 1600, "original"])
    assert (
        f'{url}?v={textured.image_version}"'
        in client.get(reverse("photo_detail", args=[textured.pk])).content.decode()
    )
    vetoes.veto(alice, marta)
    html = client.get(reverse("photo_detail", args=[textured.pk])).content.decode()
    assert f"{url}?v={textured.image_version}-k1" in html


# ---------------------------------------------------------------------------
# Hidden everywhere for the user who vetoes
# ---------------------------------------------------------------------------


def test_photo_page_without_the_vetoed_face(client, alice, bob, family, textured):
    luis, marta, *_ = family
    vetoes.veto(alice, marta)
    client.force_login(alice)
    html = client.get(reverse("photo_detail", args=[textured.pk])).content.decode()
    assert "Marta" not in html and "Pablo" in html
    client.force_login(bob)
    assert "Marta" in client.get(reverse("photo_detail", args=[textured.pk])).content.decode()


def test_the_tree_without_the_vetoed_person(client, alice, bob, family):
    luis, marta, pablo, rosa = family
    vetoes.veto(alice, marta)
    client.force_login(alice)
    response = client.get(reverse("tree") + f"?person={luis.pk}")
    assert "Marta" not in response.content.decode()
    drawn = {item["person"] for item in response.context["nodes"]}
    assert drawn == {luis, pablo}  # Rosa was only linked through Marta; Pablo hangs from Luis
    focus = client.get(reverse("tree") + f"?person={marta.pk}").context["focus"]
    assert focus != marta
    client.force_login(bob)
    assert "Marta" in client.get(reverse("tree") + f"?person={luis.pk}").content.decode()


def test_graph_leaves_out_hidden_people_and_their_deductions(family):
    luis, marta, pablo, rosa = family
    graph = kinship.Graph.load(hidden={marta.pk})
    assert graph.parents[pablo.pk] == {luis.pk}
    assert rosa.pk not in graph.deduced(pablo.pk)  # no grandmother through Marta
    assert rosa.pk in kinship.Graph.load().deduced(pablo.pk)
    relations = kinship.relations_for(pablo, hidden={marta.pk})
    assert {r.person.pk for r in relations} == {luis.pk}


def test_lists_page_autocomplete_and_gallery(client, alice, family, textured):
    luis, marta, *_ = family
    vetoes.veto(alice, marta)
    client.force_login(alice)
    assert "Marta" not in client.get(reverse("persons")).content.decode()
    assert "Marta" not in client.get(reverse("persons") + "?q=marta").content.decode()
    assert client.get(reverse("person_detail", args=[marta.pk])).status_code == 404
    page = client.get(reverse("person_detail", args=[luis.pk])).content.decode()
    assert "Marta" not in page  # neither in relations nor in the autocomplete
    gallery = client.get(reverse("gallery") + f"?person={marta.pk}")
    assert gallery.context["chosen_people"] == []
    assert marta not in gallery.context["persons"]


def test_veto_and_lift_from_the_pages(client, alice, family):
    luis, marta, *_ = family
    client.force_login(alice)
    page = client.get(reverse("person_detail", args=[marta.pk])).content.decode()
    assert reverse("person_veto", args=[marta.pk]) in page
    response = client.post(reverse("person_veto", args=[marta.pk]))
    assert response.url == reverse("persons")
    profile = client.get(reverse("profile")).content.decode()
    assert "Marta" in profile and reverse("person_unveto", args=[marta.pk]) in profile
    response = client.post(reverse("person_unveto", args=[marta.pk]))
    assert response.url == reverse("profile") + "#setting-vetoes"
    assert client.get(reverse("person_detail", args=[marta.pk])).status_code == 200


def test_pending_proposals_and_questions_about_the_vetoed_person(
    client, alice, bob, family, textured
):
    from catalog.models import Question
    from catalog.services import questions, voting

    luis, marta, *_ = family
    unknown = Face.objects.create(photo=textured, x=300, y=50, w=60, h=60, score=0.9)
    Proposal.objects.create(
        photo=textured, face=unknown, kind=Proposal.Kind.FACE_IDENTITY, person=marta, author=bob
    )
    marta_face = textured.faces.get(person=marta)
    Question.objects.create(photo=textured, face=marta_face, author=bob, text="¿Dónde es?")
    Question.objects.create(photo=textured, author=bob, text="¿Qué año?")
    assert voting.pending_for_user(alice).count() == 1
    assert questions.pending_count(alice) == 2
    vetoes.veto(alice, marta)
    assert voting.pending_for_user(alice).count() == 0
    assert questions.pending_count(alice) == 1
    assert [q.text for q in questions.for_photo(textured, alice)] == ["¿Qué año?"]
    assert voting.pending_for_user(make_user("carol2")).count() == 1
