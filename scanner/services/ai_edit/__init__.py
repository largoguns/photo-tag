"""Image editing with a paid AI provider (docs/spec/ai-editing-gemini.md).

get_provider() is the only way in: Gemini while it has a key, else None (the engine does
not exist). The tests put a fake provider in with use_provider().
"""

from django.conf import settings

_override = None


def get_provider():
    if _override is not None:
        return _override
    if not settings.GEMINI_API_KEY:
        return None
    from scanner.services.ai_edit.gemini import Gemini

    return Gemini()


def use_provider(provider):
    """For the tests: every call gets `provider` (None to go back to the real one)."""
    global _override
    _override = provider
