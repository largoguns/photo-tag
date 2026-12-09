"""Fixed instructions for the image-editing provider (docs/spec/ai-editing-gemini.md,
«Instrucciones»), and the only source of them: the panel «Editar con IA»
(catalog/services/external_prompts.py, docs/spec/external-versions.md) uses the same texts.

Word for word the two texts proven by hand in Gemini's chat, and nothing else: no extra
sentence and nothing of the catalogue (names, dates, places). The only addition is the
administrator's optional colour hint, and only when one is written. Versioned:
PROMPT_VERSION goes into the version's options.

Restoring and colorizing «a la vez» is the chat's conversation: the second request carries
the first one (the photo, RESTORE_TEXT and the model's answer as it came) and then
COLORIZE_STEP_TWO (catalog/services/ai_edit_jobs.py). Colorizing without that conversation
(a photo or a restored version that did not come from it) sends COLORIZE_TEXT.
"""

from scanner.services.ai_edit.base import COLORIZE, RESTORE

PROMPT_VERSION = 3
MAX_HINT = 200

RESTORE_TEXT = (
    "Restaura esta fotografía antigua. Corrige solo sus defectos: arañazos, polvo, manchas, "
    "roturas, pliegues, zonas desvaídas y falta de nitidez. No cambies nada más. Mantén "
    "exactamente el mismo encuadre, la misma proporción y el mismo tamaño que la original, "
    "sin recortar, sin girar y sin añadir bordes. No inventes ni añadas detalles, personas ni "
    "objetos, y no modifiques caras, expresiones, peinados, ropa ni posturas. Si la foto es en "
    "blanco y negro o sepia, mantenla así. Devuélveme solo la imagen restaurada."
)

_COLORIZE_BODY = (
    "Usa colores realistas y propios de la época de la foto, con tonos de piel naturales. "
    "Cambia solo el color: mantén exactamente el mismo encuadre, la misma proporción y el "
    "mismo tamaño, y no modifiques ningún detalle, cara ni forma. Devuélveme solo la imagen "
    "coloreada."
)
# Step 2 of the chat, after the restoration in the same conversation.
COLORIZE_STEP_TWO = "Ahora colorea la imagen restaurada que acabas de generar. " + _COLORIZE_BODY
# On its own, with the photo (or a restored version) in the same request.
COLORIZE_TEXT = "Colorea esta fotografía. " + _COLORIZE_BODY

_HINT = " Datos de color: {hint}"


def clean_hint(hint):
    """The administrator's colour hint: one line, at most MAX_HINT characters."""
    return " ".join(str(hint or "").split())[:MAX_HINT]


def with_hint(text, hint=""):
    hint = clean_hint(hint)
    return text + _HINT.format(hint=hint) if hint else text


def build(operation, hint="", step_two=False):
    """The instructions of one request. The hint only goes with colour; `step_two`: the
    colour request continues the conversation of the restoration."""
    if operation == RESTORE:
        return RESTORE_TEXT
    if operation == COLORIZE:
        return with_hint(COLORIZE_STEP_TWO if step_two else COLORIZE_TEXT, hint)
    raise ValueError(operation)
