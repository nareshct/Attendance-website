import calendar
import logging
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.mail import send_mail
from django.db.models import Count, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce

from attendance.models import Attendance
from clients.models import Client
from clients.services import client_totals
from courses.models import Course
from enrollments.models import PaymentInstallment
from notifications.services import notify
from trainers.models import Trainer, TrainerCourseRate

from .models import (
    B2CRevenueAdjustment,
    BillingCycle,
    ClientInvoice,
    ClientInvoiceAdjustment,
    CycleRevenueSnapshot,
    Payout,
    PayoutAdjustment,
    RateHistory,
)

# Sentinel "since the beginning" effective date for the first-ever logged value of a
# rate — used so a lookup for any real, pre-existing class date resolves to that
# original value rather than finding no history at all. See log_rate_change().
RATE_HISTORY_EPOCH = date(2000, 1, 1)

logger = logging.getLogger(__name__)


def log_rate_change(entity, course, old_rate, new_rate, effective_date=None):
    """Record that `entity`'s (Client/Trainer/Course) rate for `course` (None
    for a flat rate) changed from old_rate to new_rate, so historical_rate()
    can look it up later. Called from each rate field's owning model's save()
    whenever the value actually changes — see RateHistory.

    On the very first logged change for a given entity+course, also backfills
    a row for the old value at RATE_HISTORY_EPOCH, so a lookup for any
    pre-existing class date still resolves correctly instead of finding no
    history and silently falling back to today's rate.
    """
    if old_rate == new_rate:
        return
    effective_date = effective_date or date.today()
    content_type = ContentType.objects.get_for_model(entity)
    has_history = RateHistory.objects.filter(
        content_type=content_type, object_id=entity.pk, course=course
    ).exists()
    if not has_history and old_rate is not None:
        RateHistory.objects.create(
            content_type=content_type, object_id=entity.pk, course=course,
            rate_per_class=old_rate, effective_from=RATE_HISTORY_EPOCH,
        )
    if new_rate is not None:
        RateHistory.objects.create(
            content_type=content_type, object_id=entity.pk, course=course,
            rate_per_class=new_rate, effective_from=effective_date,
        )


def historical_rate(entity, course, as_of_date):
    """The rate that was in effect for `entity` (a Client, a Trainer, or a
    Course itself for its own flat B2C price) x `course` (None for a flat
    rate) on as_of_date — mirrors Client.rate_for()/Trainer.rate_for()'s
    override-then-flat precedence, just at a point in the past instead of now.

    Returns None if there's no tracked history predating that date, meaning
    this rate has simply never changed since tracking began — the caller
    should fall back to the live rate_for()/rate_per_class in that case.
    """
    content_type = ContentType.objects.get_for_model(entity)
    qs = RateHistory.objects.filter(
        content_type=content_type, object_id=entity.pk, effective_from__lte=as_of_date
    )
    if course is not None:
        override = qs.filter(course=course).order_by('-effective_from', '-id').first()
        if override:
            return override.rate_per_class
    flat = qs.filter(course__isnull=True).order_by('-effective_from', '-id').first()
    return flat.rate_per_class if flat else None


def cycle_bounds_for_date(d):
    """1st-15th or 16th-month-end, whichever half `d` falls in."""
    if d.day <= 15:
        return d.replace(day=1), d.replace(day=15)
    last_day = calendar.monthrange(d.year, d.month)[1]
    return d.replace(day=16), d.replace(day=last_day)


def get_or_create_cycle(for_date=None):
    for_date = for_date or date.today()
    start, end = cycle_bounds_for_date(for_date)
    return BillingCycle.objects.get_or_create(cycle_start=start, cycle_end=end)


def trainer_totals_for_range(trainer, start, end, as_of=None):
    """Present classes and earnings for one trainer between start/end (inclusive), by course rate.

    Excludes attendance already carried forward via a PayoutAdjustment — its earnings
    are deliberately booked on a different cycle (see PayoutAdjustment), so counting
    it here too would double-pay the class.

    Mirrors client_totals()'s as_of behavior: without it (the normal case — a cycle
    can span a rate change), each class is priced individually at whatever rate was
    actually in effect on *that class's own date*, via historical_rate(). Pass as_of
    to instead price every class at the single rate in effect on that one date.
    """
    course_counts = (
        Attendance.objects.filter(
            marked_by=trainer,
            status='present',
            date__gte=start,
            date__lte=end,
            payout_adjustment__isnull=True,
        )
        .values('enrollment__course', 'enrollment__trainer_rate_per_class', 'date')
        .annotate(count=Count('id'))
    )

    overrides = {
        r.course_id: r.rate_per_class
        for r in TrainerCourseRate.objects.filter(trainer=trainer)
    }
    default_rate = trainer.default_rate_per_class or Decimal('0.00')

    total_classes = 0
    total_amount = Decimal('0.00')
    for row in course_counts:
        course_id = row['enrollment__course']
        count = row['count']
        price_date = as_of if as_of is not None else row['date']

        # An enrollment-specific rate (set on the enrollment form) always wins over the
        # trainer's own course rate — see Enrollment.trainer_rate_per_class. Applies to
        # whoever actually taught the class (the enrollment's own trainer or a
        # substitute), since it prices the batch, not the trainer.
        rate = row['enrollment__trainer_rate_per_class']
        if rate is None:
            rate = historical_rate(trainer, course_id, price_date)
            if rate is None:
                rate = overrides.get(course_id, default_rate)

        total_classes += count
        total_amount += rate * count

    return total_classes, total_amount


def current_cycle_summary(trainer, cycle=None):
    """Live totals for a trainer's in-progress cycle, including any PayoutAdjustment
    amounts already assigned to this cycle (added when a late-approved class's own
    cycle had already been paid out).

    These are never "pending" — they're assigned to the current cycle the moment
    they're created, so they show up here immediately rather than waiting for a
    future cycle to close.

    Defaults to today's cycle, but works for any still-open cycle you pass — e.g.
    TrainerViewSet.current_cycle uses this for every open cycle, not just the one
    matching today's date, in case an older one was never closed before the next
    one started (see the comment there for why that matters).
    """
    if cycle is None:
        cycle, _ = get_or_create_cycle()
    total_classes, total_amount = trainer_totals_for_range(trainer, cycle.cycle_start, cycle.cycle_end)

    adjustments = PayoutAdjustment.objects.filter(trainer=trainer, applied_cycle=cycle)
    adjustment_total = adjustments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    adjustment_count = adjustments.count()

    return {
        'cycle_id': cycle.id,
        'cycle_start': cycle.cycle_start,
        'cycle_end': cycle.cycle_end,
        'total_classes': total_classes + adjustment_count,
        'total_amount': total_amount + adjustment_total,
        'carried_forward_amount': adjustment_total,
        'carried_forward_count': adjustment_count,
    }


class AlreadyDecidedCycleMismatch(Exception):
    """Raised by settle_trainer_current_cycle() when the trainer's live current-
    cycle total has grown past what an already-paid/cancelled Payout for that
    same cycle recorded — e.g. an attendance request got approved (crediting a
    new PayoutAdjustment to this cycle) after the cycle was already settled and
    marked paid. Silently bumping an already-decided payout's amount would
    misrepresent what was actually paid, so this refuses instead — surfaced to
    the admin, who needs to reconcile it manually (see billing/views.py's
    PayoutViewSet for the normal mark_paid/cancel actions)."""


def settle_trainer_current_cycle(trainer):
    """Materializes a real Payout row for `trainer`'s current, still-open cycle
    right now, without closing the cycle for anyone else — unlike
    calculate_payouts_for_cycle(), which only ever runs as part of formally
    closing a cycle for every trainer at once.

    For a trainer being archived with real unpaid earnings sitting in the
    still-open current cycle (regular attendance, or a carried-forward
    PayoutAdjustment from a late-approved attendance request — see
    AttendanceRequestViewSet.approve), waiting for the whole cycle to close
    naturally could be weeks away. This settles just their share now, as an
    ordinary pending Payout — mark_paid/cancel then handle it exactly like any
    other payout.

    Safe to call more than once while the resulting Payout is still pending —
    e.g. if more attendance gets approved for this cycle after an earlier
    settle, calling this again just refreshes the same row's totals. But once
    that Payout has been marked paid or cancelled, this refuses to touch it
    again if the live total no longer matches what was recorded — raises
    AlreadyDecidedCycleMismatch rather than silently changing a decided
    amount.

    Returns None, creating nothing, if there's zero classes and zero
    adjustments this cycle — an empty Payout row would just be noise.
    """
    summary = current_cycle_summary(trainer)
    if summary['total_classes'] == 0:
        return None

    cycle, _ = get_or_create_cycle()
    existing = Payout.objects.filter(trainer=trainer, cycle=cycle).first()
    if existing is not None and existing.paid_status != 'pending' and existing.total_amount != summary['total_amount']:
        raise AlreadyDecidedCycleMismatch(
            f"This trainer's current-cycle payout was already marked {existing.paid_status} at "
            f"₹{existing.total_amount}, but their live total for this cycle is now ₹{summary['total_amount']} "
            '— likely a late attendance request got approved afterward. Reconcile this manually '
            'on the Payouts page rather than settling again.'
        )

    payout, _ = Payout.objects.update_or_create(
        trainer=trainer, cycle=cycle,
        defaults={'total_classes': summary['total_classes'], 'total_amount': summary['total_amount']},
    )
    return payout


def client_current_cycle_totals(client, cycle=None, as_of=None):
    """Totals for a client's billing cycle — "current" by default, but works
    for any cycle you pass, using *that cycle's own* date range. Also folds in
    any ClientInvoiceAdjustment amounts already assigned to it (added when a
    late-approved class's own cycle had already been invoiced to the client).

    Unlike PayoutAdjustment, these are never "pending" — they're assigned to the
    current cycle the moment they're created, so they show up here immediately
    rather than waiting for a future cycle to close.

    Pass an already-resolved `cycle` when calling this for many clients in one
    request (e.g. a list/summary endpoint) to skip the redundant
    get_or_create_cycle() round trip on every call. Pass `as_of` to price at a
    past date's rate — see client_totals().
    """
    if cycle is None:
        cycle, _ = get_or_create_cycle()
    totals = client_totals(client, cycle.cycle_start, cycle.cycle_end, as_of=as_of)

    adjustments = ClientInvoiceAdjustment.objects.filter(client=client, applied_cycle=cycle)
    adjustment_agg = adjustments.aggregate(amount=Sum('amount'), trainer_cost=Sum('trainer_cost'))
    adjustment_total = adjustment_agg['amount'] or Decimal('0.00')
    adjustment_trainer_cost = adjustment_agg['trainer_cost'] or Decimal('0.00')
    adjustment_count = adjustments.count()

    return {
        'cycle_start': cycle.cycle_start,
        'cycle_end': cycle.cycle_end,
        'total_classes': totals['total_classes'] + adjustment_count,
        'total_revenue': totals['total_revenue'] + adjustment_total,
        'trainer_cost': totals['trainer_cost'] + adjustment_trainer_cost,
        'our_earning': totals['our_earning'] + adjustment_total - adjustment_trainer_cost,
        'carried_forward_amount': adjustment_total,
        'carried_forward_count': adjustment_count,
    }


def client_all_time_totals(client):
    """All-time totals for a client. client_totals() alone now excludes attendance
    carried forward via a ClientInvoiceAdjustment (to avoid double-billing it on
    both its original date and its diverted cycle), so add every such adjustment's
    amount back in here — every one of them represents a real class that must be
    counted exactly once somewhere, and this is the "somewhere" for an all-time view.
    """
    totals = client_totals(client)

    adjustments = ClientInvoiceAdjustment.objects.filter(client=client)
    adjustment_agg = adjustments.aggregate(amount=Sum('amount'), trainer_cost=Sum('trainer_cost'))
    adjustment_total = adjustment_agg['amount'] or Decimal('0.00')
    adjustment_trainer_cost = adjustment_agg['trainer_cost'] or Decimal('0.00')
    adjustment_count = adjustments.count()

    return {
        'total_classes': totals['total_classes'] + adjustment_count,
        'total_revenue': totals['total_revenue'] + adjustment_total,
        'trainer_cost': totals['trainer_cost'] + adjustment_trainer_cost,
        'our_earning': totals['our_earning'] + adjustment_total - adjustment_trainer_cost,
    }


def b2c_totals_for_range(start, end, as_of=None):
    """Present classes, accrued revenue, trainer cost, and our margin for B2C
    students between start/end (inclusive). Mirrors client_totals()'s shape and
    method exactly, just swapping the client's per-course billing rate for
    Course.rate_per_class (the flat B2C price list) and scoping to B2C students
    instead of one client's students.

    Revenue is priced by classes taught x rate (same accrual model as B2B)
    rather than tracking when a payment-plan installment actually gets paid — a
    B2C parent's payment schedule is milestone-based (see PaymentPlan) and
    rarely lines up with a billing cycle's date range, so it isn't a usable
    basis for "revenue this cycle". This is the figure used for the admin
    dashboard's cycle revenue card.

    Excludes attendance already carried forward via a B2CRevenueAdjustment —
    its revenue is deliberately booked on a different cycle (see
    B2CRevenueAdjustment), so counting it here too would double-count the class.

    Pass `as_of` to price every class at the single rate in effect on that one
    date. Without it, each class is instead priced individually at whatever
    rate was actually in effect on *that class's own date* — see
    client_totals()'s `as_of` for why a single as_of date would be wrong for a
    range that can cross a rate change.
    """
    group_fields = ['marked_by', 'enrollment__course', 'enrollment__trainer_rate_per_class']
    group_fields += [] if as_of is not None else ['date']
    rows = (
        Attendance.objects.filter(
            status='present',
            date__gte=start,
            date__lte=end,
            enrollment__student__source_type='B2C',
            b2c_revenue_adjustment__isnull=True,
        )
        .values(*group_fields)
        .annotate(count=Count('id'))
    )

    trainer_ids = {row['marked_by'] for row in rows}
    trainers = {t.id: t for t in Trainer.objects.filter(id__in=trainer_ids)}
    trainer_overrides = {
        (r.trainer_id, r.course_id): r.rate_per_class
        for r in TrainerCourseRate.objects.filter(trainer_id__in=trainer_ids)
    }
    course_rates = {c.id: c.rate_per_class or Decimal('0.00') for c in Course.objects.all()}
    course_ids = {row['enrollment__course'] for row in rows}
    courses_by_id = {c.id: c for c in Course.objects.filter(id__in=course_ids)}

    total_classes = 0
    total_revenue = Decimal('0.00')
    trainer_cost = Decimal('0.00')
    for row in rows:
        trainer_id = row['marked_by']
        course_id = row['enrollment__course']
        count = row['count']
        trainer = trainers[trainer_id]
        price_date = as_of if as_of is not None else row['date']

        # See trainer_totals_for_range() — an enrollment-specific rate always wins.
        trainer_rate = row['enrollment__trainer_rate_per_class']
        if trainer_rate is None:
            trainer_rate = historical_rate(trainer, course_id, price_date)
            if trainer_rate is None:
                trainer_rate = trainer_overrides.get((trainer_id, course_id), trainer.default_rate_per_class or Decimal('0.00'))
        course_rate = historical_rate(courses_by_id[course_id], None, price_date)
        if course_rate is None:
            course_rate = course_rates.get(course_id, Decimal('0.00'))

        total_classes += count
        total_revenue += course_rate * count
        trainer_cost += trainer_rate * count

    return {
        'total_classes': total_classes,
        'total_revenue': total_revenue,
        'trainer_cost': trainer_cost,
        'our_earning': total_revenue - trainer_cost,
    }


def b2c_current_cycle_totals(cycle, as_of=None):
    """Live B2C totals for a cycle, including any B2CRevenueAdjustment amounts
    already assigned to it (added when a late-approved B2C class's own cycle
    had already been snapshotted/closed). Mirrors client_current_cycle_totals()
    for B2B — see B2CRevenueAdjustment.

    Used both for the still-open cycle (live) and inside snapshot_cycle_revenue
    when a cycle closes, so any adjustment already routed to it (from an even
    earlier closed cycle's late approval) gets folded into its own snapshot.
    Pass `as_of` to price at a past date's rate — see client_totals().
    """
    totals = b2c_totals_for_range(cycle.cycle_start, cycle.cycle_end, as_of=as_of)

    adjustments = B2CRevenueAdjustment.objects.filter(applied_cycle=cycle)
    adjustment_agg = adjustments.aggregate(amount=Sum('amount'), trainer_cost=Sum('trainer_cost'))
    adjustment_amount = adjustment_agg['amount'] or Decimal('0.00')
    adjustment_trainer_cost = adjustment_agg['trainer_cost'] or Decimal('0.00')
    adjustment_count = adjustments.count()

    total_revenue = totals['total_revenue'] + adjustment_amount
    trainer_cost = totals['trainer_cost'] + adjustment_trainer_cost

    return {
        'total_classes': totals['total_classes'] + adjustment_count,
        'total_revenue': total_revenue,
        'trainer_cost': trainer_cost,
        'our_earning': total_revenue - trainer_cost,
    }


def current_payouts_for_cycle(cycle):
    """Live preview of what calculate_payouts_for_cycle() would produce for this
    cycle if it were closed right now — same computation, but read-only and
    nothing is persisted. Powers the admin Payouts page's still-open cycle row,
    so it shows real per-trainer numbers instead of "not closed yet". Since
    it's recomputed from Attendance on every request rather than cached, a
    trainer marking or deleting an attendance record is reflected the next time
    this is fetched, with no extra recalculation step needed.
    """
    trainer_ids = set(
        Attendance.objects.filter(
            status='present',
            date__gte=cycle.cycle_start,
            date__lte=cycle.cycle_end,
        ).values_list('marked_by_id', flat=True)
    )
    trainer_ids |= set(
        PayoutAdjustment.objects.filter(applied_cycle=cycle).values_list('trainer_id', flat=True)
    )

    rows = []
    for trainer in Trainer.objects.filter(id__in=trainer_ids).order_by('name'):
        total_classes, total_amount = trainer_totals_for_range(trainer, cycle.cycle_start, cycle.cycle_end)

        adjustments = PayoutAdjustment.objects.filter(trainer=trainer, applied_cycle=cycle)
        adjustment_total = adjustments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        adjustment_count = adjustments.count()

        rows.append({
            'trainer': trainer.id,
            'trainer_name': trainer.name,
            'total_classes': total_classes + adjustment_count,
            'total_amount': total_amount + adjustment_total,
            'carried_forward_amount': adjustment_total,
            'carried_forward_count': adjustment_count,
        })
    return rows


def calculate_payouts_for_cycle(cycle):
    """
    For each trainer with present attendance in this cycle: group by course,
    multiply count x TrainerCourseRate, sum -> upsert a Payout row. Any
    PayoutAdjustment already assigned to this cycle (see current_cycle_summary)
    is folded in on top — those were carried forward from a late-approved class
    whose own cycle had already been paid out, so they ride along with whatever
    this cycle pays. Trainers with no present attendance and no adjustment are
    left without a Payout row.
    """
    try:
        trainer_ids = set(
            Attendance.objects.filter(
                status='present',
                date__gte=cycle.cycle_start,
                date__lte=cycle.cycle_end,
            ).values_list('marked_by_id', flat=True)
        )
        trainer_ids |= set(
            PayoutAdjustment.objects.filter(applied_cycle=cycle).values_list('trainer_id', flat=True)
        )

        payouts = []
        for trainer in Trainer.objects.filter(id__in=trainer_ids):
            total_classes, total_amount = trainer_totals_for_range(trainer, cycle.cycle_start, cycle.cycle_end)

            adjustments = PayoutAdjustment.objects.filter(trainer=trainer, applied_cycle=cycle)
            adjustment_total = adjustments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            total_classes += adjustments.count()
            total_amount += adjustment_total

            payout, _ = Payout.objects.update_or_create(
                trainer=trainer,
                cycle=cycle,
                defaults={'total_classes': total_classes, 'total_amount': total_amount},
            )
            payouts.append(payout)

        return payouts
    except Exception:
        logger.exception('calculate_payouts_for_cycle failed for cycle %s (%s to %s)', cycle.id, cycle.cycle_start, cycle.cycle_end)
        raise


def send_payout_paid_email(payout):
    """Email a trainer their payout details the moment admin marks it paid (see
    PayoutViewSet.mark_paid). Best-effort: a missing trainer email or an SMTP
    failure is logged and swallowed rather than raised, so a real-world payment
    that already went out never gets stuck un-marked just because the email
    side of it failed.
    """
    email = payout.trainer.user.email
    if not email:
        logger.warning('No email on file for trainer %s — skipping payout-paid email.', payout.trainer.name)
        return

    carried_forward = PayoutAdjustment.objects.filter(
        trainer=payout.trainer, applied_cycle=payout.cycle,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    lines = [
        f'Hi {payout.trainer.name},',
        '',
        f'Your payout for the {payout.cycle.cycle_start} to {payout.cycle.cycle_end} billing cycle has been marked as paid.',
        '',
        f'Classes taken: {payout.total_classes}',
        f'Total amount: Rs.{payout.total_amount}',
    ]
    if carried_forward:
        lines.append(f'(includes Rs.{carried_forward} carried forward from a late-approved class in an earlier cycle)')
    lines += [
        '',
        f'View your full earnings history at {settings.FRONTEND_URL}.',
    ]

    try:
        send_mail(
            subject=f'Apex Binary: Payout for {payout.cycle.cycle_start} - {payout.cycle.cycle_end} has been paid',
            message='\n'.join(lines),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
        )
    except Exception:
        logger.exception('send_payout_paid_email failed for payout %s (trainer %s)', payout.id, payout.trainer.name)


def calculate_client_invoices_for_cycle(cycle):
    """
    For each B2B client with present attendance in this cycle: group by course,
    bill at the client's rate, sum -> upsert a ClientInvoice row. Any
    ClientInvoiceAdjustment already assigned to this cycle (see
    client_current_cycle_totals) is folded in on top — those were carried
    forward from a late-approved class whose own cycle had already been
    invoiced, so they ride along with whatever this cycle bills.
    Clients with no present attendance and no adjustment are left without an invoice row.
    """
    try:
        client_ids = set(
            Attendance.objects.filter(
                status='present',
                date__gte=cycle.cycle_start,
                date__lte=cycle.cycle_end,
                enrollment__student__client__isnull=False,
            ).values_list('enrollment__student__client_id', flat=True)
        )
        client_ids |= set(
            ClientInvoiceAdjustment.objects.filter(applied_cycle=cycle).values_list('client_id', flat=True)
        )

        invoices = []
        for client in Client.objects.filter(id__in=client_ids):
            totals = client_totals(client, cycle.cycle_start, cycle.cycle_end)

            adjustments = ClientInvoiceAdjustment.objects.filter(client=client, applied_cycle=cycle)
            adjustment_total = adjustments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            total_classes = totals['total_classes'] + adjustments.count()
            total_amount = totals['total_revenue'] + adjustment_total

            invoice, _ = ClientInvoice.objects.update_or_create(
                client=client,
                cycle=cycle,
                defaults={'total_classes': total_classes, 'total_amount': total_amount},
            )
            invoices.append(invoice)
            # client.user is nullable (portal access is opt-in, see Client.user's
            # docstring) — a client with no login simply has nowhere to be notified.
            # Isolated in its own try/except, same reasoning as
            # send_payout_paid_email's: this whole function runs inside
            # BillingCycleViewSet.close()'s transaction, so an unguarded failure here
            # would roll back every trainer's payout and every client's invoice for
            # the entire cycle, not just this one notification.
            if client.user_id:
                try:
                    notify(
                        client.user, 'invoice_issued',
                        f'Invoice for {cycle.cycle_start} to {cycle.cycle_end}',
                        body=f'{total_classes} classes — ₹{total_amount}.', link='/client/invoices',
                    )
                except Exception:
                    logger.exception('invoice_issued notification failed for client %s, cycle %s', client.id, cycle.id)

        return invoices
    except Exception:
        logger.exception('calculate_client_invoices_for_cycle failed for cycle %s (%s to %s)', cycle.id, cycle.cycle_start, cycle.cycle_end)
        raise


def snapshot_cycle_revenue(cycle):
    """Freeze this cycle's B2B/B2C classes/revenue/trainer-cost split into a
    CycleRevenueSnapshot. Called once, from BillingCycleViewSet.close(), right
    alongside calculate_payouts_for_cycle/calculate_client_invoices_for_cycle —
    the same moment those other frozen records get created.

    Uses client_current_cycle_totals()/b2c_current_cycle_totals() rather than
    the raw client_totals()/b2c_totals_for_range(), so that any
    ClientInvoiceAdjustment/B2CRevenueAdjustment already routed to this cycle
    (from an even earlier closed cycle's late-approved class) is folded in —
    same as calculate_payouts_for_cycle/calculate_client_invoices_for_cycle
    already do for Payout/ClientInvoice.

    Prices everything as of this cycle's own cycle_end — not today — so that a
    rate change made after this cycle closed can't silently reprice it. This
    matters most for the lazy-backfill path: CycleRevenueView calls this for
    any closed cycle that doesn't have a snapshot yet, which can happen long
    after that cycle actually closed (e.g. an old cycle from before this
    snapshot mechanism existed, viewed for the first time today).

    An update_or_create upsert, so it's safe to call again for a cycle that
    already has a snapshot — it will simply recompute and overwrite it.
    """
    as_of = cycle.cycle_end

    try:
        b2b_classes = 0
        b2b_revenue = Decimal('0.00')
        b2b_trainer_cost = Decimal('0.00')
        for client in Client.objects.all():
            totals = client_current_cycle_totals(client, cycle=cycle, as_of=as_of)
            b2b_classes += totals['total_classes']
            b2b_revenue += totals['total_revenue']
            b2b_trainer_cost += totals['trainer_cost']

        b2c = b2c_current_cycle_totals(cycle, as_of=as_of)

        snapshot, _ = CycleRevenueSnapshot.objects.update_or_create(
            cycle=cycle,
            defaults={
                'b2b_classes': b2b_classes,
                'b2b_revenue': b2b_revenue,
                'b2b_trainer_cost': b2b_trainer_cost,
                'b2c_classes': b2c['total_classes'],
                'b2c_revenue': b2c['total_revenue'],
                'b2c_trainer_cost': b2c['trainer_cost'],
            },
        )
        return snapshot
    except Exception:
        logger.exception('snapshot_cycle_revenue failed for cycle %s (%s to %s)', cycle.id, cycle.cycle_start, cycle.cycle_end)
        raise


def cycle_revenue_totals(cycle):
    """B2B/B2C classes, revenue, trainer cost, and profit for one BillingCycle —
    the shared computation behind both CycleRevenueView (single cycle) and
    CycleRevenueHistoryView (many cycles), so the two never drift apart.

    The still-open cycle is computed live (rates can and should move it, same
    as every other "current cycle" figure elsewhere in the app). A closed cycle
    instead reads its CycleRevenueSnapshot, frozen the moment it closed, so a
    trainer/course rate change made afterward can't rewrite the profit of a
    cycle that's already been invoiced and paid out — backfilled lazily here if
    it closed before that snapshot existed.
    """
    if cycle.status == 'open':
        b2b_classes = 0
        b2b_revenue = Decimal('0.00')
        b2b_trainer_cost = Decimal('0.00')
        # Every client, not just active ones — same reasoning as ClientViewSet.summary()
        # and snapshot_cycle_revenue()'s own Client.objects.all() below: an archived
        # client's classes taught this cycle are still real revenue/cost, and this
        # figure would otherwise silently jump the moment the cycle closes (snapshot
        # never filtered by status) purely because of an unrelated archive action.
        for client in Client.objects.all():
            totals = client_current_cycle_totals(client, cycle=cycle)
            b2b_classes += totals['total_classes']
            b2b_revenue += totals['total_revenue']
            b2b_trainer_cost += totals['trainer_cost']

        b2c = b2c_current_cycle_totals(cycle)
        b2c_classes = b2c['total_classes']
        b2c_revenue = b2c['total_revenue']
        b2c_trainer_cost = b2c['trainer_cost']
    else:
        snapshot = getattr(cycle, 'revenue_snapshot', None) or snapshot_cycle_revenue(cycle)
        b2b_classes = snapshot.b2b_classes
        b2b_revenue = snapshot.b2b_revenue
        b2b_trainer_cost = snapshot.b2b_trainer_cost
        b2c_classes = snapshot.b2c_classes
        b2c_revenue = snapshot.b2c_revenue
        b2c_trainer_cost = snapshot.b2c_trainer_cost

    b2b_profit = b2b_revenue - b2b_trainer_cost
    b2c_profit = b2c_revenue - b2c_trainer_cost

    result = {
        'cycle_id': cycle.id,
        'cycle_start': cycle.cycle_start,
        'cycle_end': cycle.cycle_end,
        'status': cycle.status,
        'b2b_classes': b2b_classes,
        'b2b_revenue': b2b_revenue,
        'b2b_trainer_cost': b2b_trainer_cost,
        'b2b_profit': b2b_profit,
        'b2c_classes': b2c_classes,
        'b2c_revenue': b2c_revenue,
        'b2c_trainer_cost': b2c_trainer_cost,
        'b2c_profit': b2c_profit,
        'total_classes': b2b_classes + b2c_classes,
        'total_revenue': b2b_revenue + b2c_revenue,
        'total_trainer_cost': b2b_trainer_cost + b2c_trainer_cost,
        'total_profit': b2b_profit + b2c_profit,
    }

    if cycle.status == 'open':
        result.update(_cycle_pace_projection(cycle, result))

    return result


def _cycle_pace_projection(cycle, actual):
    """Pace-based forecast of this still-open cycle's likely final totals:
    (value_so_far / days_elapsed) * days_in_cycle, applied to revenue and
    trainer cost. Assumes the rest of the cycle keeps the same daily pace as
    the part already taught, so it over/undershoots whenever that pace isn't
    steady (a slow start, a trainer on leave, etc.) — a rough estimate, not a
    prediction. Never stored, unlike CycleRevenueSnapshot — recomputed live
    every time, same as `actual` itself.
    """
    today = date.today()
    days_in_cycle = (cycle.cycle_end - cycle.cycle_start).days + 1
    days_elapsed = (min(today, cycle.cycle_end) - cycle.cycle_start).days + 1
    days_elapsed = max(1, min(days_elapsed, days_in_cycle))

    def project(value):
        return (value / days_elapsed * days_in_cycle).quantize(Decimal('0.01'))

    estimated_revenue = project(actual['total_revenue'])
    estimated_trainer_cost = project(actual['total_trainer_cost'])

    return {
        'days_elapsed': days_elapsed,
        'days_in_cycle': days_in_cycle,
        'estimated_total_revenue': estimated_revenue,
        'estimated_total_trainer_cost': estimated_trainer_cost,
        'estimated_total_profit': estimated_revenue - estimated_trainer_cost,
    }


def compute_admin_alerts():
    """Things needing admin attention right now: overdue B2B invoices and B2C
    installments that have reached their due milestone but are still unpaid.
    Computed live rather than stored — same as every other "current state"
    figure in this app. Shared by AdminAlertsView (the dashboard's live view)
    and the send_admin_digest management command (an emailed summary, for
    admins who don't have the dashboard open) so the two can't drift apart.
    """
    overdue_invoices = []
    for inv in ClientInvoice.objects.select_related('client', 'cycle').filter(
        status='pending', cycle__status='closed'
    ):
        if inv.is_overdue:
            overdue_invoices.append({
                'id': inv.id,
                'client_id': inv.client_id,
                'client_name': inv.client.company_name,
                'cycle_start': inv.cycle.cycle_start,
                'cycle_end': inv.cycle.cycle_end,
                'amount': inv.total_amount,
                'days_overdue': inv.days_overdue,
            })
    overdue_invoices.sort(key=lambda row: -row['days_overdue'])

    due_installments = []
    installments = PaymentInstallment.objects.select_related(
        'plan__enrollment__student', 'plan__enrollment__course'
    ).filter(paid_status='pending')
    for inst in installments:
        enrollment = inst.plan.enrollment
        is_due = inst.due_at_classes is None or enrollment.classes_completed >= inst.due_at_classes - 1
        if is_due:
            due_installments.append({
                'id': inst.id,
                'student_id': enrollment.student_id,
                'student_name': enrollment.student.name,
                'course_name': enrollment.course.name,
                'sequence': inst.sequence,
                'amount': inst.amount,
                'due_at_classes': inst.due_at_classes,
                'classes_completed': enrollment.classes_completed,
            })

    pending_payouts = []
    for payout in Payout.objects.select_related('trainer', 'cycle').filter(paid_status='pending'):
        pending_payouts.append({
            'id': payout.id,
            'trainer_id': payout.trainer_id,
            'trainer_name': payout.trainer.name,
            'cycle_start': payout.cycle.cycle_start,
            'cycle_end': payout.cycle.cycle_end,
            'amount': payout.total_amount,
        })
    pending_payouts.sort(key=lambda row: row['cycle_start'])

    return {
        'overdue_invoices': overdue_invoices,
        'due_installments': due_installments,
        'pending_payouts': pending_payouts,
    }


def payouts_with_carried_forward(queryset):
    """Annotate a Payout queryset with `carried_forward_amount_annotated` — the sum of
    PayoutAdjustment amounts already assigned to each row's own (trainer, cycle) pair —
    as a single correlated subquery instead of one query per row. See
    PayoutSerializer.get_carried_forward_amount(), which prefers this annotation when
    present and falls back to a live per-object query otherwise.
    """
    adjustments = (
        PayoutAdjustment.objects.filter(trainer=OuterRef('trainer'), applied_cycle=OuterRef('cycle'))
        .values('trainer', 'applied_cycle').annotate(total=Sum('amount')).values('total')
    )
    return queryset.annotate(carried_forward_amount_annotated=Coalesce(Subquery(adjustments), Decimal('0.00')))


def client_invoices_with_carried_forward(queryset):
    """Same as payouts_with_carried_forward(), for ClientInvoice/ClientInvoiceAdjustment —
    see ClientInvoiceSerializer.get_carried_forward_amount()."""
    adjustments = (
        ClientInvoiceAdjustment.objects.filter(client=OuterRef('client'), applied_cycle=OuterRef('cycle'))
        .values('client', 'applied_cycle').annotate(total=Sum('amount')).values('total')
    )
    return queryset.annotate(carried_forward_amount_annotated=Coalesce(Subquery(adjustments), Decimal('0.00')))
