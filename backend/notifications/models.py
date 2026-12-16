from django.conf import settings
from django.db import models


class Notification(models.Model):
    """An in-app notification for one user (trainer or admin today — nothing
    creates these for a client account yet). Created by notifications.services
    functions, called from the various admin/trainer-facing actions elsewhere
    in the app (see each call site's own comment for why that moment matters).
    """

    TYPE_CHOICES = [
        ('new_enrollment', 'New enrollment assigned'),
        ('schedule_change', 'Schedule changed'),
        ('enrollment_near_completion', 'Enrollment nearing completion'),
        ('substitute_assigned', 'Substitute coverage assigned'),
        ('enrollment_paused', 'Enrollment paused'),
        ('enrollment_resumed', 'Enrollment resumed'),
        ('enrollment_transferred', 'Enrollment transferred'),
        ('enrollment_withdrawn', 'Enrollment withdrawn'),
        ('demo_class_assigned', 'Demo class assigned'),
        ('attendance_request_submitted', 'Attendance request submitted'),
        ('cycle_ready_to_close', 'Billing cycle ready to close'),
        ('invoice_issued', 'Invoice issued'),
        ('demo_class_scheduled', 'Demo class scheduled'),
    ]

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notifications')
    notif_type = models.CharField(max_length=40, choices=TYPE_CHOICES)
    title = models.CharField(max_length=255)
    body = models.CharField(max_length=500, blank=True, default='')
    # Frontend route to send the user to on click, e.g. '/admin/payouts'. Blank
    # means the notification isn't actionable — just informational.
    link = models.CharField(max_length=255, blank=True, default='')
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # Set only for notifications that get re-derived/re-checked on every request
    # (e.g. "cycle ready to close") or that must fire at most once per real-world
    # event (e.g. "enrollment crossed 85%") — see notifications.services.notify().
    # Left blank for one-off event notifications that can never naturally repeat
    # (e.g. a specific transfer action), so those don't need a dedupe key at all.
    dedupe_key = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['recipient', 'is_read', '-created_at'])]
        constraints = [
            models.UniqueConstraint(
                fields=['recipient', 'dedupe_key'],
                condition=~models.Q(dedupe_key=''),
                name='uniq_notification_recipient_dedupe_key',
            ),
        ]

    def __str__(self):
        return f'{self.recipient} — {self.title}'
