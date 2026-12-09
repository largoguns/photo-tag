"""The instructions of «Editar con IA» (docs/spec/external-versions.md, «El panel»).

The same texts as Google's AI through the API (scanner/services/ai_edit/prompts.py, the
only source): in Spanish, versioned. PROMPT_VERSION goes into the options of a version
uploaded after using the panel. What is edited in the panel's box is only for that time.
"""

from scanner.services.ai_edit import prompts

PROMPT_VERSION = prompts.PROMPT_VERSION
MAX_HINT = prompts.MAX_HINT

RESTORE = prompts.RESTORE_TEXT
COLORIZE = prompts.COLORIZE_STEP_TWO
clean_hint = prompts.clean_hint


def colorize(hint=""):
    """The instructions of step 2, with the colour hint at the end."""
    return prompts.with_hint(COLORIZE, hint)
