"""The «Importar música» button from the console (docs/spec/music-tags.md)."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from videos.models import ImportedSong, MusicTag
from videos.services import jamendo, music_import


class Command(BaseCommand):
    help = "Import Creative Commons music from Jamendo for the tags below their target."

    def add_arguments(self, parser):
        parser.add_argument("--tag", action="append", help="Only this tag (repeatable).")
        parser.add_argument("--limit", type=int, help="At most N songs per tag.")
        parser.add_argument("--more", action="store_true", help="Go on from the last search.")
        parser.add_argument("--dry-run", action="store_true", help="Only list the candidates.")

    def handle(self, *args, **options):
        tags = None
        if options["tag"]:
            tags = [tag for tag in MusicTag.objects.all() if tag.name in options["tag"]]
            if not tags:
                raise CommandError("No such tag.")
        try:
            batch = music_import.build_preview(
                None, tags, more=options["more"], limit=options["limit"]
            )
        except jamendo.JamendoError as exc:
            raise CommandError(f"Jamendo did not answer: {exc}") from None
        songs = list(batch.songs.prefetch_related("tags"))
        for song in songs:
            tags_text = ", ".join(tag.name for tag in song.tags.all())
            self.stdout.write(
                f"  {song.artist} — {song.title} ({round(song.duration)} s, "
                f"{song.license_name}) [{tags_text}]"
            )
        self.stdout.write(f"{len(songs)} candidates.")
        if options["dry_run"] or not songs:
            music_import.discard_previews()
            return
        try:
            music_import.confirm(None, batch, [song.pk for song in songs])
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from None
        while music_import.download_next(pause=lambda seconds: None) is not None:
            pass
        failed = batch.songs.filter(status=ImportedSong.Status.FAILED).count()
        self.stdout.write(f"Downloaded {len(songs) - failed}, failed {failed}.")
