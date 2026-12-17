"""«Por familia» in «Personas» (persons-by-kinship.md): the people grouped by their kinship
degree to the viewer's person, alphabetical inside each group.

The blood degree is the civil one: generations up to the common ancestor plus the ones
down, as the shortest path over the blood relationships of the tree. In-laws, friends and
the rest go in groups of their own.
"""

import heapq
import unicodedata
from dataclasses import dataclass, field

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from catalog.models import Person
from catalog.services import kinship

K = kinship.K

# (key, title, hint) in the order they are shown.
GROUPS = (
    ("g1", gettext_lazy("1.er grado"), gettext_lazy("padres e hijos")),
    ("g2", gettext_lazy("2.º grado"), gettext_lazy("abuelos, hermanos y nietos")),
    ("g3", gettext_lazy("3.er grado"), gettext_lazy("tíos, sobrinos y bisabuelos")),
    ("g4", gettext_lazy("4.º grado"), gettext_lazy("primos y tíos abuelos")),
    ("far", gettext_lazy("5.º grado o más"), gettext_lazy("familia más lejana")),
    ("pol", gettext_lazy("Familia política"), gettext_lazy("parejas y familia de las parejas")),
    (
        "soc",
        gettext_lazy("Amigos y otras relaciones"),
        gettext_lazy("relaciones del árbol que no son de sangre"),
    ),
    ("none", gettext_lazy("Sin relación en el árbol"), gettext_lazy("aún no están en el árbol")),
)
FOLDED = {"far"}  # groups shown folded until the user opens them
BLOOD_KEYS = {1: "g1", 2: "g2", 3: "g3", 4: "g4"}
FAR = 5
# A partner's family and the partners of one's family count as in-laws up to this degree.
IN_LAW_DEGREE = 3
IN_LAW_ROLES = {
    "partner",
    "ex_partner",
    "parent_in_law",
    "child_in_law",
    "sibling_in_law",
    "step_parent",
    "step_child",
    "step_sibling",
}


@dataclass
class Group:
    key: str
    title: str
    hint: str
    rows: list = field(default_factory=list)  # [(person, label)]

    @property
    def count(self):
        return len(self.rows)

    @property
    def folded(self):
        return self.key in FOLDED


def name_key(person):
    """Alphabetical, ignoring case and accents, as the A–Z list reads."""
    text = unicodedata.normalize("NFKD", person.shown_name.casefold())
    return "".join(char for char in text if not unicodedata.combining(char)), person.pk


def blood_edges(graph):
    """{person: [(other, weight)]}: the blood relationships of `graph`, both ways, each
    weighing the generations it spans (a parent 1, a sibling 2, an uncle 3, a cousin 4).
    Partners, steps, guardians and social relationships are not blood."""
    edges = {}

    def link(a, b, weight):
        edges.setdefault(a, []).append((b, weight))
        edges.setdefault(b, []).append((a, weight))

    for child, parents in graph.parents.items():
        for parent in parents:
            link(parent, child, 1)
    for person, uppers in graph.upper.items():
        for upper in uppers - graph.parents[person]:
            link(upper, person, 2)  # an explicit grandparent: two generations
    for weight, pairs in ((2, graph.siblings), (3, graph.uncles), (4, graph.cousins)):
        for person, others in pairs.items():
            for other in others:
                link(person, other, weight)
    return edges


def degrees(edges, start, limit=None):
    """{person: blood degree} from `start` (Dijkstra; `limit`: no further than that)."""
    found = {start: 0}
    queue = [(0, start)]
    while queue:
        degree, current = heapq.heappop(queue)
        if degree > found.get(current, degree):
            continue
        for other, weight in edges.get(current, ()):
            reach = degree + weight
            if (limit is None or reach <= limit) and reach < found.get(other, reach + 1):
                found[other] = reach
                heapq.heappush(queue, (reach, other))
    found.pop(start)
    return found


def groups_for(viewer_person, people, graph=None, hidden=()):
    """The groups of `people` (Person objects; the viewer's own person is left out) by
    kinship to `viewer_person`, in order, without the empty ones.

    graph: the tree (`kinship.Graph`), loaded without `hidden` (the persons the viewer
    vetoed: no deduction goes through them) when not given.
    """
    viewer = viewer_person.pk
    graph = graph or kinship.Graph.load(hidden=hidden)
    edges = blood_edges(graph)
    blood = degrees(edges, viewer)

    # The closest relation to the viewer of each person (explicit first, then deduced).
    relations = {}
    for relation in kinship.relations_for(viewer_person, graph, hidden=hidden):
        relations.setdefault(relation.person.pk, relation)

    # Familia política.
    in_laws = set(graph.partners[viewer]) | set(graph.ex_partners[viewer])
    for partner in graph.partners[viewer]:
        in_laws |= set(degrees(edges, partner, IN_LAW_DEGREE))
    for relative, degree in blood.items():
        if degree <= IN_LAW_DEGREE:
            in_laws |= graph.partners[relative]
    in_laws |= graph.step_parents[viewer] | graph.step_children[viewer]
    in_laws |= set(graph.step_relations().get(viewer, {}))
    in_laws |= {pid for pid, relation in relations.items() if relation.role in IN_LAW_ROLES}
    in_laws -= set(blood) | {viewer}

    # Amigos y otras relaciones: a social (or guardian) relationship with the viewer or
    # with someone already in a family group; through whom, for the label.
    placed = set(blood) | in_laws
    rank = {pid: (blood.get(pid, FAR + 1),) for pid in placed}
    through = {}
    for person_from, person_to, kind, _activity in graph.edges:
        if kind not in kinship.SOCIAL_KINDS and kind != K.GUARDIAN:
            continue
        for anchor, other, anchor_is_from in (
            (person_from, person_to, True),
            (person_to, person_from, False),
        ):
            if other == viewer or other in placed or (anchor != viewer and anchor not in placed):
                continue
            key = (-1,) if anchor == viewer else rank[anchor]
            if other not in through or key < through[other][0]:
                through[other] = (key, anchor, kind, anchor_is_from)

    shown = {person.pk: person for person in people if person.pk != viewer}
    anchors = Person.objects.in_bulk(
        {anchor for _key, anchor, _kind, _from in through.values() if anchor != viewer}
    )

    def social_label(person):
        relation = relations.get(person.pk)
        if relation is not None:
            return relation.label
        _key, anchor, kind, anchor_is_from = through[person.pk]
        other = anchors.get(anchor)
        if other is None:
            return ""
        role = kinship.role_of_other(kind, anchor_is_from)
        name = other.shown_name
        if role == "guardian":  # «Crio a Tía Carmen», not «La crio de…»
            return _("Crio a %(person)s") % {"person": name}
        if role == "ward":  # «Criada por Abuela Ana»
            return _("%(role)s %(person)s") % {
                "role": kinship.relation_label(role, person, other),
                "person": name,
            }
        return _("%(role)s de %(person)s") % {
            "role": kinship.relation_label(role, person, other),
            "person": name,
        }

    def family_label(person):
        relation = relations.get(person.pk)
        if relation is not None:
            return relation.label
        degree = blood.get(person.pk)
        return _("Familiar · %(n)s.º grado") % {"n": degree} if degree else ""

    groups = {key: Group(key, str(title), str(hint)) for key, title, hint in GROUPS}
    for pid, person in shown.items():
        if pid in blood:
            key = BLOOD_KEYS.get(blood[pid], "far")
            groups[key].rows.append((person, family_label(person)))
        elif pid in in_laws:
            groups["pol"].rows.append((person, family_label(person)))
        elif pid in through:
            groups["soc"].rows.append((person, social_label(person)))
        else:
            groups["none"].rows.append((person, ""))
    for group in groups.values():
        group.rows.sort(key=lambda row: name_key(row[0]))
    return [groups[key] for key, _title, _hint in GROUPS if groups[key].rows]
