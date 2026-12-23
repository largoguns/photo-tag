"""Gemini («Nano Banana») as an image-editing provider (docs/spec/ai-editing-gemini.md).

The official `google-genai` SDK, only in the worker (the key lives there). Immediate
requests use generate_content; the night queue uses the Batch API (half price), with the
requests inline when they fit under its size limit, else a JSONL uploaded with the Files
API. Every error becomes a typed one of base.py, with the key taken out of its message.
"""

import base64
import json
import logging
import tempfile
from pathlib import Path

from django.conf import settings

from scanner.services.ai_edit import base

logger = logging.getLogger("scanner")

# USD per image of output by size, and per million tokens of input and output, from
# https://ai.google.dev/gemini-api/docs/pricing (December 2026). GEMINI_PRICES (JSON, by
# model) replaces any of them if Google changes its prices.
PRICES = {
    "gemini-3.1-flash-image": {
        "1K": 0.067,
        "2K": 0.101,
        "4K": 0.151,
        "input_per_m": 0.50,
        "output_per_m": 60.0,
    },
    "gemini-3-pro-image": {
        "1K": 0.134,
        "2K": 0.134,
        "4K": 0.24,
        "input_per_m": 2.00,
        "output_per_m": 120.0,
    },
    # The text model of the anecdotes' game questions (docs/spec/
    # anecdote-voice-and-question.md), checked on the pricing page on 2026-12-09.
    "gemini-3.1-flash-lite": {"input_per_m": 0.25, "output_per_m": 1.50},
}
TEXT_MAX_TOKENS = 200  # a question, or the short JSON of who is who in a narration
BATCH_DISCOUNT = 0.5
INPUT_TOKENS = 1400  # an image (about 1,120 tokens) plus the instructions
INLINE_LIMIT = 18 * 1024 * 1024  # the Batch API takes inline requests up to 20 MB

STATES = {
    "JOB_STATE_PENDING": base.PENDING,
    "JOB_STATE_QUEUED": base.PENDING,
    "JOB_STATE_RUNNING": base.RUNNING,
    "JOB_STATE_UPDATING": base.RUNNING,
    "JOB_STATE_PAUSED": base.RUNNING,
    "JOB_STATE_CANCELLING": base.RUNNING,
    "JOB_STATE_SUCCEEDED": base.SUCCEEDED,
    "JOB_STATE_PARTIALLY_SUCCEEDED": base.SUCCEEDED,
    "JOB_STATE_FAILED": base.FAILED,
    "JOB_STATE_CANCELLED": base.CANCELLED,
    "JOB_STATE_EXPIRED": base.EXPIRED,
}


def prices():
    table = {model: dict(row) for model, row in PRICES.items()}
    try:
        extra = json.loads(settings.GEMINI_PRICES) if settings.GEMINI_PRICES else {}
    except ValueError:
        logger.warning("event=gemini_prices_invalid")
        extra = {}
    for model, row in (extra if isinstance(extra, dict) else {}).items():
        if isinstance(row, dict):
            table.setdefault(model, {}).update(
                {key: float(value) for key, value in row.items() if _number(value)}
            )
    return table


def _number(value):
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _row(model):
    table = prices()
    if model in table:
        return table[model]
    # A newer id of the same family (e.g. «gemini-3.1-flash-image-002»): its base prices.
    for name, row in table.items():
        if model.startswith(name):
            return row
    return table["gemini-3-pro-image" if "pro" in model else "gemini-3.1-flash-image"]


def _text_row(model):
    table = prices()
    if model in table:
        return table[model]
    for name, row in table.items():
        if model.startswith(name):
            return row
    return table["gemini-3.1-flash-lite"]


def scrub(text):
    """The message of an error, never with the key in it."""
    text = str(text or "")
    key = settings.GEMINI_API_KEY
    if key:
        text = text.replace(key, "***")
    return text[:500]


def classify(exc):
    """A typed error (base.py) from whatever the SDK or the network raised."""
    from google.genai import errors

    if isinstance(exc, base.AiEditError):
        return exc
    if isinstance(exc, errors.APIError):
        code = getattr(exc, "code", 0) or 0
        status = str(getattr(exc, "status", "") or "")
        message = scrub(getattr(exc, "message", "") or exc)
        lowered = f"{status} {message}".lower()
        if any(word in lowered for word in ("credit", "billing", "prepay", "balance")):
            return base.NoCredit(message)
        if code in (401, 403) or "api key" in lowered or "permission" in lowered:
            return base.AuthError(message)
        if code == 404:
            return base.AuthError(message or "model not found")
        if code == 429 or "resource_exhausted" in lowered or "quota" in lowered:
            return base.QuotaExceeded(message)
        if code >= 500:
            return base.Transient(message)
        return base.Refused(message)
    name = type(exc).__name__.lower()
    if "timeout" in name or "connect" in name or "network" in name or isinstance(exc, OSError):
        return base.Transient(scrub(exc))
    return base.Transient(scrub(exc))


def _usage(metadata):
    if metadata is None:
        return {}
    get = metadata.get if isinstance(metadata, dict) else lambda k: getattr(metadata, k, None)
    usage = {
        "input_tokens": get("prompt_token_count") or get("promptTokenCount") or 0,
        # The thinking is charged as output too.
        "output_tokens": (get("candidates_token_count") or get("candidatesTokenCount") or 0)
        + (get("thoughts_token_count") or get("thoughtsTokenCount") or 0),
    }
    return {key: int(value) for key, value in usage.items() if value}


def _turn_json(content):
    """The model's turn as it came (every part and signature), as JSON text: what a later
    request of the same conversation sends back. None if it cannot be kept."""
    if content is None:
        return None
    try:
        if isinstance(content, dict):
            from google.genai import types

            content = types.Content.model_validate_json(json.dumps(content))
        return content.model_dump_json(exclude_none=True)
    except Exception:  # an odd answer: the version is still made, without the conversation
        logger.warning("event=ai_edit_turn_unreadable")
        return None


def parse_response(response):
    """Result of a GenerateContentResponse (an SDK object)."""
    usage = _usage(getattr(response, "usage_metadata", None))
    images = []
    reasons = []
    turn = None
    for candidate in getattr(response, "candidates", None) or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            data = getattr(getattr(part, "inline_data", None), "data", None)
            if data and not getattr(part, "thought", None):
                images.append(data if isinstance(data, bytes) else base64.b64decode(data))
                if turn is None:
                    turn = _turn_json(content)
        reason = getattr(candidate, "finish_reason", None)
        if reason is not None:
            reasons.append(str(getattr(reason, "value", reason)))
    if images:
        return base.Result(image=images[0], usage=usage, images=len(images), turn=turn)
    feedback = getattr(response, "prompt_feedback", None)
    blocked = getattr(feedback, "block_reason", None)
    if blocked is not None:
        reasons.append(str(getattr(blocked, "value", blocked)))
    why = ", ".join(reasons) or "no image"
    return base.Result(error=base.Refused(why, usage), usage=usage)


def parse_json_response(data):
    """Result of a response of a batch file (JSON, camelCase or snake_case)."""
    usage = _usage(data.get("usageMetadata") or data.get("usage_metadata"))
    images, reasons = [], []
    turn = None
    for candidate in data.get("candidates") or []:
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data") or {}
            if inline.get("data") and not part.get("thought"):
                images.append(base64.b64decode(inline["data"]))
                if turn is None:
                    turn = _turn_json(content)
        if candidate.get("finishReason") or candidate.get("finish_reason"):
            reasons.append(str(candidate.get("finishReason") or candidate.get("finish_reason")))
    if images:
        return base.Result(image=images[0], usage=usage, images=len(images), turn=turn)
    feedback = data.get("promptFeedback") or data.get("prompt_feedback") or {}
    if feedback.get("blockReason") or feedback.get("block_reason"):
        reasons.append(str(feedback.get("blockReason") or feedback.get("block_reason")))
    return base.Result(error=base.Refused(", ".join(reasons) or "no image", usage), usage=usage)


class Gemini(base.Provider):
    name = "gemini"

    def __init__(self, api_key=None):
        self.api_key = api_key if api_key is not None else settings.GEMINI_API_KEY
        self._client = None

    # --- configuration ------------------------------------------------------------------

    def available(self):
        if not self.api_key:
            return False, "no key"
        return True, ""

    def models(self):
        return {"normal": settings.GEMINI_MODEL, "max": settings.GEMINI_MODEL_PRO or ""}

    def price(self, model, size, batch):
        row = _row(model)
        image = row.get(size) or row.get("2K") or 0.0
        total = image + INPUT_TOKENS * row.get("input_per_m", 0.0) / 1_000_000
        return round(total * (BATCH_DISCOUNT if batch else 1.0), 4)

    def cost(self, model, usage, batch):
        if not usage or not usage.get("output_tokens"):
            return None
        row = _row(model)
        total = (
            usage.get("input_tokens", 0) * row.get("input_per_m", 0.0)
            + usage["output_tokens"] * row.get("output_per_m", 0.0)
        ) / 1_000_000
        return round(total * (BATCH_DISCOUNT if batch else 1.0), 4)

    # --- the SDK --------------------------------------------------------------------------

    @property
    def client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    @staticmethod
    def _config(request):
        from google.genai import types

        return types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(
                aspect_ratio=request.aspect_ratio, image_size=request.image_size
            ),
        )

    @staticmethod
    def _contents(request):
        """The conversation of a request: its history (the user turns as image and text, the
        model's turns exactly as they came, signatures included) and then the new turn."""
        from google.genai import types

        def user(jpeg, text):
            parts = [types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")] if jpeg else []
            return types.Content(role="user", parts=[*parts, types.Part.from_text(text=text)])

        contents = []
        for turn in request.history:
            if isinstance(turn, str):
                contents.append(types.Content.model_validate_json(turn))
            else:
                contents.append(user(turn.get("jpeg"), turn["text"]))
        contents.append(user(request.jpeg, request.prompt))
        return contents

    @staticmethod
    def _size(request):
        """About the bytes of a request inside a batch."""
        history = sum(
            len(turn) if isinstance(turn, str) else len(turn.get("jpeg") or b"") * 4 // 3
            for turn in request.history
        )
        return len(request.jpeg) * 4 // 3 + len(request.prompt) + history

    def text_cost(self, model, input_tokens, output_tokens):
        row = _text_row(model)
        total = (
            input_tokens * row.get("input_per_m", 0.0)
            + output_tokens * row.get("output_per_m", 0.0)
        ) / 1_000_000
        return round(total, 6)

    def text(self, system, user, model=None, max_tokens=TEXT_MAX_TOKENS):
        """A short text answer (the text engine with TEXT_AI_ENGINE=gemini): `system` as the
        system instruction, the least thinking the model allows and a short output.
        → (text, input tokens, output tokens, info)."""
        from google.genai import types

        model = model or settings.GEMINI_TEXT_MODEL
        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max_tokens,
            thinking_config=types.ThinkingConfig(thinking_level="minimal"),
        )
        try:
            response = self.client.models.generate_content(
                model=model, contents=user, config=config
            )
        except Exception as exc:
            raise classify(exc) from None
        usage = _usage(getattr(response, "usage_metadata", None))
        answer = ""
        for candidate in getattr(response, "candidates", None) or []:
            content = getattr(candidate, "content", None)
            for part in getattr(content, "parts", None) or []:
                if getattr(part, "text", None) and not getattr(part, "thought", None):
                    answer += part.text
            if answer:
                break
        if not answer.strip():
            raise base.Refused("no text", usage)
        tokens_in, tokens_out = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
        return answer.strip(), tokens_in, tokens_out, {"model": model}

    def edit(self, request):
        try:
            response = self.client.models.generate_content(
                model=request.model, contents=self._contents(request), config=self._config(request)
            )
        except Exception as exc:
            raise classify(exc) from None
        result = parse_response(response)
        if result.error is not None:
            raise result.error
        return result

    def submit_batch(self, requests):
        from google.genai import types

        if not requests:
            raise ValueError("an empty batch")
        model = requests[0].model
        size = sum(self._size(request) for request in requests)
        try:
            if size < INLINE_LIMIT:
                source = [
                    types.InlinedRequest(
                        contents=self._contents(request),
                        config=self._config(request),
                        metadata={"key": request.key},
                    )
                    for request in requests
                ]
            else:
                source = self._upload(requests)
            job = self.client.batches.create(
                model=model, src=source, config={"display_name": "phototag"}
            )
        except Exception as exc:
            raise classify(exc) from None
        return job.name

    def _upload(self, requests):
        from google.genai import types

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "requests.jsonl"
            with path.open("w") as handle:
                for request in requests:
                    line = {
                        "key": request.key,
                        "request": {
                            "contents": [
                                json.loads(content.model_dump_json(exclude_none=True))
                                for content in self._contents(request)
                            ],
                            "generation_config": {
                                "response_modalities": ["IMAGE"],
                                "image_config": {
                                    "aspect_ratio": request.aspect_ratio,
                                    "image_size": request.image_size,
                                },
                            },
                        },
                    }
                    handle.write(json.dumps(line) + "\n")
            uploaded = self.client.files.upload(
                file=str(path),
                config=types.UploadFileConfig(display_name="phototag", mime_type="jsonl"),
            )
        return uploaded.name

    def poll_batch(self, batch_id):
        try:
            job = self.client.batches.get(name=batch_id)
        except Exception as exc:
            raise classify(exc) from None
        state = getattr(job.state, "name", str(job.state))
        return STATES.get(state, base.RUNNING)

    def fetch_batch(self, batch_id):
        try:
            job = self.client.batches.get(name=batch_id)
            destination = job.dest
            results = {}
            if destination is not None and destination.inlined_responses:
                for item in destination.inlined_responses:
                    key = (item.metadata or {}).get("key", "")
                    if item.error is not None:
                        message = scrub(getattr(item.error, "message", item.error))
                        results[key] = base.Result(error=base.Refused(message))
                    else:
                        results[key] = parse_response(item.response)
            elif destination is not None and destination.file_name:
                content = self.client.files.download(file=destination.file_name)
                for line in bytes(content).decode().splitlines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    key = data.get("key", "")
                    if data.get("error"):
                        message = scrub((data["error"] or {}).get("message", "error"))
                        results[key] = base.Result(error=base.Refused(message))
                    else:
                        results[key] = parse_json_response(data.get("response") or {})
        except Exception as exc:
            raise classify(exc) from None
        return results

    def cancel_batch(self, batch_id):
        try:
            self.client.batches.cancel(name=batch_id)
        except Exception as exc:
            raise classify(exc) from None

    def check(self):
        """Listing the models is free: it proves the key and says what it can see."""
        try:
            names = [model.name for model in self.client.models.list()]
        except Exception as exc:
            raise classify(exc) from None
        return [name.removeprefix("models/") for name in names]
