from django.conf import settings
from django.db import models

from courses.models import Course
from students.models import Student
from trainers.models import Trainer


class DemoClass(models.Model):
    """A one-time trial session — a parent trying a trainer/course out before
    committing — not an Enrollment. `date`/`time` are a single slot, not a
    recurring weekly schedule like Enrollment.class_days/class_time. No
    rate/billing fields: demo classes aren't paid for (see `enroll`, which
    only starts billing once/if a real Enrollment is created from it).

    Deliberately has no schedule-conflict check against the trainer's real
    enrollments — this is a one-off slot, not a recurring booking, so it
    doesn't compete for a permanent weekly time the way find_schedule_conflict()
    guards against (see enrollments/services.py).
    """

    STATUS_CHOICES = [
        ('scheduled', 'Scheduled'),
        ('enrolled', 'Enrolled'),
        ('declined', 'Declined'),
    ]

    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='demo_classes')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='demo_classes')
    trainer = models.ForeignKey(Trainer, on_delete=models.CASCADE, related_name='demo_classes')
    date = models.DateField()
    time = models.TimeField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='scheduled')
    # Set once `enroll` succeeds — traceability back to the resulting Enrollment.
    enrollment = models.ForeignKey(
        'enrollments.Enrollment', on_delete=models.SET_NULL, null=True, blank=True, related_name='demo_class_source',
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-time']

    def __str__(self):
        return f'{self.student.name} — {self.course.name} demo on {self.date} ({self.status})'
