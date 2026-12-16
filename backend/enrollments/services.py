from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from audit.services import log_action
from notifications.services import notify, notify_admins

from .models import (
    DAYS_OF_WEEK,
    PLAN_SCHEDULES,
    Enrollment,
    EnrollmentPause,
    PaymentInstallment,
    PaymentPlan,
    SubstituteAssignment,
)

DAY_LABELS = {'MON': 'Mon', 'TUE': 'Tue', 'WED': 'Wed', 'THU': 'Thu', 'FRI': 'Fri', 'SAT': 'Sat', 'SUN': 'Sun'}


def _resolve_time(value):
    """Normalizes a day_time_overrides value to a datetime.time — handles both a
    freshly-validated time object (straight from a serializer's validated_data) and a
    plain "HH:MM:SS" string (read back from the JSONField after a save/reload)."""
    if value is None:
        return None
    if isinstance(value, str):
        return datetime.strptime(value, '%H:%M:%S').time()
    return value


def _format_time_label(class_time):
    period = 'PM' if class_time.hour >= 12 else 'AM'
    hour12 = class_time.hour % 12 or 12
    return f'{hour12}:{class_time.minute:02d} {period}'


def format_schedule(class_time, class_days, day_time_overrides=None):
    """'Mon, Tue, Wed · 3:00 AM' — mirrors formatDays()/formatTime() in
    frontend/src/utils/schedule.js. With day_time_overrides, groups days by their
    effective time instead: 'Mon, Wed, Fri at 3:00 PM, Sun at 2:00 PM'.
    """
    days = (class_days or '').split(',')
    ordered_days = [d for d in DAYS_OF_WEEK if d in days]
    day_time_overrides = day_time_overrides or {}

    if not day_time_overrides:
        day_label = ', '.join(DAY_LABELS[d] for d in ordered_days)
        if not class_time:
            return day_label
        time_label = _format_time_label(class_time)
        return f'{day_label} · {time_label}' if day_label else time_label

    # Group days that share the same effective time so a schedule with just one
    # exception day still reads as one phrase for "the rest" rather than one phrase
    # per day, e.g. "Mon, Wed, Fri at 3:00 PM, Sun at 2:00 PM" not four separate parts.
    groups = {}
    for day in ordered_days:
        effective = _resolve_time(day_time_overrides.get(day)) or class_time
        groups.setdefault(effective, []).append(day)

    parts = []
    for effective, day_group in groups.items():
        day_label = ', '.join(DAY_LABELS[d] for d in day_group)
        parts.append(f'{day_label} at {_format_time_label(effective)}' if effective else day_label)
    return ', '.join(parts)


def schedule_conflict_message(trainer, conflict, suffix):
    """Builds the 'X already has a class <day> at <time> — student (course). <suffix>'
    message from a find_schedule_conflict() result — shared by every call site
    (EnrollmentSerializer.validate(), EnrollmentViewSet.transfer()/.assign_substitute(),
    resume_enrollment()) so the day/time formatting isn't repeated at each one. `suffix`
    is the only part that varies by call site (what the user can actually do about it —
    e.g. "Choose a different trainer." for Transfer, which can't change the time, vs.
    "Choose a different time or trainer." for a new enrollment, which can).
    """
    conflict_enrollment, conflict_day = conflict
    existing_time = conflict_enrollment.effective_time_for_day(conflict_day)
    time_label = f' at {_format_time_label(existing_time)}' if existing_time else ''
    return (
        f'{trainer.name} already has a class {DAY_LABELS[conflict_day]}{time_label} '
        f'— {conflict_enrollment.student.name} ({conflict_enrollment.course.name}). {suffix}'
    )


def trainer_assignment_blocker(trainer, student=None, course=None):
    """Returns a reason `trainer` can't be assigned this course/student, or None if
    there's no objection — rate, course-qualification, and language checks only.
    Schedule conflicts are handled separately via find_schedule_conflict() +
    schedule_conflict_message(), since the "what to do about it" suggestion in that
    message differs by call site (Transfer can't change the time, a new enrollment
    can). Shared by EnrollmentSerializer.validate() and EnrollmentViewSet.transfer()/
    .assign_substitute() — each previously repeated these three checks independently.
    """
    if course is not None and not trainer.has_rate_for(course):
        return f'{trainer.name} has no rate set for {course.name} — set a default rate or add a course override first.'
    # An empty qualified_courses list means "not configured yet" — every course is
    # allowed, same as before that field existed.
    if course is not None and trainer.qualified_courses.exists() and not trainer.qualified_courses.filter(pk=course.pk).exists():
        return f'{trainer.name} is not listed as qualified to teach {course.name}.'
    if student is not None and not trainer.shares_language_with(student):
        return f'{trainer.name} does not share a language with {student.name}.'
    return None


def total_amount_for_discount(course, classes_total, discount_percent):
    """A B2C student's total course fee: the course's standard price
    (rate_per_class x classes_total) reduced by `discount_percent` (0-15, see
    MAX_B2C_DISCOUNT in enrollments/serializers.py — enforced there, not
    here). Rounded to the nearest paisa.
    """
    standard_total = (course.rate_per_class or Decimal('0.00')) * classes_total
    discount_percent = discount_percent or Decimal('0.00')
    return (standard_total * (1 - discount_percent / Decimal('100'))).quantize(Decimal('0.01'))


def upfront_payment_for(plan_type, total_amount, classes_total):
    """The amount due before class 1 for a B2C payment plan: the plan's first
    milestone's class count x this plan's own effective per-class rate
    (total_amount / classes_total) — not the course's flat rate_per_class, so
    a per-student discount on the total course fee (see EnrollmentSerializer's
    15%-max discount cap) is reflected proportionally in the upfront amount
    too, rather than always charging the undiscounted rate upfront. Rounded to
    the nearest whole rupee rather than charging fractional paise.
    """
    milestone_classes = PLAN_SCHEDULES[plan_type][1]
    effective_rate = (total_amount / classes_total) if classes_total else Decimal('0.00')
    whole_rupees = (Decimal(milestone_classes) * effective_rate).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    return whole_rupees.quantize(Decimal('0.01'))


def create_payment_plan(enrollment, plan_type, total_amount, discount_percent=Decimal('0.00')):
    """Build a PaymentPlan + its PaymentInstallment rows for a B2C enrollment.

    The first installment (due_at_classes=None) is always the plan's upfront
    payment — see upfront_payment_for() — due before the first class. The
    remainder is split evenly across the plan's other milestone installments,
    with the last one absorbing any rounding remainder so the installments
    always sum to exactly `total_amount`.

    `discount_percent` is stored on the plan (not just applied here) so a later
    classes_total edit can reprice with the same discount — see
    recalculate_payment_plan().
    """
    milestones = PLAN_SCHEDULES[plan_type]
    first_payment = upfront_payment_for(plan_type, total_amount, enrollment.classes_total)
    plan = PaymentPlan.objects.create(
        enrollment=enrollment, plan_type=plan_type, total_amount=total_amount, discount_percent=discount_percent,
    )

    remaining = total_amount - first_payment
    remaining_count = len(milestones) - 1
    share = (remaining / remaining_count).quantize(Decimal('0.01')) if remaining_count else Decimal('0.00')

    installments = []
    for i, due_at_classes in enumerate(milestones, start=1):
        if due_at_classes is None:
            amount = first_payment
        elif i == len(milestones):
            # Last installment absorbs the rounding remainder so the total is exact.
            amount = remaining - share * (remaining_count - 1)
        else:
            amount = share
        installments.append(PaymentInstallment(
            plan=plan, sequence=i, due_at_classes=due_at_classes, amount=amount,
        ))

    PaymentInstallment.objects.bulk_create(installments)
    return plan


def recalculate_payment_plan(plan, course, new_classes_total, user):
    """Re-price a B2C PaymentPlan after its enrollment's classes_total changes (see
    EnrollmentSerializer.update()). Reuses total_amount_for_discount() with the plan's
    own discount_percent — the same calculation used to price it at creation (see
    EnrollmentSerializer.create()) — so a batch-count edit reprices exactly the way a
    fresh enrollment at that class count would have.

    Already-paid installments are frozen — untouched, no exceptions. The difference
    between the new total and what's already committed (paid + still-pending) is spread
    evenly across the still-pending installments only, with the rounding remainder on
    the last one so they keep summing exactly to the new balance.

    Raises ValidationError if there's nothing pending left to absorb the difference (the
    plan is fully paid), or if a downward edit would need to take more out of the
    pending installments than they add up to.
    """
    plan = PaymentPlan.objects.select_for_update().get(pk=plan.pk)
    old_total_amount = plan.total_amount
    new_total_amount = total_amount_for_discount(course, new_classes_total, plan.discount_percent)
    if new_total_amount == old_total_amount:
        return

    installments = list(plan.installments.select_for_update())
    paid_total = sum((i.amount for i in installments if i.paid_status == 'paid'), Decimal('0.00'))
    unpaid = [i for i in installments if i.paid_status == 'pending']
    unpaid_total = sum((i.amount for i in unpaid), Decimal('0.00'))

    difference = new_total_amount - paid_total - unpaid_total

    if not unpaid:
        raise ValidationError(
            "This enrollment's payment plan is already fully paid — its batch count can't be "
            'changed automatically. Handle this manually (e.g. a new enrollment or a manual '
            'adjustment) instead.'
        )
    if unpaid_total + difference < 0:
        raise ValidationError(
            f'Reducing the batch count would need to take ₹{-difference} out of only '
            f'₹{unpaid_total} of still-pending installments. Handle this manually instead.'
        )

    share = (difference / len(unpaid)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    changed = []
    for i, installment in enumerate(unpaid, start=1):
        old_amount = installment.amount
        # Last unpaid installment absorbs the rounding remainder so the total is exact.
        portion = (difference - share * (len(unpaid) - 1)) if i == len(unpaid) else share
        # Defensive floor — in practice unreachable given the aggregate check above and
        # that unpaid installments are already near-equal (see create_payment_plan), but
        # guards against a single installment going negative if that's ever not true.
        new_amount = max(old_amount + portion, Decimal('0.00'))
        if new_amount != old_amount:
            installment.amount = new_amount
            changed.append((installment, old_amount, new_amount))

    if changed:
        PaymentInstallment.objects.bulk_update([c[0] for c in changed], ['amount'])

    plan.total_amount = new_total_amount
    plan.save(update_fields=['total_amount'])

    change_summary = '; '.join(f'#{i.sequence} ₹{old} → ₹{new}' for i, old, new in changed)
    log_action(
        user, 'payment_plan_recalculate',
        f'{plan.enrollment.student.name} — {plan.enrollment.course.name}',
        f'total ₹{old_total_amount} → ₹{new_total_amount} (classes_total → {new_classes_total})'
        + (f'; installments: {change_summary}' if change_summary else ''),
    )


def sync_enrollment_status_after_classes_total_change(enrollment, old_classes_total, new_classes_total, user):
    """After classes_total changes, flip status between 'ongoing' and 'completed' to
    match classes_completed — reuses Enrollment.sync_completion_status(), the same
    transition logic attendance/views.py already uses after classes_completed itself
    changes. Most commonly fires when an already-completed enrollment's batch count is
    extended past classes_completed, reopening it so the trainer can mark the newly
    added classes again.
    """
    old_status = enrollment.sync_completion_status()
    if old_status is not None:
        log_action(
            user, 'enrollment_status_change',
            f'{enrollment.student.name} — {enrollment.course.name}',
            f'{old_status} → {enrollment.status} (classes_total {old_classes_total} → {new_classes_total})',
        )


def notify_new_enrollment(enrollment):
    """Notify the assigned trainer, and the client too for a B2B student, that a
    new enrollment now exists. Shared by EnrollmentViewSet.perform_create() (a
    plain new enrollment) and DemoClassViewSet.enroll() (converting a demo class
    into one) — both create the same kind of record and must notify identically;
    having only one of them call this directly was the bug that prompted
    extracting it here.
    """
    detail = f'{enrollment.student.name} — {enrollment.course.name}'
    notify(
        enrollment.trainer.user, 'new_enrollment', f'New enrollment: {detail}',
        body=f'Starts {enrollment.start_date}.', link='/trainer/my-batches',
    )
    # B2C students have no client at all (Student.client is null) — only a B2B
    # student's client, if they have portal access set up, gets notified.
    if enrollment.student.client_id and enrollment.student.client.user_id:
        notify(
            enrollment.student.client.user, 'new_enrollment', f'New enrollment: {detail}',
            body=f'Starts {enrollment.start_date} with {enrollment.trainer.name}.',
            link='/client/enrollments',
        )


def pause_enrollment(enrollment, start_date, reason, user):
    """Put an ongoing enrollment on hold from `start_date` onward — see
    EnrollmentPause and enrollment_blocked_for_date() below. Only valid from
    'ongoing', mirroring the withdraw/transfer guards in EnrollmentViewSet.
    """
    if enrollment.status != 'ongoing':
        raise ValidationError('Only an ongoing enrollment can be paused.')
    if start_date < enrollment.start_date:
        raise ValidationError(f"Pause date can't be before the enrollment's start date ({enrollment.start_date}).")

    EnrollmentPause.objects.create(enrollment=enrollment, start_date=start_date, reason=reason, created_by=user)
    enrollment.status = 'paused'
    enrollment.save(update_fields=['status'])
    log_action(
        user, 'enrollment_pause', f'{enrollment.student.name} — {enrollment.course.name}',
        f'from {start_date}' + (f' — {reason}' if reason else ''),
    )
    title = f'{enrollment.student.name} — {enrollment.course.name} paused from {start_date}'
    notify(enrollment.trainer.user, 'enrollment_paused', title, body=reason, link='/trainer/my-batches')
    notify_admins('enrollment_paused', title, body=reason, link='/admin/enrollments')
    return enrollment


def resume_enrollment(enrollment, resume_date, user):
    """Close the enrollment's open pause as of `resume_date` and put it back
    to 'ongoing' — see EnrollmentPause. `resume_date` itself becomes
    markable again; everything before it in the pause window stays blocked
    forever (see enrollment_blocked_for_date()). Re-runs
    sync_completion_status() immediately after so an enrollment that was
    already at/past its class count when paused lands on 'completed' rather
    than incorrectly reopening to 'ongoing'.
    """
    if enrollment.status != 'paused':
        raise ValidationError('Only a paused enrollment can be resumed.')
    pause = enrollment.pauses.filter(end_date__isnull=True).order_by('-start_date').first()
    if pause is None:
        raise ValidationError('No open pause found for this enrollment.')
    if resume_date < pause.start_date:
        raise ValidationError(f"Resume date can't be before the pause started ({pause.start_date}).")

    # The trainer's availability may have changed while this enrollment was paused
    # (e.g. an admin narrowed it to weekends-only) — re-check it same as the schedule
    # conflict below, rather than silently resuming into a slot they're no longer
    # willing to teach.
    availability_conflict = find_availability_conflict(
        enrollment.trainer, enrollment.class_days, enrollment.class_time, enrollment.day_time_overrides,
    )
    if availability_conflict:
        raise ValidationError(
            availability_message(
                enrollment.trainer, availability_conflict, 'Resolve that before resuming this enrollment.'
            )
        )

    # A paused enrollment doesn't occupy the trainer's schedule slot (see
    # find_schedule_conflict — it only checks status='ongoing'), so something else
    # may have been booked into this exact time/day since it was paused. Block the
    # resume rather than silently double-booking the trainer — same check and
    # exclude_enrollment_id pattern as EnrollmentViewSet.transfer/.assign_substitute.
    conflict = find_schedule_conflict(
        enrollment.trainer, enrollment.class_days, enrollment.class_time,
        day_time_overrides=enrollment.day_time_overrides, exclude_enrollment_id=enrollment.id,
    )
    if conflict is not None:
        raise ValidationError(
            schedule_conflict_message(enrollment.trainer, conflict, 'Resolve that conflict before resuming this enrollment.')
        )

    pause.end_date = resume_date
    pause.save(update_fields=['end_date'])
    enrollment.status = 'ongoing'
    enrollment.save(update_fields=['status'])
    enrollment.sync_completion_status()
    log_action(user, 'enrollment_resume', f'{enrollment.student.name} — {enrollment.course.name}', f'from {resume_date}')
    notify(
        enrollment.trainer.user, 'enrollment_resumed',
        f'{enrollment.student.name} — {enrollment.course.name} resumed from {resume_date}',
        link='/trainer/my-batches',
    )
    return enrollment


def edit_resume_date(enrollment, new_resume_date, user):
    """Correct a mistaken resume_date after the fact — e.g. an admin meant to resume
    on the 20th but typed the 25th. Finds this enrollment's most recently closed
    pause (the one resume_enrollment() last closed) and moves its end_date to
    `new_resume_date`, changing which dates enrollment_blocked_for_date() treats as
    permanently blocked. Unlike resume_enrollment(), this doesn't re-check trainer
    availability/schedule conflicts — the enrollment's ongoing assignment isn't
    changing, only which past dates are blocked for attendance, so there's nothing
    new to double-book.
    """
    pause = enrollment.pauses.filter(end_date__isnull=False).order_by('-start_date').first()
    if pause is None:
        raise ValidationError('This enrollment has no resume date to edit.')
    if new_resume_date < pause.start_date:
        raise ValidationError(f"Resume date can't be before the pause started ({pause.start_date}).")

    old_resume_date = pause.end_date
    if new_resume_date > old_resume_date:
        # Pushing the resume date later widens the blocked window — anything already
        # marked in the newly-blocked range would be orphaned (a real Attendance row
        # sitting inside what's now a permanently-blocked window) rather than safely
        # left alone, so this has to be resolved first instead of silently allowed.
        newly_blocked_count = enrollment.attendance_records.filter(
            date__gte=old_resume_date, date__lt=new_resume_date,
        ).count()
        if newly_blocked_count:
            raise ValidationError(
                f'{newly_blocked_count} class(es) are already marked between {old_resume_date} and '
                f'{new_resume_date} — resolve those first before pushing the resume date later.'
            )

    pause.end_date = new_resume_date
    pause.save(update_fields=['end_date'])
    log_action(
        user, 'enrollment_resume_date_edit', f'{enrollment.student.name} — {enrollment.course.name}',
        f'{old_resume_date} → {new_resume_date}',
    )
    return enrollment


def enrollment_blocked_for_date(enrollment, attendance_date):
    """Whether `attendance_date` falls inside any of this enrollment's pause
    windows — [start_date, end_date), or [start_date, +inf) while still open
    (end_date is None). Used by AttendanceSerializer.validate() so a pause
    blocks marking attendance from its start date onward while still
    allowing a backfilled date from before the pause, and keeps a closed
    pause window blocked forever even after the enrollment has resumed.
    """
    return enrollment.pauses.filter(start_date__lte=attendance_date).filter(
        Q(end_date__isnull=True) | Q(end_date__gt=attendance_date)
    ).exists()


def trainer_payment_gate(enrollment):
    """Trainer-facing visibility gate for a B2C enrollment's payment plan.

    - 'hidden': the first payment hasn't been recorded yet — the enrollment (and the
      student's name) shouldn't appear to the trainer at all.
    - 'blocked': the first payment was recorded and classes started, but the student
      has reached a later milestone (e.g. the 6th class) without that installment
      being marked paid — the trainer keeps seeing the student's name, but the
      schedule/attendance-marking is paused until admin records the payment.
    - 'clear': no B2C payment plan, or nothing currently blocking.
    """
    plan = getattr(enrollment, 'payment_plan', None)
    if plan is None:
        return 'clear'

    installments = list(plan.installments.all())  # PaymentInstallment.Meta.ordering = ['sequence']
    if not installments:
        return 'clear'

    if installments[0].paid_status != 'paid':
        return 'hidden'

    for inst in installments[1:]:
        if (
            inst.paid_status != 'paid'
            and inst.due_at_classes is not None
            and enrollment.classes_completed >= inst.due_at_classes - 1
        ):
            return 'blocked'

    return 'clear'


def trainer_covers_enrollment(trainer, enrollment_id):
    """Whether `trainer` currently has active substitute coverage (today falls in
    [start_date, end_date] — see SubstituteAssignment) for the given enrollment.

    Used everywhere a non-owning trainer's read access to an enrollment needs to match
    what MyStudentsView already surfaces to them (a covered enrollment shows up in their
    My Students list with a 'covering_for' label) — attendance history and report/
    certificate downloads should be reachable for the same enrollments, not just the
    ones they're permanently assigned to.
    """
    today = timezone.localdate()
    return SubstituteAssignment.objects.filter(
        enrollment_id=enrollment_id, substitute_trainer=trainer, start_date__lte=today, end_date__gte=today,
    ).exists()


# Every class is assumed to run this long — see the docstring on find_schedule_conflict()
# for why it's used to detect *overlapping* start times, not just identical ones.
CLASS_DURATION_MINUTES = 60


def _times_overlap(time_a, time_b):
    """Whether two CLASS_DURATION_MINUTES-long classes starting at `time_a` and
    `time_b` would occupy any of the same clock time — i.e. their start times are
    less than one class length apart. Same-day only: a class starting late enough
    to run past midnight isn't checked against the next/previous day's schedule —
    the whole conflict model is already day-based (class_days), so a session
    spilling across midnight was never represented either.
    """
    minutes_a = time_a.hour * 60 + time_a.minute
    minutes_b = time_b.hour * 60 + time_b.minute
    return abs(minutes_a - minutes_b) < CLASS_DURATION_MINUTES


def find_schedule_conflict(trainer, class_days, class_time, day_time_overrides=None, exclude_enrollment_id=None, date_range=None):
    """The first ongoing enrollment that would clash with `trainer` teaching a
    CLASS_DURATION_MINUTES-long class on any of `class_days`, at `class_time` by
    default or `day_time_overrides[day]` on days that have one — i.e. a start time
    within one class length of an existing one (not just an identical start time) on
    at least one shared day. Checks both the trainer's own permanently-assigned
    enrollments and anything they're currently covering as a substitute.

    Since each side's time can now vary per day (day_time_overrides), this can't
    be one flat time-vs-time comparison the way it could when every day shared one
    class_time — it has to resolve and compare each *shared* day's effective time
    individually: two schedules can clash on Sunday but not on Monday even though
    both days are common to both, if an override makes Sunday's time different.

    Returns `(conflicting_enrollment, conflicting_day)`, or None if there's no
    conflict — the day is needed by schedule_conflict_message() to name the
    specific slot that clashed, not the whole schedule.

    `date_range` (start, end), when given, additionally scopes the substitute
    side of the check to assignments that overlap that range — irrelevant for
    a permanent Transfer (always "active"), relevant for a new
    SubstituteAssignment (only actually clashes if the date ranges overlap).
    """
    if not class_time or not class_days:
        return None
    requested_days = set(class_days.split(','))
    day_time_overrides = day_time_overrides or {}

    def requested_time_for_day(day):
        return _resolve_time(day_time_overrides.get(day)) or class_time

    def check(enrollment):
        shared_days = requested_days & set((enrollment.class_days or '').split(','))
        for day in shared_days:
            existing_time = enrollment.effective_time_for_day(day)
            requested_time = requested_time_for_day(day)
            if existing_time and requested_time and _times_overlap(existing_time, requested_time):
                return day
        return None

    # Overlap can't be expressed as a single equality filter, so this pulls every
    # one of the trainer's ongoing enrollments (a trainer's own roster is small —
    # a few dozen at most) and checks each in Python instead of in the query.
    own = Enrollment.objects.filter(trainer=trainer, status='ongoing')
    if exclude_enrollment_id:
        own = own.exclude(id=exclude_enrollment_id)
    for enrollment in own:
        day = check(enrollment)
        if day:
            return enrollment, day

    covering = SubstituteAssignment.objects.filter(substitute_trainer=trainer).select_related('enrollment')
    if exclude_enrollment_id:
        covering = covering.exclude(enrollment_id=exclude_enrollment_id)
    if date_range:
        start, end = date_range
        covering = covering.filter(start_date__lte=end, end_date__gte=start)
    else:
        # No range means this is a permanent commitment (Transfer, new enrollment,
        # schedule edit) — it only actually clashes with substitute coverage that
        # hasn't fully ended yet. Without this, an assignment whose end_date is long in
        # the past (the row is never deleted on expiry, see SubstituteAssignment's
        # docstring) would incorrectly count as "still busy" forever.
        covering = covering.filter(end_date__gte=timezone.localdate())
    for assignment in covering:
        day = check(assignment.enrollment)
        if day:
            return assignment.enrollment, day

    return None


def find_availability_conflict(trainer, class_days, class_time, day_time_overrides=None):
    """The first day in `class_days` where `trainer` isn't available at its effective
    time (a day_time_overrides entry if one exists for that day, else class_time) — or
    None if every day is fine. An empty Trainer.availability means unrestricted (see
    Trainer.is_available_at()), so this only ever blocks once an admin has actually set
    something. Returns `(day, effective_time)`, not an enrollment — there's no clashing
    row to point to, unlike find_schedule_conflict().
    """
    if not trainer.availability or not class_time or not class_days:
        return None
    day_time_overrides = day_time_overrides or {}
    for day in class_days.split(','):
        effective_time = _resolve_time(day_time_overrides.get(day)) or class_time
        if not trainer.is_available_at(day, effective_time):
            return day, effective_time
    return None


def availability_message(trainer, conflict, suffix):
    """Builds the "X isn't available <day> at <time>. <suffix>" message from a
    find_availability_conflict() result — same suffix-varies-by-call-site convention
    as schedule_conflict_message()."""
    day, time = conflict
    return f"{trainer.name} isn't available {DAY_LABELS[day]} at {_format_time_label(time)}. {suffix}"
