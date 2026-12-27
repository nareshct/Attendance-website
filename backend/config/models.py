import binascii
import os

from django.conf import settings
from django.db import models, transaction
from django.db.models import F


class AuthToken(models.Model):
    """One row per *login*, not per user — unlike DRF's built-in
    rest_framework.authtoken.Token (a OneToOneField to user, so a whole
    account only ever has one live token). That shared-token design meant
    logging in on a second device silently handed back the same key the
    first device was already using, and logging out — or any single
    device's session getting invalidated — deleted that one shared row and
    signed every device out at once. AuthToken gives each login its own key
    so devices can't step on each other; see LoginView/LogoutView in
    config/views.py and AuthTokenAuthentication in config/authentication.py.
    """

    key = models.CharField(max_length=40, primary_key=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='auth_tokens', on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created']

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = self.generate_key()
        return super().save(*args, **kwargs)

    @staticmethod
    def generate_key():
        return binascii.hexlify(os.urandom(20)).decode()

    def __str__(self):
        return f'{self.user}: {self.key[:8]}…'


class IdSequence(models.Model):
    """Backs auto-generated IDs (Trainer.trainer_id, Student.student_id) with a
    real atomic counter, one row per key (e.g. 'trainer-2026') — see
    next_value() below. Replaces the old "look up the current max, add one,
    retry a few times on collision" approach: locking the *current* highest
    row with select_for_update() can't stop a concurrent transaction from
    inserting a brand new row that wasn't there to lock in the first place
    (Postgres has no gap/predicate locking), so that approach was only
    "good enough in practice," not provably race-free. Locking this row
    instead has no such gap, because the row already exists.
    """

    key = models.CharField(max_length=40, primary_key=True)
    last_value = models.PositiveIntegerField(default=0)

    @classmethod
    def next_value(cls, key):
        # get_or_create's own IntegrityError-and-retry already makes first-use
        # row creation safe under concurrency — the same documented-safe
        # pattern billing.services.get_or_create_cycle() relies on for
        # BillingCycle.
        #
        # The increment itself uses an F()-expression UPDATE rather than
        # select_for_update()+save(): this project runs on SQLite in
        # production (PythonAnywhere's free tier can't reach an external
        # Postgres host), and Django's SQLite backend has
        # has_select_for_update = False, so select_for_update() silently
        # drops the FOR UPDATE clause there — no lock, no error. Two
        # near-simultaneous requests would both read the same last_value and
        # produce duplicate IDs (this is what caused the
        # students_student.student_id UNIQUE collision in production). An
        # UPDATE ... SET last_value = last_value + 1 computes the increment
        # as part of one write statement evaluated against the live row, so
        # it's race-free even without row-level locking — concurrent writers
        # still serialize on SQLite, but neither ever works from a stale
        # Python-held value.
        cls.objects.get_or_create(key=key)
        with transaction.atomic():
            cls.objects.filter(key=key).update(last_value=F('last_value') + 1)
            return cls.objects.get(key=key).last_value
