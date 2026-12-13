"""Golden test: a family with the shape of the real tree that broke (family-tree.md),
anonymised. Checked with the «Parejas sin hijos» filter on and off."""

from collections import defaultdict

import pytest

from catalog.models import Relationship
from catalog.services import tree_layout
from catalog.services.kinship import Graph
from catalog.services.tree_layout import LABEL, NODE_R, SLOT

K = Relationship.Kind

P = {n: n for n in range(1, 41)}  # P1…P40
FOCUS = 14
CHILDLESS = {28, 32, 37, 40}  # partners who share no child shown in the tree


def _rows():
    """Grandparents P1 + P2 (couple): P3 and P4 are P1's only, P5 is both's. Grandmother
    P6 alone: P7, P8, P9, P10, with partners and children. P20, P1's friend, raised P4.
    P5 + P7 → P14 (focus) and P15. Three generations down, with partners (some without
    children), an ex-partner and a stepchild."""
    rows = [(1, 2, K.PARTNER), (1, 20, K.FRIEND), (20, 4, K.GUARDIAN)]
    rows += [(1, c, K.PARENT) for c in (3, 4, 5)] + [(2, 5, K.PARENT)]
    rows += [(6, c, K.PARENT) for c in (7, 8, 9, 10)]
    couples = {
        (5, 7): (14, 15),
        (8, 11): (16, 17),
        (9, 12): (18,),
        (10, 13): (19,),
        (3, 21): (22,),
        (4, 23): (24, 25),
        (14, 26): (27,),
        (16, 29): (30, 31),
        (17, 35): (36,),
        (24, 38): (39,),
    }
    for (a, b), children in couples.items():
        kind = K.EX_PARTNER if (a, b) in {(10, 13), (17, 35)} else K.PARTNER
        rows.append((a, b, kind))
        rows += [(parent, c, K.PARENT) for parent in (a, b) for c in children]
    rows += [(15, 28, K.PARTNER), (18, 32, K.PARTNER), (22, 37, K.PARTNER), (25, 40, K.PARTNER)]
    # Step: P26 has P34 from before; the focus is P34's stepparent.
    rows += [(26, 34, K.PARENT), (14, 34, K.STEP_PARENT)]
    return rows


def _tree(partners):
    return tree_layout.family_tree(Graph(_rows()), FOCUS, up=3, down=3, partners=partners)


def _strokes(d):
    """("H", y, x0, x1) and ("V", x, y0, y1) of a path of M, H, V and Q (rounded corner)
    commands; a corner counts as its square corner."""
    strokes, x, y, tokens, i = [], 0.0, 0.0, d.split(), 0
    while i < len(tokens):
        token = tokens[i]
        if token[0] == "Q":
            cx, cy = (float(v) for v in token[1:].split(","))
            kind, at, low, high = strokes[-1]
            corner = cx if kind == "H" else cy
            strokes[-1] = (kind, at, min(low, corner), max(high, corner))
            x, y = cx, cy
            i += 1
        elif token[0] == "M":
            x, y = (float(v) for v in token[1:].split(","))
        elif token[0] == "H":
            nx = float(token[1:])
            strokes.append(("H", y, min(x, nx), max(x, nx)))
            x = nx
        elif token[0] == "V":
            ny = float(token[1:])
            strokes.append(("V", x, min(y, ny), max(y, ny)))
            y = ny
        i += 1
    return strokes


def _ends(d):
    strokes = _strokes(d)
    first = tuple(float(v) for v in d.split()[0][1:].split(","))
    kind, at, low, high = strokes[-1]
    last_tokens = d.split()[-1]
    value = float(last_tokens[1:])
    last = (value, at) if kind == "H" else (at, value)
    return first, last


def _families(layout):
    """{start of the line: ({y: (left, right)}, [child ends])}."""
    families = defaultdict(lambda: ({}, []))
    for edge in layout.edges:
        if edge.style != "parent":
            continue
        bars, ends = families[edge.d.split()[0]]
        for kind, at, low, high in _strokes(edge.d):
            if kind == "H":
                left, right = bars.get(at, (low, high))
                bars[at] = (min(left, low), max(right, high))
        ends.append(_ends(edge.d)[1])
    return families


@pytest.fixture(params=[True, False], ids=["partners", "no-partners"])
def layout(request):
    return _tree(request.param)


def test_co_parents_sit_side_by_side(layout):
    graph = Graph(_rows())
    pos = {n.person_id: (n.x, n.y) for n in layout.nodes}
    for child in pos:
        parents = [p for p in graph.parents[child] if p in pos and pos[p][1] < pos[child][1]]
        if len(parents) == 2:
            (ax, ay), (bx, by) = pos[parents[0]], pos[parents[1]]
            assert ay == by and abs(abs(ax - bx) - SLOT) < 0.01, (child, parents)


def test_every_child_is_under_its_familys_line(layout):
    for start, (bars, ends) in _families(layout).items():
        for x, _y in ends:
            if bars:
                assert any(left - 0.5 <= x <= right + 0.5 for left, right in bars.values())
            else:
                assert abs(float(start[1:].split(",")[0]) - x) < 0.5, start


def test_family_lines_at_one_height_leave_room_between_their_ends(layout):
    lines = [
        (y, left, right, start)
        for start, (bars, _ends) in _families(layout).items()
        for y, (left, right) in bars.items()
    ]
    for y, left, right, start in lines:
        for oy, oleft, oright, other in lines:
            if other == start:
                continue
            if abs(y - oy) < 14:
                assert oleft - right >= 24 - 0.01 or left - oright >= 24 - 0.01, (start, other)


def test_no_line_crosses_a_node(layout):
    boxes = {n.person_id: (n.x, n.y - NODE_R, n.y + NODE_R + LABEL) for n in layout.nodes}

    def inside(point, box):
        x, top, bottom = box
        return abs(point[0] - x) <= NODE_R + 0.5 and top - 0.5 <= point[1] <= bottom + 0.5

    for edge in layout.edges:
        ends = _ends(edge.d)
        for pid, box in boxes.items():
            if any(inside(end, box) for end in ends):
                continue
            x, top, bottom = box
            for kind, at, low, high in _strokes(edge.d):
                if kind == "V":
                    crosses = abs(at - x) < NODE_R and low < bottom and high > top
                else:
                    crosses = top < at < bottom and low < x + NODE_R and high > x - NODE_R
                assert not crosses, (edge.style, edge.d, pid)


def test_the_guardian_line_shares_no_stretch_with_a_family_line(layout):
    family = [s for e in layout.edges if e.style == "parent" for s in _strokes(e.d)]
    guardian = [e for e in layout.edges if e.style == "guardian"]
    assert len(guardian) == 1
    for kind, at, low, high in _strokes(guardian[0].d):
        for okind, oat, olow, ohigh in family:
            if kind == okind and abs(at - oat) < 1:
                assert min(high, ohigh) - max(low, olow) <= 1, (kind, at, low, high)


def test_the_guardian_sits_next_to_her_friend():
    layout = _tree(True)
    pos = {n.person_id: (n.x, n.y) for n in layout.nodes}
    assert pos[20][1] == pos[1][1] and abs(abs(pos[20][0] - pos[1][0]) - SLOT) < 0.01
    assert any(e.style == "social" for e in layout.edges)


def test_the_filter_only_hides_partners_without_children():
    on, off = _tree(True), _tree(False)
    on_pos = {n.person_id: (n.x, n.y) for n in on.nodes}
    off_pos = {n.person_id: (n.x, n.y) for n in off.nodes}
    assert CHILDLESS <= set(on_pos)
    assert set(off_pos) == set(on_pos) - CHILDLESS
    graph = Graph(_rows())
    for child in off_pos:
        parents = sorted(p for p in graph.parents[child] if p in off_pos)
        if len(parents) == 2:
            a, b = parents
            assert (on_pos[a][0] < on_pos[b][0]) == (off_pos[a][0] < off_pos[b][0])
            assert on_pos[a][1] == off_pos[a][1]


def test_lines_are_drawn_in_order():
    """Family lines, then couple lines, then the dotted ones."""
    order = {"parent": 0, "partner": 1, "ex_partner": 1, "social": 2, "guardian": 2, "step": 2}
    styles = [order[e.style] for e in _tree(True).edges]
    assert styles == sorted(styles)


def test_without_the_filter_a_co_parents_own_child_still_shows():
    rows = [r for r in _rows() if r[2] != K.STEP_PARENT]  # P34: only P26's son
    layout = tree_layout.family_tree(Graph(rows), FOCUS, partners=False)
    assert layout.node(34) and layout.node(26)
