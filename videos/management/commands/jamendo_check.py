"""Check the Jamendo Client ID and count the importable songs of each tag."""

from django.core.management.base import BaseCommand, CommandError

from videos.models import MusicTag
from videos.services import jamendo, music_import


class Command(BaseCommand):
    help = "Check JAMENDO_CLIENT_ID and show, per tag, how many valid candidates there are."

    def handle(self, *args, **options):
        client = jamendo.Client.from_settings()
        if not client.configured:
            raise CommandError("Set JAMENDO_CLIENT_ID (Jamendo developer portal).")
        for tag in MusicTag.objects.filter(active=True):
            valid = total = 0
            try:
                for _key, query in music_import._queries(tag):
                    tracks, _more = client.tracks(**query, instrumental=tag.instrumental_only)
                    total += len(tracks)
                    valid += sum(1 for track in tracks if not music_import.accepted(track))
            except jamendo.JamendoError as exc:
                raise CommandError(f"Jamendo did not answer: {exc}") from None
            self.stdout.write(
                f"  {tag.name}: {valid} downloadable with a valid licence "
                f"in the first {total} results"
            )
        self.stdout.write("Jamendo reachable with this Client ID.")
