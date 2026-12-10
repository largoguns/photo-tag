"""The anecdote music tags (0011) and the tones' (0012) were created without Jamendo terms,
so the importer found nothing for them (docs/spec/music-tags.md). Their terms, and
instrumental only (they play under a voice), only on the tags still without terms: what an
administrator already edited is kept."""

from django.db import migrations

# name → (Jamendo tags, any of them)
JAMENDO = {
    "anécdota": ["background", "acoustic", "soft", "piano"],
    "divertido": ["funny", "playful", "quirky", "comedy"],
    "nostálgico": ["nostalgic", "melancholic", "retro", "piano"],
    "tierno": ["tender", "sweet", "soft", "lullaby"],
    "aventura": ["adventure", "epic", "cinematic", "travel"],
}


def fill(apps, schema_editor):
    MusicTag = apps.get_model("videos", "MusicTag")
    for tag in MusicTag.objects.all():
        terms = JAMENDO.get(" ".join(tag.name.split()).casefold())
        if terms is None or tag.jamendo_tags or tag.jamendo_search:
            continue
        tag.jamendo_tags = terms
        tag.instrumental_only = True
        tag.save(update_fields=["jamendo_tags", "instrumental_only"])


class Migration(migrations.Migration):
    dependencies = [("videos", "0012_anecdote_mood_tags")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
