"""What the worker does each night with the music (docs/spec/music-tags.md)."""

from django.core.management.base import BaseCommand

from videos.services import music_import


class Command(BaseCommand):
    help = "Scan the tag folders, link waiting songs with Navidrome and update the playlists."

    def handle(self, *args, **options):
        added = music_import.scan_tag_folders()
        music_import.delete_files()
        linked = music_import.link_waiting()
        synced = music_import.sync_playlists()
        self.stdout.write(
            f"New files in tag folders: {added}. Linked with Navidrome: {linked}. "
            f"Playlists {'updated' if synced else 'not updated (Navidrome unavailable)'}."
        )
