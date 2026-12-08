"""The instructions of «Editar con IA» (docs/spec/external-versions.md, «El panel»).

In Spanish (they are pasted in a chat the administrator reads), versioned: PROMPT_VERSION
goes into the options of a version uploaded after using the panel. What is edited in the
panel's box is only for that time.
"""

PROMPT_VERSION = 1
MAX_HINT = 200

RESTORE = (
    "Restaura esta fotografía antigua. Corrige solo sus defectos: arañazos, polvo, manchas, "
    "roturas, pliegues, zonas desvaídas y falta de nitidez. No cambies nada más. Mantén "
    "exactamente el mismo encuadre, la misma proporción y el mismo tamaño que la original, "
    "sin recortar, sin girar y sin añadir bordes. No inventes ni añadas detalles, personas ni "
    "objetos, y no modifiques caras, expresiones, peinados, ropa ni posturas. Si la foto es en "
    "blanco y negro o sepia, mantenla así. Devuélveme solo la imagen restaurada."
)

COLORIZE = (
    "Ahora colorea la imagen restaurada que acabas de generar. Usa colores realistas y "
    "propios de la época de la foto, con tonos de piel naturales. Cambia solo el color: "
    "mantén exactamente el mismo encuadre, la misma proporción y el mismo tamaño, y no "
    "modifiques ningún detalle, cara ni forma. Devuélveme solo la imagen coloreada."
)


def clean_hint(hint):
    return " ".join(str(hint or "").split())[:MAX_HINT]


def colorize(hint=""):
    """The instructions of step 2, with the colour hint at the end."""
    hint = clean_hint(hint)
    return f"{COLORIZE} Datos de color: {hint}" if hint else COLORIZE
