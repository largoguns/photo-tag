"""Any OpenAI-compatible chat endpoint as the text engine, like OmniRoute and its free
models (docs/spec/anecdote-voice-and-question.md, «Motor de texto»).

POST {TEXT_AI_BASE_URL}/chat/completions with a system and a user message. Standard library
only. The key never reaches a log, an error message or the database; neither does what is
sent. Errors become the typed ones of scanner/services/ai_edit/base.py.
"""

import json
import logging
import urllib.error
import urllib.request

from django.conf import settings

from scanner.services.ai_edit import base

logger = logging.getLogger("scanner")

MAX_TOKENS = 600  # GPT OSS reasons first: with less, the answer can come back empty
TEMPERATURE = 0.7
USER_AGENT = "PhotoTag/1.0"  # OmniRoute answers 403 to Python-urllib's own
INFO_HEADERS = ("x-omniroute-provider", "x-omniroute-model", "x-omniroute-response-cost")
_no_reasoning = set()  # models that refused reasoning_effort, for this process


class ConfigError(base.AiEditError):
    """A configuration problem on the other side (a model it does not have): pause."""

    pause = True


class OpenAICompatible:
    name = "openai"
    paid = False

    def __init__(
        self,
        base_url=None,
        api_key=None,
        model=None,
        effort=None,
        timeout=None,
        max_tokens=MAX_TOKENS,
    ):
        self.max_tokens = max_tokens
        self.base_url = (base_url if base_url is not None else settings.TEXT_AI_BASE_URL).rstrip(
            "/"
        )
        self.api_key = api_key if api_key is not None else settings.TEXT_AI_API_KEY
        self.model = model if model is not None else settings.TEXT_AI_MODEL
        self.effort = effort if effort is not None else settings.TEXT_AI_REASONING_EFFORT
        self.timeout = timeout if timeout is not None else settings.TEXT_AI_TIMEOUT

    def fingerprint(self):
        return f"openai:{self.model}"

    def cost(self, tokens_in, tokens_out):
        return 0.0

    def _scrub(self, text):
        text = str(text or "")
        if self.api_key:
            text = text.replace(self.api_key, "***")
        return text[:300]

    def _body(self, system, user, effort):
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": TEMPERATURE,
            "max_tokens": self.max_tokens,
        }
        if effort:
            body["reasoning_effort"] = effort
        return body

    def _post(self, body):
        request = urllib.request.Request(  # noqa: S310 (the configured endpoint)
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
            return response.read().decode(), dict(response.headers.items())

    def text(self, system, user):
        """→ (answer, tokens in, tokens out, info). Raises a typed AiEditError."""
        effort = "" if self.model in _no_reasoning else (self.effort or "")
        try:
            try:
                raw, headers = self._post(self._body(system, user, effort))
            except urllib.error.HTTPError as exc:
                detail = self._scrub(exc.read().decode(errors="replace") if exc.fp else exc)
                exc.phototag_detail = detail
                if exc.code == 400 and effort and "reasoning_effort" in detail:
                    _no_reasoning.add(self.model)  # once without it, and remembered
                    raw, headers = self._post(self._body(system, user, ""))
                else:
                    raise
        except urllib.error.HTTPError as exc:
            raise self._error(exc) from None
        except (TimeoutError, OSError) as exc:
            raise base.Transient(self._scrub(f"{type(exc).__name__}: {exc}")) from None
        try:
            data = json.loads(raw)
        except ValueError:
            logger.warning("event=text_ai_unreadable body=%s", self._scrub(raw))
            raise base.Transient("unreadable answer") from None
        usage = data.get("usage") or {}
        choices = data.get("choices") or [{}]
        answer = str(((choices[0] or {}).get("message") or {}).get("content") or "").strip()
        lowered = {key.lower(): value for key, value in headers.items()}
        info = {key: lowered[key] for key in INFO_HEADERS if lowered.get(key)}
        if data.get("model"):
            info["model"] = data["model"]
        if not answer:
            raise base.Refused("empty", usage)
        tokens_in = int(usage.get("prompt_tokens") or 0)
        tokens_out = int(usage.get("completion_tokens") or 0)
        return answer, tokens_in, tokens_out, info

    def _error(self, exc):
        detail = getattr(exc, "phototag_detail", None)
        if detail is None:
            try:
                detail = self._scrub(exc.read().decode(errors="replace") if exc.fp else "")
            except Exception:  # an unreadable body: the code says enough
                detail = ""
        logger.warning("event=text_ai_http_error status=%s body=%s", exc.code, detail)
        if exc.code in (401, 403):
            return base.AuthError(
                f"OmniRoute ha rechazado la clave (HTTP {exc.code}). Revisa TEXT_AI_API_KEY y "
                "los permisos de la clave."
            )
        if exc.code == 429 or exc.code >= 500:
            return base.Transient(f"HTTP {exc.code}")
        if exc.code in (400, 404) and "model" in detail.lower():
            return ConfigError(detail or f"HTTP {exc.code}")
        return base.Refused(detail or f"HTTP {exc.code}")
