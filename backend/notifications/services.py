import logging

from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import Notification

logger = logging.getLogger(__name__)


def notify(recipient, notif_type, title, body='', link='', dedupe_key=''):
    """Create one Notification for one user. Never raises — this is a
    side-channel, not the real business action its callers are in the middle
    of (approving a class, pausing an enrollment, closing a billing cycle),
    several of which call this from inside their own transaction.atomic()
    block. A duplicate dedupe_key is expected and silently returns None (see
    Notification.dedupe_key); anything else is logged and swallowed too,
    rather than letting a notification failure roll back or 500 a real action
    that already succeeded.
    """
    try:
        return Notification.objects.create(
            recipient=recipient, notif_type=notif_type, title=title, body=body, link=link, dedupe_key=dedupe_key,
        )
    except Exception:
        logger.exception('notify() failed: recipient=%s type=%s title=%r', recipient, notif_type, title)
        return None


def notify_admins(notif_type, title, body='', link='', dedupe_key=''):
    """notify() every staff account. Admin accounts are few (this is a two-person
    back office — see AuditLog's docstring), so one row per admin rather than a
    shared "broadcast" row: each admin gets their own independent read state.
    """
    User = get_user_model()
    for admin in User.objects.filter(is_staff=True):
        notify(admin, notif_type, title, body=body, link=link, dedupe_key=dedupe_key)


NEAR_COMPLETION_RATIO = 0.85


def notify_if_near_completion(enrollment, old_completed):
    """Call right after enrollment.classes_completed has been incremented (and
    refreshed from the DB) by one — fires exactly once per enrollment, the
    moment classes_completed/classes_total first reaches 85%, to the trainer
    and every admin. `old_completed` is the count from just before this
    increment, so a trainer whose enrollment is created already past the
    threshold (classes_total edited down, say) doesn't get skipped, but an
    enrollment that was already past 85% before this class doesn't re-notify
    on every subsequent class either.
    """
    total = enrollment.classes_total
    if total <= 0:
        return
    old_ratio = old_completed / total
    new_ratio = enrollment.classes_completed / total
    if old_ratio >= NEAR_COMPLETION_RATIO or new_ratio < NEAR_COMPLETION_RATIO:
        return

    title = f'{enrollment.student.name} is nearing course completion'
    body = (
        f'{enrollment.course.name} — {enrollment.classes_completed}/{enrollment.classes_total} '
        f'classes completed.'
    )
    # classes_total is part of the key, not just the enrollment id, so extending an
    # already-near-complete batch (which drops the ratio back down) lets a genuine
    # second 85% crossing notify again — without it, the first crossing's dedupe row
    # would permanently block every later one for the same enrollment.
    dedupe_key = f'near_completion:{enrollment.id}:{total}'
    notify(
        enrollment.trainer.user, 'enrollment_near_completion', title, body=body,
        link='/trainer/my-students', dedupe_key=dedupe_key,
    )
    notify_admins('enrollment_near_completion', title, body=body, link='/admin/enrollments', dedupe_key=dedupe_key)


def check_cycles_ready_to_close():
    """Notify admins about any still-open BillingCycle whose cycle_end has
    already passed. Nothing in this project runs on a schedule (see
    send_admin_digest's docstring) and this specific event has no natural
    "action" to hang off like the others in this module do — it's the passage
    of time, not something a user did — so instead it's re-derived lazily
    every time NotificationViewSet is listed by an admin, the same lazy
    "compute on request" pattern billing.services.get_or_create_cycle() uses.
    dedupe_key makes repeating this check on every list call harmless — each
    cycle only ever produces one notification per admin, no matter how many
    times it's re-checked while still open and overdue.
    """
    from billing.models import BillingCycle

    for cycle in BillingCycle.objects.filter(status='open', cycle_end__lt=timezone.localdate()):
        notify_admins(
            'cycle_ready_to_close',
            title=f'Billing cycle {cycle.cycle_start} to {cycle.cycle_end} is ready to close',
            body='This cycle ended and is still open — close it to generate payouts and invoices.',
            link='/admin/payouts',
            dedupe_key=f'cycle_ready_to_close:{cycle.id}',
        )
