"""What's new (docs/spec/whats-new.md): the entries file, the window, the page and the
push notification of each release."""

import datetime
import json
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import Resolver404, resolve, reverse
from django.utils import translation

from accounts.models import Role, User
from notifications.models import NotificationSettings, PushSubscription, WhatsNewState
from notifications.services import push
from notifications.services import whats_new as announcer
from phototag import whats_new
from tests.conftest import make_user

pytestmark = pytest.mark.django_db

# Wednesday 2026-11-11 12:00 and 23:30 local time (Europe/Madrid, UTC+1 in November).
NOON = datetime.datetime(2026, 11, 11, 11, 0, tzinfo=datetime.UTC)
NIGHT = datetime.datetime(2026, 11, 11, 22, 30, tzinfo=datetime.UTC)


def entry(seq, **extra):
    return {
        "seq": seq,
        "id": f"entry-{seq}",
        "date": f"2026-{10 if seq <= 3 else 11}-0{seq}",
        "icon": "palette",
        "title": {"es": f"Novedad {seq}", "en": f"News {seq}"},
        "body": {"es": f"Texto {seq}", "en": f"Text {seq}"},
        "link": {"url": "/gallery/", "label": {"es": "Ver", "en": "See"}},
        **extra,
    }


@pytest.fixture
def news(settings, tmp_path):
    """Seven test entries (seq 1–7) instead of the real file."""
    path = tmp_path / "whats_new.json"
    path.write_text(json.dumps([entry(seq) for seq in range(1, 8)]), encoding="utf-8")
    settings.WHATS_NEW_FILE = path
    return path


@pytest.fixture
def maria(news):
    """A collaborator who has seen nothing yet (as existing users after the migration)."""
    user = make_user("maria", display_name="María")
    User.objects.filter(pk=user.pk).update(whats_new_seen=0)
    user.refresh_from_db()
    return user


def window(response):
    return 'id="whats-new"' in response.content.decode()


# ---------------------------------------------------------------------------
# The entries file
# ---------------------------------------------------------------------------


def _icons():
    sprite = (Path(settings.BASE_DIR) / "static" / "img" / "icons.svg").read_text()
    return set(re.findall(r'id="i-([\w-]+)"', sprite))


def _resolves(path):
    try:
        resolve(path)
    except Resolver404:
        return False
    return True


def test_the_real_file_is_well_formed():
    data = json.loads((Path(settings.BASE_DIR) / "phototag" / "whats_new.json").read_text())
    errors = whats_new.validate(
        data,
        icons=_icons(),
        static_root=Path(settings.BASE_DIR) / "static",
        resolves=_resolves,
    )
    assert errors == []


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda e: e[1].update(seq=1), "repeated"),
        (lambda e: e.reverse(), "must grow"),
        (lambda e: e[1].update(id="entry-1"), "id repeated"),
        (lambda e: e[0].update(date="7/12/2026"), "YYYY-MM-DD"),
        (lambda e: e[0]["title"].pop("en"), "missing «en»"),
        (lambda e: e[0]["body"].update(es=" "), "missing «es»"),
        (lambda e: e[0].update(icon="nope"), "no icon"),
        (lambda e: e[0]["link"].update(url="/nowhere/"), "does not exist"),
        (lambda e: e[0]["link"].update(url="https://example.com/"), "internal path"),
        (
            lambda e: e[0].update(image={"src": "whats_new/x.png", "alt": {"es": "a", "en": "b"}}),
            "does not exist",
        ),
        (lambda e: e[0].pop("body"), "missing body"),
    ],
)
def test_a_malformed_entry_fails(change, error):
    data = [entry(1), entry(2)]
    change(data)
    errors = whats_new.validate(
        data, icons={"palette"}, static_root=settings.BASE_DIR, resolves=_resolves
    )
    assert any(error in found for found in errors), errors


# ---------------------------------------------------------------------------
# Who has seen what
# ---------------------------------------------------------------------------


def test_a_new_user_starts_at_the_latest_entry(news):
    assert make_user("nuevo").whats_new_seen == 7


def _migrate(target):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(target or executor.loader.graph.leaf_nodes())
    return executor.loader.project_state(target).apps if target else None


def test_existing_users_see_the_first_entries_after_the_migration(transactional_db, news):
    """The migration adds the field with 0 for the users that were already there."""
    before = [("accounts", "0005_restore")]
    old_apps = _migrate(before)
    try:
        old_apps.get_model("accounts", "User").objects.create(username="antigua")
    finally:
        _migrate(None)
    assert User.objects.get(username="antigua").whats_new_seen == 0
    assert make_user("nueva").whats_new_seen == 7


def test_seen_never_goes_back(maria):
    whats_new.mark_seen(maria, 5)
    whats_new.mark_seen(maria, 3)
    maria.refresh_from_db()
    assert maria.whats_new_seen == 5
    whats_new.mark_seen(maria, 99)  # never above the latest entry
    maria.refresh_from_db()
    assert maria.whats_new_seen == 7


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------


def test_a_collaborator_gets_the_window_once(client, maria):
    client.force_login(maria)
    response = client.get(reverse("gallery"))
    html = response.content.decode()
    assert window(response)
    assert html.count('class="news-entry"') == 5  # at most 5, newest first
    assert html.index("Novedad 7") < html.index("Novedad 3")
    assert "y 2 más" in html and 'data-seq="7"' in html

    assert client.post(reverse("whats_new_seen"), {"seq": "7"}).status_code == 204
    maria.refresh_from_db()
    assert maria.whats_new_seen == 7
    assert not window(client.get(reverse("gallery")))


def test_not_in_htmx_nor_in_the_pages_that_are_left_out(client, maria):
    client.force_login(maria)
    assert not window(client.get(reverse("gallery"), HTTP_HX_REQUEST="true"))
    assert not window(client.get(reverse("whats_new")))  # marks everything seen too
    User.objects.filter(pk=maria.pk).update(whats_new_seen=0)
    User.objects.filter(pk=maria.pk).update(must_change_password=True)
    assert not window(client.get(reverse("password_change_forced")))


@pytest.mark.parametrize("role", [Role.ADMIN, Role.SUPERADMIN])
def test_administrators_never_get_the_window(client, news, role):
    admin = make_user(f"boss-{role}", role)
    User.objects.filter(pk=admin.pk).update(whats_new_seen=0)
    client.force_login(admin)
    response = client.get(reverse("gallery"))
    assert not window(response)
    assert "menu-dot" in response.content.decode()  # but the page has something new


def test_the_window_speaks_the_users_language(client, maria):
    client.force_login(maria)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
    html = client.get(reverse("gallery")).content.decode()
    assert "News 7" in html and "Novedad 7" not in html


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------


def test_the_page_lists_everything_by_month_and_marks_it_seen(client, maria):
    client.force_login(maria)
    assert "menu-dot" in client.get(reverse("photo_map")).content.decode()
    html = client.get(reverse("whats_new")).content.decode()
    assert html.count('class="news-entry"') == 7
    assert html.count('class="news-month"') == 2
    maria.refresh_from_db()
    assert maria.whats_new_seen == 7
    assert "menu-dot" not in client.get(reverse("photo_map")).content.decode()


def test_the_seen_view_needs_a_number(client, maria):
    client.force_login(maria)
    assert client.post(reverse("whats_new_seen"), {"seq": "x"}).status_code == 400
    assert client.get(reverse("whats_new_seen")).status_code == 405


# ---------------------------------------------------------------------------
# The push notification
# ---------------------------------------------------------------------------


@pytest.fixture
def sent(settings, monkeypatch):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = push.generate_vapid_keys()
    settings.NOTIFY_QUIET_HOURS = "22-9"
    calls = []
    monkeypatch.setattr(push, "send", lambda sub, payload: calls.append((sub, payload)) or True)
    return calls


def subscribe(user, language="es"):
    return PushSubscription.objects.create(
        user=user,
        endpoint=f"https://push.example.com/{user.username}-{language}",
        p256dh="key",
        auth="auth",
        language=language,
    )


def test_one_notification_per_release_and_collaborator(maria, sent):
    subscribe(maria)
    subscribe(maria, "en")
    admin = make_user("boss", Role.ADMIN)
    User.objects.filter(pk=admin.pk).update(whats_new_seen=0)
    subscribe(admin)

    assert announcer.announce(NOON) == 1
    payloads = {sub.language: payload for sub, payload in sent}
    assert set(payloads) == {"es", "en"}  # both of María's devices, nobody else
    assert payloads["es"]["title"] == "✨ 7 novedades en PhotoTag"
    assert payloads["es"]["body"] == "Novedad 7"
    assert payloads["en"]["title"] == "✨ 7 news in PhotoTag"
    assert payloads["es"]["url"] == reverse("whats_new")

    assert announcer.announce(NOON) == 0  # a restart never repeats it
    assert len(sent) == 2
    assert WhatsNewState.load().announced_seq == 7


def test_a_single_entry_is_named_and_what_was_seen_is_skipped(maria, sent, settings, tmp_path):
    subscribe(maria)
    bob = make_user("bob2")
    subscribe(bob)
    WhatsNewState.objects.update_or_create(pk=1, defaults={"announced_seq": 6})
    User.objects.filter(pk=bob.pk).update(whats_new_seen=7)  # seen in the window already

    assert announcer.announce(NOON) == 1
    ((subscription, payload),) = sent
    assert subscription.user == maria
    assert payload["title"] == "✨ Novedad en PhotoTag: Novedad 7"
    assert payload["body"] == "Texto 7"


def test_quiet_hours_and_the_preference(maria, sent):
    subscribe(maria)
    assert announcer.announce(NIGHT) == 0
    assert WhatsNewState.load().announced_seq == 0  # waits for the morning
    NotificationSettings.objects.filter(pk=NotificationSettings.for_user(maria).pk).update(
        whats_new=False
    )
    assert announcer.announce(NOON) == 0 and not sent
    assert WhatsNewState.load().announced_seq == 7


def test_the_preference_is_offered_to_collaborators_only(client, maria):
    from notifications.forms import NotificationSettingsForm

    form = NotificationSettingsForm(instance=NotificationSettings.for_user(maria))
    assert "whats_new" in form.fields
    admin = make_user("boss", Role.ADMIN)
    form = NotificationSettingsForm(instance=NotificationSettings.for_user(admin))
    assert "whats_new" not in form.fields


def test_entries_are_localized_with_a_spanish_fallback():
    value = {"es": "Hola", "en": "Hello"}
    assert whats_new.text(value, "en") == "Hello"
    assert whats_new.text(value, "fr") == "Hola"
    with translation.override("en"):
        assert whats_new.text(value) == "Hello"
