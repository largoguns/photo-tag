"""Hiding every person's name before a text leaves the NAS (docs/spec/visits.md, 6.3).

What someone tells in a visit is read by a text AI that never sees a name: each one is
replaced by a token, and the answer, written with the same tokens, is put back here.

- «[YO]»: whoever is telling it.
- «[P12]»: person 12 of the catalogue, by any of their names or nicknames.
- «[N3]»: a name nobody in the catalogue has, or one that several have. It comes from a
  local recogniser (spaCy) and, behind it, from any capitalised word nobody can explain.

Better a place hidden than a name leaked: hiding too much costs little, because everything
is put back. The mapping {token: original} lives in memory and in VisitPhoto.mask_map; it
never goes to a prompt, a log or an error. `leaks` is the last check before sending.
"""

import logging
import re
import unicodedata

from django.conf import settings

from catalog.models import EventType, Location, Person, PersonNickname
from catalog.services import anecdotes, person_sex

logger = logging.getLogger("catalog")

ME = "[YO]"
TOKEN = re.compile(r"\[(?:YO|P\d+|N\d+)\]")
WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")
JOIN = re.compile(r" (?:del? |de l[ao]s? )?")  # «San Antonio», «Virgen del Pino»
FIRST_NAME_MIN = 300  # bearers in the INE list for a word that starts a sentence to be a name


class RecogniserMissing(Exception):
    """The local recogniser is not installed: nothing is sent without it."""


def _fold(text):
    return anecdotes._fold(str(text))[0]


def _set(words):
    return {_fold(word) for word in words.split()}


# Kinship nouns say who someone is to the teller, not their name: they stay.
KIN = _set(
    "papá papi papa mamá mami mama padre madre padres abuelo abuela abuelos abuelito abuelita "
    "yayo yaya yayos bisabuelo bisabuela tío tía tíos tito tita primo prima primos hermano "
    "hermana hermanos hijo hija hijos nieto nieta nietos sobrino sobrina sobrinos cuñado "
    "cuñada suegro suegra suegros marido mujer esposo esposa novio novia padrino madrina "
    "nene nena niño niña niños bebé compadre comadre padrastro madrastra vecino vecina amigo "
    "amiga"
)
# «mi papá», «la abuela»: someone else's, even if a person of the catalogue is «Papá».
DETERMINERS = _set(
    "mi mis tu tus su sus nuestro nuestra nuestros nuestras vuestro vuestra el la los las "
    "un una al del aquel aquella otro otra"
)
TITLES = _set("don doña señor señora señorito señorita sr sra")
# Capitalised for no reason a name would have (the transcription starts a phrase, a
# language, God…).
STOP = _set(
    "a ah ahí ahora al allí anda aquel aquella aquí así aunque ay bien bueno cada casi claro "
    "como con creo cuando de desde después dios donde el ella ellos en entonces era eran eres "
    "es esa ese eso esta estaba estábamos este esto está están fue fueron fui había hace hasta "
    "hay hombre hoy iba íbamos jesús joder la las le les lo los luego madre más me mi mira "
    "mire muy nada ni no nos nosotros o oye para pero perdona por porque pues que qué quién "
    "cuál cómo cuándo dónde cuántos quizá sabes se ser si sí siempre sin sobre su sé también "
    "tampoco tan te tendría tenía tenías toda todo todos tu tú un una unos usted vamos vale "
    "vaya ver y ya yo e u ustedes mis tus sus nuestro nuestra señor señora don doña "
    "español española castellano inglés francés alemán catalán"
)
PLACES = _set(
    "españa andalucía galicia aragón cataluña catalunya extremadura asturias cantabria murcia "
    "navarra canarias baleares mancha castilla euskadi rioja álava albacete alicante almería "
    "ávila badajoz barcelona bilbao burgos cáceres cádiz castellón ceuta córdoba coruña cuenca "
    "gerona girona granada guadalajara guipúzcoa huelva huesca ibiza jaén lérida lleida logroño "
    "lugo madrid málaga mallorca melilla menorca oviedo ourense orense palencia palma pamplona "
    "pontevedra salamanca santander segovia sevilla soria tarragona tenerife teruel toledo "
    "valencia valladolid vigo vitoria vizcaya zamora zaragoza francia italia portugal alemania "
    "suiza inglaterra londres parís roma lisboa europa américa argentina méxico"
)
EVENT_WORDS = _set(
    "navidad navidades nochebuena nochevieja reyes feria carnaval boda bodas comunión bautizo "
    "confirmación cumpleaños santo mili romería verbena vendimia matanza pascua semana santa "
    "corpus aniversario graduación jubilación entierro funeral misa lunes martes miércoles "
    "jueves viernes sábado domingo enero febrero marzo abril mayo junio julio agosto "
    "septiembre octubre noviembre diciembre"
)
KNOWN_WORDS = PLACES | EVENT_WORDS
# Familiar forms that are in no list of names; «Rosita», «Juanito» are worked out.
FAMILIAR = _set(
    "paca toñín lali curra kiko chusa perico isa fali rafi pepín chano goyo carmencita trini "
    "asun joselito manolín milagritos chencho encarnita merceditas angelines nines"
)
SMALL = re.compile(r"(?:it[oa]|ill[oa]|in|ina)$")


# ---------------------------------------------------------------------------
# The local recogniser
# ---------------------------------------------------------------------------

_nlp = None
_override = None


def use_recogniser(function):
    """For the tests: `function(text)` → [(start, end)] of the people (None: the model)."""
    global _override
    _override = function


def recognise(text):
    """[(start, end)] of the people named in `text`. Raises RecogniserMissing."""
    global _nlp
    if _override is not None:
        return _override(text)
    if _nlp is None:
        try:
            import spacy

            _nlp = spacy.load(
                settings.VISIT_NER_MODEL,
                exclude=["morphologizer", "parser", "senter", "attribute_ruler", "lemmatizer"],
            )
        except (ImportError, OSError) as exc:
            raise RecogniserMissing(type(exc).__name__) from None
    return [(ent.start_char, ent.end_char) for ent in _nlp(text).ents if ent.label_ == "PER"]


def release():
    """Forget the model: it takes memory the worker needs for other things."""
    global _nlp
    _nlp = None


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------


def _overlaps(start, end, spans):
    return any(start < other_end and other_start < end for other_start, other_end in spans)


def _starts_sentence(text, start):
    before = text[:start].rstrip(" \t¿¡«\"'“‘(—–-")
    return not before or before[-1] in ".!?…:\n"


class Masker:
    """Masks several texts with the same tokens: the transcript first, then what the photo
    already has, so «Lola» is the same one everywhere."""

    def __init__(self, interviewee=None, present=()):
        """interviewee: «[YO]». present: pks of the people in the photo, who settle which
        «Carmen» is meant when the family has several."""
        self.interviewee = interviewee
        self.present = set(present)
        self.mapping = {}  # {token: original}
        self._unknown = {}  # {folded original: token}
        self._full, self._words = {}, {}  # {folded term: {person pk}}
        self._terms = {}  # {folded term: term as written}
        self._load()

    def _load(self):
        people = {p.pk: p for p in Person.objects.select_related("merged_into")}
        nicknames = {}
        for pk, text in PersonNickname.objects.values_list("person_id", "text"):
            nicknames.setdefault(pk, []).append(text)
        for person in people.values():
            pk = person.resolved().pk
            full = {person.display_name, person.shown_name, *nicknames.get(person.pk, [])}
            full = {_fold(term.strip()) for term in full}
            for term in anecdotes.terms_for(person, nicknames.get(person.pk, [])):
                key = _fold(term)
                if not WORD.search(key):
                    continue  # a nickname that is only an emoji
                self._terms.setdefault(key, term)
                (self._full if key in full else self._words).setdefault(key, set()).add(pk)
        self.places = [
            _fold(place)
            for place in Location.objects.exclude(locality="").values_list("locality", flat=True)
        ]
        self.event_names = [
            _fold(name)
            for name in EventType.objects.filter(is_provisional=False).values_list(
                "name", flat=True
            )
        ]

    # --- Tokens -----------------------------------------------------------------------

    def _person_token(self, pk, surface):
        mine = self.interviewee is not None and pk == self.interviewee.pk
        token = ME if mine else f"[P{pk}]"
        self.mapping.setdefault(token, surface)
        return token

    def _unknown_token(self, surface):
        key = _fold(surface)
        token = self._unknown.get(key)
        if token is None:
            # «Lola», after «Lola Pérez», is the same person.
            same = {t for full, t in self._unknown.items() if key in full.split()}
            if len(same) == 1:
                return same.pop()
            token = f"[N{sum(1 for t in self.mapping if t.startswith('[N')) + 1}]"
            self._unknown[key] = token
            self.mapping[token] = surface
        return token

    def _owner(self, key):
        """(pk of the only person `key` can be or None, whether it is a whole name)."""
        full = key in self._full
        owners = self._full.get(key) or self._words.get(key) or set()
        if len(owners) > 1:
            owners = (owners & self.present) or owners
        return (next(iter(owners)) if len(owners) == 1 else None), full

    # --- Finding ----------------------------------------------------------------------

    def _known(self, text):
        """[(start, end, folded term)] of the names of the catalogue."""
        folded = _fold(text)
        terms = {term for key, term in self._terms.items() if key in folded}
        tokens = [match.span() for match in TOKEN.finditer(text)]
        found = []
        for start, end in anecdotes.spans(text, terms):
            if _overlaps(start, end, tokens):
                continue
            key = _fold(text[start:end])
            if key in KIN and not self._is_name(text, start):
                continue
            found.append((start, end, key))
        return found

    @staticmethod
    def _is_name(text, start):
        """«Papá» is someone's name in «Papá, ¿quién es?», not in «mi papá»."""
        before = WORD.findall(text[:start])
        return text[start].isupper() and not (before and _fold(before[-1]) in DETERMINERS)

    def _people(self, text):
        """[(start, end)] the recogniser takes for people, without «la tía», «don»…"""
        spans = []
        for start, end in recognise(text):
            words = [m for m in WORD.finditer(text, start, end)]
            while words and _fold(words[0].group()) in KIN | DETERMINERS | TITLES:
                words.pop(0)
            while words and _fold(words[-1].group()) in KIN | anecdotes.PARTICLES:
                words.pop()
            if words and not (len(words) == 1 and _fold(words[0].group()) in STOP):
                spans.append((words[0].start(), words[-1].end()))
        return spans

    def _explained(self, text):
        """Spans of the places and events everyone knows."""
        folded, positions = anecdotes._fold(text)
        spans = []
        for phrase in {p for p in self.places + self.event_names if p and p in folded}:
            for match in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", folded):
                spans.append((positions[match.start()], positions[match.end() - 1] + 1))
        return spans

    def _unexplained(self, text, taken):
        """The safety net: capitalised words that nothing explains, joined when they go
        together («San Antonio»)."""
        explained = self._explained(text)
        found = []
        for match in WORD.finditer(text):
            start, end = match.span()
            key = _fold(match.group())
            if not text[start].isupper() or len(key) < 2 or key in STOP | KIN | KNOWN_WORDS:
                continue
            if _overlaps(start, end, taken) or _overlaps(start, end, explained):
                continue
            if _starts_sentence(text, start) and not self._first_name(match.group()):
                continue
            if found and JOIN.fullmatch(text[found[-1][1] : start]):
                found[-1] = (found[-1][0], end)
                continue
            found.append((start, end))
        return found

    @staticmethod
    def _first_name(word):
        word = person_sex.name_key(word)
        stem = SMALL.sub("", word)
        forms = {word} if stem == word or len(stem) < 3 else {word, stem, stem + "a", stem + "o"}
        return bool(forms & (FAMILIAR | set(person_sex.DIMINUTIVES))) or any(
            sum(person_sex._names().get(form, (0, 0))) >= FIRST_NAME_MIN for form in forms
        )

    # --- The text ---------------------------------------------------------------------

    def mask(self, text):
        """`text` with a token instead of every name. Raises RecogniserMissing."""
        text = unicodedata.normalize("NFC", str(text or ""))
        if not text.strip():
            return text
        known = self._known(text)
        tokens = [match.span() for match in TOKEN.finditer(text)]
        replace = []  # (start, end, token), never overlapping
        for start, end in self._people(text):
            if _overlaps(start, end, tokens):
                continue
            inside = [k for k in known if start < k[1] and k[0] < end]
            whole = [k for k in inside if k[2] in self._full]
            words = [m for m in WORD.finditer(text, start, end)]
            named = [m for m in words if _fold(m.group()) not in anecdotes.PARTICLES]
            owners = {self._owner(k[2])[0] for k in inside}
            if not whole and (len(inside) < len(named) or len(owners) != 1 or None in owners):
                # «Lola Ruiz», with a Carmen Ruiz in the catalogue: someone else.
                start = min([start, *(k[0] for k in inside)])
                end = max([end, *(k[1] for k in inside)])
                known = [k for k in known if k not in inside]
                replace.append((start, end, None))
            else:
                covered = [(k[0], k[1]) for k in inside]
                for m in named:
                    if not _overlaps(*m.span(), covered) and m.group()[0].isupper():
                        replace.append((*m.span(), None))
        for start, end, key in known:
            replace.append((start, end, key))
        taken = [(s, e) for s, e, _k in replace] + tokens
        replace += [(s, e, None) for s, e in self._unexplained(text, taken)]
        text = self._replace(text, replace)
        return self._again(text)

    def _replace(self, text, spans):
        """Tokens are numbered in reading order, then put in from the end."""
        done = []
        for start, end, key in sorted(spans, key=lambda span: (span[0], -span[1])):
            if done and start < done[-1][1]:
                continue
            surface = text[start:end]
            owner = self._owner(key)[0] if key else None
            token = self._person_token(owner, surface) if owner else self._unknown_token(surface)
            done.append((start, end, token))
        for start, end, token in reversed(done):
            text = text[:start] + token + text[end:]
        return text

    def _hidden_again(self, text):
        """[(start, end, token)] of the unknown names already found that are still there:
        whole in any case, or one of their words with its capital."""
        tokens = [match.span() for match in TOKEN.finditer(text)]
        found = []
        terms = {}
        for key, token in self._unknown.items():
            terms[key] = (token, False)
        for key, token in self._unknown.items():
            parts = [w for w in key.split() if w not in anecdotes.PARTICLES and len(w) > 1]
            for word in parts if len(parts) > 1 else []:
                if word not in KNOWN_WORDS | STOP | KIN:
                    terms.setdefault(word, (token, True))
        for start, end in anecdotes.spans(text, set(terms)):
            token, capital = terms[_fold(text[start:end])]
            if _overlaps(start, end, tokens) or (capital and not text[start].isupper()):
                continue
            found.append((start, end, token))
        return found

    def _again(self, text):
        for start, end, token in sorted(self._hidden_again(text), reverse=True):
            text = text[:start] + token + text[end:]
        return text

    def finish(self, text):
        """The whole message, once every part has been masked: a name found in the last part
        may be, unnoticed, in the first one."""
        return self._again(self._replace(text, self._known(text)))

    def leaks(self, text):
        """Whether a name of the catalogue, or one found on the way, is still in `text`."""
        return bool(self._known(text) or self._hidden_again(text))


# ---------------------------------------------------------------------------
# Putting them back
# ---------------------------------------------------------------------------


def unmask(text, mapping):
    """`text` with each known token replaced by what it stood for."""
    return TOKEN.sub(lambda match: mapping.get(match.group(), "…"), str(text or ""))


def person_id(token, visit):
    """The pk behind «[YO]» or «[P12]»; None for «[N3]»."""
    if token == ME:
        return visit.interviewee_id
    match = re.fullmatch(r"\[P(\d+)\]", token or "")
    return int(match.group(1)) if match else None
