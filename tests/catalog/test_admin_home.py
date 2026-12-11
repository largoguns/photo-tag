"""The Administration home by areas and the «Archivo y copias» page
(docs/spec/admin-home-redesign.md)."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import AiProviderStatus, EventType, Person, Scan
from catalog.services import admin_home
from exporter.models import StorageAlert
from exporter.services import storage_alerts

pytestmark = pytest.mark.django_db


def home(client):
    return client.get(reverse("admin_home")).content.decode()


def test_everything_in_order(client, admin_user):
    client.force_login(admin_user)
    content = home(client)
    assert "Todo en orden" in content and "Requiere atención" not in content


def test_each_alert_is_a_chip_with_its_link(client, admin_user, photo):
    Scan.objects.filter(pk=photo.scan_id).update(needs_review=True, reviewed=False)
    EventType.objects.create(name="Graduación", is_provisional=True)
    client.force_login(admin_user)
    alerts, _ = admin_home.build(admin_user)
    assert [(alert.text, alert.url) for alert in alerts] == [
        ("1 escaneo por revisar", reverse("admin_review_queue")),
        ("1 tipo de evento por revisar", reverse("admin_event_types")),
    ]
    content = home(client)
    assert "Requiere atención" in content and "Todo en orden" not in content
    assert '<details class="admin-attention" data-open-from="600">' in content  # folded on phones
    assert f'href="{reverse("admin_review_queue")}">1 escaneo por revisar</a>' in content
    assert 'aria-label="Cola de revisión, 1 pendiente"' in content


def test_the_system_block_shows_administrators_only_feature_usage(client, admin_user, superadmin):
    storage_alerts.raise_alert(storage_alerts.UPLOAD_ERRORS)
    client.force_login(admin_user)
    content = home(client)
    assert "Sistema" in content and reverse("usage_panel") in content  # feature-usage.md
    assert "Archivo y copias" not in content
    assert storage_alerts.text(storage_alerts.UPLOAD_ERRORS) not in content
    assert reverse("user_list") not in content

    client.force_login(superadmin)
    content = home(client)
    assert reverse("admin_archive") in content and reverse("usage_panel") in content
    assert content.count(storage_alerts.text(storage_alerts.UPLOAD_ERRORS)) == 2  # chip + row
    assert "Archivo en Drive" not in content  # the details live on their own page


def test_scanner_and_paid_ai_rows_only_when_configured(client, admin_user, settings):
    settings.SCANNER_URL = ""
    client.force_login(admin_user)
    content = home(client)
    assert reverse("scan") not in content and reverse("admin_ai") not in content

    settings.SCANNER_URL = "http://192.168.18.46/eSCL"
    AiProviderStatus.objects.create(provider="gemini", configured=True)
    content = home(client)
    assert reverse("scan") in content and reverse("admin_ai") in content


def test_rows_link_to_their_screens(client, admin_user):
    client.force_login(admin_user)
    content = home(client)
    for name in [
        "admin_review_queue",
        "admin_incoherent_dates",
        "admin_unlinked_events",
        "admin_honorifics",
        "admin_anecdotes",
        "admin_event_types",
        "admin_locations",
        "admin_merge",
        "admin_people_cleanup",
        "admin_thresholds",
        "admin_colorize",
        "video_admin",
        "music_admin",
        "family_sites",
    ]:
        assert f'href="{reverse(name)}"' in content, name
    assert "Todas generadas" in content


def test_cleanup_row_counts_the_candidates(client, admin_user, photo):
    face = photo.faces.first()
    face.person = Person.objects.create(display_name="El Vecino")
    face.save()
    client.force_login(admin_user)
    assert "1 candidata" in home(client)


@pytest.mark.parametrize("storage", [True, False])
def test_the_home_needs_at_most_20_queries(client, superadmin, photo, settings, storage):
    settings.STORAGE_ENABLED = storage
    storage_alerts.raise_alert(storage_alerts.SSD_FULL)
    client.force_login(superadmin)
    home(client)  # warm the session
    with CaptureQueriesContext(connection) as queries:
        home(client)
    own = [q["sql"] for q in queries if "django_session" not in q["sql"]]
    # Besides the page: the user and the base template (avatar, questions).
    assert len(own) <= 20 + 3, own


def test_archive_page_is_for_the_superadmin(client, admin_user, superadmin, alice):
    for user in (alice, admin_user):
        client.force_login(user)
        assert client.get(reverse("admin_archive")).status_code == 403
    client.force_login(superadmin)
    content = client.get(reverse("admin_archive")).content.decode()
    assert "Hacer copia ahora" in content and "Comprobar conexión" in content
    response = client.post(reverse("backup_check"))
    assert response.url == reverse("admin_archive")
    assert StorageAlert.objects.count() == 0
