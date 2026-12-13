"""«Árbol genealógico» screen (spec section 5.12): family tree and relationship network."""

from django.db.models import Count, Q
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from catalog import presenters
from catalog.models import Face, Person, RelationshipKind
from catalog.services import kinship, life_dates, tree_layout, vetoes
from catalog.services.avatars import face_url

NAME_CHARS = 16  # longer names are cut in the drawing (the full one is in the title)


def _central_person(request):
    value = request.GET.get("person", "")
    if value.isdigit():
        person = Person.objects.filter(pk=value).first()
        if person and not vetoes.person_hidden(request.user, person):
            return person.resolved()
    return Person.objects.filter(user=request.user, merged_into__isnull=True).first()


def _people_to_choose(user):
    people = list(
        vetoes.hide(Person.objects.active(), user)
        .filter(is_provisional=False)
        .annotate(
            photo_count=Count(
                "faces__photo", filter=Q(faces__status=Face.Status.ACTIVE), distinct=True
            )
        )
        .order_by("display_name")
    )
    avatars = presenters.person_avatars([p.pk for p in people])
    for person in people:
        person.avatar_id = avatars.get(person.pk)
    return people


def _flag(params, name):
    return params.get(name) != "0"


def _short(name):
    return name if len(name) <= NAME_CHARS else name[: NAME_CHARS - 1].rstrip() + "…"


def _level_title(mode, level):
    if mode == "social":
        return _("Relaciones directas") if level == 1 else _("Segundo grado")
    if level == 0:
        return _("Su generación")
    if level < 0:
        return ngettext("%(n)s generación por encima", "%(n)s generaciones por encima", -level) % {
            "n": -level
        }
    return ngettext("%(n)s generación por debajo", "%(n)s generaciones por debajo", level) % {
        "n": level
    }


def tree(request):
    params = request.GET
    mode = "social" if params.get("mode") == "social" else "family"
    focus = _central_person(request)
    me = Person.objects.filter(user=request.user, merged_into__isnull=True).first()
    if me and vetoes.person_hidden(request.user, me):
        me = None
    context = {
        "params": params,
        "mode": mode,
        "focus": focus,
        "people": _people_to_choose(request.user),
        "me": me,
    }
    if focus is None:
        return render(request, "catalog/tree.html", context)

    # Persons the user vetoed leave the tree with their relationships: shared children
    # hang from the other parent alone (docs/spec/vetoes.md).
    graph = kinship.Graph.load(hidden=vetoes.vetoed_ids(request.user))
    if mode == "family":
        up = tree_layout.clamp_generations(params.get("up"))
        down = tree_layout.clamp_generations(params.get("down"))
        layout = tree_layout.family_tree(
            graph,
            focus.pk,
            up=up,
            down=down,
            partners=_flag(params, "partners"),
            in_laws=_flag(params, "in_laws"),
            direct=_flag(params, "direct"),
            steps=_flag(params, "steps"),
        )
        styles = {edge.style for edge in layout.edges}
        context.update(
            up=up,
            down=down,
            generation_choices=[(n, str(n)) for n in range(1, tree_layout.MAX_GENERATIONS + 1)],
            family_toggles=[
                (
                    "partners",
                    _("Parejas sin hijos"),
                    _flag(params, "partners"),
                    _("Muestra también las parejas que no tienen hijos en el árbol"),
                ),
                ("in_laws", _("Familia política"), _flag(params, "in_laws"), ""),
                ("direct", _("Enlaces directos"), _flag(params, "direct"), ""),
                ("steps", _("Hijastros y quien los crio"), _flag(params, "steps"), ""),
            ],
            # Only the lines that are not plain kinship (family-tree.md).
            legend=[
                (style, label)
                for style, label in (("step", _("Hijastro")), ("guardian", _("Lo crio")))
                if style in styles
            ],
        )
    else:
        kind = params.get("kind", "")
        kind = kind if kind in kinship.SOCIAL_KINDS else ""
        layout = tree_layout.social_graph(
            graph,
            focus.pk,
            kinds=[kind] if kind else None,
            activity=params.get("activity", ""),
            depth=params.get("depth", "1"),
        )
        activities = sorted(
            {act for *_rest, k, act in graph.edges if k == RelationshipKind.ACTIVITY_MATE and act}
        )
        context.update(
            kind=kind,
            kind_label=RelationshipKind(kind).label if kind else "",
            kind_options=[
                (k.value, k.label) for k in RelationshipKind if k in kinship.SOCIAL_KINDS
            ],
            activities=activities,
            activity_choices=[(a, a) for a in activities],
            legend=[(k, RelationshipKind(k).label) for k in layout.kinds],
        )

    persons = Person.objects.in_bulk([node.person_id for node in layout.nodes])
    avatars = presenters.person_avatars(list(persons))
    for edge in layout.edges:  # «amiga»: the link of a guardian with the one beside them
        if edge.label_role and edge.label_person in persons:
            sex = persons[edge.label_person].known_sex
            edge.label = str(kinship.role_label(edge.label_role, sex)).lower()
    nodes = []
    for node in layout.nodes:
        person = persons.get(node.person_id)
        if person is None:
            continue
        role = node.role or node.note  # «lo crio» for someone who only raised a relative
        # Gendered as the node's person; «Lo crio» as the person raised: the focus for a
        # role, the persons they raised drawn in the tree for a note.
        if not node.role and node.note == "guardian" and node.note_for:
            raised = [persons[pid].known_sex for pid in node.note_for if pid in persons]
            label = str(kinship.guardian_label(raised))
        else:
            subject_sex = focus.known_sex if node.role else ""
            sex = kinship.label_sex(role, person.known_sex, subject_sex)
            label = str(kinship.role_label(role, sex)) if role else ""
        if node.activity:
            label = f"{label} · {node.activity}"
        avatar = avatars.get(person.pk)
        nodes.append(
            {
                "node": node,
                "person": person,
                "short_name": _short(person.shown_name),
                # «1950–2010» (docs/spec/life-dates.md).
                "years": life_dates.years_label(person),
                "role": label,
                "avatar_url": face_url(avatar),
                "image_x": node.x - tree_layout.NODE_R,
                "image_y": node.y - tree_layout.NODE_R,
                "name_y": node.y + tree_layout.NODE_R + 18,
                "role_y": node.y + tree_layout.NODE_R + 34,
                "years_y": node.y + tree_layout.NODE_R + (50 if node.unlinked and label else 34),
            }
        )
    levels = {}
    for item in sorted(nodes, key=lambda i: (i["node"].level, i["node"].x)):
        if not item["node"].focus:
            levels.setdefault(item["node"].level, []).append(item)
    context.update(
        layout=layout,
        nodes=nodes,
        node_r=tree_layout.NODE_R,
        list_view=params.get("view") == "list",
        list_levels=[(_level_title(mode, level), items) for level, items in sorted(levels.items())],
    )
    # Desktop side panel: the user's own person until a node is selected.
    if me:
        context.update(_panel_context(request.user, me, _("Tú")))
    return render(request, "catalog/tree.html", context)


TREE_PANEL_PHOTOS = 6


def _panel_context(user, person, role=""):
    from django.db.models import F

    from catalog.models import Photo

    photos = (
        Photo.objects.visible()
        .filter(faces__person=person, faces__status=Face.Status.ACTIVE)
        .distinct()
        .order_by(F("date_value").desc(nulls_last=True), "-pk")
    )
    return {
        "panel_person": person,
        "panel_role": role,
        "panel_years": life_dates.years_label(person),
        "panel_avatar": presenters.person_avatars([person.pk]).get(person.pk),
        "panel_photos": list(photos[:TREE_PANEL_PHOTOS]),
    }


def tree_person_panel(request, pk):
    """The side panel of the tree on desktop (docs/spec/desktop-layout.md, 3.3): the
    selected person's face, name, kinship, six photos and actions."""
    from django.http import Http404
    from django.shortcuts import get_object_or_404

    person = get_object_or_404(Person, pk=pk)
    if vetoes.person_hidden(request.user, person):
        raise Http404
    role = request.GET.get("role", "")[:100]  # the node's label, already shown in the tree
    context = _panel_context(request.user, person.resolved(), role)
    context["params"] = request.GET
    return render(request, "catalog/_tree_panel.html", context)
