from django.db import migrations

SEED_LANGUAGES = ['Tamil', 'English']


def seed_languages(apps, schema_editor):
    Language = apps.get_model('languages', 'Language')
    Language.objects.bulk_create([Language(name=name) for name in SEED_LANGUAGES], ignore_conflicts=True)


def unseed_languages(apps, schema_editor):
    Language = apps.get_model('languages', 'Language')
    Language.objects.filter(name__in=SEED_LANGUAGES).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('languages', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_languages, unseed_languages),
    ]
