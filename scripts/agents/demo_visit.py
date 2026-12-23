"""The worker's part of a visit, for ui_check.mjs (docs/spec/visits.md): joins and cuts the
recording for real, with a made-up transcription and answer of the AI (nothing is sent).

    DEMO_VISIT=3 python manage.py shell -c 'exec(open("scripts/agents/demo_visit.py").read())'
"""

import json
import os

from django.conf import settings
from django.utils import timezone

from catalog.models import Visit
from catalog.services import name_mask, visit_processing
from scanner.services import text_ai


class Canned:
    name, model, paid = "demo", "demo", False

    def text(self, _system, _user):
        items = [
            {
                "kind": "date",
                "payload": {"year": 1969, "precision": "year"},
                "quote": "Esto fue en 1969.",
                "confidence": 0.9,
            },
            {
                "kind": "place",
                "payload": {"name": "La huerta de los almendros", "locality": "Córdoba"},
                "quote": "Estábamos en la huerta de los almendros.",
                "confidence": 0.8,
            },
        ]
        return json.dumps(items), 0, 0, {}

    def cost(self, *_tokens):
        return 0


SAID = "Esto fue en 1969. Estábamos en la huerta de los almendros, todos juntos."
settings.STT_URL = "http://demo.invalid"
settings.VISIT_EXTRACTION_ENGINE = "free"
text_ai.use_engine(Canned())
name_mask.use_recogniser(lambda _text: [])
visit_processing.transcribe = lambda _wav, _work: (SAID, 25.0)
visit = Visit.objects.get(pk=int(os.environ["DEMO_VISIT"]))
visit_processing.process(visit)
visit.refresh_from_db()
print(visit.status, timezone.now())
