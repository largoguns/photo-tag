"""Fixed instructions for the image-editing provider (docs/spec/ai-editing-gemini.md,
«Instrucciones»), and the only source of them: the panel «Editar en Gemini»
(catalog/services/external_prompts.py, docs/spec/external-versions.md) uses the same texts.

In Spanish: these are the ones proven in Gemini's chat, which give a faithful result. Each
one says to fix only the defects, to keep the sharpness, grain and blur of the time and not
to retouch faces, against the «synthetic» look. Versioned: PROMPT_VERSION goes into the
version's options so it can be told apart after the instructions change. Nothing of the
catalogue (names, dates, places) ever goes in: only the administrator's optional colour hint.

Restoring and colorizing «a la vez» is two requests, as in the chat: first restore, then
colorize the restored photo (catalog/services/ai_edit_jobs.py).
"""

from scanner.services.ai_edit.base import COLORIZE, RESTORE

PROMPT_VERSION = 2
MAX_HINT = 200

RESTORE_TEXT = (
    "Restaura esta fotografía antigua. Corrige solo sus defectos: arañazos, polvo, manchas, "
    "roturas, pliegues, zonas desvaídas y falta de nitidez. No cambies nada más. Mantén "
    "exactamente el mismo encuadre, la misma proporción y el mismo tamaño que la original, "
    "sin recortar, sin girar y sin añadir bordes. No inventes ni añadas detalles, personas ni "
    "objetos, y no modifiques caras, expresiones, peinados, ropa ni posturas. No aumentes la "
    "nitidez más allá de lo que tenía la foto, no retoques la piel ni embellezcas las caras, y "
    "conserva el grano y el desenfoque propios de la época. Si la foto es en blanco y negro o "
    "sepia, mantenla así. Devuélveme solo la imagen restaurada."
)

# What colorizing asks, after how it starts: the API sends the photo itself («Colorea esta
# fotografía.»); in the panel it is step 2 of the chat, over the image just restored.
_COLORIZE_BODY = (
    "Usa colores realistas y propios de la época de la foto, con tonos de piel naturales. "
    "Cambia solo el color: mantén exactamente el mismo encuadre, la misma proporción y el "
    "mismo tamaño, y no modifiques ningún detalle, cara ni forma. No aumentes la nitidez ni "
    "retoques la piel. Devuélveme solo la imagen coloreada."
)
COLORIZE_TEXT = "Colorea esta fotografía. " + _COLORIZE_BODY
COLORIZE_STEP_TWO = "Ahora colorea la imagen restaurada que acabas de generar. " + _COLORIZE_BODY

_HINT = " Datos de color: {hint}"


def clean_hint(hint):
    """The administrator's colour hint: one line, at most MAX_HINT characters."""
    return " ".join(str(hint or "").split())[:MAX_HINT]


def with_hint(text, hint=""):
    hint = clean_hint(hint)
    return text + _HINT.format(hint=hint) if hint else text


def build(operation, hint=""):
    """The instructions of one request. The hint only goes with colour."""
    if operation == RESTORE:
        return RESTORE_TEXT
    if operation == COLORIZE:
        return with_hint(COLORIZE_TEXT, hint)
    raise ValueError(operation)
