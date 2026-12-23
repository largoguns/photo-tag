"""The text AI engine (docs/spec/anecdote-voice-and-question.md, «Motor de texto»): the game
questions of the anecdotes and who is who in a narration.

TEXT_AI_ENGINE says which: «openai» (any OpenAI-compatible endpoint, like OmniRoute and its
free models), «gemini» (Google's text model, inside the paid AI budget) or «off». Every
engine has `name`, `model`, `paid` and text(system, user) → (answer, tokens in, tokens
out, info). Only the worker has the variables; it writes for `web` what is offered.
"""

from django.conf import settings

ENGINES = ("openai", "gemini", "off")
_override = None


class GeminiText:
    """Google's text model behind the common signature; it costs (inside the budget)."""

    name = "gemini"
    paid = True

    def __init__(self, provider=None, max_tokens=None):
        from scanner.services import ai_edit

        self.max_tokens = max_tokens

        self.provider = provider or ai_edit.get_provider()
        self.model = settings.GEMINI_TEXT_MODEL

    def text(self, system, user):
        extra = {"max_tokens": self.max_tokens} if self.max_tokens else {}
        return self.provider.text(system, user, model=self.model, **extra)

    def cost(self, tokens_in, tokens_out):
        return self.provider.text_cost(self.model, tokens_in, tokens_out)

    def fingerprint(self):
        return f"gemini:{self.model}"


def config_problem():
    """Why the configured engine cannot work ("" if it can, or if it is «off»)."""
    engine = (settings.TEXT_AI_ENGINE or "off").strip().lower()
    if engine not in ENGINES:
        return f"TEXT_AI_ENGINE={engine!r} is not one of {', '.join(ENGINES)}"
    if engine == "openai":
        missing = [
            name
            for name in ("TEXT_AI_BASE_URL", "TEXT_AI_API_KEY", "TEXT_AI_MODEL")
            if not getattr(settings, name)
        ]
        if missing:
            return f"TEXT_AI_ENGINE=openai needs {', '.join(missing)}"
    if engine == "gemini" and not settings.GEMINI_API_KEY:
        return "TEXT_AI_ENGINE=gemini needs GEMINI_API_KEY"
    return ""


def get_engine():
    """The text engine, or None (off, or not configured)."""
    if _override is not None:
        return _override
    engine = (settings.TEXT_AI_ENGINE or "off").strip().lower()
    if engine == "off" or config_problem():
        return None
    if engine == "openai":
        from scanner.services.text_ai.openai_compatible import OpenAICompatible

        return OpenAICompatible()
    return GeminiText()


def use_engine(engine):
    """For the tests: every call gets `engine` (None to go back to the configured one)."""
    global _override
    _override = engine
