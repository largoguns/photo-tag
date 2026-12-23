"""What every push notification carries (docs/spec/rich-notifications.md).

`kind` decides the icon, badge, vibration and whether it sounds again (templates/pwa/
sw.js); the emoji goes at the start of the title, the only thing every platform shows.
`image` and `actions` are optional: each platform shows what it can, and tapping the
notification always opens its main `url`. Never more than Web Push's ~4 KB: no image
travels inside, only its URL.
"""

import json
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

MAX_BYTES = 3800  # Web Push allows ~4 KB once encrypted: keep a margin
MAX_ACTIONS = 2


@dataclass(frozen=True)
class Kind:
    emoji: str
    title: object  # lazy text
    icon: str  # symbol of static/img/icons.svg, also static/notifications/<icon>.png
    renotify: bool = False
    vibrate: tuple = ()


KINDS = {
    "videos": Kind("🎬", _("Vídeos nuevos"), "movie", renotify=True),
    "birthdays": Kind(
        "🎂", _("Cumpleaños"), "cake", renotify=True, vibrate=(100, 50, 100, 50, 200)
    ),
    "memorial": Kind("🕯️", _("Cumpleaños"), "candle", renotify=True, vibrate=(200,)),
    "questions": Kind("❓", _("Preguntas"), "help"),
    "answers": Kind("💬", _("Respuestas"), "chat"),
    "stories": Kind("🎙️", _("Historias nuevas"), "mic"),
    "anecdotes": Kind("🤫", _("Anécdotas"), "sports_esports"),
    "challenge": Kind("🏆", _("Retos"), "trophy"),
    "new_photos": Kind("📷", _("Fotos nuevas"), "photo_camera"),
    "pending_votes": Kind("🗳️", _("Pendientes de tu voto"), "how_to_vote"),
    "whats_new": Kind("✨", _("Novedades"), "wand_stars", renotify=True),
    "visit": Kind("🎙️", _("Visitas"), "mic", renotify=True),
    "scan": Kind("🖨️", _("Escaneo"), "scanner"),
    "reviews": Kind("🛠️", _("Para revisar"), "build"),
    "resolved": Kind("✅", _("Tus propuestas"), "check_circle"),
    "backup": Kind("🛟", _("Copia de seguridad"), "backup"),
    "restore": Kind("🪄", _("Restauración con IA"), "healing"),
    "test": Kind("🔔", "PhotoTag", "notifications"),
}


def title(kind, text=None):
    """«🎂 Cumpleaños», or the emoji before a title of its own («🎬 Nuevo vídeo: …»)."""
    info = KINDS[kind]
    return f"{info.emoji} {text if text is not None else info.title}"


def action(name, label, url):
    return {"action": name, "title": str(label), "url": url}


def build(kind, body, url, tag=None, *, actions=(), image=None, heading=None):
    """The payload of a notification of `kind`, in the active language."""
    payload = {
        "kind": kind,
        "title": title(kind, heading),
        "body": str(body),
        "url": url,
        "tag": tag or f"phototag-{kind}",
    }
    if image:
        payload["image"] = image
    if actions:
        payload["actions"] = [dict(a) for a in actions[:MAX_ACTIONS]]
    while len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_BYTES:
        if len(payload["body"]) > 40:
            payload["body"] = payload["body"][: len(payload["body"]) * 3 // 4].rstrip() + "…"
        elif "image" in payload:
            del payload["image"]
        else:
            payload.pop("actions", None)
            break
    return payload


def service_worker_kinds():
    """{kind: {icon, badge, renotify, vibrate}} for templates/pwa/sw.js."""
    from django.templatetags.static import static

    return {
        kind: {
            "icon": static(f"notifications/{info.icon}.png"),
            "badge": static(f"notifications/{info.icon}-badge.png"),
            "renotify": info.renotify,
            "vibrate": list(info.vibrate),
        }
        for kind, info in KINDS.items()
    }
