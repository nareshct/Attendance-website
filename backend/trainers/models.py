from datetime import datetime

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from courses.models import Course
from languages.models import Language


def _parse_time(value):
    """'HH:MM:SS' (as read back from a JSONField, or sent by the frontend's
    <input type="time"> as 'HH:MM') -> datetime.time."""
    return datetime.strptime(value, '%H:%M:%S' if value.count(':') == 2 else '%H:%M').time()


class Trainer(models.Model):
    STATUS_CHOICES = [
        ('active', 'Active'),
        ('archived', 'Archived'),
    ]

    trainer_id = models.CharField(max_length=20, unique=True, blank=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='trainer')
    name = models.CharField(max_length=255)
    phone_number = models.CharField(max_length=20)
    place = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='active')
    default_rate_per_class = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)],
        help_text='Applies to every course unless overridden by a TrainerCourseRate for that course.',
    )
    # Which courses this trainer is actually qualified to teach — independent of
    # TrainerCourseRate, which is about per-course pricing, not capability (a trainer
    # can be qualified for a course on their flat default_rate_per_class with no
    # override at all). Restricts the trainer picker on New Enrollment/Demo Class forms
    # to only the courses listed here — see EnrollmentSerializer.validate()/
    # DemoClassSerializer.validate().
    qualified_courses = models.ManyToManyField(Course, blank=True, related_name='qualified_trainers')
    # Which languages this trainer can teach in — same "empty = unrestricted" convention
    # as qualified_courses. Checked against Student.languages (see shares_language_with())
    # by EnrollmentSerializer.validate()/DemoClassSerializer.validate()/
    # EnrollmentViewSet.transfer()/assign_substitute() before a trainer is assigned.
    languages = models.ManyToManyField(Language, blank=True, related_name='speaking_trainers')
    # Which days/time-windows this trainer is willing to teach — e.g.
    # {"SAT": [["09:00", "13:00"]], "SUN": [["10:00", "16:00"]]} for "weekends only,
    # mornings on Saturday." Empty dict (the default) = unrestricted, same convention as
    # qualified_courses/languages — every existing trainer stays unaffected until an
    # admin opts in. Once non-empty, a day absent from it entirely means unavailable
    # that whole day. Checked alongside schedule conflicts by find_schedule_conflict()'s
    # callers in enrollments/services.py.
    availability = models.JSONField(default=dict, blank=True, encoder=DjangoJSONEncoder)

    def save(self, *args, **kwargs):
        if self.pk:
            from billing.services import log_rate_change
            old_rate = Trainer.objects.filter(pk=self.pk).values_list('default_rate_per_class', flat=True).first()
            log_rate_change(self, None, old_rate, self.default_rate_per_class)

        if self.trainer_id:
            super().save(*args, **kwargs)
            return

        # Retry on a unique-constraint collision — two near-simultaneous creates can
        # both compute the same next_seq from the same "last" row before either commits.
        year = timezone.now().year
        prefix = f'TRN-{year}-'
        for attempt in range(5):
            last = (
                Trainer.objects.filter(trainer_id__startswith=prefix)
                .order_by('-trainer_id')
                .first()
            )
            next_seq = int(last.trainer_id.rsplit('-', 1)[1]) + 1 if last else 1
            self.trainer_id = f'{prefix}{next_seq:03d}'
            try:
                with transaction.atomic():
                    super().save(*args, **kwargs)
                return
            except IntegrityError:
                if attempt == 4:
                    raise

    def __str__(self):
        return f'{self.trainer_id} — {self.name}'

    def rate_for(self, course):
        """The effective rate for a course: an explicit override if one exists, else the default."""
        override = self.course_rates.filter(course=course).first()
        if override:
            return override.rate_per_class
        return self.default_rate_per_class

    def has_rate_for(self, course):
        return self.rate_for(course) is not None

    def shares_language_with(self, student):
        """True if either side has no language set (unrestricted — same convention as
        qualified_courses), or the two have at least one language in common."""
        if not self.languages.exists() or not student.languages.exists():
            return True
        return self.languages.filter(pk__in=student.languages.all()).exists()

    def is_available_at(self, day, time):
        """Whether this trainer is willing to teach on `day` (a DAYS_OF_WEEK code, e.g.
        'SAT') at `time` (a datetime.time) — True if availability is empty (unrestricted,
        same convention as qualified_courses/languages), else True only if `day` has at
        least one [start, end] window containing `time`."""
        if not self.availability:
            return True
        for start, end in self.availability.get(day, []):
            if _parse_time(start) <= time <= _parse_time(end):
                return True
        return False


class TrainerCourseRate(models.Model):
    trainer = models.ForeignKey(Trainer, on_delete=models.CASCADE, related_name='course_rates')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='trainer_rates')
    rate_per_class = models.DecimalField(max_digits=8, decimal_places=2, validators=[MinValueValidator(0)])

    class Meta:
        unique_together = ('trainer', 'course')

    def save(self, *args, **kwargs):
        if self.pk:
            from billing.services import log_rate_change
            old_rate = TrainerCourseRate.objects.filter(pk=self.pk).values_list('rate_per_class', flat=True).first()
            log_rate_change(self.trainer, self.course, old_rate, self.rate_per_class)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.trainer.name} / {self.course.name} — ₹{self.rate_per_class}'
