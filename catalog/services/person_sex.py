"""Deducing the sex of a person from the treatment and the first name (family-tree.md,
people.md «Sexo»). Local and free: no name leaves the server unless PERSON_SEX_AI=gemini.

`guess(person) -> (sex, source, confidence)`, the first rule that answers wins:
1. the treatment («Tita», «Abuelo», «Doña»…), in `honorific` or at the start of the name;
2. the first word of the name, in the INE list (`catalog/data/first_names_es.csv`) when
   95 % or more of its holders share a sex, or in the diminutives INE does not have.
A sex set by hand (`sex_source="manual"`) is never overwritten.
"""

import csv
import json
import logging
import re
import unicodedata
from functools import cache
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger("catalog")

FEMALE, MALE = "female", "male"
HONORIFIC, NAMES, AI, MANUAL = "honorific", "names", "ai", "manual"
THRESHOLD = 0.95
NAMES_CSV = Path(__file__).resolve().parents[1] / "data" / "first_names_es.csv"
AI_OPERATION = "person_sex"
AI_BATCH = 100

TREATMENTS = {
    **dict.fromkeys(("tia", "tita", "abuela", "yaya", "mama", "doña", "sor"), FEMALE),
    **dict.fromkeys(("tio", "tito", "abuelo", "yayo", "papa", "don", "fray"), MALE),
}
# Common diminutives and short forms that INE does not list (it records the full name).
DIMINUTIVES = {
    **dict.fromkeys(
        "toñi charo lola loli merche maribel pepa pepi conchi puri mari pili encarni reme nati"
        " inma maite marisa marisol chelo chon rosi susi tere maripaz mariluz chari lourdes"
        " paqui manoli juani fini angustias".split(),
        FEMALE,
    ),
    **dict.fromkeys(
        "paco paquito pepe pepito manolo quique nacho chema curro pancho juanjo juanma"
        " josemi lolo nando fede rafa santi javi dani isra nico edu toni chimo kike"
        " txema".split(),
        MALE,
    ),
}
# Names the family uses for both sexes, whatever the share says: left «Sin indicar».
MIXED = {"trinidad", "reyes", "rosario", "amparo", "cruz", "guadalupe"}


def name_key(text):
    """«María José» → «maria jose»: lower case, without accents but with «ñ»."""
    text = unicodedata.normalize("NFKD", str(text).strip().lower().replace("ñ", "\0"))
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("\0", "ñ")
    return " ".join(re.sub(r"[^\wñ' -]", " ", text).split())


@cache
def _names():
    """{name: (female, male)} from the INE list; also without «ñ» when that is unique."""
    table = {}
    with NAMES_CSV.open(encoding="utf-8") as handle:
        rows = csv.DictReader(line for line in handle if not line.startswith("#"))
        for row in rows:
            table[row["name"]] = (int(row["female"]), int(row["male"]))
    for name, counts in list(table.items()):
        if "ñ" in name:
            table.setdefault(name.replace("ñ", "n"), counts)
    return table


def _by_name(word):
    """(sex, confidence) of a first name, or ("", 0)."""
    if not word or word in MIXED:
        return "", 0.0
    if word in DIMINUTIVES:
        return DIMINUTIVES[word], 1.0
    female, male = _names().get(word, (0, 0))
    total = female + male
    if not total:
        return "", 0.0
    for sex, count in ((FEMALE, female), (MALE, male)):
        if count / total >= THRESHOLD:
            return sex, round(count / total, 3)
    return "", round(max(female, male) / total, 3)


def guess(person):
    """(sex, source, confidence) from the treatment, then the first name; ("", "", 0)."""
    words = name_key(person.display_name).split()
    honorific = name_key(person.honorific).split()
    for word in [*honorific[:1], *words[:1]]:
        if word in TREATMENTS:
            return TREATMENTS[word], HONORIFIC, 1.0
    if words and words[0] in TREATMENTS:  # «Tita Toñi» typed as the name
        words = words[1:]
    sex, confidence = _by_name(words[0] if words else "")
    return (sex, NAMES, confidence) if sex else ("", "", confidence)


def fill(person):
    """On saving a new person: the deduced sex, unless it has one or it was set by hand."""
    if person.sex or person.sex_source == MANUAL:
        return
    sex, source, _confidence = guess(person)
    if sex:
        person.sex, person.sex_source = sex, source


def run(apply=False, persons=None):
    """`person_sex_guess`: deduce the sex of the persons without one (an AI suggestion
    included). Never touches a manual one. → {"sources": Counter-like dict, "undecided":
    [persons]}; with `apply`, saved (a rule wins over an AI suggestion)."""
    from django.db.models import Q

    from catalog.models import Person

    persons = persons if persons is not None else Person.objects.active()
    sources, undecided = {HONORIFIC: 0, NAMES: 0}, []
    pending = persons.filter(Q(sex="") | Q(sex_source=AI)).exclude(sex_source=MANUAL)
    for person in pending.order_by("display_name"):
        sex, source, _confidence = guess(person)
        if not sex:
            undecided.append(person)
            continue
        sources[source] += 1
        if apply:
            Person.objects.filter(pk=person.pk).update(sex=sex, sex_source=source)
    return {"sources": sources, "undecided": undecided}


# --- Optional AI (off by default) ---------------------------------------------------------


def ai_engine():
    """The engine for PERSON_SEX_AI, or None when it is off. Only the paid Gemini engine:
    a list of names of a family is personal data, never for free or shared providers."""
    wanted = (getattr(settings, "PERSON_SEX_AI", "") or "").strip().lower()
    if not wanted:
        return None
    if wanted != "gemini":
        raise ImproperlyConfigured(f"PERSON_SEX_AI={wanted!r}: only «gemini» is allowed")
    from scanner.services import text_ai as engines

    engine = engines.get_engine()
    if engine is None or getattr(engine, "name", "") != "gemini":
        raise ImproperlyConfigured("PERSON_SEX_AI=gemini needs TEXT_AI_ENGINE=gemini configured")
    return engine


AI_PROMPT = (
    "You get a JSON list of Spanish first names. Answer only a JSON object that maps each "
    'name to "female", "male" or "unknown" (use "unknown" when the name is used for both).'
)


def ai_suggest(persons):
    """Ask Gemini about the first words of `persons` still undecided (nothing else is
    sent) and save the answers as suggestions (`sex_source="ai"`, never applied).
    → how many suggestions were saved."""
    from catalog.models import Person
    from catalog.services import text_ai

    engine = ai_engine()
    if engine is None or not persons:
        return 0
    by_word = {}
    for person in persons:
        words = name_key(person.display_name).split()
        if words and words[0] in TREATMENTS:
            words = words[1:]
        if words:
            by_word.setdefault(words[0], []).append(person)
    saved = 0
    words = sorted(by_word)
    for start in range(0, len(words), AI_BATCH):
        batch = words[start : start + AI_BATCH]
        try:
            answer = text_ai.ask(engine, AI_PROMPT, json.dumps(batch), AI_OPERATION)
            data = json.loads(answer.text.strip().removeprefix("```json").strip("`\n "))
        except (text_ai.Stop, ValueError) as exc:
            logger.info("event=person_sex_ai_skipped reason=%s", getattr(exc, "reason", "json"))
            continue
        for word in batch:
            sex = data.get(word) if isinstance(data, dict) else None
            if sex not in (FEMALE, MALE):
                continue
            for person in by_word[word]:
                Person.objects.filter(pk=person.pk, sex="").exclude(sex_source=MANUAL).update(
                    sex=sex, sex_source=AI
                )
                saved += 1
    return saved
