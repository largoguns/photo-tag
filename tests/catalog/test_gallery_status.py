"""Gallery thumbnails show what is left to do; a cataloged photo shows nothing."""

import pytest
from django.template.loader import render_to_string

from catalog.models import Photo

pytestmark = pytest.mark.django_db


def icon(photo):
    html = render_to_string("catalog/_justified_item.html", {"photo": photo})
    return html.split('class="jitem-status ')[1].split('"')[0] if "jitem-status" in html else None


def test_status_icons(photo):
    photo.status = Photo.Status.PENDING
    assert icon(photo) == "pending"
    photo.status = Photo.Status.CATALOGED
    assert icon(photo) is None  # the shared gallery needs no «done» mark
    photo.status = Photo.Status.PENDING
    photo.pending_my_vote = True
    assert icon(photo) == "vote"  # what I can do comes first


def test_a_photo_to_catalogue_has_one_badge_titled_por_catalogar(photo):
    photo.status = Photo.Status.PENDING
    html = render_to_string("catalog/_justified_item.html", {"photo": photo})
    assert html.count("jitem-status") == 1
    assert 'title="Por catalogar"' in html and "En curso" not in html


def test_old_in_progress_links_filter_like_pending(client, alice, photo):
    from django.http import QueryDict
    from django.urls import reverse

    from catalog.services import gallery

    Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.PENDING)
    legacy = set(gallery.gallery_queryset(QueryDict("status=in_progress"), alice))
    assert legacy == set(gallery.gallery_queryset(QueryDict("status=pending"), alice))
    Photo.objects.filter(pk=photo.pk).update(status=Photo.Status.CATALOGED)
    assert not gallery.gallery_queryset(QueryDict("status=in_progress"), alice).exists()
    client.force_login(alice)
    assert client.get(reverse("gallery"), {"status": "in_progress"}).status_code == 200


def test_the_status_filter_has_three_options(client, alice):
    from django.urls import reverse

    client.force_login(alice)
    statuses = client.get(reverse("gallery")).context["statuses"]
    assert [label for _value, label in statuses] == [
        "Por catalogar",
        "Catalogada",
        "Con preguntas abiertas",
    ]


def test_the_person_list_badge_does_not_use_the_photo_status():
    from pathlib import Path

    from django.conf import settings

    html = (Path(settings.BASE_DIR) / "templates" / "catalog" / "persons.html").read_text()
    assert "status-pending" not in html
