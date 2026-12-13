"""Kinship rules (spec section 5.12): roles, labels, canonical form and deductions.

A relationship is stored once in canonical form (see `RelationshipKind`):

- asymmetric kinds go downwards, `person_from` being the upper role: parent→child,
  grandparent→grandchild, uncle→nephew, parent-in-law→child-in-law, godparent→godchild;
- symmetric kinds go with `person_from.id < person_to.id`.

The interface speaks in *roles*: "<other> is <role> of <subject>". This module translates
between both and deduces family relationships from the primary ones (parent and partner).
Nothing here writes to the database.
"""

from collections import defaultdict
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from catalog.models import ASYMMETRIC_KINDS, Person, Relationship, RelationshipKind

K = RelationshipKind

FAMILY, SOCIAL = "family", "social"

FAMILY_KINDS = frozenset(
    {
        K.PARENT,
        K.GRANDPARENT,
        K.UNCLE,
        K.PARENT_IN_LAW,
        K.SIBLING,
        K.COUSIN,
        K.SIBLING_IN_LAW,
        K.PARTNER,
        K.EX_PARTNER,
        K.STEP_PARENT,
    }
)
# Family kinds added on top of the pair's family relationship (family-tree.md): drawn in
# the family tree, but not one of the «one family relationship per pair»; validated like
# the social ones (one per pair and kind).
ADDITIVE_FAMILY_KINDS = frozenset({K.GUARDIAN})
SOCIAL_KINDS = frozenset(set(K) - FAMILY_KINDS - ADDITIVE_FAMILY_KINDS)
# Kinds that make `person_from` an ancestor of `person_to`.
ANCESTRY_KINDS = frozenset({K.PARENT, K.GRANDPARENT})

# Asymmetric kind → (upper role, lower role).
_ASYMMETRIC_ROLES = {
    K.PARENT: ("parent", "child"),
    K.GRANDPARENT: ("grandparent", "grandchild"),
    K.UNCLE: ("uncle", "nephew"),
    K.PARENT_IN_LAW: ("parent_in_law", "child_in_law"),
    K.GODPARENT: ("godparent", "godchild"),
    K.OWNER: ("owner", "pet"),
    K.STEP_PARENT: ("step_parent", "step_child"),
    K.GUARDIAN: ("guardian", "ward"),
}

# role → (kind, True if the role is the `person_from` side).
ROLES = {}
for _kind, (_upper, _lower) in _ASYMMETRIC_ROLES.items():
    ROLES[_upper] = (_kind, True)
    ROLES[_lower] = (_kind, False)
for _kind in K:
    if _kind not in ASYMMETRIC_KINDS:
        ROLES[_kind.value] = (_kind, None)

ROLE_LABELS = {
    "parent": _("Progenitor"),
    "child": _("Hijo"),
    "grandparent": _("Abuelo"),
    "grandchild": _("Nieto"),
    "uncle": _("Tío"),
    "nephew": _("Sobrino"),
    "parent_in_law": _("Suegro"),
    "child_in_law": _("Hijo político"),
    "godparent": _("Padrino"),
    "godchild": _("Ahijado"),
    "owner": _("Dueño"),
    "pet": _("Mascota"),
    "step_parent": _("Padrastro"),
    "step_child": _("Hijastro"),
    "step_sibling": _("Hermanastro"),  # deduced only, never stored
    "guardian": _("Lo crio"),
    "ward": _("Criado por"),
    **{kind.value: kind.label for kind in K if kind not in ASYMMETRIC_KINDS},
}

# Gendered forms {role: (female, male)} (family-tree.md). The form follows the sex of
# the person the label describes, except «Lo crio», whose pronoun is the subject: see
# `label_sex`. Roles not here (partner, ex_partner, pet) do not change.
ROLE_LABELS_BY_SEX = {
    "parent": (pgettext_lazy("female", "Madre"), pgettext_lazy("male", "Padre")),
    "child": (pgettext_lazy("female", "Hija"), pgettext_lazy("male", "Hijo")),
    "grandparent": (pgettext_lazy("female", "Abuela"), pgettext_lazy("male", "Abuelo")),
    "grandchild": (pgettext_lazy("female", "Nieta"), pgettext_lazy("male", "Nieto")),
    "uncle": (pgettext_lazy("female", "Tía"), pgettext_lazy("male", "Tío")),
    "nephew": (pgettext_lazy("female", "Sobrina"), pgettext_lazy("male", "Sobrino")),
    "parent_in_law": (pgettext_lazy("female", "Suegra"), pgettext_lazy("male", "Suegro")),
    "child_in_law": (pgettext_lazy("female", "Nuera"), pgettext_lazy("male", "Yerno")),
    "sibling": (pgettext_lazy("female", "Hermana"), pgettext_lazy("male", "Hermano")),
    "cousin": (pgettext_lazy("female", "Prima"), pgettext_lazy("male", "Primo")),
    "sibling_in_law": (pgettext_lazy("female", "Cuñada"), pgettext_lazy("male", "Cuñado")),
    "godparent": (pgettext_lazy("female", "Madrina"), pgettext_lazy("male", "Padrino")),
    "godchild": (pgettext_lazy("female", "Ahijada"), pgettext_lazy("male", "Ahijado")),
    "step_parent": (pgettext_lazy("female", "Madrastra"), pgettext_lazy("male", "Padrastro")),
    "step_child": (pgettext_lazy("female", "Hijastra"), pgettext_lazy("male", "Hijastro")),
    "step_sibling": (pgettext_lazy("female", "Hermanastra"), pgettext_lazy("male", "Hermanastro")),
    "guardian": (pgettext_lazy("female", "La crio"), pgettext_lazy("male", "Lo crio")),
    "ward": (pgettext_lazy("female", "Criada por"), pgettext_lazy("male", "Criado por")),
    "friend": (pgettext_lazy("female", "Amiga"), pgettext_lazy("male", "Amigo")),
    "compadre": (pgettext_lazy("female", "Comadre"), pgettext_lazy("male", "Compadre")),
    "neighbor": (pgettext_lazy("female", "Vecina"), pgettext_lazy("male", "Vecino")),
    "coworker": (
        pgettext_lazy("female", "Compañera de trabajo"),
        pgettext_lazy("male", "Compañero de trabajo"),
    ),
    "classmate": (
        pgettext_lazy("female", "Compañera de clase"),
        pgettext_lazy("male", "Compañero de clase"),
    ),
    "activity_mate": (
        pgettext_lazy("female", "Compañera de actividad"),
        pgettext_lazy("male", "Compañero de actividad"),
    ),
    "owner": (pgettext_lazy("female", "Dueña"), pgettext_lazy("male", "Dueño")),
}

# Roles offered in the interface, family first, in a natural reading order.
FAMILY_ROLES = [
    "parent",
    "child",
    "sibling",
    "partner",
    "ex_partner",
    "step_parent",
    "step_child",
    "guardian",
    "ward",
    "grandparent",
    "grandchild",
    "uncle",
    "nephew",
    "cousin",
    "parent_in_law",
    "child_in_law",
    "sibling_in_law",
]
SOCIAL_ROLES = [
    "friend",
    "compadre",
    "godparent",
    "godchild",
    "neighbor",
    "coworker",
    "classmate",
    "activity_mate",
    "pet",  # «<other> es mascota de <person>» (spec 5.16)
    "owner",  # «<other> es dueño de <pet>»
]
PET_ROLES = {"pet", "owner"}


# Roles only deduced, never offered nor stored (their place when listing).
DEDUCED_ROLES = ["step_sibling"]


def tree_of(kind):
    return FAMILY if kind in FAMILY_KINDS or kind in ADDITIVE_FAMILY_KINDS else SOCIAL


def canonical(subject_id, role, other_id):
    """'<other> is <role> of <subject>' → (person_from_id, person_to_id, kind)."""
    try:
        kind, other_is_from = ROLES[role]
    except KeyError:
        raise ValueError(f"unknown role {role!r}") from None
    if other_is_from is None:
        return min(subject_id, other_id), max(subject_id, other_id), kind
    if other_is_from:
        return other_id, subject_id, kind
    return subject_id, other_id, kind


def role_of_other(kind, viewer_is_from):
    """Role of the other person of a relationship, seen from the viewer."""
    if kind not in ASYMMETRIC_KINDS:
        return K(kind).value
    upper, lower = _ASYMMETRIC_ROLES[K(kind)]
    # The viewer is the upper side, so the other one is the lower side, and vice versa.
    return lower if viewer_is_from else upper


def role_label(role, sex=""):
    """Label of a role; with `sex` ("female"/"male") its gendered form, if it has one."""
    forms = ROLE_LABELS_BY_SEX.get(role)
    if forms and sex == "female":
        return forms[0]
    if forms and sex == "male":
        return forms[1]
    return ROLE_LABELS[role]


def label_sex(role, other_sex, subject_sex=""):
    """The sex the label of `role` agrees with, in «<other> · <role>» on the page of the
    subject: the other's, except «Lo crio», whose pronoun is the person raised (the subject)."""
    return subject_sex if role == "guardian" else other_sex


def guardian_label(sexes):
    """«La crio» / «Lo crio» for one person raised, by their sex; «Las crio» / «Los crio»
    for several of one sex; «Crio a 3» when they are mixed or unknown."""
    if len(sexes) <= 1:
        return role_label("guardian", sexes[0] if sexes else "")
    if all(sex == "female" for sex in sexes):
        return pgettext_lazy("female plural", "Las crio")
    if all(sex == "male" for sex in sexes):
        return pgettext_lazy("male plural", "Los crio")
    return _("Crio a %(count)d") % {"count": len(sexes)}


def relation_label(role, other, subject=None):
    """«Madre», «La crio»…: `role` of the person `other` seen from `subject`."""
    subject_sex = subject.known_sex if subject is not None else ""
    return role_label(role, label_sex(role, other.known_sex, subject_sex))


# ---------------------------------------------------------------------------
# Graph of accepted relationships
# ---------------------------------------------------------------------------


class Graph:
    """Relationships in memory, loaded with a single query.

    `rows` are (person_from, person_to, kind) or (person_from, person_to, kind, activity).
    """

    def __init__(self, rows=()):
        self.edges = []  # (person_from, person_to, kind, activity), every relationship
        self.parents = defaultdict(set)
        self.children = defaultdict(set)
        self.partners = defaultdict(set)
        self.ex_partners = defaultdict(set)
        self.siblings = defaultdict(set)  # explicit sibling relationships only
        self.cousins = defaultdict(set)  # explicit cousin relationships only
        self.uncles = defaultdict(set)  # explicit: person → their uncles
        self.step_parents = defaultdict(set)  # explicit: person → their stepparents
        self.step_children = defaultdict(set)  # explicit: stepparent → their stepchildren
        self.guardians = defaultdict(set)  # person → who raised them (never deduced)
        self.wards = defaultdict(set)  # guardian → the persons they raised
        self._closure = None
        self._step = None
        self.upper = defaultdict(set)  # ancestors one explicit step away (parent/grandparent)
        self.family = {}  # frozenset(pair) → kind, the explicit family relationship of a pair
        for row in rows:
            person_from, person_to, kind = row[:3]
            self.edges.append((person_from, person_to, kind, row[3] if len(row) > 3 else ""))
            if kind in FAMILY_KINDS:
                self.family[frozenset((person_from, person_to))] = kind
            if kind == K.PARENT:
                self.parents[person_to].add(person_from)
                self.children[person_from].add(person_to)
            elif kind == K.PARTNER:
                self.partners[person_from].add(person_to)
                self.partners[person_to].add(person_from)
            elif kind == K.EX_PARTNER:
                self.ex_partners[person_from].add(person_to)
                self.ex_partners[person_to].add(person_from)
            elif kind == K.SIBLING:
                self.siblings[person_from].add(person_to)
                self.siblings[person_to].add(person_from)
            elif kind == K.COUSIN:
                self.cousins[person_from].add(person_to)
                self.cousins[person_to].add(person_from)
            elif kind == K.UNCLE:
                self.uncles[person_to].add(person_from)
            elif kind == K.STEP_PARENT:
                self.step_parents[person_to].add(person_from)
                self.step_children[person_from].add(person_to)
            elif kind == K.GUARDIAN:
                self.guardians[person_to].add(person_from)
                self.wards[person_from].add(person_to)
            if kind in ANCESTRY_KINDS:
                self.upper[person_to].add(person_from)

    @classmethod
    def load(cls, exclude_family_pair=None, hidden=()):
        """All accepted relationships, optionally ignoring the family one of a pair (used
        when a proposal would replace it).

        hidden: persons left out with every relationship they take part in (persons the
        viewer vetoed, docs/spec/vetoes.md). Only for showing, never for validating.
        """
        skip = frozenset(exclude_family_pair) if exclude_family_pair else None
        rows = Relationship.objects.values_list(
            "person_from_id", "person_to_id", "kind", "activity"
        )
        return cls(
            row
            for row in rows
            if (skip is None or row[2] not in FAMILY_KINDS or frozenset(row[:2]) != skip)
            and row[0] not in hidden
            and row[1] not in hidden
        )

    def ancestors(self, pid):
        """Everyone above `pid` through parent and grandparent relationships."""
        seen, stack = set(), list(self.upper[pid])
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(self.upper[current])
        return seen

    def _sibling_component(self, pid):
        """`pid` and everyone linked to them by explicit sibling relationships (transitive)."""
        seen, stack = {pid}, [pid]
        while stack:
            for other in self.siblings[stack.pop()]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        return seen

    def siblings_of(self, pid):
        """Explicit siblings (transitively) and the children of their parents.

        Shared parents are not chained: a half-sibling's half-sibling is no sibling.
        """
        component = self._sibling_component(pid)
        shared = {c for member in component for p in self.parents[member] for c in self.children[p]}
        return (component | shared) - {pid}

    def _uncles_and_cousins(self):
        """{person: uncles}, {person: cousins} closed under the family rules, computed once.

        - my parents' siblings and my siblings' explicit uncles are my uncles;
        - my uncles' children and my siblings' explicit cousins are my cousins;
        - my cousins' siblings are my cousins, and I am theirs (with my siblings);
        - my cousins' parents are my uncles.
        Nothing further: no second cousins and no great-uncles.
        """
        if self._closure is not None:
            return self._closure
        people = set(self.parents) | set(self.children) | set(self.siblings)
        people |= set(self.cousins) | set(self.uncles)
        people |= {u for us in self.uncles.values() for u in us}
        sibs = {pid: self.siblings_of(pid) for pid in people}
        uncles = {pid: set() for pid in people}
        cousins = {pid: set() for pid in people}
        for pid in people:
            for p in self.parents[pid]:
                uncles[pid] |= sibs.get(p) or self.siblings_of(p)
            for s in sibs[pid] | {pid}:
                uncles[pid] |= self.uncles[s]
                cousins[pid] |= self.cousins[s]
        changed = True
        while changed:
            before = sum(map(len, uncles.values())) + sum(map(len, cousins.values()))
            for pid in people:
                for s in sibs[pid]:  # siblings share uncles and cousins
                    uncles[pid] |= uncles.get(s, set())
                    cousins[pid] |= cousins.get(s, set())
                for u in list(uncles[pid]):
                    cousins[pid] |= self.children[u]
                for c in list(cousins[pid]):
                    cousins[pid] |= sibs.get(c) or self.siblings_of(c)
                    uncles[pid] |= self.parents[c]
                    cousins.setdefault(c, set()).update({pid} | sibs[pid])
            for pid in people:
                excluded = {pid} | sibs[pid] | self.parents[pid] | self.children[pid]
                uncles[pid] -= excluded
                cousins[pid] -= excluded | uncles[pid]
            after = sum(map(len, uncles.values())) + sum(map(len, cousins.values()))
            changed = after != before
        nephews = defaultdict(set)
        for pid, ups in uncles.items():
            for u in ups:
                nephews[u].add(pid)
        self._closure = (uncles, cousins, nephews)
        return self._closure

    def ancestors_with_steps(self, pid):
        """Ancestors counting a stepparent as one generation up (only to refuse cycles)."""
        seen, stack = set(), list(self.upper[pid] | self.step_parents[pid])
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(self.upper[current] | self.step_parents[current])
        return seen

    def step_relations(self):
        """{person: {other: role}} of the deduced step relationships, computed once:

        - the current partner of my progenitor who is not my progenitor is my stepparent
          (never an ex-partner: an explicit one stays when they split up);
        - the children of my stepparents (explicit or deduced) who are not my siblings are
          my stepsiblings.
        Nothing further: no step-cousins, step-uncles or step-grandparents.
        """
        if self._step is not None:
            return self._step
        step = defaultdict(dict)
        step_parents = defaultdict(set)
        for child, parents in list(self.parents.items()):
            for parent in parents:
                for partner in self.partners[parent]:
                    if partner != child and partner not in parents:
                        step_parents[child].add(partner)
                        step[child].setdefault(partner, "step_parent")
                        step[partner].setdefault(child, "step_child")
        for child, explicit in list(self.step_parents.items()):
            step_parents[child] |= explicit
        for child, uppers in step_parents.items():
            siblings = self.siblings_of(child)
            for upper in uppers:
                for other in self.children[upper]:
                    if other == child or other in siblings:
                        continue
                    step[child].setdefault(other, "step_sibling")
                    step[other].setdefault(child, "step_sibling")
        self._step = step
        return step

    def deduced(self, pid):
        """{other_id: role} of the family relationships that follow from the primary ones.

        Pairs with an explicit family relationship are left out (they are not deduced).
        """
        parents = self.parents[pid]
        children = self.children[pid]
        partners = self.partners[pid]
        siblings = self.siblings_of(pid)
        all_uncles, all_cousins, all_nephews = self._uncles_and_cousins()
        groups = [
            ("sibling", siblings),
            ("grandparent", {g for p in parents for g in self.parents[p]}),
            ("grandchild", {g for c in children for g in self.children[c]}),
            ("uncle", all_uncles.get(pid, set())),
            ("nephew", all_nephews.get(pid, set())),
            ("cousin", all_cousins.get(pid, set())),
            ("parent_in_law", {p for q in partners for p in self.parents[q]}),
            ("child_in_law", {q for c in children for q in self.partners[c]}),
            (
                "sibling_in_law",
                {s for q in partners for s in self.siblings_of(q)}
                | {q for s in siblings for q in self.partners[s]},
            ),
        ]
        step = self.step_relations().get(pid, {})
        for role in ("step_parent", "step_child", "step_sibling"):
            groups.append((role, {other for other, r in step.items() if r == role}))
        result = {}
        for role, others in groups:  # closest relationship first; steps last
            for other in others:
                if other == pid or other in result:
                    continue
                if frozenset((pid, other)) in self.family:
                    continue
                result[other] = role
        return result


# ---------------------------------------------------------------------------
# Relationships of one person, for the interface
# ---------------------------------------------------------------------------


@dataclass
class Relation:
    person: Person
    role: str
    tree: str
    deduced: bool = False
    activity: str = ""
    relationship: Relationship | None = None
    subject_sex: str = ""  # sex of the person whose relationships these are

    @property
    def label(self):
        return role_label(self.role, label_sex(self.role, self.person.known_sex, self.subject_sex))


def relations_for(person, graph=None, hidden=()):
    """Explicit and deduced relationships of `person`, family first.

    hidden: persons the viewer vetoed, left out (also as links of deductions).
    """
    pid = person.pk
    explicit = list(
        Relationship.objects.filter(person_from=pid)
        .exclude(person_to__in=hidden)
        .select_related("person_to")
    ) + list(
        Relationship.objects.filter(person_to=pid)
        .exclude(person_from__in=hidden)
        .select_related("person_from")
    )
    relations = []
    for rel in explicit:
        is_from = rel.person_from_id == pid
        other = rel.person_to if is_from else rel.person_from
        relations.append(
            Relation(
                person=other,
                role=role_of_other(rel.kind, is_from),
                tree=tree_of(rel.kind),
                activity=rel.activity,
                relationship=rel,
                subject_sex=person.known_sex,
            )
        )
    graph = graph or Graph.load(hidden=hidden)
    deduced = graph.deduced(pid)
    others = Person.objects.in_bulk(deduced)
    for other_id, role in deduced.items():
        if other_id in others:
            relations.append(
                Relation(
                    person=others[other_id],
                    role=role,
                    tree=FAMILY,
                    deduced=True,
                    subject_sex=person.known_sex,
                )
            )
    order = {role: i for i, role in enumerate(FAMILY_ROLES + DEDUCED_ROLES + SOCIAL_ROLES)}
    relations.sort(key=lambda r: (r.tree != FAMILY, r.deduced, order[r.role], r.person.shown_name))
    return relations


def inverse_role(role):
    """«nephew» → «uncle»: the role seen from the other side of the relationship."""
    if role in DEDUCED_ROLES:  # symmetric
        return role
    kind, other_is_from = ROLES[role]
    if other_is_from is None:
        return role
    upper, lower = _ASYMMETRIC_ROLES[kind]
    return lower if role == upper else upper
