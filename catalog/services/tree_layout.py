"""Layout of the family tree and of the relationship network (spec section 5.12).

Pure functions over a `kinship.Graph`: they choose who appears around a central person
and give every node coordinates and every edge an SVG path. The template only draws.

Family tree: one row per generation (ancestors above, descendants below). A person and
their partners or ex-partners form a *unit* drawn side by side; children hang from the
middle of their parents' unit. Units are placed as a tidy forest from the top, then each
row is nudged so parents sit over their children where there is room.

Relationship network: the central person in the middle, direct relationships on a first
ring and, optionally, theirs on a second ring.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field

from catalog.models import RelationshipKind
from catalog.services import kinship
from catalog.services.names import name_key

K = RelationshipKind

SLOT = 128  # horizontal room for one person (node and name)
ROW = 168  # vertical distance between generations
NODE_R = 28  # avatar radius
LABEL = 30  # room for the name under the avatar
LANE_STEP = 14  # vertical gap between the lines of families that would overlap
LINE_GAP = 24  # least room between the ends of two families' lines at the same height
BRIDGE = 5  # half the gap a horizontal line leaves where another family's line crosses it
DOT_GAP = 2  # half the gap a dotted line leaves where it crosses a family's line
RADIUS = 6  # rounded corners of the orthogonal lines
LAND = 12  # «Lo crio» lands this far from the middle of the node, off the family's line
LINE_CLEARANCE = 10  # least vertical distance between lines of different families
MARGIN = 72
MAX_FAMILY_NODES = 400
MAX_SOCIAL_NODES = 200
MAX_GENERATIONS = 5

# Generation of the other person relative to the central one, by role.
ROLE_OFFSET = {
    "parent": -1,
    "child": 1,
    "grandparent": -2,
    "grandchild": 2,
    "uncle": -1,
    "nephew": 1,
    "parent_in_law": -1,
    "child_in_law": 1,
    "sibling": 0,
    "cousin": 0,
    "sibling_in_law": 0,
    "partner": 0,
    "ex_partner": 0,
    "step_parent": -1,
    "step_child": 1,
    "guardian": -1,
    "ward": 1,
}
IN_LAW_KINDS = {K.PARENT_IN_LAW, K.SIBLING_IN_LAW}
DIRECT_KINDS = {K.GRANDPARENT, K.UNCLE, K.SIBLING, K.COUSIN}


@dataclass
class Node:
    person_id: int
    x: float
    y: float
    level: int  # generation (family) or ring (network)
    role: str = ""  # role relative to the central person (kinship.ROLES), "" if none
    activity: str = ""
    focus: bool = False
    unlinked: bool = False  # family tree: no line joins them to the central person yet
    # Family tree: how they came in when it is not through kinship («guardian»: they raised
    # someone in the tree), shown under the name when they are unlinked.
    note: str = ""
    note_for: tuple = ()  # «guardian»: the persons they raised drawn in the tree


@dataclass
class Edge:
    d: str  # SVG path
    style: str  # partner, ex_partner, parent, step, guardian or a social kind
    icon_x: float | None = None  # «Lo crio»: where its small heart goes
    icon_y: float | None = None
    # «social»: the link of someone who is in the tree only because of «Lo crio» with the
    # person they sit next to; the role of `label_person` (gendered by the view).
    label_role: str = ""
    label_person: int | None = None
    label_x: float | None = None
    label_y: float | None = None
    label: str = ""


@dataclass
class Layout:
    nodes: list = field(default_factory=list)
    edges: list = field(default_factory=list)
    width: float = 0
    height: float = 0
    truncated: bool = False
    kinds: list = field(default_factory=list)  # social kinds drawn (legend)

    def node(self, person_id):
        return next((n for n in self.nodes if n.person_id == person_id), None)


def _clamp(value, low, high, default):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def clamp_generations(value, default=3):
    return _clamp(value, 1, MAX_GENERATIONS, default)


def _explicit_roles(graph, focus):
    """{other_id: (role, kind, activity)} of the relationships stored for `focus`."""
    roles = {}
    for person_from, person_to, kind, activity in graph.edges:
        if focus not in (person_from, person_to):
            continue
        is_from = person_from == focus
        other = person_to if is_from else person_from
        roles.setdefault(other, (kinship.role_of_other(kind, is_from), kind, activity))
    return roles


# ---------------------------------------------------------------------------
# Family tree
# ---------------------------------------------------------------------------


def _select_family(graph, focus, up, down, partners, in_laws, direct, steps=False):
    """{person_id: generation} of the people drawn, whether the cap was hit, and
    {person_id: note} of those who came in through a step or «lo crio» link."""
    gen = {focus: 0}
    truncated = False

    def add(pid, level):
        nonlocal truncated
        if pid in gen:
            return False
        if len(gen) >= MAX_FAMILY_NODES:
            truncated = True
            return False
        gen[pid] = level
        return True

    # Ancestors (and explicit grandparents when direct links are shown).
    queue = [focus]
    while queue:
        current = queue.pop(0)
        for parent in sorted(graph.parents[current]):
            if gen[current] - 1 >= -up and add(parent, gen[current] - 1):
                queue.append(parent)
    ancestors = [pid for pid, level in gen.items() if level < 0]

    # Descendants of the ancestors and of the central person: siblings, uncles, cousins…
    queue = [focus, *sorted(ancestors, key=lambda pid: (gen[pid], pid))]
    while queue:
        current = queue.pop(0)
        for child in sorted(graph.children[current]):
            if gen[current] + 1 <= down and add(child, gen[current] + 1):
                queue.append(child)

    if partners:
        for pid in list(gen):
            for other in sorted(graph.partners[pid] | graph.ex_partners[pid]):
                add(other, gen[pid])

    # Relatives with no line to the central person yet: explicit ones (a cousin added
    # without their parent)…
    loose = []
    for other, (role, kind, _activity) in _explicit_roles(graph, focus).items():
        wanted = (in_laws and kind in IN_LAW_KINDS) or (direct and kind in DIRECT_KINDS)
        level = ROLE_OFFSET.get(role)
        if wanted and level is not None and -up <= level <= down and add(other, level):
            loose.append(other)
    # …their siblings, deduced relatives of the same kind (that cousin's brothers are
    # cousins too), in the same row…
    for other in list(loose):
        for sibling in sorted(graph.siblings_of(other)):
            if add(sibling, gen[other]):
                loose.append(sibling)

    # …and their descendants (a cousin's daughter) with their partners.
    queue = list(loose)
    while queue:
        current = queue.pop(0)
        if partners:
            for other in sorted(graph.partners[current] | graph.ex_partners[current]):
                add(other, gen[current])
        for child in sorted(graph.children[current]):
            if gen[current] + 1 <= down and add(child, gen[current] + 1):
                queue.append(child)
    # Co-parents always go together, whatever the «Parejas sin hijos» filter: the other
    # progenitor of a child shown with one of their parents (family-tree.md).
    for child in sorted(gen, key=lambda p: (gen[p], p)):
        level = gen[child] - 1
        if level < -up or not any(gen.get(p) == level for p in graph.parents[child]):
            continue
        for parent in sorted(graph.parents[child]):
            add(parent, level)
    notes = _add_steps(graph, gen, add, up, down, partners) if steps else {}
    return gen, truncated, notes


def _add_steps(graph, gen, add, up, down, partners):
    """Stepchildren and who raised someone (family-tree.md), after everyone related by
    blood, so they never move anyone from their row: a partner's own children (hanging
    from that partner only), explicit stepparents and stepchildren, and the guardians and
    wards of the people drawn. Returns {person_id: note} of those with no other way in."""
    notes = {}

    def bring(pid, level, note):
        if -up <= level <= down and add(pid, level):
            notes[pid] = note
            return True
        return False

    queue = []
    # A partner's own children; without «Parejas sin hijos», only those of the partners
    # drawn because they share a child (they never move anyone).
    co_parents = _co_parents(graph, gen)
    for pid in sorted(gen, key=lambda p: (gen[p], p)):
        drawn = set(gen) if partners else co_parents[pid]
        for partner in sorted(graph.partners[pid] & drawn):
            for child in sorted(graph.children[partner]):
                if gen[partner] + 1 <= down and add(child, gen[partner] + 1):
                    queue.append(child)
    while queue:  # their descendants, as for anyone else
        current = queue.pop(0)
        for child in sorted(graph.children[current]):
            if gen[current] + 1 <= down and add(child, gen[current] + 1):
                queue.append(child)
    for pid in sorted(gen, key=lambda p: (gen[p], p)):
        for child in sorted(graph.step_children[pid]):
            bring(child, gen[pid] + 1, "step_child")
        for parent in sorted(graph.step_parents[pid]):
            bring(parent, gen[pid] - 1, "step_parent")
    for pid in sorted(gen, key=lambda p: (gen[p], p)):
        for guardian in sorted(graph.guardians[pid]):
            bring(guardian, gen[pid] - 1, "guardian")
        for ward in sorted(graph.wards[pid]):
            bring(ward, gen[pid] + 1, "ward")
    return notes


def _co_parents(graph, gen):
    """{person: the other progenitors of their children shown}, in the row above them."""
    links = defaultdict(set)
    for child in gen:
        parents = [p for p in graph.parents[child] if gen.get(p) == gen[child] - 1]
        for parent in parents:
            links[parent].update(p for p in parents if p != parent)
    return links


def _units(graph, gen, partners):
    """Units per generation: co-parents always side by side and, with `partners`, a person
    with their partners/ex-partners in the same row too."""
    co_parents = _co_parents(graph, gen)
    unit_of = {}
    units = []
    for pid in sorted(gen, key=lambda p: (gen[p], p)):
        if pid in unit_of:
            continue
        members, stack = [], [pid]
        while stack:
            current = stack.pop()
            if current in unit_of:
                continue
            unit_of[current] = len(units)
            members.append(current)
            others = set(co_parents[current])
            if partners:
                others |= graph.partners[current] | graph.ex_partners[current]
            for other in sorted(others):
                if other in gen and gen[other] == gen[current] and other not in unit_of:
                    stack.append(other)
        # Members with parents in the tree go first, so their line comes from the left.
        members.sort(key=lambda p: (not any(par in gen for par in graph.parents[p]), p))
        units.append(members)
    return units, unit_of


def family_tree(graph, focus, up=3, down=3, partners=True, in_laws=True, direct=True, steps=True):
    up, down = clamp_generations(up), clamp_generations(down)
    gen, truncated, notes = _select_family(graph, focus, up, down, partners, in_laws, direct, steps)
    units, unit_of = _units(graph, gen, partners)
    level = [gen[members[0]] for members in units]
    # Whoever is here only because they raised someone is placed by an anchor afterwards.
    anchored = {
        unit_of[pid]
        for pid, note in notes.items()
        if note == "guardian" and len(units[unit_of[pid]]) == 1 and graph.wards[pid] & set(gen)
    }

    def children_units(u):
        result = []
        for member in units[u]:
            for child in sorted(graph.children[member]):
                if child in gen and gen[child] == level[u] + 1:
                    cu = unit_of[child]
                    if cu not in result:
                        result.append(cu)
        return result

    def has_parents(u):
        return any(p in gen and gen[p] == level[u] - 1 for m in units[u] for p in graph.parents[m])

    center = {}  # unit → x of its middle
    claimed = set()

    def other_family(kid, u):
        """-1 if a member of `kid` also has parents already placed (that family is on the
        left), 1 if not placed yet (it will go on the right), 0 if `u` is their only family."""
        side = 0
        for member in units[kid]:
            for p in graph.parents[member]:
                if p in gen and gen[p] == level[kid] - 1 and unit_of[p] != u:
                    side = -1 if unit_of[p] in claimed else max(side, 1)
                    if side < 0:
                        return side
        return side

    def parents_side(kid, u):
        """Where the children of `kid`'s parents in `u` go, by the parents' places in the
        unit (family-tree.md): a couple's under the couple line, those of one of them alone
        on that one's outer side, those with another partner on that partner's side."""
        index = {member: i for i, member in enumerate(units[u])}
        for member in units[kid]:
            places = sorted(index[p] for p in graph.parents[member] if p in index)
            if not places:
                continue
            if len(places) > 1:
                return sum(places) / len(places)
            last = len(units[u]) - 1
            place_ = places[0]
            if last and place_ == 0:
                return -0.5
            if last and place_ == last:
                return last + 0.5
            return place_
        return 0

    def place(u, left):
        """Place unit `u` and its descendants from `left`; return the width used."""
        if u in anchored:
            return 0
        own = len(units[u]) * SLOT
        kids = [c for c in children_units(u) if c not in claimed]
        # Siblings go together by their parents; a child who married into another family
        # sits on the edge of their group facing that family.
        order = {kid: i for i, kid in enumerate(kids)}
        kids.sort(key=lambda kid: (parents_side(kid, u), other_family(kid, u), order[kid]))
        claimed.update(kids)
        cursor = left
        for kid in kids:
            cursor += place(kid, cursor)
        width = max(own, cursor - left)
        if kids:
            middle = (center[kids[0]] + center[kids[-1]]) / 2
            middle = min(max(middle, left + own / 2), left + width - own / 2)
        else:
            middle = left + width / 2
        center[u] = middle
        return width

    # Roots: the central person's ancestors' side first, then the rest, top to bottom.
    roots = [u for u in range(len(units)) if not has_parents(u)]

    def family_key(u):
        # Siblings without parents in the tree (cousins whose parent is missing) go together.
        return min(min(graph.siblings_of(m) | {m}) for m in units[u])

    roots.sort(key=lambda u: (level[u], family_key(u), min(units[u])))
    cursor = 0
    for root in roots:
        if root not in claimed:
            claimed.add(root)
            cursor += place(root, cursor)
    for u in range(len(units)):  # anything left (inconsistent data): to the right
        if u not in center and u not in anchored:
            claimed.add(u)
            cursor += place(u, cursor)

    _nudge_parents(units, level, center, children_units)
    loose = [u for u in center if not has_parents(u) and not children_units(u)]
    _close_gaps(units, level, center, set(loose))
    _order_couples(graph, gen, units, unit_of, level, center)
    anchors = _anchor_guardians(graph, gen, units, unit_of, level, center, anchored)

    # Coordinates.
    top = min(level)
    x_of, y_of = {}, {}
    for u, members in enumerate(units):
        first = center[u] - len(members) * SLOT / 2 + SLOT / 2
        for i, pid in enumerate(members):
            x_of[pid] = first + i * SLOT
            y_of[pid] = (level[u] - top) * ROW
    min_x = min(x_of.values())
    for pid in x_of:
        x_of[pid] += MARGIN - min_x
        y_of[pid] += MARGIN

    explicit = _explicit_roles(graph, focus)
    deduced = graph.deduced(focus)
    # Relatives added without the people in between (a cousin whose parent is not in the
    # album) are not joined by any line: they show their kinship under the name instead.
    connected = _connected(graph, gen, unit_of, focus)
    layout = Layout(truncated=truncated)
    for pid in gen:
        role = explicit[pid][0] if pid in explicit else deduced.get(pid, "")
        layout.nodes.append(
            Node(
                pid,
                x_of[pid],
                y_of[pid],
                gen[pid],
                role=role,
                focus=pid == focus,
                unlinked=pid not in connected,
                note=notes.get(pid, ""),
                note_for=tuple(sorted(graph.wards[pid] & set(gen)))
                if notes.get(pid) == "guardian"
                else (),
            )
        )
    family_edges, *lines = _family_edges(graph, gen, units, unit_of, x_of, y_of)
    # Family lines first, then the couple lines, then the dotted ones; nodes on top.
    layout.edges = family_edges
    layout.edges += _anchor_edges(graph, anchors, x_of, y_of)
    if steps:
        beside = {units[u][0] for u in anchored if u in center}
        layout.edges += _step_edges(graph, gen, x_of, y_of, lines, beside)
    layout.width = max(x_of.values()) + MARGIN
    layout.height = max(y_of.values()) + NODE_R + LABEL + MARGIN
    return layout


def _nudge_parents(units, level, center, children_units):
    """Move each unit towards the middle of its children, keeping the row's order and
    never overlapping its neighbours. Bottom rows first."""
    rows = defaultdict(list)
    for u in center:
        rows[level[u]].append(u)
    for row in sorted(rows, reverse=True):
        ordered = sorted(rows[row], key=lambda u: center[u])
        for index, u in enumerate(ordered):
            kids = children_units(u)
            if not kids:
                continue
            target = sum(center[k] for k in kids) / len(kids)
            half = len(units[u]) * SLOT / 2
            low, high = -math.inf, math.inf
            if index > 0:
                prev = ordered[index - 1]
                low = center[prev] + len(units[prev]) * SLOT / 2 + half
            if index + 1 < len(ordered):
                nxt = ordered[index + 1]
                high = center[nxt] - len(units[nxt]) * SLOT / 2 - half
            center[u] = min(max(target, low), high) if low <= high else center[u]


def _close_gaps(units, level, center, loose):
    """People hanging from nobody in the tree (a cousin whose parent is not in the album)
    sit right after the previous person of their row instead of at the far end."""
    rows = defaultdict(list)
    for u in center:
        rows[level[u]].append(u)
    for row in rows.values():
        row.sort(key=lambda u: center[u])
        for prev, u in zip(row, row[1:], strict=False):
            if u in loose:
                half = len(units[u]) * SLOT / 2
                center[u] = min(center[u], center[prev] + len(units[prev]) * SLOT / 2 + half)


def _order_couples(graph, gen, units, unit_of, level, center):
    """When both partners have parents in the tree, each one goes on their parents' side,
    so a partner never sits between the other one and their siblings."""
    for u, members in enumerate(units):
        if len(members) < 2:
            continue
        parent_x = {}
        for member in members:
            xs = [
                center[unit_of[p]]
                for p in graph.parents[member]
                if p in gen and gen[p] == level[u] - 1
            ]
            if xs:
                parent_x[member] = sum(xs) / len(xs)
        if len(parent_x) < 2:
            continue
        with_parents = sorted(parent_x, key=lambda m: (parent_x[m], m))
        members[:] = with_parents + [m for m in members if m not in parent_x]


SOCIAL_ANCHOR_KINDS = kinship.SOCIAL_KINDS - {K.OWNER}  # not a pet


def _x_in_unit(units, center, unit, pid):
    members = units[unit]
    return center[unit] - len(members) * SLOT / 2 + SLOT / 2 + members.index(pid) * SLOT


def _anchor_guardians(graph, gen, units, unit_of, level, center, anchored):
    """Place whoever is in the tree only because of «Lo crio» (family-tree.md) next to
    their anchor: someone drawn they have a social relationship with (a parent of the one
    they raised first, then the nearest one), else the nearest parent of the one they
    raised, else above that person. Returns {guardian: (anchor, role of the guardian)}
    for the social anchors, whose link is drawn."""
    placed = {u for u in center}

    def x(pid):
        return _x_in_unit(units, center, unit_of[pid], pid)

    def distance(pid, ward):
        return abs(x(pid) - x(ward)) + abs(gen[pid] - gen[ward]) * ROW

    links = {}
    for u in sorted(anchored, key=lambda u: units[u][0]):
        guardian = units[u][0]
        wards = sorted(w for w in graph.wards[guardian] if w in gen and unit_of[w] in placed)
        if not wards:
            continue
        social = []
        for person_from, person_to, kind, _activity in graph.edges:
            if kind not in SOCIAL_ANCHOR_KINDS or guardian not in (person_from, person_to):
                continue
            other = person_to if person_from == guardian else person_from
            if other in gen and unit_of[other] in placed and other != guardian:
                role = kinship.role_of_other(kind, other == person_from)
                social.append((other, role))
        anchor, role = None, ""
        if social:
            anchor, role = min(
                social,
                key=lambda item: (
                    not any(item[0] in graph.parents[w] for w in wards),
                    min(distance(item[0], w) for w in wards),
                    item[0],
                ),
            )
        else:
            parents = [
                (p, w)
                for w in wards
                for p in graph.parents[w]
                if p in gen and gen[p] == gen[w] - 1 and unit_of[p] in placed
            ]
            if parents:
                anchor = min(parents, key=lambda pw: (distance(*pw), pw[0]))[0]
        nearest_ward = min(wards, key=lambda w: (abs(x(w) - (x(anchor) if anchor else 0)), w))
        if anchor is None:
            level[u] = gen[guardian] = gen[nearest_ward] - 1
            _insert(units, level, center, u, x(nearest_ward), 0)
        else:
            level[u] = gen[guardian] = gen[anchor]
            au = unit_of[anchor]
            members = units[au]
            index = members.index(anchor)
            toward_ward = 1 if x(nearest_ward) > x(anchor) else -1
            if len(members) > 1 and index == 0:
                side = -1
            elif len(members) > 1 and index == len(members) - 1:
                side = 1
            else:
                side = toward_ward
            edge = center[au] + side * len(members) * SLOT / 2
            _insert(units, level, center, u, edge + side * SLOT / 2, side, beside=au)
            if role:
                links[guardian] = (anchor, role)
        placed.add(u)
    return links


def _insert(units, level, center, u, x, side, beside=None):
    """Put unit `u` at `x` in its row and push the units in the way outwards: those on
    `side` of `beside` (or on either side of `x` when `side` is 0), never `beside`."""
    center[u] = x
    half = len(units[u]) * SLOT / 2
    row = [v for v in center if v != u and v != beside and level[v] == level[u]]
    for direction in (-1, 1):
        if side and direction != side:
            continue
        if beside is not None:
            ahead = [v for v in row if (center[v] - center[beside]) * direction > 0]
        else:
            ahead = [v for v in row if (center[v] < x) == (direction < 0)]
        edge = x + direction * half
        for v in sorted(ahead, key=lambda v: center[v] * direction):
            other = len(units[v]) * SLOT / 2
            if (center[v] - other - edge) * direction < 0:  # overlapping: push it out
                center[v] = edge + direction * other
            edge = center[v] + direction * other


def _anchor_edges(graph, links, x_of, y_of):
    """The dotted line (no heart) between someone in the tree only because of «Lo crio»
    and the person they sit next to, with their social link in the middle («amiga»)."""
    edges = []
    for guardian, (anchor, role) in sorted(links.items()):
        (ax, ay), (bx, by) = (x_of[anchor], y_of[anchor]), (x_of[guardian], y_of[guardian])
        left, right = sorted((ax, bx))
        if abs(bx - ax) <= SLOT + 0.01:  # side by side: straight between the two
            d = f"M{left + NODE_R},{ay} H{right - NODE_R}"
            label_y = ay - 6
        else:  # someone in between: below the names
            low = ay + GAP_Y
            d = f"M{ax},{ay + NODE_R + LABEL} V{low} H{bx} V{by + NODE_R + LABEL}"
            label_y = low - 6
        edges.append(
            Edge(
                d,
                "social",
                label_role=role,
                label_person=guardian,
                label_x=(left + right) / 2,
                label_y=label_y,
            )
        )
    return edges


def _parent_lanes(families):
    """Height offset of each family's horizontal line: lines of one row that overlap or
    whose ends are less than LINE_GAP apart go LANE_STEP apart in height, so two families
    never look like one (family-tree.md)."""
    lanes = {}  # widest first; a line goes below every wider line near it (nearer the
    # children), so the one that covers less is always the lower one
    by_width = sorted(families.items(), key=lambda item: (item[1][0] - item[1][1], item[1]))
    for key, (left, right) in by_width:
        above = [
            lanes[other]
            for other in lanes
            if left - families[other][1] < LINE_GAP and families[other][0] - right < LINE_GAP
        ]
        lanes[key] = max(above) + 1 if above else 0
    count = max(lanes.values(), default=0) + 1
    return {key: (lane - (count - 1) / 2) * LANE_STEP for key, lane in lanes.items()}


def _num(value):
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _clean(points):
    """`points` without repeated points or points in the middle of a straight stretch."""
    result = []
    for x, y in points:
        if result and abs(x - result[-1][0]) < 0.01 and abs(y - result[-1][1]) < 0.01:
            continue
        if len(result) >= 2:
            (ax, ay), (bx, by) = result[-2], result[-1]
            if (abs(ax - bx) < 0.01 and abs(bx - x) < 0.01) or (
                abs(ay - by) < 0.01 and abs(by - y) < 0.01
            ):
                result[-1] = (x, y)
                continue
        result.append((x, y))
    return result


def _path(points, crossings=(), across=(), bridge=BRIDGE):
    """SVG path through `points` (an orthogonal polyline) with rounded corners. Horizontal
    stretches leave a small gap (a bridge, `bridge` on each side) where one of `crossings`
    (x, top, bottom), a vertical line of another family, crosses them, and vertical ones
    where one of `across` (y, left, right), a horizontal line, does, so two lines never
    look joined."""
    points = _clean(points)
    if len(points) < 2:
        return f"M{_num(points[0][0])},{_num(points[0][1])}" if points else ""

    def length(i):
        (ax, ay), (bx, by) = points[i], points[i + 1]
        return abs(bx - ax) + abs(by - ay)

    last = len(points) - 1
    radius = [0] + [min(RADIUS, length(i - 1) / 2, length(i) / 2) for i in range(1, last)] + [0]
    parts = [f"M{_num(points[0][0])},{_num(points[0][1])}"]
    for i in range(1, len(points)):
        (ax, ay), (bx, by) = points[i - 1], points[i]
        horizontal = abs(ay - by) < 0.01
        a, b = (ax, bx) if horizontal else (ay, by)
        step = 1 if b > a else -1
        begin, finish = a + step * radius[i - 1], b - step * radius[i]
        low, high = sorted((begin, finish))
        if horizontal:
            cuts = {cx for cx, top, bottom in crossings if top < ay < bottom}
        else:
            cuts = {cy for cy, left, right in across if left < ax < right}
        cuts = sorted((c for c in cuts if low + bridge <= c <= high - bridge), reverse=step < 0)
        for cut in cuts:
            if horizontal:
                parts.append(
                    f"H{_num(cut - step * bridge)} M{_num(cut + step * bridge)},{_num(ay)}"
                )
            else:
                parts.append(
                    f"V{_num(cut - step * bridge)} M{_num(ax)},{_num(cut + step * bridge)}"
                )
        parts.append(f"H{_num(finish)}" if horizontal else f"V{_num(finish)}")
        if i < last:  # the corner, a quarter curve into the next stretch
            nx, ny = points[i + 1]
            r = radius[i]
            if horizontal:
                ex, ey = bx, by + (r if ny > by else -r)
            else:
                ex, ey = bx + (r if nx > bx else -r), by
            parts.append(f"Q{_num(bx)},{_num(by)} {_num(ex)},{_num(ey)}")
    return " ".join(parts)


def _family_edges(graph, gen, units, unit_of, x_of, y_of):
    """Parent lines and then the couple lines, drawn over them (family-tree.md). Also
    every vertical stretch of the parent lines (x, top, bottom), every horizontal one
    (y, left, right), and the highest and lowest parent line under each row
    ({row y: line y})."""
    co_parents = _co_parents(graph, gen)
    couples = []
    # Partners and co-parents side by side (a line behind any member in between).
    for members in units:
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                if b in graph.partners[a]:
                    style = "partner"
                elif b in graph.ex_partners[a]:
                    style = "ex_partner"
                elif b in co_parents[a]:
                    style = "partner"
                else:
                    continue
                left, right = sorted((a, b), key=lambda p: x_of[p])
                d = f"M{_num(x_of[left] + NODE_R)},{_num(y_of[a])} H{_num(x_of[right] - NODE_R)}"
                couples.append(Edge(d, style))
    # Children from their parents: a couple's drop leaves from the middle of the couple
    # line, a single parent's from under that parent. The children of the same parents
    # share one horizontal line, which covers only them.
    families = defaultdict(list)  # (parents, row) → children
    for child in gen:
        parents = [p for p in graph.parents[child] if p in gen and gen[p] == gen[child] - 1]
        groups = defaultdict(list)
        for parent in parents:
            groups[unit_of[parent]].append(parent)
        for members in groups.values():
            families[(tuple(sorted(members)), gen[child])].append(child)
    starts, rows = {}, defaultdict(dict)
    for key, children in families.items():
        members = sorted(key[0], key=lambda p: x_of[p])
        if len(members) == 2:
            sx, sy = (x_of[members[0]] + x_of[members[1]]) / 2, y_of[members[0]]
        else:
            sx, sy = x_of[members[0]], y_of[members[0]] + NODE_R + LABEL
        starts[key] = (sx, sy)
        xs = [sx] + [x_of[c] for c in children]
        rows[key[1]][key] = (min(xs), max(xs))
    offsets = {}
    for families_of_row in rows.values():
        offsets.update(_parent_lanes(families_of_row))
    mids, verticals, horizontals, tops, bottoms = {}, defaultdict(list), [], {}, {}
    for key, children in families.items():
        sx, sy = starts[key]
        cy = y_of[children[0]] - NODE_R
        mids[key] = mid = cy - (ROW - NODE_R * 2 - LABEL) / 2 + offsets[key]
        verticals[key] = [(sx, sy, mid)] + [(x_of[c], mid, cy) for c in children]
        left, right = rows[key[1]][key]
        if right > left:
            horizontals.append((mid, left, right))
        row_y = y_of[key[0][0]]
        tops[row_y] = min(tops.get(row_y, mid), mid)
        bottoms[row_y] = max(bottoms.get(row_y, mid), mid)
    every = [v for stretch in verticals.values() for v in stretch]
    edges = []
    for key, children in families.items():
        sx, sy = starts[key]
        others = [v for other, stretch in verticals.items() if other != key for v in stretch]
        for child in sorted(children, key=lambda c: x_of[c]):
            cx, cy = x_of[child], y_of[child] - NODE_R
            points = [(sx, sy), (sx, mids[key]), (cx, mids[key]), (cx, cy)]
            edges.append(Edge(_path(points, others), "parent"))
    return edges + couples, every, horizontals, tops, bottoms


GAP_Y = NODE_R + LABEL + 18  # below a row's names and years, above the parents' lines
CLEAR_X = SLOT / 2 - 8  # a vertical line this far from a node never touches it


def _step_edges(graph, gen, x_of, y_of, lines=None, beside=()):
    """Dotted lines of «lo crio» (with a small heart in the middle) and of explicit
    stepparents who are not the partner of the child's progenitor. Lines that would run
    along the same gap go at different heights, as the families' lines do, and always
    above the families' lines of that gap; they leave a small gap where they cross a
    family's line and land beside the node, off its family's line. Whoever sits `beside`
    the parent of the one they raised goes down along their outer side instead, under the
    families' lines, and enters that person from the side (family-tree.md).

    `lines`: the families' lines from `_family_edges` (verticals, horizontals, tops,
    bottoms)."""
    verticals, horizontals, tops, bottoms = lines or ((), (), {}, {})
    wanted = []
    for person_from, person_to, kind, _activity in graph.edges:
        if person_from not in gen or person_to not in gen:
            continue
        if kind == K.STEP_PARENT:
            if graph.partners[person_from] & graph.parents[person_to]:
                continue  # the partner of their progenitor: they hang from that progenitor
            wanted.append((person_from, person_to, "step"))
        elif kind == K.GUARDIAN:
            wanted.append((person_from, person_to, "guardian"))
    outer = {
        index
        for index, (a, b, style) in enumerate(wanted)
        if style == "guardian" and a in beside and abs(y_of[b] - y_of[a] - ROW) < 0.01
    }
    spans = defaultdict(dict)  # gap → {index: (left, right)}
    for index, (a, b, _style) in enumerate(wanted):
        if index not in outer:
            _points, _icon, (gap, left, right) = _detour(a, b, x_of, y_of)
            spans[gap][index] = (left, right)
    shift = {}
    for gap, row in spans.items():
        lanes = {
            index: offset + (len(row) > 1) * LANE_STEP / 2
            for index, offset in _parent_lanes(row).items()
        }
        # Never down on the families' lines of this gap.
        lowest = gap + GAP_Y + max(lanes.values())
        excess = lowest - (tops.get(gap, math.inf) - LINE_CLEARANCE)
        for index, value in lanes.items():
            shift[index] = value - max(excess, 0)
    edges = []
    for index, (a, b, style) in enumerate(wanted):
        if index in outer:
            points, (ix, iy) = _outer(a, b, x_of, y_of, verticals, bottoms)
        else:
            points, (ix, iy), _span = _detour(a, b, x_of, y_of, shift.get(index, 0))
        d = _path(points, verticals, horizontals, bridge=DOT_GAP)
        if style == "guardian":
            edges.append(Edge(d, style, icon_x=ix, icon_y=iy))
        else:
            edges.append(Edge(d, style))
    return edges


def _outer(a, b, x_of, y_of, verticals, bottoms):
    """Points of the «lo crio» line from `a`, sitting next to the parent of `b` one row
    above, to `b`: down along `a`'s outer side (away from `b`) in a column no family's
    line runs down, across under the families' lines and into `b` from the side. Also
    where its heart goes."""
    (ax, ay), (bx, by) = (x_of[a], y_of[a]), (x_of[b], y_of[b])
    out = -1 if ax <= bx else 1
    start = ay + NODE_R + LABEL + 14  # below the note under the name («la crio»)
    top = by - NODE_R
    low = min(top - 8, bottoms.get(ay, top - 30) + LANE_STEP)
    column = ax
    busy = [x for x, y0, y1 in verticals if y0 < low and y1 > start]
    for _ in range(20):
        if all(abs(x - column) >= LANE_STEP for x in busy):
            break
        column += out * LANE_STEP / 2
    lx, ly = _landing(column, bx, by)
    points = [(ax, start)]
    if column != ax:
        points += [(ax, start + 8), (column, start + 8)]
    points += [(column, low), (lx, low), (lx, ly)]
    if abs(lx - column) >= 40:
        icon = ((column + lx) / 2, low)
    else:
        icon = (column, (start + low) / 2)
    return points, icon


def _free_x(x_of, y_of, wanted, rows):
    """An x near `wanted` with no node of `rows` (their y) close enough to touch."""
    busy = [x_of[p] for p in x_of if y_of[p] in rows]
    for step in range(0, 40):
        for x in (wanted + step * SLOT / 4, wanted - step * SLOT / 4):
            if all(abs(x - other) >= CLEAR_X for other in busy):
                return x
    return wanted


def _landing(from_x, to_x, to_y, below=False):
    """Where a dotted line ends on the node at (to_x, to_y): beside its middle, on the
    side it comes from, so it never runs along the node's own family line."""
    side = -1 if from_x < to_x else 1
    x = to_x + side * LAND
    rise = math.sqrt(NODE_R**2 - LAND**2)
    return x, (to_y + rise if below else to_y - rise)


def _detour(a, b, x_of, y_of, shift=0):
    """Points from `a` to `b` along the gaps between rows, never across a node, `shift`
    lower than the middle of the gap; the point in the middle of its first horizontal
    stretch (for the heart); and that stretch as (gap row, left, right)."""
    (ax, ay), (bx, by) = (x_of[a], y_of[a]), (x_of[b], y_of[b])
    if ay > by:  # route from the upper one; the line looks the same
        (ax, ay), (bx, by) = (bx, by), (ax, ay)
    gap = ay + GAP_Y + shift
    # Below the note under the name («la crio») when the gap leaves room for it.
    start = max(ay + NODE_R + LABEL, min(ay + NODE_R + LABEL + 16, gap - 4))
    span = (ay, min(ax, bx), max(ax, bx))
    if ay == by:  # same row: below the names, then back up
        points = [(ax, start), (ax, gap), (bx, gap), (bx, by + NODE_R + LABEL)]
        return points, ((ax + bx) / 2, gap), span
    if by - ay <= ROW:  # next row: across the gap between them
        lx, ly = _landing(ax, bx, by)
        points = [(ax, start), (ax, gap), (lx, gap), (lx, ly)]
        return points, ((ax + lx) / 2, gap), span
    # Rows in between: down a free column, then across the gap above `b`.
    between = {y for y in y_of.values() if ay < y < by}
    column = _free_x(x_of, y_of, (ax + bx) / 2, between)
    last_gap = by - ROW + GAP_Y + shift
    lx, ly = _landing(column, bx, by)
    points = [(ax, start), (ax, gap), (column, gap), (column, last_gap), (lx, last_gap), (lx, ly)]
    return points, ((ax + column) / 2, gap), (ay, min(ax, column), max(ax, column))


def _connected(graph, gen, unit_of, focus):
    """People reachable from `focus` through the lines drawn: parent to child (one row
    apart) and partners in the same unit."""
    seen, stack = {focus}, [focus]
    while stack:
        current = stack.pop()
        near = [p for p in graph.parents[current] if p in gen and gen[p] == gen[current] - 1]
        near += [c for c in graph.children[current] if c in gen and gen[c] == gen[current] + 1]
        near += [
            o
            for o in graph.partners[current] | graph.ex_partners[current]
            if o in gen and unit_of.get(o) == unit_of[current]
        ]
        for other in near:
            if other not in seen:
                seen.add(other)
                stack.append(other)
    return seen


# ---------------------------------------------------------------------------
# Relationship network
# ---------------------------------------------------------------------------


def social_graph(graph, focus, kinds=None, activity="", depth=1):
    """The central person and their social relationships, on one or two rings."""
    depth = 2 if str(depth) == "2" else 1
    kinds = {k for k in (kinds or []) if k in kinship.SOCIAL_KINDS} or set(kinship.SOCIAL_KINDS)
    wanted_activity = name_key(activity) if activity else ""

    adjacency = defaultdict(list)  # pid → [(other, kind, activity, is_from)]
    for person_from, person_to, kind, act in graph.edges:
        if kind not in kinds:
            continue
        if wanted_activity and (kind != K.ACTIVITY_MATE or name_key(act) != wanted_activity):
            continue
        adjacency[person_from].append((person_to, kind, act, True))
        adjacency[person_to].append((person_from, kind, act, False))

    layout = Layout()
    ring1, info = [], {}
    for other, kind, act, is_from in sorted(adjacency[focus], key=lambda e: (e[0], e[1])):
        if other not in info:
            ring1.append(other)
            info[other] = (kinship.role_of_other(kind, is_from), act)
    truncated = len(ring1) > MAX_SOCIAL_NODES
    ring1 = ring1[:MAX_SOCIAL_NODES]
    ring2 = []  # (pid, via)
    if depth == 2:
        seen = {focus, *ring1}
        for via in ring1:
            for other, _kind, _act, _is_from in sorted(adjacency[via], key=lambda e: e[0]):
                if other not in seen and len(ring1) + len(ring2) < MAX_SOCIAL_NODES:
                    seen.add(other)
                    ring2.append((other, via))
    layout.truncated = truncated

    r1 = max(SLOT * 1.4, len(ring1) * SLOT / (2 * math.pi))
    r2 = max(r1 + ROW, len(ring2) * SLOT / (2 * math.pi))
    pos = {focus: (0.0, 0.0)}
    for i, pid in enumerate(ring1):
        angle = -math.pi / 2 + 2 * math.pi * i / max(1, len(ring1))
        pos[pid] = (r1 * math.cos(angle), r1 * math.sin(angle))
    for i, (pid, _via) in enumerate(ring2):
        angle = -math.pi / 2 + 2 * math.pi * (i + 0.5) / max(1, len(ring2))
        pos[pid] = (r2 * math.cos(angle), r2 * math.sin(angle))

    radius = r2 if ring2 else (r1 if ring1 else 0)
    shift = radius + MARGIN + SLOT / 2
    for pid, (x, y) in pos.items():
        level = 0 if pid == focus else (1 if pid in info else 2)
        role, act = info.get(pid, ("", ""))
        layout.nodes.append(
            Node(pid, x + shift, y + shift, level, role=role, activity=act, focus=pid == focus)
        )
    drawn = set(pos)
    kinds_drawn = []
    for person_from, person_to, kind, act in graph.edges:
        if person_from not in drawn or person_to not in drawn:
            continue
        if kind not in kinds or (wanted_activity and name_key(act) != wanted_activity):
            continue
        (x1, y1), (x2, y2) = pos[person_from], pos[person_to]
        layout.edges.append(
            Edge(f"M{x1 + shift},{y1 + shift} L{x2 + shift},{y2 + shift}", str(kind))
        )
        if kind not in kinds_drawn:
            kinds_drawn.append(kind)
    layout.kinds = kinds_drawn
    layout.width = layout.height = 2 * shift
    return layout
