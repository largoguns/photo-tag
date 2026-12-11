"""Every full page of the app, for checks that must cover all screens (shell_audit.mjs).

Walks the URL patterns; routes without arguments are taken as they are, routes with an
integer argument are tried with the first ids (1–5) until one answers. Only GET answers
of 200 that are whole HTML pages (not HTMX fragments, files or JSON) are printed, one per
line. Run against the seeded demo database (seed_demo.py), with its environment:

    DJANGO_DEBUG=1 DATA_DIR=… DATABASE_URL=sqlite:///…/db.sqlite3 \
        python scripts/agents/screen_urls.py > /tmp/screens.txt
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "phototag.settings")

import django  # noqa: E402

django.setup()

from django.test import Client  # noqa: E402
from django.urls import URLPattern, URLResolver, get_resolver, reverse  # noqa: E402

from accounts.models import User  # noqa: E402

# Routes that change something on GET or only make sense in a flow.
SKIP = {"logout", "next_uncataloged", "photo_random", "set_language"}
# The same route in another mode that looks different (the photo: «Ver» and «Editar»).
MODES = {"photo_detail": ["?edit=1"]}


def patterns(resolver, prefix=""):
    for entry in resolver.url_patterns:
        if isinstance(entry, URLResolver):
            if entry.namespace in ("admin", "djdt"):
                continue
            yield from patterns(entry, prefix + (f"{entry.namespace}:" if entry.namespace else ""))
        elif isinstance(entry, URLPattern) and entry.name:
            yield prefix + entry.name, entry.pattern


def candidates(name, pattern):
    converters = getattr(pattern, "converters", {})
    if not converters:
        yield reverse(name)
        return
    if len(converters) > 1 or any(type(c).__name__ != "IntConverter" for c in converters.values()):
        return
    key = next(iter(converters))
    for pk in range(1, 6):
        yield reverse(name, kwargs={key: pk})


def main():
    client = Client(HTTP_HOST="127.0.0.1")
    client.force_login(User.objects.get(username=os.environ.get("UI_USER", "demo")))
    seen = set()
    for name, pattern in sorted(patterns(get_resolver()), key=lambda entry: entry[0]):
        if name.split(":")[-1] in SKIP:
            continue
        for url in candidates(name, pattern):
            try:
                response = client.get(url)
            except Exception:  # a route that needs more than its id
                break
            if response.status_code != 200:
                continue
            kind = response.get("Content-Type", "")
            body = response.content[:400].lower() if "html" in kind else b""
            if b"<!doctype html" in body and url not in seen:
                seen.add(url)
                print(url)
                for mode in MODES.get(name, []):
                    print(url + mode)
            break


if __name__ == "__main__":
    main()
