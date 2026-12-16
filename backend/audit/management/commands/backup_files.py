import zipfile
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMessage
from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = (
        'Email every staff account with an email on file a zip of db.sqlite3 + media/ '
        '(uploaded course materials, client logos). Complementary to backup_database '
        '(which dumps DB rows as portable JSON but skips uploaded files) — this one is '
        'a raw-file backup, meant for a SQLite-only deploy (PythonAnywhere) that has no '
        'managed database to fall back on. Nothing in this project runs on a schedule by '
        'itself; see the /cron/<token>/backup_files/ endpoint in config/views.py and '
        'backend/README-DEPLOY-PYTHONANYWHERE.md for how this gets triggered in practice.'
    )

    # Resend's limit on total request size (attachments are base64-encoded in the
    # JSON body, which adds ~33% overhead) — leave headroom rather than cut it close.
    MAX_ATTACHMENT_BYTES = 35 * 1024 * 1024

    def handle(self, *args, **options):
        User = get_user_model()
        recipients = list(
            User.objects.filter(is_staff=True).exclude(email='').values_list('email', flat=True)
        )
        if not recipients:
            self.stderr.write(
                'No admin account has an email address on file, so this backup has nowhere '
                'to go. Set one via Change Password / account settings. Skipping.'
            )
            return

        db_path = settings.DATABASES['default'].get('NAME')
        db_path = Path(db_path) if db_path else None
        if not db_path or not db_path.exists() or settings.DATABASES['default']['ENGINE'] != 'django.db.backends.sqlite3':
            self.stderr.write(
                'DATABASE_URL points at a non-SQLite database — this command only backs up '
                'a local db.sqlite3 file. Skipping (use backup_database instead for a '
                'portable JSON dump of any database).'
            )
            return

        buffer = BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_path, db_path.name)
            media_root = Path(settings.MEDIA_ROOT)
            if media_root.exists():
                for file_path in media_root.rglob('*'):
                    if file_path.is_file():
                        zf.write(file_path, Path('media') / file_path.relative_to(media_root))
        compressed = buffer.getvalue()

        timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
        filename = f'apex_binary_files_{timestamp}.zip'
        size_kb = len(compressed) / 1024

        if len(compressed) > self.MAX_ATTACHMENT_BYTES:
            self.stderr.write(self.style.WARNING(
                f'{filename} is {size_kb:.1f} KB, over the {self.MAX_ATTACHMENT_BYTES // 1024 // 1024} MB '
                'email-attachment limit — sending a warning instead of the file. Back this up '
                'manually (PythonAnywhere Files tab / Bash console) instead.'
            ))
            email = EmailMessage(
                subject=f'Apex Binary: file backup {timestamp} too large to email',
                body=(
                    f'db.sqlite3 + media/ compressed to {size_kb:.1f} KB, over the email-attachment '
                    'limit, so nothing was attached. Back this up manually from the PythonAnywhere '
                    'Files tab or a Bash console instead.'
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[],
                bcc=recipients,
            )
            email.send()
            return

        email = EmailMessage(
            subject=f'Apex Binary: file backup {timestamp}',
            body=(
                f'Automated backup of db.sqlite3 + media/, generated {timezone.now():%Y-%m-%d %H:%M} '
                f'({settings.TIME_ZONE}).\n\n'
                f'Attached: {filename} ({size_kb:.1f} KB).\n\n'
                'To restore: unzip, replace backend/db.sqlite3 and backend/media/ with the '
                'extracted copies (server stopped first — SQLite locks the file while running).'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[],
            bcc=recipients,
        )
        email.attach(filename, compressed, 'application/zip')
        email.send()

        self.stdout.write(self.style.SUCCESS(
            f'File backup emailed to {len(recipients)} admin(s): {filename} ({size_kb:.1f} KB).'
        ))
