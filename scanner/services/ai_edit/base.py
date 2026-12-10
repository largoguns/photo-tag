"""An image-editing provider (docs/spec/ai-editing-gemini.md, «Proveedor de edición de imagen»).

The queue and the interface only talk to this: Gemini is the first provider; another one
(FLUX, Qwen…) implements the same methods and nothing else changes. A provider gets a JPEG
(already framed and without metadata, scanner/services/ai_edit/framing.py) and fixed
instructions (prompts.py), and gives back an image or a typed error.
"""

from dataclasses import dataclass, field

# Operations of one request. «Restaurar y colorear a la vez» (RESTORE_COLORIZE) is not one:
# it is two requests, restore and then colorize the restored photo in the same conversation
# (ai_edit_jobs.py); the name stays for its price and the interface.
RESTORE = "restore"
COLORIZE = "colorize"
RESTORE_COLORIZE = "restore_colorize"
OPERATIONS = (RESTORE, COLORIZE)


class AiEditError(Exception):
    """A typed failure of the provider. Its message never carries the key."""

    pause = False  # the engine pauses (no credit, quota, invalid key)

    def __init__(self, message="", usage=None):
        super().__init__(message)
        self.usage = usage or {}


class Transient(AiEditError):
    """Worth retrying: a network error, a server error, a timeout."""


class Refused(AiEditError):
    """The provider gave no image: its safety filter or another reason."""


class QuotaExceeded(AiEditError):
    """Too many requests, or Google's spending cap reached."""

    pause = True


class NoCredit(AiEditError):
    """No prepaid credit left."""

    pause = True


class AuthError(AiEditError):
    """Invalid or revoked key (or a model that no longer exists)."""

    pause = True


@dataclass
class Request:
    """One image to edit: `key` identifies it in a batch (the job's request key).

    `history`: the earlier turns of the conversation, sent before this one, as the
    provider gave them (Result.turn) or as a user turn ({"role": "user", "jpeg", "text"}).
    With history, `jpeg` may be empty: the new turn is only the text (step 2 of the chat)."""

    key: str
    model: str
    jpeg: bytes
    prompt: str
    aspect_ratio: str
    image_size: str
    history: list = field(default_factory=list)


@dataclass
class Result:
    """What came back for one request: the image (bytes) or an error, and the tokens used
    (`input_tokens`, `output_tokens`) when the provider reports them."""

    image: bytes | None = None
    error: AiEditError | None = None
    usage: dict = field(default_factory=dict)
    images: int = 0  # images in the answer (some batches return and charge several)
    # The model's turn exactly as it came (JSON text of the provider's own format, with its
    # signatures), to continue the conversation later; None if the provider has no such thing.
    turn: str | None = None


# Batch states, provider-independent.
PENDING = "pending"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"
EXPIRED = "expired"
FINISHED = (SUCCEEDED, FAILED, CANCELLED, EXPIRED)


class Provider:
    """The interface. `name` goes into the variants (engine) and the usage rows."""

    name = ""

    def available(self):
        """(True, "") or (False, why)."""
        raise NotImplementedError

    def models(self):
        """{"normal": model id, "max": model id or ""}."""
        raise NotImplementedError

    def price(self, model, size, batch):
        """Estimated USD of one image (output plus input)."""
        raise NotImplementedError

    def cost(self, model, usage, batch):
        """Real USD from the reported tokens, or None without them."""
        raise NotImplementedError

    def edit(self, request):
        """One immediate request → Result (raises AiEditError)."""
        raise NotImplementedError

    def submit_batch(self, requests):
        """Send a batch of requests (one model) → the provider's batch id."""
        raise NotImplementedError

    def poll_batch(self, batch_id):
        """→ one of the batch states above."""
        raise NotImplementedError

    def fetch_batch(self, batch_id):
        """→ {request key: Result} of a finished batch."""
        raise NotImplementedError

    def cancel_batch(self, batch_id):
        raise NotImplementedError

    def text(self, system, user, model=None):
        """A short text answer → (text, input tokens, output tokens, info) (raises
        AiEditError). `model`: the text model (GEMINI_TEXT_MODEL by default)."""
        raise NotImplementedError

    def text_cost(self, model, input_tokens, output_tokens):
        """USD of a text request from its tokens."""
        raise NotImplementedError

    def check(self):
        """A free call (list the models) → the model ids it can see; AiEditError if not."""
        raise NotImplementedError
