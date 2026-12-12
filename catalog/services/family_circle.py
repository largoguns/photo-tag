"""The family circle of one or more seed persons (docs/spec/family-sites.md).

For each seed: the seed, their ancestors (every generation), their siblings (half-siblings
too), the descendants of the seed and of their siblings (every generation), and the
partners of all of them (ex-partners only if asked). With several seeds, the union.

Not in it, although they are family: the seed's uncles and aunts, their cousins and the
cousins' descendants, the parents of the partners, and any social relationship. Only
accepted relationships (kinship.Graph) and what follows from them.
"""

from collections import defaultdict

from catalog.services import kinship

SEED, ANCESTOR, SIBLING, DESCENDANT, PARTNER = (
    "seed",
    "ancestor",
    "sibling",
    "descendant",
    "partner",
)
ORDER = (SEED, ANCESTOR, SIBLING, DESCENDANT, PARTNER)


def _descendants(graph, starts):
    """Everyone below `starts` through children and explicit grandchildren."""
    lower = defaultdict(set)
    for person, uppers in graph.upper.items():
        for upper in uppers:
            lower[upper].add(person)
    seen, stack = set(), list(starts)
    while stack:
        current = stack.pop()
        for below in graph.children[current] | lower[current]:
            if below not in seen:
                seen.add(below)
                stack.append(below)
    return seen


def circle(seed_ids, include_ex_partners=False, graph=None):
    """{person id: group} of the circle, each person in the first group that fits
    (seed, ancestor, sibling, descendant, partner)."""
    graph = graph or kinship.Graph.load()
    groups = {}

    def put(person_ids, group):
        for pid in person_ids:
            groups.setdefault(pid, group)

    seeds = list(dict.fromkeys(seed_ids))
    put(seeds, SEED)
    for seed in seeds:
        put(graph.ancestors(seed), ANCESTOR)
    siblings = {}
    for seed in seeds:
        siblings[seed] = graph.siblings_of(seed)
        put(siblings[seed], SIBLING)
    for seed in seeds:
        put(_descendants(graph, {seed, *siblings[seed]}), DESCENDANT)
    blood = list(groups)
    for pid in blood:
        put(graph.partners[pid], PARTNER)
        if include_ex_partners:
            put(graph.ex_partners[pid], PARTNER)
    return groups


def tree_graph(circle_ids, include_ex_partners=False, graph=None):
    """The graph of the circle alone: only family relationships between two of its
    members (the tree of the site never shows anyone else)."""
    graph = graph or kinship.Graph.load()
    members = set(circle_ids)
    skip = set() if include_ex_partners else {kinship.K.EX_PARTNER}
    return kinship.Graph(
        edge
        for edge in graph.edges
        if edge[0] in members
        and edge[1] in members
        and kinship.tree_of(edge[2]) == kinship.FAMILY  # «Lo crio» too (family-tree.md)
        and edge[2] not in skip
    )
