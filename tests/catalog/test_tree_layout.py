import time
from collections import defaultdict

from catalog.models import Relationship
from catalog.services import tree_layout
from catalog.services.kinship import Graph
from catalog.services.tree_layout import NODE_R, SLOT

K = Relationship.Kind

# Ids:
#   10 ─┬─ 11          12 ─┬─ 13           great-grandparent 20 → 10
#       └── 1 ─┬─ 2 ───────┘ (2: child of 12 and 13)      14: uncle (12, 13 → 14)
#              ├── 3 (focus) ─┬─ 30 (partner)    31 (ex-partner of 3)
#              │              ├── 40 (child of 3 and 30)
#              │              └── 41 (child of 3 and 31: half sibling of 40)
#              └── 4 (sibling) → 42 (nephew)
#   15: child of 14 (cousin)       50: friend of 3, 51: coworker of 50
ROWS = [
    (20, 10, K.PARENT),
    (10, 11, K.PARTNER),
    (10, 1, K.PARENT),
    (11, 1, K.PARENT),
    (12, 13, K.PARTNER),
    (12, 2, K.PARENT),
    (13, 2, K.PARENT),
    (12, 14, K.PARENT),
    (13, 14, K.PARENT),
    (14, 15, K.PARENT),
    (1, 2, K.PARTNER),
    (1, 3, K.PARENT),
    (2, 3, K.PARENT),
    (1, 4, K.PARENT),
    (2, 4, K.PARENT),
    (3, 30, K.PARTNER),
    (3, 31, K.EX_PARTNER),
    (3, 40, K.PARENT),
    (30, 40, K.PARENT),
    (3, 41, K.PARENT),
    (31, 41, K.PARENT),
    (4, 42, K.PARENT),
    (3, 50, K.FRIEND),
    (50, 51, K.COWORKER),
]


def graph(rows=ROWS):
    return Graph(rows)


def positions(layout):
    return {node.person_id: (node.x, node.y) for node in layout.nodes}


def assert_no_overlaps(layout):
    rows = defaultdict(list)
    for node in layout.nodes:
        rows[node.y].append(node.x)
    for xs in rows.values():
        xs.sort()
        assert all(b - a >= SLOT - 0.01 for a, b in zip(xs, xs[1:], strict=False)), xs


def test_generations_go_in_rows():
    layout = tree_layout.family_tree(graph(), 3)
    pos = positions(layout)
    levels = {node.person_id: node.level for node in layout.nodes}

    assert levels[3] == 0 and levels[1] == levels[2] == -1 and levels[10] == -2
    assert levels[20] == -3 and levels[40] == levels[42] == 1
    assert pos[1][1] < pos[3][1] < pos[40][1]
    assert pos[3][1] == pos[4][1] == pos[15][1]  # siblings and cousins on the same row
    assert layout.node(3).focus


def test_nobody_overlaps_and_partners_are_adjacent():
    layout = tree_layout.family_tree(graph(), 3)
    pos = positions(layout)
    assert_no_overlaps(layout)
    assert abs(pos[1][0] - pos[2][0]) == SLOT
    assert {abs(pos[3][0] - pos[30][0]), abs(pos[3][0] - pos[31][0])} <= {SLOT, 2 * SLOT}


def test_children_hang_from_their_parents():
    layout = tree_layout.family_tree(graph(), 3)
    pos = positions(layout)
    left, right = sorted((pos[1][0], pos[2][0]))
    # The couple sits over its children.
    kids = (pos[3][0], pos[4][0])
    assert min(kids) - SLOT <= (left + right) / 2 <= max(kids) + SLOT
    parent_edges = [e for e in layout.edges if e.style == "parent"]
    middle = (pos[1][0] + pos[2][0]) / 2
    assert any(_start(e.d) == (middle, pos[1][1]) for e in parent_edges)
    # Half siblings: one connector from each couple.
    assert any(_end(e.d) == (pos[41][0], pos[41][1] - NODE_R) for e in parent_edges)
    assert any(_end(e.d) == (pos[40][0], pos[40][1] - NODE_R) for e in parent_edges)


def test_partner_and_ex_partner_edges():
    styles = {e.style for e in tree_layout.family_tree(graph(), 3).edges}
    assert {"partner", "ex_partner", "parent"} <= styles


def test_generation_limits():
    layout = tree_layout.family_tree(graph(), 3, up=1, down=1)
    ids = {n.person_id for n in layout.nodes}
    assert {1, 2, 4, 40, 41, 42} <= ids
    assert not ids & {10, 11, 12, 13, 14, 15, 20}
    assert tree_layout.clamp_generations("9") == 5
    assert tree_layout.clamp_generations("x") == 3


def test_partners_filter_hides_only_partners_without_children():
    rows = [*ROWS, (4, 32, K.PARTNER)]  # 32: the sibling's partner, no children
    layout = tree_layout.family_tree(graph(rows), 3, partners=False)
    pos = positions(layout)
    assert 32 not in pos
    # Co-parents stay, side by side: the partner and the ex-partner of the focus.
    assert {30, 31, 40, 41} <= set(pos)
    assert {abs(pos[3][0] - pos[30][0]), abs(pos[3][0] - pos[31][0])} <= {SLOT, 2 * SLOT}
    assert 32 in positions(tree_layout.family_tree(graph(rows), 3))


def test_in_laws_and_direct_links_filters():
    rows = [*ROWS, (60, 3, K.PARENT_IN_LAW), (3, 61, K.COUSIN)]
    full = tree_layout.family_tree(graph(rows), 3)
    assert {60, 61} <= {n.person_id for n in full.nodes}
    assert full.node(60).level == -1 and full.node(61).level == 0
    # Nothing joins them yet: no line, they show their kinship under the name instead.
    assert full.node(60).unlinked and full.node(61).unlinked
    assert {e.style for e in full.edges} <= {"partner", "ex_partner", "parent"}

    bare = tree_layout.family_tree(graph(rows), 3, in_laws=False, direct=False)
    assert not {60, 61} & {n.person_id for n in bare.nodes}


def test_roles_relative_to_the_center():
    layout = tree_layout.family_tree(graph(), 3)
    roles = {n.person_id: n.role for n in layout.nodes}
    assert roles[1] == "parent" and roles[4] == "sibling" and roles[15] == "cousin"
    assert roles[30] == "partner" and roles[10] == "grandparent" and roles[3] == ""


def test_a_person_without_relationships():
    layout = tree_layout.family_tree(graph(), 999)
    assert [n.person_id for n in layout.nodes] == [999]
    assert layout.width > 0 and layout.height > 0


def test_node_cap(monkeypatch):
    monkeypatch.setattr(tree_layout, "MAX_FAMILY_NODES", 5)
    layout = tree_layout.family_tree(graph(), 3)
    assert len(layout.nodes) == 5 and layout.truncated


def test_social_rings_depth_and_filters():
    rows = [*ROWS, (3, 52, K.ACTIVITY_MATE, "Fútbol"), (3, 53, K.ACTIVITY_MATE, "Coro")]
    g = graph([(*r, "") if len(r) == 3 else r for r in rows])

    one = tree_layout.social_graph(g, 3)
    assert {n.person_id for n in one.nodes} == {3, 50, 52, 53}  # family is not here
    assert one.node(50).role == "friend" and one.node(52).activity == "Fútbol"

    two = tree_layout.social_graph(g, 3, depth=2)
    assert two.node(51).level == 2
    assert {K.FRIEND, K.COWORKER} <= set(two.kinds)

    friends = tree_layout.social_graph(g, 3, kinds=["friend"])
    assert {n.person_id for n in friends.nodes} == {3, 50}
    football = tree_layout.social_graph(g, 3, activity="futbol")
    assert {n.person_id for n in football.nodes} == {3, 52}


def test_social_nodes_are_on_rings_around_the_center():
    layout = tree_layout.social_graph(graph(), 3)
    center = layout.node(3)
    friend = layout.node(50)
    assert friend.y < center.y  # the first one goes on top
    assert layout.width == layout.height


def test_large_family_is_fast():
    rows = []
    # 1 000 people: 10 generations of couples with three children each, wide but shallow.
    next_id = 2
    level = [1]
    while next_id < 1000:
        new_level = []
        for parent in level:
            partner = next_id
            rows.append((min(parent, partner), max(parent, partner), K.PARTNER))
            next_id += 1
            for _ in range(3):
                rows += [(parent, next_id, K.PARENT), (partner, next_id, K.PARENT)]
                new_level.append(next_id)
                next_id += 1
        level = new_level
    start = time.perf_counter()
    layout = tree_layout.family_tree(Graph(rows), level[0], up=5, down=5)
    assert time.perf_counter() - start < 0.3
    assert_no_overlaps(layout)


def _bars(layout):
    """Horizontal parent lines as (y, start x of the family, left, right)."""
    bars = set()
    for edge in layout.edges:
        if edge.style != "parent":
            continue
        sx = _start(edge.d)[0]
        for kind, y, low, high in _strokes(edge.d):
            if kind == "H":
                bars.add((y, sx, low, high))
    return bars


def test_each_partner_sits_on_their_parents_side_and_family_lines_do_not_merge():
    # Two grandmothers with no relation between them: 60 → mum (63); 61 → dad (62) and his
    # sister 64 (partner 65). Dad and mum have 66 (focus) and 67.
    rows = [
        (60, 63, K.PARENT),
        (61, 62, K.PARENT),
        (61, 64, K.PARENT),
        (64, 65, K.PARTNER),
        (62, 63, K.PARTNER),
        (62, 66, K.PARENT),
        (63, 66, K.PARENT),
        (62, 67, K.PARENT),
        (63, 67, K.PARENT),
    ]
    layout = tree_layout.family_tree(Graph(rows), 66)
    pos = positions(layout)
    assert_no_overlaps(layout)
    dad, mum, aunt = pos[62][0], pos[63][0], pos[64][0]
    assert not min(dad, aunt) < mum < max(dad, aunt)  # mum is not between dad and his sister
    # Lines of different families never overlap at the same height.
    bars = _bars(layout)
    for y1, s1, l1, r1 in bars:
        for y2, s2, l2, r2 in bars:
            if y1 == y2 and s1 != s2:
                assert r1 < l2 or r2 < l1, (y1, (l1, r1), (l2, r2))


def _family_of_the_screenshots(extra=()):
    """Grandmother 60 → dad 62 and aunt 64 (ex-partner 65, daughter 73); grandmother 61 →
    mum 63. Dad and mum → 66 (focus), 67, 68. 77: a cousin whose parent is not in the tree.
    The focus has explicit links to a sibling, the cousins and a sibling-in-law."""
    rows = [
        *extra,
        (60, 62, K.PARENT),
        (60, 64, K.PARENT),
        (61, 63, K.PARENT),
        (62, 63, K.PARTNER),
        (64, 65, K.EX_PARTNER),
        (64, 73, K.PARENT),
        (65, 73, K.PARENT),
        (68, 69, K.PARTNER),
        (66, 68, K.SIBLING),
        (66, 73, K.COUSIN),
        (66, 77, K.COUSIN),
        (66, 69, K.SIBLING_IN_LAW),
    ]
    for child in (66, 67, 68):
        rows += [(62, child, K.PARENT), (63, child, K.PARENT)]
    return tree_layout.family_tree(Graph(rows), 66)


def test_a_child_marrying_into_another_family_sits_on_its_edge():
    layout = _family_of_the_screenshots()
    pos = positions(layout)
    assert_no_overlaps(layout)
    grandma_dad, grandma_mum = pos[60][0], pos[61][0]
    dad, mum, aunt = pos[62][0], pos[63][0], pos[64][0]
    assert grandma_dad < grandma_mum and aunt < dad < mum
    # No family line crosses another one.
    bars = _bars(layout)
    for y1, s1, l1, r1 in bars:
        for y2, s2, l2, r2 in bars:
            if y1 == y2 and s1 != s2:
                assert r1 < l2 or r2 < l1


def test_only_relatives_the_tree_cannot_join_are_marked():
    layout = _family_of_the_screenshots()
    unlinked = {n.person_id for n in layout.nodes if n.unlinked}
    assert unlinked == {77}  # siblings, the cousin 73 and the sibling-in-law are joined
    assert layout.node(77).role == "cousin"


def test_unlinked_people_sit_next_to_their_row():
    layout = _family_of_the_screenshots()
    row = sorted(n.x for n in layout.nodes if n.y == layout.node(77).y)
    gaps = [b - a for a, b in zip(row, row[1:], strict=False)]
    assert layout.node(77).x == row[-1] and gaps[-1] == SLOT


def test_a_loose_cousin_brings_their_siblings_and_children():
    """Regression: Susi (77) is an explicit cousin with no parent in the tree; her brothers
    Mayte (80) and Pablo (81) are cousins too (deduced) and Dámaris (82) is her daughter.
    Before, only Susi was drawn."""
    layout = _family_of_the_screenshots(
        extra=[(77, 80, K.SIBLING), (77, 81, K.SIBLING), (77, 82, K.PARENT)]
    )
    pos = positions(layout)
    assert {77, 80, 81, 82} <= set(pos)
    assert pos[80][1] == pos[81][1] == pos[77][1]  # same row as Susi…
    assert pos[82][1] > pos[77][1]  # …and her daughter below
    assert layout.node(80).unlinked and layout.node(80).role == "cousin"
    row = sorted((x, pid) for pid, (x, y) in pos.items() if y == pos[77][1])
    ids = [pid for _x, pid in row]
    start = ids.index(min(77, 80, 81, key=ids.index))
    assert set(ids[start : start + 3]) == {77, 80, 81}  # the three siblings together
    assert_no_overlaps(layout)


# --- Siblings by their parents, lines apart, guardians anchored (family-tree.md) ---------

ANA, PEPE, MARI_CARMEN, TITO_PEPE, PAPA, MAMA, ADRIAN, TATA = range(100, 108)


def _grandparents(extra=()):
    """Abuela Ana and Abuelo Pepe → Tita Mari Carmen and Papá; Tito Pepe is Ana's alone
    (his id between theirs). Papá and Mamá → Adrián (focus). La Tata raised Mari Carmen."""
    rows = [
        (ANA, PEPE, K.PARTNER),
        (PAPA, MAMA, K.PARTNER),
        (ANA, TITO_PEPE, K.PARENT),
        (TATA, MARI_CARMEN, K.GUARDIAN),
        *extra,
    ]
    for child in (MARI_CARMEN, PAPA):
        rows += [(ANA, child, K.PARENT), (PEPE, child, K.PARENT)]
    rows += [(PAPA, ADRIAN, K.PARENT), (MAMA, ADRIAN, K.PARENT)]
    return tree_layout.family_tree(Graph(rows), ADRIAN)


def _start(d):
    return tuple(float(v) for v in d.split()[0][1:].split(","))


def _end(d):
    x = y = 0.0
    tokens = d.split()
    for i, token in enumerate(tokens):
        if token[0] == "M":
            x, y = (float(v) for v in token[1:].split(","))
        elif token[0] == "H":
            x = float(token[1:])
        elif token[0] == "V":
            y = float(token[1:])
        elif token[0] == "Q":
            x, y = (float(v) for v in tokens[i + 1].split(","))
    return x, y


def _strokes(d):
    """Horizontal and vertical stretches of an SVG path of M, H, V and Q (rounded corner)
    commands, as ("H", y, x0, x1) and ("V", x, y0, y1); a corner counts as its square
    corner, so the stretches are those of the orthogonal polyline."""
    strokes, x, y = [], 0.0, 0.0
    tokens = d.split()
    skip = False
    for token in tokens:
        if skip:
            skip = False
            continue
        if token[0] == "Q":  # the stretch so far reaches the corner, the next leaves it
            cx, cy = (float(v) for v in token[1:].split(","))
            if strokes:
                kind, at, low, high = strokes[-1]
                corner = cx if kind == "H" else cy
                strokes[-1] = (kind, at, min(low, corner), max(high, corner))
            x, y = cx, cy
            skip = True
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
    return strokes


def _families(layout):
    """{start of the family's line: (horizontal stretches, vertical stretches)}."""
    families = defaultdict(lambda: ([], []))
    for edge in layout.edges:
        if edge.style != "parent":
            continue
        bars, drops = families[edge.d.split()[0]]
        for kind, at, low, high in _strokes(edge.d):
            (bars if kind == "H" else drops).append((at, low, high))
    return families


def assert_family_lines_apart(layout):
    families = _families(layout)
    for key, (bars, _drops) in families.items():
        if not bars:
            continue
        left = min(low for _y, low, _high in bars)
        right = max(high for _y, _low, high in bars)
        for other, (other_bars, other_drops) in families.items():
            if other == key:
                continue
            # No drop of another family between the ends of this line (in its gap)…
            y = bars[0][0]
            gap = (y - tree_layout.ROW / 3, y + tree_layout.ROW / 3)
            inside = [
                x
                for x, low, high in other_drops
                if left < x < right and low < gap[1] and high > gap[0]
            ]
            assert not inside, (key, other)
            # …and never the same height over overlapping stretches.
            for y, low, high in bars:
                for oy, olow, ohigh in other_bars:
                    if abs(y - oy) < 10:
                        assert high < olow or ohigh < low, (key, other, y)


def test_a_child_of_one_parent_goes_on_that_parents_side():
    layout = _grandparents()
    pos = positions(layout)
    assert_no_overlaps(layout)
    assert pos[ANA][0] < pos[PEPE][0]
    tito = pos[TITO_PEPE][0]
    assert tito < pos[MARI_CARMEN][0] < pos[PAPA][0]  # on Ana's side, outside the couple's
    couple = [
        stroke
        for edge in layout.edges
        if edge.style == "parent" and _start(edge.d)[0] == (pos[ANA][0] + pos[PEPE][0]) / 2
        for stroke in _strokes(edge.d)
        if stroke[0] == "H"
    ]
    assert couple and all(not low <= tito <= high for _h, _y, low, high in couple)


def test_family_lines_never_cover_another_familys_drops():
    assert_family_lines_apart(_grandparents())
    assert_family_lines_apart(_family_of_the_screenshots())
    assert_family_lines_apart(tree_layout.family_tree(graph(), 3))


def test_overlapping_lines_go_at_different_heights_the_shorter_nearer_the_children():
    lanes = tree_layout._parent_lanes({"wide": (0, 500), "short": (100, 200), "apart": (600, 700)})
    assert lanes["short"] - lanes["wide"] >= 10  # lower: nearer the children


def test_a_crossing_line_leaves_a_bridge():
    d = tree_layout._path([(0, 0), (0, 50), (200, 50), (200, 100)], [(100, 0, 80)])
    assert d == "M0,0 V44 Q0,50 6,50 H95 M105,50 H194 Q200,50 200,56 V100"
    # A vertical stretch leaves one where a horizontal line crosses it.
    d = tree_layout._path([(0, 0), (0, 100)], across=[(50, -10, 10)], bridge=2)
    assert d == "M0,0 V48 M0,52 V100"


def test_a_guardian_sits_next_to_the_friend_who_is_the_wards_mother():
    layout = _grandparents(extra=[(ANA, TATA, K.FRIEND)])
    pos = positions(layout)
    assert_no_overlaps(layout)
    assert pos[TATA][1] == pos[ANA][1]  # the anchor's row
    assert pos[TATA][0] == pos[ANA][0] - SLOT  # right next to her, away from Pepe
    social = [e for e in layout.edges if e.style == "social"]
    assert len(social) == 1
    assert social[0].label_role == "friend" and social[0].label_person == TATA
    assert social[0].icon_x is None  # no heart
    guardian = next(e for e in layout.edges if e.style == "guardian")
    ends = {TATA, MARI_CARMEN}
    for kind, at, low, high in _strokes(guardian.d):
        for node in layout.nodes:
            if node.person_id in ends:
                continue
            top, bottom = node.y - NODE_R, node.y + NODE_R + tree_layout.LABEL
            if kind == "V":
                assert not (abs(at - node.x) < NODE_R and low < bottom and high > top)
            else:
                assert not (top < at < bottom and low < node.x + NODE_R and high > node.x - NODE_R)
    assert_family_lines_apart(layout)


def test_without_a_social_link_the_guardian_sits_next_to_the_nearest_parent():
    layout = _grandparents()
    pos = positions(layout)
    assert_no_overlaps(layout)
    neighbours = [p for p in (ANA, PEPE) if pos[p][1] == pos[TATA][1]]
    assert any(abs(pos[p][0] - pos[TATA][0]) == SLOT for p in neighbours)
    assert not [e for e in layout.edges if e.style == "social"]
    assert layout.node(TATA).note_for == (MARI_CARMEN,)


def test_the_guardian_label_follows_who_they_raised():
    from catalog.services import kinship

    assert str(kinship.guardian_label(["female"])) == "La crio"
    assert str(kinship.guardian_label(["male"])) == "Lo crio"
    assert str(kinship.guardian_label(["male", "male"])) == "Los crio"
    assert str(kinship.guardian_label(["female", "male"])) == "Crio a 2"


def test_lines_whose_ends_nearly_touch_go_14_px_apart():
    lanes = tree_layout._parent_lanes({"alone": (0, 100), "couple": (104, 300)})
    assert abs(lanes["alone"] - lanes["couple"]) == 14
    lanes = tree_layout._parent_lanes({"alone": (0, 100), "couple": (124, 300)})
    assert lanes["alone"] == lanes["couple"]  # 24 px apart: the same height
