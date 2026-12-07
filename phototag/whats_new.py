"""What's new in PhotoTag (docs/spec/whats-new.md).

The entries live in the repository (WHATS_NEW_FILE, phototag/whats_new.json) and are
deployed with the code. Each user keeps the highest `seq` they have seen
(User.whats_new_seen); collaborators see the newer ones once, in a window, and get a
push notification per release. Entries carry their own Spanish and English texts: they
are content for the family, not interface, so they do not go through the .po files.
"""

import datetime
import json
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.utils.translation import get_language

LANGUAGES = ("es", "en")
WINDOW_MAX = 5  # entries in the window; the rest are on the page


@lru_cache(maxsize=4)
def _load(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return tuple(sorted(data, key=lambda entry: entry["seq"]))


def entries():
    """Every entry, oldest first."""
    return _load(str(settings.WHATS_NEW_FILE))


def latest_seq():
    """The highest `seq` (0 without entries): the default of User.whats_new_seen, so a
    new user does not get the whole history at once."""
    found = entries()
    return found[-1]["seq"] if found else 0


def text(value, language=None):
    """The text of a {es, en} pair in `language` (the active one), Spanish otherwise."""
    language = (language or get_language() or "es")[:2]
    return value.get(language) or value.get("es", "")


def localized(entry, language=None):
    """An entry with its texts in one language, for templates and notifications."""
    link = entry.get("link")
    image = entry.get("image")
    return {
        "seq": entry["seq"],
        "id": entry["id"],
        "date": datetime.date.fromisoformat(entry["date"]),
        "icon": entry["icon"],
        "title": text(entry["title"], language),
        "body": text(entry["body"], language),
        "link": {"url": link["url"], "label": text(link["label"], language)} if link else None,
        "image": {"src": image["src"], "alt": text(image["alt"], language)} if image else None,
    }


def unseen(user, since=0):
    """Entries `user` has not seen (and newer than `since`), newest first."""
    floor = max(user.whats_new_seen, since)
    return [localized(entry) for entry in reversed(entries()) if entry["seq"] > floor]


def all_entries():
    """Every entry, newest first, with its texts in the active language."""
    return [localized(entry) for entry in reversed(entries())]


def mark_seen(user, seq=None):
    """`user` has seen up to `seq` (by default, everything). It never goes back."""
    from accounts.models import User

    seq = min(latest_seq(), seq if seq is not None else latest_seq())
    if seq > user.whats_new_seen:
        User.objects.filter(pk=user.pk, whats_new_seen__lt=seq).update(whats_new_seen=seq)
        user.whats_new_seen = seq


# ---------------------------------------------------------------------------
# Validation (tests/test_whats_new.py: a malformed entry fails the tests)
# ---------------------------------------------------------------------------


def _pair_errors(where, value):
    if not isinstance(value, dict):
        return [f"{where}: must be an object with {', '.join(LANGUAGES)}"]
    return [
        f"{where}: missing «{lang}»" for lang in LANGUAGES if not str(value.get(lang, "")).strip()
    ]


def validate(data, icons=(), static_root=None, resolves=None):
    """Errors of the entries file (a list of strings; empty when it is right).

    icons: names in the sprite; static_root: folder of the static files (images);
    resolves: callable telling whether an internal path exists.
    """
    if not isinstance(data, list):
        return ["the file must be a list of entries"]
    errors, seqs, ids, previous = [], set(), set(), 0
    for index, entry in enumerate(data):
        where = f"entry {index + 1}"
        if not isinstance(entry, dict):
            errors.append(f"{where}: must be an object")
            continue
        missing = [
            key for key in ("seq", "id", "date", "icon", "title", "body") if key not in entry
        ]
        if missing:
            errors.append(f"{where}: missing {', '.join(missing)}")
            continue
        where = f"entry {entry['id']}"
        seq = entry["seq"]
        if not isinstance(seq, int) or seq < 1:
            errors.append(f"{where}: seq must be a positive integer")
        elif seq in seqs:
            errors.append(f"{where}: seq {seq} repeated")
        elif seq <= previous:
            errors.append(f"{where}: seq {seq} after {previous} (must grow)")
        seqs.add(seq)
        previous = max(previous, seq) if isinstance(seq, int) else previous
        if entry["id"] in ids:
            errors.append(f"{where}: id repeated")
        ids.add(entry["id"])
        try:
            datetime.date.fromisoformat(entry["date"])
        except (TypeError, ValueError):
            errors.append(f"{where}: date must be YYYY-MM-DD")
        if icons and entry["icon"] not in icons:
            errors.append(f"{where}: no icon «{entry['icon']}» in the sprite")
        errors += _pair_errors(f"{where} title", entry["title"])
        errors += _pair_errors(f"{where} body", entry["body"])
        if link := entry.get("link"):
            url = str(link.get("url", ""))
            errors += _pair_errors(f"{where} link label", link.get("label"))
            if not url.startswith("/"):
                errors.append(f"{where}: link must be an internal path")
            elif resolves and not resolves(url.split("?")[0]):
                errors.append(f"{where}: link {url} does not exist")
        if image := entry.get("image"):
            errors += _pair_errors(f"{where} image alt", image.get("alt"))
            src = str(image.get("src", ""))
            if not src.startswith("whats_new/"):
                errors.append(f"{where}: image must be in static/whats_new/")
            elif static_root and not (Path(static_root) / src).is_file():
                errors.append(f"{where}: image {src} does not exist")
    return errors
