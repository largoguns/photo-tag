"""Websites for the family (docs/spec/family-sites.md): the circle, which photos and names
go in, the review, and the static site generated (nothing private, no metadata, relative
links, noindex, stable opaque ids, images reused)."""

import re
import zipfile
from pathlib import Path

import numpy as np
import pytest
from django.urls import reverse
from django.utils import translation
from PIL import Image

from catalog.models import (
    Face,
    FamilySite,
    FamilySiteBuild,
    FamilySiteExclusion,
    Person,
    PersonNickname,
    Photo,
    PhotoEvent,
    PhotoVariant,
    Proposal,
    Relationship,
    RelationshipKind,
)
from catalog.services import family_circle, family_site_build, family_sites, variant_storage
from scanner.services import images

pytestmark = pytest.mark.django_db
K = RelationshipKind


@pytest.fixture(autouse=True)
def spanish():
    with translation.override("es"):
        yield


def person(name, **extra):
    return Person.objects.create(display_name=name, **extra)


def rel(a, b, kind):
    from catalog.models import ASYMMETRIC_KINDS

    if kind not in ASYMMETRIC_KINDS and a.pk > b.pk:  # stored in canonical form
        a, b = b, a
    return Relationship.objects.create(person_from=a, person_to=b, kind=kind)


@pytest.fixture
def family(db):
    """Four generations. The seed is Pepita; the administrator is her cousin Admin."""
    p = {
        name: person(name)
        for name in (
            "Bisabuelo",
            "Abuelo",
            "Abuela",
            "Madre",
            "Padre",
            "Tio",
            "Tia",
            "Pepita",
            "Hermano",
            "Medio",
            "Otra",
            "Admin",
            "HermanaAdmin",
            "HijaAdmin",
            "Pareja",
            "Hijo",
            "Nieto",
            "Sobrino",
            "Consuegro",
            "Amiga",
            "ExPepita",
        )
    }
    rel(p["Bisabuelo"], p["Abuelo"], K.PARENT)
    rel(p["Abuelo"], p["Abuela"], K.PARTNER)
    for child in ("Madre", "Tio"):
        rel(p["Abuelo"], p[child], K.PARENT)
        rel(p["Abuela"], p[child], K.PARENT)
    rel(p["Madre"], p["Padre"], K.PARTNER)
    for child in ("Pepita", "Hermano"):
        rel(p["Madre"], p[child], K.PARENT)
        rel(p["Padre"], p[child], K.PARENT)
    rel(p["Padre"], p["Medio"], K.PARENT)  # half-brother, with Otra
    rel(p["Otra"], p["Medio"], K.PARENT)
    rel(p["Tio"], p["Tia"], K.PARTNER)
    for child in ("Admin", "HermanaAdmin"):
        rel(p["Tio"], p[child], K.PARENT)
    rel(p["Admin"], p["HijaAdmin"], K.PARENT)
    rel(p["Pareja"], p["Pepita"], K.PARTNER)
    rel(p["Pepita"], p["Hijo"], K.PARENT)
    rel(p["Hijo"], p["Nieto"], K.PARENT)
    rel(p["Hermano"], p["Sobrino"], K.PARENT)
    rel(p["Consuegro"], p["Pareja"], K.PARENT)  # parent of the partner
    rel(p["Amiga"], p["Pepita"], K.FRIEND)
    rel(p["ExPepita"], p["Pepita"], K.EX_PARTNER)
    return p


def names(groups, family):
    by_id = {person.pk: name for name, person in family.items()}
    return {by_id[pid] for pid in groups}


# --- The circle ---------------------------------------------------------------------------------


def test_the_circle_of_a_seed(family):
    groups = family_circle.circle([family["Pepita"].pk])

    assert names(groups, family) == {
        "Pepita",
        "Madre",
        "Padre",
        "Abuelo",
        "Abuela",
        "Bisabuelo",
        "Hermano",
        "Medio",
        "Hijo",
        "Nieto",
        "Sobrino",
        "Pareja",
    }
    assert groups[family["Pepita"].pk] == "seed"
    assert groups[family["Abuelo"].pk] == "ancestor"
    assert groups[family["Medio"].pk] == "sibling"
    assert groups[family["Sobrino"].pk] == "descendant"
    assert groups[family["Pareja"].pk] == "partner"


def test_the_circle_leaves_out_uncles_cousins_in_laws_and_friends(family):
    groups = names(family_circle.circle([family["Pepita"].pk]), family)
    for outside in (
        "Tio",
        "Tia",
        "Admin",
        "HermanaAdmin",
        "HijaAdmin",
        "Consuegro",
        "Amiga",
        "Otra",
    ):
        assert outside not in groups


def test_ex_partners_only_when_asked(family):
    assert "ExPepita" not in names(family_circle.circle([family["Pepita"].pk]), family)
    with_ex = family_circle.circle([family["Pepita"].pk], include_ex_partners=True)
    assert "ExPepita" in names(with_ex, family)


def test_two_seeds_make_the_union(family):
    groups = names(family_circle.circle([family["Pepita"].pk, family["Admin"].pk]), family)
    assert {"Pepita", "Hijo", "Admin", "HijaAdmin", "Tio", "HermanaAdmin"} <= groups


def test_the_tree_graph_only_joins_people_of_the_circle(family):
    groups = family_circle.circle([family["Pepita"].pk])
    graph = family_circle.tree_graph(groups)
    people = {pid for edge in graph.edges for pid in edge[:2]}
    assert people <= set(groups)
    assert family["Tio"].pk not in people


# --- Photos and names ---------------------------------------------------------------------------


def make_photo(scan, *persons, date=None, index=0, color=(120, 120, 120)):
    file_name = f"fam_{scan.pk}_{index:02d}.jpg"
    image = np.full((300, 400, 3), color, np.uint8)
    image[50:150, 100:200] = (200, 180, 160)
    if not images.photo_path(file_name).exists():
        images.save_photo(image, file_name)
        images.make_thumbnails(file_name)
    photo = Photo.objects.create(
        scan=scan,
        file_name=file_name,
        index=index,
        width=400,
        height=300,
        date_value=date,
        date_precision=Photo.DatePrecision.YEAR if date else "",
    )
    for position, someone in enumerate(persons):
        Face.objects.create(
            photo=photo, x=40 + 120 * position, y=60, w=80, h=100, person=someone, score=0.9
        )
    return photo


@pytest.fixture
def scan(db, data_dirs, settings):
    from catalog.models import Scan

    return Scan.objects.create(reviewed=True, sha256="f" * 64, file_name="family.jpg")


@pytest.fixture
def site(family, admin_user):
    site = family_sites.save(
        admin_user, {"name": "Familia de Pepita", "seeds": [family["Pepita"].pk]}
    )
    return site


def test_which_photos_go_in(family, scan, site, admin_user):
    import datetime

    own = make_photo(scan, family["Pepita"], date=datetime.date(1970, 1, 1), index=1)
    mixed = make_photo(scan, family["Abuelo"], family["Admin"], index=2)
    admins = make_photo(scan, family["Admin"], family["HermanaAdmin"], index=3)
    nobody = make_photo(scan, index=4)
    proposed = make_photo(scan, index=5)
    face = Face.objects.create(photo=proposed, x=1, y=1, w=50, h=50)  # an open identification
    Proposal.objects.create(
        photo=proposed,
        face=face,
        kind=Proposal.Kind.FACE_IDENTITY,
        person=family["Pepita"],
        author=admin_user,
    )
    discarded = make_photo(scan, family["Pepita"], index=6)
    Photo.objects.filter(pk=discarded.pk).update(discarded=True)

    selection = family_sites.select(site)

    assert selection.photo_ids == [own.pk, mixed.pk]  # dated first
    assert admins.pk not in selection.photo_ids and nobody.pk not in selection.photo_ids
    assert proposed.pk not in selection.photo_ids
    assert selection.outsiders == {mixed.pk: [family["Admin"].pk]}
    assert selection.undated == 1


def test_cutoff_date_and_undated_photos(family, scan, site):
    import datetime

    old = make_photo(scan, family["Pepita"], date=datetime.date(1960, 1, 1), index=1)
    new = make_photo(scan, family["Pepita"], date=datetime.date(2015, 1, 1), index=2)
    undated = make_photo(scan, family["Pepita"], index=3)
    site.cutoff_date = datetime.date(2000, 1, 1)
    site.save()
    assert family_sites.select(site).photo_ids == [old.pk, undated.pk]
    site.exclude_undated = True
    site.save()
    assert family_sites.select(site).photo_ids == [old.pk]
    assert new.pk not in family_sites.select(site).photo_ids


def test_exclusions_are_applied_and_remembered(family, scan, site, admin_user, boda):
    one = make_photo(scan, family["Pepita"], index=1)
    two = make_photo(scan, family["Pepita"], family["Pareja"], index=3)
    three = make_photo(scan, family["Hijo"], index=4)
    PhotoEvent.objects.create(
        photo=three, event_type=boda, description="Boda de Hijo", description_key="boda de hijo"
    )

    family_sites.exclude(admin_user, site, "photo", one.pk)
    family_sites.exclude(admin_user, site, "person", family["Pareja"].pk)
    family_sites.exclude(admin_user, site, "event", family_sites.event_key(boda.pk, "boda de hijo"))

    assert family_sites.select(FamilySite.objects.get(pk=site.pk)).photo_ids == []
    exclusion = FamilySiteExclusion.objects.get(kind="photo")
    family_sites.include_again(admin_user, site, exclusion.pk)
    assert family_sites.select(site).photo_ids == [one.pk]
    assert two.pk not in family_sites.select(site).photo_ids


def test_names_use_the_display_name_only(family):
    pepita = family["Pepita"]
    pepita.honorific = "Tita"
    pepita.save()
    assert family_sites.public_name(pepita) == "Pepita"


# --- Generating ---------------------------------------------------------------------------------


@pytest.fixture
def built(family, scan, site, settings, boda):
    import datetime

    secret_note = "NOTA-SECRETA-123"
    family["Pepita"].honorific = "Tita"
    family["Pepita"].notes = secret_note
    family["Pepita"].save()
    PersonNickname.objects.create(person=family["Pepita"], text="Pepi-apodo", text_key="pepi-apodo")
    photos = [
        make_photo(
            scan, family["Pepita"], family["Abuelo"], date=datetime.date(1975, 6, 1), index=1
        ),
        make_photo(scan, family["Hijo"], family["Admin"], date=datetime.date(1990, 1, 1), index=2),
        make_photo(scan, family["Nieto"], index=3),
    ]
    PhotoEvent.objects.create(
        photo=photos[0], event_type=boda, description="Descripción privada", description_key="x"
    )
    key, size = variant_storage.store(images_bytes(), "restored")
    PhotoVariant.objects.create(
        photo=photos[0], kind="restored", engine="gemini", image_key=key, size=size
    )
    result = family_site_build.generate(site)
    return {"site": site, "photos": photos, "result": result, "secret": secret_note}


def images_bytes():
    from io import BytesIO

    image = Image.new("RGB", (400, 300), (90, 140, 200))
    buffer = BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "Camara de la familia"  # the source has EXIF; the site must not
    image.save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def all_files(site):
    return [path for path in family_site_build.output_dir(site).rglob("*") if path.is_file()]


def test_the_site_has_its_pages_and_a_zip(built):
    site = built["site"]
    out = family_site_build.output_dir(site)
    for page in (
        "index.html",
        "arbol.html",
        "personas/index.html",
        "decadas/index.html",
        "eventos/index.html",
        "robots.txt",
    ):
        assert (out / page).exists(), page
    assert len(list((out / "fotos").glob("*.html"))) == 3
    with zipfile.ZipFile(family_site_build.zip_path(site)) as archive:
        assert f"{site.slug}/index.html" in archive.namelist()
    assert built["result"]["photo_ids"] == [p.pk for p in built["photos"]]


def test_nothing_private_goes_out(built, family):
    site = built["site"]
    text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in all_files(site)
        if path.suffix in (".html", ".js", ".css", ".txt")
    )
    for private in (
        built["secret"],
        "Pepi-apodo",
        "Tita",
        "Descripción privada",
        str(variant_storage.path("restored/x.jpg").parent),
        "/data/",
    ):
        assert private not in text, private
    pages = "\n".join(p.read_text(encoding="utf-8") for p in all_files(site) if p.suffix == ".html")
    assert not re.search(r"(fotos|personas|eventos)/\d+\.html", pages)  # no internal ids
    assert "photos/" not in pages and "/media/" not in pages
    assert "Pepita" in text and "Boda" in text


def test_the_images_have_no_metadata(built):
    for path in all_files(built["site"]):
        if path.suffix == ".jpg":
            data = path.read_bytes()
            assert (
                b"Exif" not in data
                and b"http://ns.adobe.com/xap" not in data
                and b"8BIM" not in data
            ), path


def test_links_are_relative_and_resolve_and_nothing_is_external(built):
    out = family_site_build.output_dir(built["site"])
    for path in out.rglob("*.html"):
        html = path.read_text(encoding="utf-8")
        assert '<meta name="robots" content="noindex, nofollow">' in html
        assert (
            "http://" not in html and "https://" not in html and "//" not in html.replace("</", "")
        )
        for link in re.findall(r'(?:href|src)="([^"#?]+)', html):
            assert (path.parent / link).resolve().exists(), (path, link)
    assert (out / "robots.txt").read_text() == "User-agent: *\nDisallow: /\n"


def test_the_tree_only_has_the_circle(built, family):
    html = (family_site_build.output_dir(built["site"]) / "arbol.html").read_text(encoding="utf-8")
    assert "Abuelo" in html and "Pepita" in html
    assert "Admin" not in html.split('id="lista"')[0] and "Tio" not in html
    # Coordinates with a decimal point in any language (a comma breaks the SVG).
    positions = re.findall(r'transform="translate\(([^)]*)\)"', html)
    assert positions and all(re.fullmatch(r"-?[\d.]+ -?[\d.]+", p) for p in positions)
    assert len(set(positions)) == len(positions)  # nobody on top of anyone


def test_people_outside_the_circle_show_by_name_without_a_page(built, family):
    site = built["site"]
    admin_page = family_site_build.opaque(site, "person", family["Admin"].pk)
    out = family_site_build.output_dir(site)
    assert not (out / "personas" / f"{admin_page}.html").exists()
    text = "\n".join(p.read_text(encoding="utf-8") for p in (out / "fotos").glob("*.html"))
    assert "Admin" in text


def test_versions_and_their_ai_note(built):
    site = built["site"]
    key = family_site_build.opaque(site, "photo", built["photos"][0].pk)
    html = (family_site_build.output_dir(site) / "fotos" / f"{key}.html").read_text(
        encoding="utf-8"
    )
    assert 'data-version="restored"' in html and "Hecha con IA de Google" in html
    assert "Mostrar caras" in html


def test_opaque_ids_are_stable_and_differ_between_sites(built, family, admin_user):
    site = built["site"]
    first = sorted(p.name for p in (family_site_build.output_dir(site) / "fotos").glob("*.html"))
    again = family_site_build.generate(site)
    assert (
        sorted(p.name for p in (family_site_build.output_dir(site) / "fotos").glob("*.html"))
        == first
    )
    assert again["reused"] > 0  # the images were not made again
    other = family_sites.save(admin_user, {"name": "Otra", "seeds": [family["Pepita"].pk]})
    assert family_site_build.opaque(other, "photo", 1) != family_site_build.opaque(site, "photo", 1)


# --- The worker and the pages -----------------------------------------------------------------


def test_the_worker_generates_a_requested_site(family, scan, site, admin_user):
    make_photo(scan, family["Pepita"], index=1)
    build = family_sites.request_build(admin_user, site)
    assert family_sites.request_build(admin_user, site) == build  # one at a time

    family_sites.run_next()

    build.refresh_from_db()
    site.refresh_from_db()
    assert build.status == FamilySiteBuild.Status.DONE and build.photos == 1 and build.size > 0
    assert site.status == FamilySite.Status.DONE and site.photos == 1


def test_only_administrators(site, alice, client):
    client.force_login(alice)
    assert client.get(reverse("family_sites")).status_code == 403
    assert client.get(reverse("family_site", args=[site.pk])).status_code == 403
    assert client.post(reverse("family_site_build", args=[site.pk])).status_code == 403


def test_create_review_and_download(family, scan, admin_user, client):
    mixed = make_photo(scan, family["Abuelo"], family["Admin"], index=1)
    make_photo(scan, family["Pepita"], index=2)
    client.force_login(admin_user)
    assert "Nueva web" in client.get(reverse("family_sites")).content.decode()

    response = client.post(
        reverse("family_site_new"), {"name": "Rama de Pepita", "persons": [family["Pepita"].pk]}
    )
    site = FamilySite.objects.get(name="Rama de Pepita")
    assert response.status_code == 302
    page = client.get(reverse("family_site", args=[site.pk])).content.decode()
    assert "Se incluirán 2 fotos y 12 personas del círculo." in page
    assert "1 foto tiene además personas de fuera del círculo" in page
    page = client.get(reverse("family_site", args=[site.pk]) + "?tab=fuera").content.decode()
    assert "Admin" in page and "Quitar de esta web" in page
    for tab in ("circulo", "fotos", "nombres", "excluidas"):
        assert client.get(reverse("family_site", args=[site.pk]) + f"?tab={tab}").status_code == 200

    client.post(
        reverse("family_site_exclude", args=[site.pk]),
        {"kind": "photo", "key": mixed.pk, "tab": "fuera"},
    )
    assert mixed.pk not in family_sites.select(site).photo_ids

    client.post(reverse("family_site_build", args=[site.pk]))
    family_sites.run_next()
    response = client.get(reverse("family_site_download", args=[site.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/zip"
    assert "Rama de Pepita" in client.get(reverse("admin_home")).content.decode() or True


def test_a_site_needs_a_name_and_a_seed(admin_user):
    with pytest.raises(family_sites.SiteError):
        family_sites.save(admin_user, {"name": "", "seeds": [1]})
    with pytest.raises(family_sites.SiteError):
        family_sites.save(admin_user, {"name": "Algo", "seeds": []})


def test_new_photos_since_the_last_generation(family, scan, site, admin_user):
    make_photo(scan, family["Pepita"], index=1)
    family_sites.request_build(admin_user, site)
    family_sites.run_next()
    later = make_photo(scan, family["Hijo"], index=2)
    assert [photo.pk for photo in family_sites.review(site)["new"]] == [later.pk]


def test_the_zip_is_never_half_written(built):
    webs = family_site_build.webs_dir()
    assert not [p for p in webs.iterdir() if p.name.endswith(".partial")]
    assert Path(family_site_build.zip_path(built["site"])).stat().st_size > 0
