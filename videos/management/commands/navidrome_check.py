"""Check the connection to Navidrome and list the playlists PhotoTag would use."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from videos.services import music
from videos.services.subsonic import Client, SubsonicError


class Command(BaseCommand):
    help = "Check Navidrome (music for the memory videos) and show PhotoTag's playlists."

    def handle(self, *args, **options):
        client = Client.from_settings()
        if not client.configured:
            raise CommandError("Set NAVIDROME_URL, NAVIDROME_USER and NAVIDROME_PASSWORD.")
        try:
            client.ping()
            playlists = client.playlists()
        except SubsonicError as exc:
            raise CommandError(f"Navidrome did not answer: {exc}") from None
        self.stdout.write(f"Navidrome reachable at {settings.NAVIDROME_URL} as {client.user}")
        for playlist in playlists:
            self.stdout.write(
                f"  playlist «{playlist.get('name')}»: {playlist.get('songCount', '?')} songs"
            )
        library = music._load(client)
        self.stdout.write(
            f"PhotoTag library «{settings.NAVIDROME_PLAYLIST}»: {len(library.general)} songs; "
            f"by event type: {', '.join(sorted(library.by_type)) or 'none'}; "
            f"shareable: {len(library.shareable)} songs"
        )
