"""`python manage.py usage_report [--days 90]`: the «Uso de funcionalidades» panel as text
(docs/spec/feature-usage.md)."""

from django.core.management.base import BaseCommand

from catalog.services import feature_usage


class Command(BaseCommand):
    help = "Which features the collaborators use (30, 90 or 365 days)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=90, help="30, 90 or 365 (the nearest)")

    def handle(self, *args, days, **options):
        for line in feature_usage.report(days):
            self.stdout.write(line)
