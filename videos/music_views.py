"""Administración → Música (docs/spec/music-tags.md): tags, the Jamendo importer and the
imported songs. Thin views: the work is in services/music_import."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from accounts.permissions import admin_required
from accounts.services import audit
from videos.models import ImportedSong, MusicImport, MusicTag
from videos.services import jamendo, music, music_import

SONGS_PER_PAGE = 50


class MusicTagForm(forms.ModelForm):
    jamendo_tags = forms.CharField(
        label=gettext_lazy("Etiquetas de Jamendo"),
        required=False,
        help_text=gettext_lazy(
            "Separadas por comas: «happy, positive». Una canción con "
            "cualquiera de ellas recibe esta etiqueta."
        ),
    )

    class Meta:
        model = MusicTag
        fields = [
            "name",
            "name_en",
            "jamendo_tags",
            "jamendo_search",
            "instrumental_only",
            "target",
            "order",
            "active",
        ]
        help_texts = {
            "name": gettext_lazy("También es el nombre de su playlist: «PhotoTag – Emotivo»."),
            "jamendo_search": gettext_lazy("Texto que se busca además por nombre (opcional)."),
            "target": gettext_lazy("Canciones que se quieren tener en esta etiqueta."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["jamendo_tags"] = ", ".join(self.instance.jamendo_tags)

    def clean_jamendo_tags(self):
        words = [w.strip().lower() for w in self.cleaned_data["jamendo_tags"].split(",")]
        return list(dict.fromkeys(word for word in words if word))


def _status():
    found = music.library()
    used = music_import.used_bytes()
    limit = settings.MUSIC_IMPORT_MAX_BYTES
    return {
        "navidrome_available": found.available,
        "jamendo_configured": bool(settings.JAMENDO_CLIENT_ID),
        "used_bytes": used,
        "max_bytes": limit,
        "used_percent": min(100, round(100 * used / limit)) if limit else 0,
    }


def _tags():
    counts = music_import.tag_counts()
    tags = list(MusicTag.objects.all())
    for tag in tags:
        tag.count = counts.get(tag.pk, 0)
        tag.missing = max(0, tag.target - tag.count)
    return tags


def _songs(params):
    songs = ImportedSong.objects.exclude(status=ImportedSong.Status.CANDIDATE).prefetch_related(
        "tags"
    )
    if params.get("tag", "").isdigit():
        songs = songs.filter(
            assignments__tag_id=params["tag"],
            assignments__remove_pending=False,
            assignments__removed_by_hand=False,
        )
    if params.get("status") in ImportedSong.Status.values:
        songs = songs.filter(status=params["status"])
    else:
        songs = songs.exclude(status=ImportedSong.Status.REJECTED)
    if params.get("licence"):
        songs = songs.filter(license_name__icontains=params["licence"])
    return songs.distinct().order_by("-created_at", "-pk")


@admin_required
def music_admin(request):
    batch = MusicImport.objects.filter(
        status__in=[
            MusicImport.Status.QUEUED,
            MusicImport.Status.RUNNING,
            MusicImport.Status.PAUSED,
        ]
    ).first()
    songs = _songs(request.GET)
    licences = (
        ImportedSong.objects.exclude(license_name="")
        .values("license_name")
        .annotate(count=Count("pk"))
        .order_by("license_name")
    )
    return render(
        request,
        "videos/music_admin.html",
        {
            **_status(),
            "tags": _tags(),
            "batch": batch,
            "batch_progress": music_import.progress(batch) if batch else None,
            "preview": MusicImport.objects.filter(status=MusicImport.Status.PREVIEW).first(),
            "page": Paginator(songs, SONGS_PER_PAGE).get_page(request.GET.get("page")),
            "statuses": [s for s in ImportedSong.Status.choices if s[0] != "candidate"],
            "licences": [row["license_name"] for row in licences],
            "params": request.GET,
            "all_tags": MusicTag.objects.all(),
            "failed": ImportedSong.objects.filter(status=ImportedSong.Status.FAILED).count(),
        },
    )


@admin_required
def music_progress(request, pk):
    """HTMX: progress of a batch being downloaded («23 de 220 canciones»)."""
    batch = get_object_or_404(MusicImport, pk=pk)
    return render(
        request,
        "videos/_music_progress.html",
        {"batch": batch, "batch_progress": music_import.progress(batch)},
    )


@admin_required
def music_tag_edit(request, pk=None):
    tag = get_object_or_404(MusicTag, pk=pk) if pk else None
    old_name = tag.name if tag else ""
    form = MusicTagForm(request.POST or None, instance=tag)
    if request.method == "POST" and form.is_valid():
        tag = form.save()
        if old_name and old_name != tag.name:
            audit.log(request.user, "music.tag_rename", tag, old=old_name, new=tag.name)
            music_import.sync_playlists()  # its playlist is renamed too
        else:
            audit.log(request.user, "music.tag_edit", tag, name=tag.name)
        messages.success(request, _("Etiqueta «%(name)s» guardada.") % {"name": tag.name})
        return redirect("music_admin")
    return render(request, "videos/music_tag_form.html", {"form": form, "tag": tag})


@admin_required
@require_POST
def music_import_start(request):
    """«Importar música» / «Buscar más»: a preview of candidates from Jamendo."""
    if not settings.JAMENDO_CLIENT_ID:
        messages.error(request, _("Falta el Client ID de Jamendo (JAMENDO_CLIENT_ID)."))
        return redirect("music_admin")
    try:
        batch = music_import.build_preview(request.user, more=request.POST.get("more") == "1")
    except jamendo.JamendoError as exc:
        messages.error(request, _("Jamendo no respondió: %(error)s") % {"error": exc})
        return redirect("music_admin")
    if not batch.songs.exists():
        messages.info(
            request,
            _(
                "No hay canciones nuevas que importar: las etiquetas ya "
                "tienen sus canciones o Jamendo no tiene más."
            ),
        )
        music_import.discard_previews()
        return redirect("music_admin")
    return redirect("music_import_preview")


@admin_required
def music_import_preview(request):
    batch = MusicImport.objects.filter(status=MusicImport.Status.PREVIEW).first()
    if batch is None:
        return redirect("music_admin")
    if request.method == "POST":
        if request.POST.get("action") == "discard":
            music_import.discard_previews()
            messages.info(request, _("Vista previa descartada."))
            return redirect("music_admin")
        try:
            count = music_import.confirm(request.user, batch, request.POST.getlist("song"))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("music_admin")
        messages.success(
            request,
            _("Importación en marcha: el worker descargará %(count)s canciones.")
            % {"count": count},
        )
        return redirect("music_admin")
    songs = list(batch.songs.prefetch_related("tags").order_by("pk"))
    groups = {}
    for song in songs:
        first = next(iter(song.tags.all()), None)
        groups.setdefault(first, []).append(song)
    tags = {tag.pk: tag for tag in _tags()}
    return render(
        request,
        "videos/music_preview.html",
        {
            "batch": batch,
            "groups": [
                (tags.get(tag.pk, tag) if tag else None, rows) for tag, rows in groups.items()
            ],
            "count": len(songs),
            "estimated": sum(song.estimated_bytes for song in songs),
            "free": music_import.free_bytes(),
        },
    )


@admin_required
@require_POST
def music_batch(request, pk):
    """Pause or resume the download of a batch."""
    batch = get_object_or_404(MusicImport, pk=pk)
    music_import.set_paused(batch, request.POST.get("action") == "pause")
    return redirect("music_admin")


@admin_required
@require_POST
def music_song(request, pk):
    """«Cambiar etiquetas», «Eliminar» and «Reintentar» of an imported song."""
    song = get_object_or_404(
        ImportedSong.objects.exclude(status=ImportedSong.Status.CANDIDATE), pk=pk
    )
    action = request.POST.get("action")
    if action == "delete":
        music_import.delete(request.user, song)
        messages.success(request, _("«%(title)s» eliminada.") % {"title": song.title})
    elif action == "retry":
        music_import.retry(song)
        messages.success(request, _("«%(title)s»: se vuelve a intentar.") % {"title": song.title})
    elif action == "tags":
        tags = MusicTag.objects.filter(pk__in=request.POST.getlist("tag"))
        music_import.set_tags(request.user, song, tags)
        messages.success(request, _("Etiquetas de «%(title)s» guardadas.") % {"title": song.title})
    back = request.POST.get("next", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else "music_admin")


def music_counts():
    """For the Administration card: songs ready and with a problem."""
    rows = ImportedSong.objects.aggregate(
        ready=Count("pk", filter=Q(status=ImportedSong.Status.READY)),
        failed=Count("pk", filter=Q(status=ImportedSong.Status.FAILED)),
    )
    return rows
