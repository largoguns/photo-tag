"""Fixed instructions for the image-editing provider (docs/spec/ai-editing-gemini.md,
«Instrucciones»). In English, versioned: PROMPT_VERSION goes into the variant's options so a
version can be told apart after the instructions change. Nothing of the catalogue (names,
dates, places) ever goes in: only the administrator's optional colour hint."""

from scanner.services.ai_edit.base import COLORIZE, RESTORE, RESTORE_COLORIZE

PROMPT_VERSION = 1
MAX_HINT = 200

_KEEP = (
    "Do not change faces, expressions, hairstyles, clothing, poses or the framing. "
    "Do not add or remove people or objects. Keep the same composition and the look of a "
    "photograph of its time. Return only the edited photo, with nothing else around it."
)

_RESTORE = (
    "Restore this old photograph: repair scratches, tears, cracks, dust, spots, stains and "
    "fading, and recover sharpness and contrast."
)

_RESTORE_MONOCHROME = (
    " The photograph is black and white (or sepia): keep it so. Restoring does not colorize."
)

_COLORIZE = (
    "Colorize this black and white photograph with realistic colours of the time it was "
    "taken and natural skin tones. Change nothing but the colour."
)

_HINT = " Colour information from the family: {hint}"


def clean_hint(hint):
    """The administrator's colour hint: one line, at most MAX_HINT characters."""
    return " ".join(str(hint or "").split())[:MAX_HINT]


def build(operation, monochrome=False, hint=""):
    """The instructions of an operation. The hint only goes with colour."""
    if operation == RESTORE:
        text = _RESTORE + (_RESTORE_MONOCHROME if monochrome else "") + " " + _KEEP
    elif operation == COLORIZE:
        text = _COLORIZE + " " + _KEEP
    elif operation == RESTORE_COLORIZE:
        text = _RESTORE + " " + _COLORIZE + " " + _KEEP
    else:
        raise ValueError(operation)
    hint = clean_hint(hint)
    if hint and operation != RESTORE:
        text += _HINT.format(hint=hint)
    return text
