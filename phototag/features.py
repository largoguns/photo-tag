"""The catalogue of PhotoTag's features (docs/spec/feature-usage.md).

The entries live in the repository (FEATURES_FILE, phototag/features.json), like the news
of phototag/whats_new.json. Each one names the views (URL names) and browser events
(PhotoTag.track in static/js/app.js) whose use counts as using it. Every named view
belongs to a feature or to EXCLUDED_VIEWS, so a new screen is not left unmeasured
(tests/test_feature_usage.py).
"""

import datetime
import json
import re
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from phototag.whats_new import LANGUAGES, text

AREAS = {
    "catalog": ("Catalogar", "Cataloguing"),
    "explore": ("Explorar", "Exploring"),
    "play": ("Jugar", "Playing"),
    "remember": ("Recordar", "Remembering"),
    "admin": ("Administrar", "Administering"),
}
TRACK_CALL = re.compile(r"""track\(\s*["']([\w.]+)["']""")

# Views that are no feature of their own: sign-in, the app shell, images and files other
# pages show, polling, and the administration's housekeeping.
EXCLUDED_VIEWS = frozenset(
    {
        # Sign-in, the app shell, PWA and health
        "login",
        "logout",
        "password_change_forced",
        "healthz",
        "pwa_manifest",
        "pwa_service_worker",
        "pwa_offline",
        "notify_image",
        "whats_new_seen",
        "celebration_next",
        "celebration_seen",
        "usage_events",
        "usage_answer",
        # Images and previews shown inside other screens
        "photo_image",
        "photo_image_kind",
        "face_image",
        # A visit's upload, piece by piece, and the clips of its review
        "visit_state",
        "visit_chunk",
        "visit_clip",
        "color_image",
        "restored_image",
        "restore_preview_image",
        "now_ghost",
        "now_image",
        "scan_preview",
        "quiz_image",
        "nav_admin_alerts",
        "quiz_eye_strip",
        "quiz_eye_photo",
        "event_descriptions",
        "video_thumbnail",
        "external_upload_image",
        "admin_ai_trial_image",
        # Administration housekeeping (not a feature for the family)
        "admin_home",
        "admin_event_types",
        "admin_event_type_edit",
        "admin_event_type_review",
        "admin_event_type_suggest",
        "admin_event_type_suggest_status",
        "admin_corners",
        "admin_corners_preview",
        "admin_corners_debug",
        "photo_corners_mode",
        "photo_corners_refill",
        "photo_unfilled",
        "admin_locations",
        "admin_location_edit",
        "admin_location_review",
        "admin_thresholds",
        "admin_review_queue",
        "admin_review_ok",
        "admin_photo_toggle_discard",
        "admin_photo_not_duplicate",
        "admin_photo_delete",
        "admin_scan_delete",
        "admin_scan_reprocess",
        "admin_scan_origin",
        "admin_merge",
        "admin_people_cleanup",
        "admin_people_bulk_delete",
        "admin_person_restore",
        "admin_honorifics",
        "admin_incoherent_dates",
        "admin_unlinked_events",
        "admin_anecdotes",
        "anecdote_keep",
        "anecdote_hide",
        "admin_ai",
        "admin_ai_check",
        "admin_ai_resume",
        "admin_text_ai_card",
        "admin_text_ai_test",
        "admin_text_ai_resume",
        "admin_ai_trial_save",
        "admin_archive",
        "backup_card",
        "backup_now",
        "backup_check",
        "backup_local_copy",
        "backup_restore_test",
        "user_list",
        "user_create",
        "user_edit",
        "user_toggle_active",
        "user_reset_password",
        "audit",
        "face_ignore",
        "person_delete",
        "person_keep",
        "admin_person_sex",
        "video_admin",
        "music_admin",
        "music_tag_new",
        "music_tag_edit",
        "music_import_start",
        "music_import_preview",
        "music_batch",
        "music_progress",
        "music_song",
        "usage_panel",
        "usage_feature",
        "usage_user",
    }
)


@lru_cache(maxsize=4)
def _load(path):
    return tuple(json.loads(Path(path).read_text(encoding="utf-8")))


def entries():
    """Every feature, in the file's order."""
    return _load(str(settings.FEATURES_FILE))


@lru_cache(maxsize=4)
def _indexes(path):
    by_view, by_event, by_key = {}, {}, {}
    for entry in _load(path):
        by_key[entry["key"]] = entry
        for view in entry.get("views", ()):
            by_view[view] = entry["key"]
        for event in entry.get("events", ()):
            by_event[event] = entry["key"]
    return by_view, by_event, by_key


def for_view(url_name):
    """The key of the feature a view belongs to, or None."""
    return _indexes(str(settings.FEATURES_FILE))[0].get(url_name)


def for_event(event):
    """The key of the feature a browser event belongs to, or None."""
    return _indexes(str(settings.FEATURES_FILE))[1].get(event)


def get(key):
    return _indexes(str(settings.FEATURES_FILE))[2].get(key)


def since(entry):
    return datetime.date.fromisoformat(entry["since"])


def name(entry, language=None):
    return text(entry["name"], language)


def area_name(area, language=None):
    es, en = AREAS.get(area, (area, area))
    return text({"es": es, "en": en}, language)


def tracked_events(js_dir=None):
    """Event names that static/js calls PhotoTag.track with."""
    folder = Path(js_dir or Path(settings.BASE_DIR) / "static" / "js")
    found = set()
    for path in folder.glob("*.js"):
        if path.name.endswith(".min.js"):
            continue
        found.update(TRACK_CALL.findall(path.read_text(encoding="utf-8")))
    return found


# ---------------------------------------------------------------------------
# Validation (tests/test_feature_usage.py: a malformed entry fails the tests)
# ---------------------------------------------------------------------------


def validate(data, icons=(), url_names=None, events=None, news_seqs=None):
    """Errors of the catalogue (a list of strings; empty when it is right).

    icons: names in the sprite; url_names: every named view; events: the names the JS
    tracks; news_seqs: the `seq` of the news entries.
    """
    if not isinstance(data, list):
        return ["the file must be a list of features"]
    errors, keys, views = [], set(), {}
    for index, entry in enumerate(data):
        where = f"feature {index + 1}"
        if not isinstance(entry, dict):
            errors.append(f"{where}: must be an object")
            continue
        missing = [k for k in ("key", "name", "icon", "since", "area", "ask") if k not in entry]
        if missing:
            errors.append(f"{where}: missing {', '.join(missing)}")
            continue
        key = entry["key"]
        where = f"feature {key}"
        if not re.fullmatch(r"[a-z][a-z0-9_]*", str(key)):
            errors.append(f"{where}: key must be lower_snake_case")
        if key in keys:
            errors.append(f"{where}: key repeated")
        keys.add(key)
        name_value = entry["name"]
        if not isinstance(name_value, dict):
            errors.append(f"{where}: name must be an object with {', '.join(LANGUAGES)}")
        else:
            for lang in LANGUAGES:
                if not str(name_value.get(lang, "")).strip():
                    errors.append(f"{where}: name missing «{lang}»")
        if icons and entry["icon"] not in icons:
            errors.append(f"{where}: no icon «{entry['icon']}» in the sprite")
        try:
            datetime.date.fromisoformat(entry["since"])
        except (TypeError, ValueError):
            errors.append(f"{where}: since must be YYYY-MM-DD")
        if entry["area"] not in AREAS:
            errors.append(f"{where}: area must be one of {', '.join(AREAS)}")
        if not isinstance(entry["ask"], bool):
            errors.append(f"{where}: ask must be true or false")
        if not entry.get("views") and not entry.get("events"):
            errors.append(f"{where}: needs views or events")
        for view in entry.get("views", ()):
            if view in views:
                errors.append(f"{where}: view {view} already in {views[view]}")
            views[view] = key
            if url_names is not None and view not in url_names:
                errors.append(f"{where}: no view named {view}")
            if view in EXCLUDED_VIEWS:
                errors.append(f"{where}: view {view} is also excluded")
        for event in entry.get("events", ()):
            if not re.fullmatch(r"[a-z_]+\.[a-z_]+", str(event)):
                errors.append(f"{where}: event {event} must be «area.action»")
            elif events is not None and event not in events:
                errors.append(f"{where}: event {event} is never tracked in static/js")
        seq = entry.get("whats_new")
        if seq is not None and news_seqs is not None and seq not in news_seqs:
            errors.append(f"{where}: no news entry with seq {seq}")
    return errors
