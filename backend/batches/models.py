from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

from courses.models import Course
from students.models import Student

PAYMENT_TYPE_CHOICES = [
    ('one_time', 'One-time payment'),
    ('two_installments', 'Two installments'),
    ('three_installments', 'Three installments'),
    ('four_installments', 'Four installments'),
]

# Fraction of the batch's total sessions at which each installment becomes due — the
# first is always due immediately at signup (None). Batches don't track per-student
# attendance (see Batch's docstring), so "due" is measured against the batch's own
# session count (see BatchSession) rather than an individual student's classes
# completed. Amounts are split evenly across the plan — unlike the individual B2C
# course plans, a batch has one flat fee rather than a per-class rate to derive an
# uneven upfront amount from. See batches/services.py.
PAYMENT_MILESTONES = {
    'one_time': [None],
    'two_installments': [None, Decimal('0.5')],
    'three_installments': [None, Decimal('0.34'), Decimal('0.67')],
    'four_installments': [None, Decimal('0.25'), Decimal('0.5'), Decimal('0.75')],
}


class Batch(models.Model):
    """A group class run over Google Meet — priced as one flat fee per
    enrolled student (not per attended class like an individual Enrollment),
    with no single mandatory trainer.

    `trainer_names` is an unlimited, free-text list of who's associated with
    running the batch — for split schedules (e.g. one person on Mon/Wed,
    another on Fri) or co-teaching. Deliberately NOT restricted to the
    registered Trainer table: any name works, since "any buddy" can help run
    a batch, same free-text convention as BatchSession.conducted_by_name
    (which logs who actually ran a specific session — independent of this
    list).

    `trainers` is an optional, explicit link to specific registered Trainer
    rows — not a replacement for trainer_names (both are kept in sync by the
    admin UI: picking an "existing trainer" adds their name to trainer_names
    *and* their row here; typing a "new" name only touches trainer_names).
    batches.services.batch_ids_for_trainer() trusts trainer_names for
    portal-access matching only when a trainer's name happens to be globally
    unique — two registered trainers sharing a name can no longer silently see
    each other's batch just because both match the same free-text entry; an
    admin picking the correct one explicitly here is what disambiguates.

    Payouts for running the batch are tracked per person — see BatchPayout
    below — the same "any number, any name" approach as trainer_names, since
    a batch can be co-taught or split across several people who each need
    their own agreed amount recorded.

    Deliberately has nothing to do with BillingCycle/Payout/ClientInvoice —
    this is a separate revenue stream with its own accounting, see
    batches/services.py.
    """

    STATUS_CHOICES = [
        ('ongoing', 'Ongoing'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]

    name = models.CharField(max_length=255, help_text='e.g. "Scratch Programming — July 2026 batch"')
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name='batches')
    # Comma-separated free-text names — mirrors the class_days field's convention
    # (a simple delimited list, split/joined by the frontend), not a relation to any
    # other table, since these don't have to be registered trainers.
    trainer_names = models.CharField(max_length=1000, blank=True, default='')
    # Explicit disambiguation link, set only when an admin picks "existing trainer"
    # instead of typing a name — see this model's docstring and
    # batches.services.batch_ids_for_trainer().
    trainers = models.ManyToManyField('trainers.Trainer', blank=True, related_name='co_taught_batches')
    description = models.TextField(blank=True, default='')
    total_classes = models.IntegerField()
    fee_per_student = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    payment_type = models.CharField(max_length=20, choices=PAYMENT_TYPE_CHOICES, default='one_time')
    start_date = models.DateField()
    class_time = models.TimeField(null=True, blank=True)
    class_days = models.CharField(max_length=50, blank=True, default='', help_text='Comma-separated day codes, e.g. MON,WED,FRI')
    meet_link = models.URLField(blank=True, default='')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='ongoing')
    # Independent of `status` — a batch can stay "ongoing" (classes still running) while
    # no longer accepting new sign-ups, e.g. once it's too far in to be worth a late
    # joiner catching up. Blocks new enrollments both via "Add student" and Excel import.
    accepting_enrollments = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date']

    def __str__(self):
        return self.name


class BatchEnrollment(models.Model):
    """One student's membership (and payment plan) in a Batch.

    Always linked to a registered Student — see batches.services.find_or_create_student,
    called from both the manual "add student" flow and the Excel import, which matches an
    existing student by name+phone or creates a new one. Name/phone are never stored here
    separately — Student.name/parent_phone_number are the one canonical copy. The
    remaining fields below (occupation/contact_email/lead_source) capture lead-tracking
    info that has no home on Student at all — occupation/email don't apply to most (K-12)
    students, and lead_source ("how did you hear about us") is inherently a per-signup
    fact, not a per-person one — a repeat student can be acquired via a different channel
    each time they join a new batch, which is exactly what source_report() breaks down.
    """

    STATUS_CHOICES = [
        ('active', 'Active'),
        ('withdrawn', 'Withdrawn'),
    ]

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='batch_enrollments')
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='batch_enrollments')
    contact_email = models.EmailField(blank=True, default='')
    occupation = models.CharField(max_length=255, blank=True, default='')
    lead_source = models.CharField(max_length=255, blank=True, default='', help_text='How they heard about us, e.g. referral, social media, walk-in')
    joined_date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='active')
    # Set on withdraw when money already collected needs to be handed back — subtracted
    # from batch_revenue_summary's `collected` figure so a refunded installment doesn't
    # keep counting as real revenue forever. Mirrors PaymentPlan.refund_note/refunded_amount
    # on the individual B2C course flow.
    refunded_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    refund_note = models.TextField(blank=True, default='')

    class Meta:
        unique_together = ('batch', 'student')
        ordering = ['-joined_date']

    @property
    def display_name(self):
        return self.student.name

    def __str__(self):
        return f'{self.display_name} — {self.batch.name}'


class BatchInstallment(models.Model):
    PAID_STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('paid', 'Paid'),
        ('cancelled', 'Cancelled'),
    ]

    batch_enrollment = models.ForeignKey(BatchEnrollment, on_delete=models.CASCADE, related_name='installments')
    sequence = models.IntegerField()
    # None = due immediately at signup. Otherwise a resolved session-count milestone
    # (see PAYMENT_MILESTONES) — informational only, parents may pay earlier.
    due_at_sessions = models.IntegerField(null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    paid_status = models.CharField(max_length=10, choices=PAID_STATUS_CHOICES, default='pending')
    paid_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['sequence']

    def __str__(self):
        return f'{self.batch_enrollment} — installment {self.sequence} — ₹{self.amount}'


class BatchSession(models.Model):
    """One class actually held for a Batch. No per-student attendance is
    recorded here on purpose — sessions are conducted over Google Meet,
    recorded, and the recording link is shared with the student group
    directly, so this is just a log of when it happened, who ran it, and
    where the recording is.
    """

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='sessions')
    date = models.DateField()
    conducted_by_name = models.CharField(max_length=255, help_text='Trainer or anyone else who took this session')
    topic_covered = models.TextField(blank=True, default='')
    recording_link = models.URLField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    # Who actually submitted this log entry via the API — distinct from
    # conducted_by_name, which is free text describing who *ran* the class (may name
    # someone else, e.g. a substitute). Used only to scope edit/delete to the trainer
    # who logged it (see BatchSessionViewSet); null for rows created before this field
    # existed, or if the submitting user is later deleted — those stay editable by any
    # co-trainer on the batch rather than becoming permanently locked.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )

    class Meta:
        ordering = ['-date']

    def __str__(self):
        return f'{self.batch.name} — {self.date}'


class BatchPayout(models.Model):
    """One agreed payment for one person who helped run a Batch — recipient
    name is free text, same "any buddy" convention as trainer_names /
    BatchSession.conducted_by_name, not tied to the registered Trainer table.
    A batch can have any number of these (e.g. one per co-teaching trainer),
    unlike an individual Enrollment's single per-class trainer rate.

    `recipient` is the same kind of optional, explicit disambiguation link as
    Batch.trainers — set only when an admin picks "existing trainer" instead of
    typing a name. See batches.services.batch_payouts_for_trainer().
    """

    PAID_STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('paid', 'Paid'),
        ('cancelled', 'Cancelled'),
    ]

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='payouts')
    recipient_name = models.CharField(max_length=255)
    recipient = models.ForeignKey(
        'trainers.Trainer', null=True, blank=True, on_delete=models.SET_NULL, related_name='batch_payouts',
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    paid_status = models.CharField(max_length=10, choices=PAID_STATUS_CHOICES, default='pending')
    paid_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.recipient_name} — {self.batch.name} — ₹{self.amount}'
