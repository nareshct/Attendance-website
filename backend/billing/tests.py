import datetime
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from rest_framework.test import APIRequestFactory, APITestCase, force_authenticate

from attendance.models import Attendance
from audit.models import AuditLog
from clients.models import Client
from clients.services import client_totals
from courses.models import Course
from enrollments.models import Enrollment
from enrollments.services import create_payment_plan
from students.models import Student
from trainers.models import Trainer

from .invoice_pdf import render_invoice_pdf
from .models import BillingCycle, ClientInvoice, ClientInvoiceAdjustment, CycleRevenueSnapshot, Payout
from .services import (
    b2c_totals_for_range,
    calculate_payouts_for_cycle,
    compute_admin_alerts,
    cycle_bounds_for_date,
    cycle_revenue_totals,
    get_or_create_cycle,
    historical_rate,
    snapshot_cycle_revenue,
)
from .views import (
    AdminAlertsView,
    BillingCycleViewSet,
    ClientInvoiceViewSet,
    CycleRevenueHistoryView,
    CycleRevenueView,
    MyClientBillingHistoryView,
    MyClientCurrentCycleView,
    MyClientInvoiceViewSet,
    MyCurrentCycleView,
    MyEarningsView,
    PayoutViewSet,
)


def _make_trainer(username, rate):
    user = get_user_model().objects.create_user(username=username, password='x')
    return Trainer.objects.create(user=user, name=username, phone_number='0000000000', place='Here', default_rate_per_class=rate)


class ClientTotalsAsOfTests(TestCase):
    """Regression coverage for the bug where snapshot_cycle_revenue() priced a
    closed cycle using today's live rate instead of the rate that was in
    effect when that cycle actually happened — see clients.services.client_totals
    and billing.services.snapshot_cycle_revenue.
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer_a', Decimal('100'))
        self.client_obj = Client.objects.create(company_name='Acme School', contact_phone='123', rate_per_class=Decimal('200'))
        self.course = Course.objects.create(name='Python', total_classes=24, rate_per_class=Decimal('300'))
        from students.models import Student
        self.student = Student.objects.create(name='Kid A', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present',
            topic_covered='intro', marked_by=self.trainer,
        )

    def test_each_class_priced_at_the_rate_in_effect_on_its_own_date(self):
        """Without as_of (the all-time/multi-cycle case), each class must price at
        whatever rate was actually in effect on THAT class's own date — not today's
        live rate. This was itself a bug (client_all_time_totals() priced every
        historical class at today's rate); fixed by grouping client_totals()'s
        as_of=None path by date too and doing a per-date historical_rate() lookup.
        """
        totals = client_totals(self.client_obj, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31))
        self.assertEqual(totals['total_revenue'], Decimal('200.00'))

        # Bump the client's rate today — the Jan 5th class must stay priced at the
        # 200 that was actually in effect back then, not the new live 500.
        self.client_obj.rate_per_class = Decimal('500')
        self.client_obj.save()
        totals = client_totals(self.client_obj, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31))
        self.assertEqual(totals['total_revenue'], Decimal('200.00'), "a past class must keep its own historical rate")

        # A class taught today, though, should correctly pick up the new live rate —
        # proving this isn't just "always use the oldest rate" overcorrection.
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date.today(), status='present',
            topic_covered='new class after the rate bump', marked_by=self.trainer,
        )
        totals = client_totals(self.client_obj, datetime.date(2026, 1, 1), datetime.date.today())
        self.assertEqual(totals['total_revenue'], Decimal('700.00'), "old class stays at 200, new class prices at the new 500")

    def test_as_of_pins_the_rate_that_was_in_effect_back_then(self):
        # Rate changes today; a lookup as_of a date BEFORE the change must still
        # resolve to the original rate, not the new one.
        self.client_obj.rate_per_class = Decimal('500')
        self.client_obj.save()

        totals = client_totals(
            self.client_obj, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31), as_of=datetime.date(2026, 1, 15),
        )
        self.assertEqual(totals['total_revenue'], Decimal('200.00'), 'as_of should ignore the later rate change')

        totals_today = client_totals(
            self.client_obj, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31), as_of=datetime.date.today(),
        )
        self.assertEqual(totals_today['total_revenue'], Decimal('500.00'), 'as_of today should see the new rate')


class ClosedCycleSnapshotTests(TestCase):
    """Regression test for the exact bug found in this session: closing (or
    lazily backfilling) an OLD cycle must price it using that cycle's own
    date range and the rate in effect at the time — not today's date range or
    today's rate.
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer_b', Decimal('100'))
        self.client_obj = Client.objects.create(company_name='Old Client', contact_phone='123', rate_per_class=Decimal('200'))
        self.course = Course.objects.create(name='Scratch', total_classes=24, rate_per_class=Decimal('300'))
        from students.models import Student
        self.student = Student.objects.create(name='Kid B', grade='4', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2025, 1, 1), class_time='11:00', class_days='TUE',
        )
        # A class taught back in an old, already-closed cycle.
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2025, 1, 7), status='present',
            topic_covered='intro', marked_by=self.trainer,
        )
        self.old_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2025, 1, 1), cycle_end=datetime.date(2025, 1, 15), status='closed',
        )

    def test_backfill_prices_at_the_cycle_own_date_range_and_rate(self):
        # Snapshot once, at the "correct" rate (200/class).
        snapshot = snapshot_cycle_revenue(self.old_cycle)
        self.assertEqual(snapshot.b2b_revenue, Decimal('200.00'))

        # Now bump the client's rate, as if months have passed since this cycle closed.
        self.client_obj.rate_per_class = Decimal('900')
        self.client_obj.save()

        # Simulate "never snapshotted until now" by deleting it, then backfilling —
        # this is exactly what CycleRevenueView's lazy backfill does.
        CycleRevenueSnapshot.objects.filter(cycle=self.old_cycle).delete()
        result = cycle_revenue_totals(self.old_cycle)

        self.assertEqual(
            result['b2b_revenue'], Decimal('200.00'),
            'A closed cycle must stay priced at its own historical rate, not a later rate change.',
        )
        self.assertEqual(result['b2b_classes'], 1)

    def test_open_cycle_still_uses_live_rate(self):
        # The open-cycle path must NOT be pinned to a past rate — only closed/frozen cycles are.
        today = datetime.date.today()
        start, end = cycle_bounds_for_date(today)
        open_cycle = BillingCycle.objects.create(cycle_start=start, cycle_end=end, status='open')
        Attendance.objects.create(
            enrollment=self.enrollment, date=today, status='present', topic_covered='x', marked_by=self.trainer,
        )
        self.client_obj.rate_per_class = Decimal('700')
        self.client_obj.save()

        result = cycle_revenue_totals(open_cycle)
        self.assertEqual(result['b2b_revenue'], Decimal('700.00'), 'the open cycle should reflect the live current rate')

    def test_open_cycle_still_counts_an_archived_clients_revenue(self):
        # Same "money vanishes for archived clients" bug already fixed once in
        # ClientViewSet.summary() — cycle_revenue_totals()'s open-cycle path must
        # match its own closed-cycle path (Client.objects.all(), no status filter).
        today = datetime.date.today()
        start, end = cycle_bounds_for_date(today)
        open_cycle = BillingCycle.objects.create(cycle_start=start, cycle_end=end, status='open')
        Attendance.objects.create(
            enrollment=self.enrollment, date=today, status='present', topic_covered='x', marked_by=self.trainer,
        )
        self.client_obj.status = 'archived'
        self.client_obj.save()

        result = cycle_revenue_totals(open_cycle)
        self.assertEqual(result['b2b_classes'], 1)
        self.assertEqual(result['b2b_revenue'], Decimal('200.00'))


class B2CTotalsTests(TestCase):
    def test_b2c_revenue_uses_course_flat_rate(self):
        trainer = _make_trainer('trainer_c', Decimal('100'))
        course = Course.objects.create(name='Robotics', total_classes=24, rate_per_class=Decimal('1000'))
        from students.models import Student
        student = Student.objects.create(name='Kid C', grade='6', source_type='B2C')
        enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=trainer,
            start_date=datetime.date(2026, 1, 1), class_time='12:00', class_days='WED',
        )
        Attendance.objects.create(
            enrollment=enrollment, date=datetime.date(2026, 1, 7), status='present',
            topic_covered='intro', marked_by=trainer,
        )

        totals = b2c_totals_for_range(datetime.date(2026, 1, 1), datetime.date(2026, 1, 31))
        self.assertEqual(totals['total_classes'], 1)
        self.assertEqual(totals['total_revenue'], Decimal('1000.00'))
        self.assertEqual(totals['trainer_cost'], Decimal('100.00'))
        self.assertEqual(totals['our_earning'], Decimal('900.00'))


class HistoricalRateTests(TestCase):
    def test_no_history_returns_none(self):
        client_obj = Client.objects.create(company_name='Fresh Client', contact_phone='123', rate_per_class=Decimal('200'))
        # rate_per_class was set at creation via .create(), which bypasses the
        # save()-diff logging path (no prior value to diff against) — so there's
        # no RateHistory row yet, and historical_rate() must say so honestly.
        self.assertIsNone(historical_rate(client_obj, None, datetime.date(2020, 1, 1)))

    def test_rate_change_is_logged_and_queryable(self):
        client_obj = Client.objects.create(company_name='Tracked Client', contact_phone='123', rate_per_class=Decimal('200'))
        before_change = datetime.date.today() - datetime.timedelta(days=1)

        client_obj.rate_per_class = Decimal('500')
        client_obj.save()

        self.assertEqual(historical_rate(client_obj, None, before_change), Decimal('200.00'))
        self.assertEqual(historical_rate(client_obj, None, datetime.date.today()), Decimal('500.00'))


class AdminAlertsTests(TestCase):
    """compute_admin_alerts() powers both AdminAlertsView and the
    send_admin_digest management command — regression coverage for what
    counts as overdue (invoices) / due (installments)."""

    def test_overdue_invoice_is_reported_recent_one_is_not(self):
        client_obj = Client.objects.create(company_name='Alert Client', contact_phone='123', rate_per_class=Decimal('200'))
        old_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date.today() - datetime.timedelta(days=30),
            cycle_end=datetime.date.today() - datetime.timedelta(days=16),
            status='closed',
        )
        recent_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date.today() - datetime.timedelta(days=2),
            cycle_end=datetime.date.today(),
            status='closed',
        )
        overdue_invoice = ClientInvoice.objects.create(
            client=client_obj, cycle=old_cycle, total_classes=1, total_amount=Decimal('200'), status='pending',
        )
        # Within the 3-day grace period — not overdue yet.
        ClientInvoice.objects.create(
            client=client_obj, cycle=recent_cycle, total_classes=1, total_amount=Decimal('200'), status='pending',
        )

        alerts = compute_admin_alerts()
        reported_ids = [row['id'] for row in alerts['overdue_invoices']]
        self.assertEqual(reported_ids, [overdue_invoice.id])

    def test_installment_reported_once_its_milestone_is_reached(self):
        trainer = _make_trainer('alert_trainer', Decimal('100'))
        course = Course.objects.create(name='Alert Course', total_classes=24, rate_per_class=Decimal('1000'))
        from students.models import Student
        student = Student.objects.create(name='Alert Kid', grade='5', source_type='B2C')
        enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        plan = create_payment_plan(enrollment, 'three_installments', Decimal('9000'))
        first = plan.installments.get(sequence=1)
        first.paid_status = 'paid'
        first.save()
        second = plan.installments.get(sequence=2)  # due_at_classes=6

        due_ids = [row['id'] for row in compute_admin_alerts()['due_installments']]
        self.assertNotIn(second.id, due_ids, 'not due yet at 0 classes completed')

        enrollment.classes_completed = 5
        enrollment.save()
        due_ids = [row['id'] for row in compute_admin_alerts()['due_installments']]
        self.assertIn(second.id, due_ids)


class CycleRevenueHistoryLimitParamTests(APITestCase):
    """A malformed ?limit= must return a clean 400, not a raw 500 — see
    CycleRevenueHistoryView.get()."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_limit_param', password='x', is_staff=True)
        self.factory = APIRequestFactory()

    def test_non_numeric_limit_returns_400(self):
        request = self.factory.get('/api/cycle-revenue-history/?limit=abc')
        force_authenticate(request, user=self.admin)
        response = CycleRevenueHistoryView.as_view()(request)
        self.assertEqual(response.status_code, 400)

    def test_numeric_limit_still_works(self):
        BillingCycle.objects.create(cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed')
        BillingCycle.objects.create(cycle_start=datetime.date(2026, 1, 16), cycle_end=datetime.date(2026, 1, 31), status='closed')
        request = self.factory.get('/api/cycle-revenue-history/?limit=1')
        force_authenticate(request, user=self.admin)
        response = CycleRevenueHistoryView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)


class ClientInvoiceOverdueTests(TestCase):
    """is_overdue/days_overdue use timezone.localdate() rather than the naive
    date.today() — functional behavior is unchanged, this just locks in the basic
    true/false/day-count cases across that swap."""

    def setUp(self):
        self.client_obj = Client.objects.create(company_name='Overdue Co', contact_phone='123', rate_per_class=Decimal('200'))

    def _invoice(self, cycle_end, status='pending'):
        cycle = BillingCycle.objects.create(
            cycle_start=cycle_end - datetime.timedelta(days=14), cycle_end=cycle_end, status='closed',
        )
        return ClientInvoice.objects.create(
            client=self.client_obj, cycle=cycle, total_classes=5, total_amount=Decimal('1000.00'), status=status,
        )

    def test_pending_invoice_past_the_grace_period_is_overdue(self):
        far_past = datetime.date.today() - datetime.timedelta(days=30)
        invoice = self._invoice(far_past)
        self.assertTrue(invoice.is_overdue)
        self.assertEqual(invoice.days_overdue, 30 - ClientInvoice.OVERDUE_GRACE_DAYS)

    def test_pending_invoice_within_the_grace_period_is_not_overdue(self):
        recent = datetime.date.today()
        invoice = self._invoice(recent)
        self.assertFalse(invoice.is_overdue)
        self.assertEqual(invoice.days_overdue, 0)

    def test_received_invoice_is_never_overdue_regardless_of_age(self):
        far_past = datetime.date.today() - datetime.timedelta(days=60)
        invoice = self._invoice(far_past, status='received')
        self.assertFalse(invoice.is_overdue)
        self.assertEqual(invoice.days_overdue, 0)


class AdminOnlyEndpointPermissionTests(APITestCase):
    """CycleRevenueView, CycleRevenueHistoryView, AdminAlertsView, and
    BillingCycleViewSet.generate_current/current_payouts are all IsAdmin-only —
    previously unverified by any test, unlike the equally-sensitive mark_paid/cancel/
    mark_received actions elsewhere in this file. A trainer has no business seeing
    cross-trainer/cross-client revenue and payout figures."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_only_perm', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_admin_only_perm', Decimal('100'))
        self.factory = APIRequestFactory()

    def test_trainer_cannot_view_cycle_revenue(self):
        request = self.factory.get('/api/cycle-revenue/')
        force_authenticate(request, user=self.trainer.user)
        response = CycleRevenueView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_view_cycle_revenue(self):
        request = self.factory.get('/api/cycle-revenue/')
        force_authenticate(request, user=self.admin)
        response = CycleRevenueView.as_view()(request)
        self.assertEqual(response.status_code, 200)

    def test_trainer_cannot_view_cycle_revenue_history(self):
        request = self.factory.get('/api/cycle-revenue/history/')
        force_authenticate(request, user=self.trainer.user)
        response = CycleRevenueHistoryView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_trainer_cannot_view_admin_alerts(self):
        request = self.factory.get('/api/alerts/')
        force_authenticate(request, user=self.trainer.user)
        response = AdminAlertsView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_view_admin_alerts(self):
        request = self.factory.get('/api/alerts/')
        force_authenticate(request, user=self.admin)
        response = AdminAlertsView.as_view()(request)
        self.assertEqual(response.status_code, 200)

    def test_trainer_cannot_generate_current_cycle(self):
        request = self.factory.post('/api/billing-cycles/generate_current/')
        force_authenticate(request, user=self.trainer.user)
        response = BillingCycleViewSet.as_view({'post': 'generate_current'})(request)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_generate_current_cycle(self):
        request = self.factory.post('/api/billing-cycles/generate_current/')
        force_authenticate(request, user=self.admin)
        response = BillingCycleViewSet.as_view({'post': 'generate_current'})(request)
        self.assertIn(response.status_code, (200, 201))

    def test_trainer_cannot_view_current_payouts(self):
        cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 3, 1), cycle_end=datetime.date(2026, 3, 15), status='open',
        )
        request = self.factory.get(f'/api/billing-cycles/{cycle.id}/current_payouts/')
        force_authenticate(request, user=self.trainer.user)
        response = BillingCycleViewSet.as_view({'get': 'current_payouts'})(request, pk=cycle.id)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_view_current_payouts(self):
        cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 3, 1), cycle_end=datetime.date(2026, 3, 15), status='open',
        )
        request = self.factory.get(f'/api/billing-cycles/{cycle.id}/current_payouts/')
        force_authenticate(request, user=self.admin)
        response = BillingCycleViewSet.as_view({'get': 'current_payouts'})(request, pk=cycle.id)
        self.assertEqual(response.status_code, 200)


class TrainerFacingBillingEndpointTests(APITestCase):
    """MyEarningsView/MyCurrentCycleView are IsTrainer-only and must scope strictly to
    the requesting trainer — previously untested end-to-end (only exercised indirectly
    through other apps' tests)."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_trainer_facing', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_facing_own', Decimal('100'))
        self.other_trainer = _make_trainer('trainer_facing_other', Decimal('100'))
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 4, 1), cycle_end=datetime.date(2026, 4, 15), status='closed',
        )
        self.own_payout = Payout.objects.create(
            trainer=self.trainer, cycle=self.cycle, total_classes=5, total_amount=Decimal('500.00'), paid_status='pending',
        )
        Payout.objects.create(
            trainer=self.other_trainer, cycle=self.cycle, total_classes=3, total_amount=Decimal('300.00'), paid_status='pending',
        )
        self.factory = APIRequestFactory()

    def test_admin_cannot_use_the_trainer_facing_earnings_view(self):
        request = self.factory.get('/api/my-earnings/')
        force_authenticate(request, user=self.admin)
        response = MyEarningsView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_trainer_only_sees_their_own_payouts(self):
        request = self.factory.get('/api/my-earnings/')
        force_authenticate(request, user=self.trainer.user)
        response = MyEarningsView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        payout_ids = [p['id'] for p in response.data['results']]
        self.assertIn(self.own_payout.id, payout_ids)
        self.assertEqual(len(payout_ids), 1)

    def test_admin_cannot_use_the_trainer_facing_current_cycle_view(self):
        request = self.factory.get('/api/my-earnings/current/')
        force_authenticate(request, user=self.admin)
        response = MyCurrentCycleView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_trainer_can_view_their_own_current_cycle(self):
        request = self.factory.get('/api/my-earnings/current/')
        force_authenticate(request, user=self.trainer.user)
        response = MyCurrentCycleView.as_view()(request)
        self.assertEqual(response.status_code, 200)


class MyCurrentCycleViewOpenCyclesTests(APITestCase):
    """Regression test mirroring TrainerViewSet.current_cycle's stale-open-cycle fix
    (see trainers.tests.TrainerCurrentCycleShowsEveryOpenCycleTests) — a trainer's own
    MyEarningsPage.jsx must also surface a forgotten, never-closed older cycle rather
    than only ever showing today's, while every existing flat field on this response
    (consumed by TrainerDashboard.jsx) keeps working unchanged."""

    def setUp(self):
        self.trainer = _make_trainer('open_cycles_trainer', Decimal('100'))
        course = Course.objects.create(name='Open Cycles Course', total_classes=24)
        student = Student.objects.create(name='Open Cycles Kid', grade='5', source_type='B2C')
        enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 8, 16), class_time='10:00', class_days='MON',
        )
        self.stale_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 8, 16), cycle_end=datetime.date(2026, 8, 31), status='open',
        )
        Attendance.objects.create(enrollment=enrollment, date=datetime.date(2026, 8, 20), status='present', marked_by=self.trainer)
        self.factory = APIRequestFactory()

    def _get(self):
        request = self.factory.get('/api/my-earnings/current/')
        force_authenticate(request, user=self.trainer.user)
        return MyCurrentCycleView.as_view()(request)

    def test_flat_fields_still_describe_todays_cycle(self):
        todays_cycle, _ = get_or_create_cycle()
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['cycle_start'], todays_cycle.cycle_start)
        self.assertEqual(response.data['cycle_end'], todays_cycle.cycle_end)

    def test_open_cycles_includes_the_stale_cycle_with_todays_first(self):
        todays_cycle, _ = get_or_create_cycle()
        response = self._get()
        self.assertEqual(response.status_code, 200)
        cycle_ranges = [(oc['cycle_start'], oc['cycle_end']) for oc in response.data['open_cycles']]
        self.assertIn((self.stale_cycle.cycle_start, self.stale_cycle.cycle_end), cycle_ranges)
        self.assertEqual(response.data['open_cycles'][0]['cycle_start'], todays_cycle.cycle_start)
        self.assertEqual(response.data['open_cycles'][-1]['cycle_start'], self.stale_cycle.cycle_start)
        stale_row = next(oc for oc in response.data['open_cycles'] if oc['cycle_start'] == self.stale_cycle.cycle_start)
        self.assertEqual(stale_row['total_classes'], 1)
        self.assertEqual(stale_row['total_amount'], Decimal('100.00'))


class ClientInvoicePdfPermissionTests(APITestCase):
    """A trainer has no business seeing a B2B client's invoice — untested until now."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_invoice_pdf_perm', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_invoice_pdf_perm', Decimal('100'))
        client_obj = Client.objects.create(company_name='PDF Perm Co', contact_phone='123', rate_per_class=Decimal('200'))
        cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 5, 1), cycle_end=datetime.date(2026, 5, 15), status='closed',
        )
        self.invoice = ClientInvoice.objects.create(
            client=client_obj, cycle=cycle, total_classes=5, total_amount=Decimal('1000.00'), status='pending',
        )
        self.factory = APIRequestFactory()

    def test_trainer_cannot_download_an_invoice_pdf(self):
        request = self.factory.get(f'/api/client-invoices/{self.invoice.id}/pdf/')
        force_authenticate(request, user=self.trainer.user)
        response = ClientInvoiceViewSet.as_view({'get': 'pdf'})(request, pk=self.invoice.id)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_download_an_invoice_pdf(self):
        request = self.factory.get(f'/api/client-invoices/{self.invoice.id}/pdf/')
        force_authenticate(request, user=self.admin)
        response = ClientInvoiceViewSet.as_view({'get': 'pdf'})(request, pk=self.invoice.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')


class BillingCycleCloseTests(APITestCase):
    """Closing a cycle generates its Payout/ClientInvoice/CycleRevenueSnapshot rows and
    freezes it — see BillingCycleViewSet.close(). The status check + mutation run inside
    a transaction with select_for_update() on the cycle row, so two concurrent closes
    can't both pass the 'already closed' check before either writes 'closed' — this
    confirms that lock didn't break the ordinary happy-path / already-closed behavior."""

    def setUp(self):
        from students.models import Student

        self.admin = get_user_model().objects.create_user(username='admin_close_cycle', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_close_cycle', Decimal('100'))
        self.client_obj = Client.objects.create(
            company_name='Close Cycle Co', contact_phone='123', rate_per_class=Decimal('200'),
        )
        self.course = Course.objects.create(name='Close Cycle Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Close Cycle Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='open',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )
        self.factory = APIRequestFactory()

    def _close(self):
        request = self.factory.post(f'/api/billing-cycles/{self.cycle.id}/close/')
        force_authenticate(request, user=self.admin)
        return BillingCycleViewSet.as_view({'post': 'close'})(request, pk=self.cycle.id)

    def test_close_generates_payout_invoice_and_snapshot_and_freezes_the_cycle(self):
        response = self._close()
        self.assertEqual(response.status_code, 200, response.data)

        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'closed')

        payout = Payout.objects.get(trainer=self.trainer, cycle=self.cycle)
        self.assertEqual(payout.total_amount, Decimal('100.00'))
        invoice = ClientInvoice.objects.get(client=self.client_obj, cycle=self.cycle)
        self.assertEqual(invoice.total_amount, Decimal('200.00'))
        self.assertTrue(CycleRevenueSnapshot.objects.filter(cycle=self.cycle).exists())

    def test_closing_an_already_closed_cycle_returns_400_and_does_not_reprocess(self):
        first = self._close()
        self.assertEqual(first.status_code, 200, first.data)
        payout_count_after_first_close = Payout.objects.filter(cycle=self.cycle).count()

        second = self._close()
        self.assertEqual(second.status_code, 400)
        self.assertIn('already', second.data['detail'])

        # No duplicate Payout rows were created by the second, rejected attempt.
        self.assertEqual(Payout.objects.filter(cycle=self.cycle).count(), payout_count_after_first_close)

    def test_non_admin_cannot_close_a_cycle(self):
        trainer = _make_trainer('trainer_close_cycle_denied', Decimal('50'))
        request = self.factory.post(f'/api/billing-cycles/{self.cycle.id}/close/')
        force_authenticate(request, user=trainer.user)
        response = BillingCycleViewSet.as_view({'post': 'close'})(request, pk=self.cycle.id)
        self.assertEqual(response.status_code, 403)

        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'open')


class BillingCycleReopenTests(APITestCase):
    """Undoing a mistaken close() — see BillingCycleViewSet.reopen(). Only
    allowed while nothing it generated has been acted on yet; once anything's
    paid/cancelled/received, reopening is refused rather than silently losing
    that record.
    """

    def setUp(self):
        from students.models import Student

        self.admin = get_user_model().objects.create_user(username='admin_reopen_cycle', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_reopen_cycle', Decimal('100'))
        self.client_obj = Client.objects.create(
            company_name='Reopen Cycle Co', contact_phone='123', rate_per_class=Decimal('200'),
        )
        self.course = Course.objects.create(name='Reopen Cycle Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Reopen Cycle Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='open',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )
        self.factory = APIRequestFactory()
        self._close()

    def _close(self):
        request = self.factory.post(f'/api/billing-cycles/{self.cycle.id}/close/')
        force_authenticate(request, user=self.admin)
        return BillingCycleViewSet.as_view({'post': 'close'})(request, pk=self.cycle.id)

    def _reopen(self, user=None):
        request = self.factory.post(f'/api/billing-cycles/{self.cycle.id}/reopen/')
        force_authenticate(request, user=user or self.admin)
        return BillingCycleViewSet.as_view({'post': 'reopen'})(request, pk=self.cycle.id)

    def test_reopen_deletes_generated_rows_and_reopens_the_cycle(self):
        response = self._reopen()
        self.assertEqual(response.status_code, 200, response.data)

        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'open')
        self.assertFalse(Payout.objects.filter(cycle=self.cycle).exists())
        self.assertFalse(ClientInvoice.objects.filter(cycle=self.cycle).exists())
        self.assertFalse(CycleRevenueSnapshot.objects.filter(cycle=self.cycle).exists())

    def test_cannot_reopen_an_already_open_cycle(self):
        self._reopen()  # now open
        response = self._reopen()
        self.assertEqual(response.status_code, 400)

    def test_reopen_is_blocked_once_a_payout_is_marked_paid(self):
        payout = Payout.objects.get(trainer=self.trainer, cycle=self.cycle)
        request = self.factory.post(f'/api/payouts/{payout.id}/mark_paid/')
        force_authenticate(request, user=self.admin)
        PayoutViewSet.as_view({'post': 'mark_paid'})(request, pk=payout.id)

        response = self._reopen()

        self.assertEqual(response.status_code, 400)
        self.assertIn('already paid', response.data['detail'])
        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'closed')
        self.assertTrue(Payout.objects.filter(cycle=self.cycle).exists())

    def test_reopen_is_blocked_once_an_invoice_is_marked_received(self):
        invoice = ClientInvoice.objects.get(client=self.client_obj, cycle=self.cycle)
        request = self.factory.post(f'/api/client-invoices/{invoice.id}/mark_received/')
        force_authenticate(request, user=self.admin)
        ClientInvoiceViewSet.as_view({'post': 'mark_received'})(request, pk=invoice.id)

        response = self._reopen()

        self.assertEqual(response.status_code, 400)
        self.assertIn('already', response.data['detail'])
        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'closed')
        self.assertTrue(ClientInvoice.objects.filter(cycle=self.cycle).exists())

    def test_non_admin_cannot_reopen(self):
        trainer = _make_trainer('trainer_reopen_denied', Decimal('50'))
        response = self._reopen(user=trainer.user)
        self.assertEqual(response.status_code, 403)
        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'closed')


class BillingCalculationFailureLoggingTests(TestCase):
    """See billing/services.py — calculate_payouts_for_cycle/
    calculate_client_invoices_for_cycle/snapshot_cycle_revenue each log the
    exception via logger.exception() before re-raising, so a mid-calculation
    failure reaches the LOGGING destination (mail_admins) instead of vanishing
    into an unwatched console. Wrapped inside the shared service functions
    rather than in BillingCycleViewSet.close()/close_billing_cycle.py
    separately, so every caller (the close action, the CLI command, and
    cycle_revenue_totals()'s lazy snapshot backfill) is covered by one log
    line instead of the same failure being logged twice."""

    def setUp(self):
        from students.models import Student

        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='open',
        )
        self.trainer = _make_trainer('trainer_calc_failure', Decimal('100'))
        self.course = Course.objects.create(name='Calc Failure Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Calc Failure Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )

    def test_calculate_payouts_for_cycle_logs_before_reraising(self):
        with mock.patch('billing.services.trainer_totals_for_range', side_effect=RuntimeError('boom')):
            with self.assertLogs('billing.services', level='ERROR') as logs:
                with self.assertRaises(RuntimeError):
                    calculate_payouts_for_cycle(self.cycle)

        self.assertTrue(any('calculate_payouts_for_cycle failed' in message for message in logs.output))

    def test_snapshot_cycle_revenue_logs_before_reraising(self):
        with mock.patch('billing.services.b2c_current_cycle_totals', side_effect=RuntimeError('boom')):
            with self.assertLogs('billing.services', level='ERROR') as logs:
                with self.assertRaises(RuntimeError):
                    snapshot_cycle_revenue(self.cycle)

        self.assertTrue(any('snapshot_cycle_revenue failed' in message for message in logs.output))


class InvoicePdfEscapesUserTextTests(TestCase):
    """A client's name/phone/email containing markup-like characters must not break PDF
    generation — see invoice_pdf.py's use of xml.sax.saxutils.escape() before passing
    user text into ReportLab's Paragraph()."""

    def test_invoice_pdf_survives_a_malicious_client_name(self):
        client_obj = Client.objects.create(
            company_name='<script>alert(1)</script> & <unclosed',
            contact_phone='<b>unclosed',
            contact_email='parent@example.com',
            rate_per_class=Decimal('200'),
        )
        cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        invoice = ClientInvoice.objects.create(
            client=client_obj, cycle=cycle, total_classes=5, total_amount=Decimal('1000.00'), status='pending',
        )

        pdf_bytes = render_invoice_pdf(invoice)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))


class CloseBillingCycleCommandTests(TestCase):
    """The close_billing_cycle management command wraps the same close logic as
    BillingCycleViewSet.close() for ops/cron use — see billing/management/commands/
    close_billing_cycle.py."""

    def setUp(self):
        from students.models import Student

        self.trainer = _make_trainer('trainer_close_cmd', Decimal('100'))
        self.client_obj = Client.objects.create(
            company_name='Close Cmd Co', contact_phone='123', rate_per_class=Decimal('200'),
        )
        self.course = Course.objects.create(name='Close Cmd Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Close Cmd Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='open',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )

    def test_closes_the_specified_cycle_and_generates_payouts(self):
        out = StringIO()
        call_command('close_billing_cycle', self.cycle.id, stdout=out)

        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'closed')
        self.assertTrue(Payout.objects.filter(trainer=self.trainer, cycle=self.cycle).exists())
        self.assertTrue(ClientInvoice.objects.filter(client=self.client_obj, cycle=self.cycle).exists())
        # Regression coverage: the CLI command used to skip snapshot_cycle_revenue()
        # entirely, unlike BillingCycleViewSet.close() — a cycle closed via this
        # command must get the same frozen CycleRevenueSnapshot as one closed via the API.
        self.assertTrue(CycleRevenueSnapshot.objects.filter(cycle=self.cycle).exists())
        self.assertIn('Closed cycle', out.getvalue())

    def test_failure_partway_through_rolls_back_everything(self):
        # Payout calculation succeeds first, then client invoice calculation blows up —
        # the whole close must roll back as one unit (see the command's
        # transaction.atomic() block), not leave a committed Payout with the cycle
        # still 'open' and no ClientInvoice/CycleRevenueSnapshot.
        with mock.patch(
            'billing.management.commands.close_billing_cycle.calculate_client_invoices_for_cycle',
            side_effect=RuntimeError('simulated failure mid-close'),
        ):
            with self.assertRaises(RuntimeError):
                call_command('close_billing_cycle', self.cycle.id)

        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'open')
        self.assertFalse(Payout.objects.filter(cycle=self.cycle).exists())
        self.assertFalse(ClientInvoice.objects.filter(cycle=self.cycle).exists())
        self.assertFalse(CycleRevenueSnapshot.objects.filter(cycle=self.cycle).exists())

    def test_defaults_to_the_oldest_open_cycle_when_no_id_given(self):
        out = StringIO()
        call_command('close_billing_cycle', stdout=out)

        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.status, 'closed')

    def test_raises_command_error_for_an_already_closed_cycle(self):
        self.cycle.status = 'closed'
        self.cycle.save(update_fields=['status'])
        with self.assertRaises(CommandError):
            call_command('close_billing_cycle', self.cycle.id)

    def test_raises_command_error_when_no_open_cycles_and_no_id_given(self):
        self.cycle.delete()
        with self.assertRaises(CommandError):
            call_command('close_billing_cycle')

    def test_raises_command_error_for_unknown_cycle_id(self):
        with self.assertRaises(CommandError):
            call_command('close_billing_cycle', 999999)


class ClientInvoiceMarkReceivedTests(APITestCase):
    """See ClientInvoiceViewSet.mark_received() — flips a B2B client's invoice
    to 'received' once they've actually paid it."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_mark_received', password='x', is_staff=True)
        self.client_obj = Client.objects.create(
            company_name='Mark Received Co', contact_phone='123', rate_per_class=Decimal('200'),
        )
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        self.invoice = ClientInvoice.objects.create(
            client=self.client_obj, cycle=self.cycle, total_classes=5, total_amount=Decimal('1000.00'), status='pending',
        )
        self.factory = APIRequestFactory()

    def _mark_received(self, user):
        request = self.factory.post(f'/api/client-invoices/{self.invoice.id}/mark_received/')
        force_authenticate(request, user=user)
        return ClientInvoiceViewSet.as_view({'post': 'mark_received'})(request, pk=self.invoice.id)

    def test_mark_received_flips_status_and_logs_it(self):
        response = self._mark_received(self.admin)
        self.assertEqual(response.status_code, 200, response.data)

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'received')

        log = AuditLog.objects.filter(action='invoice_mark_received').latest('created_at')
        self.assertIn('Mark Received Co', log.object_repr)
        self.assertIn('1000', log.detail)

    def test_non_admin_cannot_mark_received(self):
        trainer_user = get_user_model().objects.create_user(username='trainer_mark_received_denied', password='x')
        Trainer.objects.create(
            user=trainer_user, name='Denied Trainer', phone_number='0000000000', place='Here', default_rate_per_class=Decimal('100'),
        )
        response = self._mark_received(trainer_user)
        self.assertEqual(response.status_code, 403)

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'pending')

    def test_marking_an_already_received_invoice_is_rejected_and_does_not_reprocess(self):
        first = self._mark_received(self.admin)
        self.assertEqual(first.status_code, 200, first.data)
        log_count_after_first = AuditLog.objects.filter(action='invoice_mark_received').count()

        second = self._mark_received(self.admin)
        self.assertEqual(second.status_code, 400)
        self.assertIn('already', second.data['detail'])

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, 'received')
        # The rejected second call didn't write another audit log entry.
        self.assertEqual(AuditLog.objects.filter(action='invoice_mark_received').count(), log_count_after_first)


class PayoutMarkPaidTests(APITestCase):
    """See PayoutViewSet.mark_paid() — flips a trainer's payout to 'paid' once
    they've actually been paid."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_mark_paid', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_mark_paid', Decimal('100'))
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        self.payout = Payout.objects.create(
            trainer=self.trainer, cycle=self.cycle, total_classes=5, total_amount=Decimal('500.00'), paid_status='pending',
        )
        self.factory = APIRequestFactory()

    def _mark_paid(self, user):
        request = self.factory.post(f'/api/payouts/{self.payout.id}/mark_paid/')
        force_authenticate(request, user=user)
        return PayoutViewSet.as_view({'post': 'mark_paid'})(request, pk=self.payout.id)

    def test_mark_paid_flips_status_and_logs_it(self):
        response = self._mark_paid(self.admin)
        self.assertEqual(response.status_code, 200, response.data)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'paid')

        log = AuditLog.objects.filter(action='payout_mark_paid').latest('created_at')
        self.assertIn('trainer_mark_paid', log.object_repr)
        self.assertIn('500', log.detail)

    def test_non_admin_cannot_mark_paid(self):
        other_trainer = _make_trainer('trainer_mark_paid_denied', Decimal('100'))
        response = self._mark_paid(other_trainer.user)
        self.assertEqual(response.status_code, 403)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'pending')

    def test_marking_an_already_paid_payout_is_rejected_and_does_not_reprocess(self):
        first = self._mark_paid(self.admin)
        self.assertEqual(first.status_code, 200, first.data)
        log_count_after_first = AuditLog.objects.filter(action='payout_mark_paid').count()

        second = self._mark_paid(self.admin)
        self.assertEqual(second.status_code, 400)
        self.assertIn('already', second.data['detail'])

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'paid')
        # The rejected second call didn't write another audit log entry.
        self.assertEqual(AuditLog.objects.filter(action='payout_mark_paid').count(), log_count_after_first)


class PayoutCancelTests(APITestCase):
    """See PayoutViewSet.cancel() — the counterpart to mark_paid, e.g. for a
    payout that turns out not to be owed (trainer archived mid-cycle, etc)."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_cancel_payout', password='x', is_staff=True)
        self.trainer = _make_trainer('trainer_cancel_payout', Decimal('100'))
        self.cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 2, 1), cycle_end=datetime.date(2026, 2, 15), status='closed',
        )
        self.payout = Payout.objects.create(
            trainer=self.trainer, cycle=self.cycle, total_classes=5, total_amount=Decimal('500.00'), paid_status='pending',
        )
        self.factory = APIRequestFactory()

    def _cancel(self, user):
        request = self.factory.post(f'/api/payouts/{self.payout.id}/cancel/')
        force_authenticate(request, user=user)
        return PayoutViewSet.as_view({'post': 'cancel'})(request, pk=self.payout.id)

    def _mark_paid(self, user):
        request = self.factory.post(f'/api/payouts/{self.payout.id}/mark_paid/')
        force_authenticate(request, user=user)
        return PayoutViewSet.as_view({'post': 'mark_paid'})(request, pk=self.payout.id)

    def test_cancel_flips_status_and_logs_it(self):
        response = self._cancel(self.admin)
        self.assertEqual(response.status_code, 200, response.data)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'cancelled')

        log = AuditLog.objects.filter(action='payout_cancel').latest('created_at')
        self.assertIn('trainer_cancel_payout', log.object_repr)

    def test_non_admin_cannot_cancel(self):
        other_trainer = _make_trainer('trainer_cancel_payout_denied', Decimal('100'))
        response = self._cancel(other_trainer.user)
        self.assertEqual(response.status_code, 403)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'pending')

    def test_cannot_cancel_an_already_paid_payout(self):
        self._mark_paid(self.admin)
        response = self._cancel(self.admin)
        self.assertEqual(response.status_code, 400)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'paid')

    def test_cannot_mark_paid_a_cancelled_payout(self):
        self._cancel(self.admin)
        response = self._mark_paid(self.admin)
        self.assertEqual(response.status_code, 400)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.paid_status, 'cancelled')


class MyClientInvoiceViewSetTests(APITestCase):
    """Client-facing invoice access — see MyClientInvoiceViewSet. Must scope
    strictly to request.user.client, unlike admin's ClientInvoiceViewSet which
    accepts an arbitrary ?client= filter."""

    def setUp(self):
        self.client_a_user = get_user_model().objects.create_user(username='invoice_client_a', password='x')
        self.client_a = Client.objects.create(
            company_name='Invoice Client A', contact_phone='123', rate_per_class=Decimal('200'), user=self.client_a_user,
        )
        self.client_b_user = get_user_model().objects.create_user(username='invoice_client_b', password='x')
        self.client_b = Client.objects.create(
            company_name='Invoice Client B', contact_phone='123', rate_per_class=Decimal('200'), user=self.client_b_user,
        )
        cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 5, 1), cycle_end=datetime.date(2026, 5, 15), status='closed',
        )
        self.invoice_a = ClientInvoice.objects.create(
            client=self.client_a, cycle=cycle, total_classes=5, total_amount=Decimal('1000.00'), status='pending',
        )
        self.invoice_b = ClientInvoice.objects.create(
            client=self.client_b, cycle=cycle, total_classes=3, total_amount=Decimal('600.00'), status='pending',
        )
        self.factory = APIRequestFactory()

    def test_client_only_sees_their_own_invoices(self):
        request = self.factory.get('/api/my-client-invoices/')
        force_authenticate(request, user=self.client_a_user)
        response = MyClientInvoiceViewSet.as_view({'get': 'list'})(request)
        self.assertEqual(response.status_code, 200)
        ids = [row['id'] for row in response.data['results']]
        self.assertEqual(ids, [self.invoice_a.id])

    def test_client_cannot_retrieve_another_clients_invoice(self):
        request = self.factory.get(f'/api/my-client-invoices/{self.invoice_b.id}/')
        force_authenticate(request, user=self.client_a_user)
        response = MyClientInvoiceViewSet.as_view({'get': 'retrieve'})(request, pk=self.invoice_b.id)
        self.assertEqual(response.status_code, 404)

    def test_client_cannot_download_another_clients_invoice_pdf(self):
        request = self.factory.get(f'/api/my-client-invoices/{self.invoice_b.id}/pdf/')
        force_authenticate(request, user=self.client_a_user)
        response = MyClientInvoiceViewSet.as_view({'get': 'pdf'})(request, pk=self.invoice_b.id)
        self.assertEqual(response.status_code, 404)

    def test_client_can_download_their_own_invoice_pdf(self):
        request = self.factory.get(f'/api/my-client-invoices/{self.invoice_a.id}/pdf/')
        force_authenticate(request, user=self.client_a_user)
        response = MyClientInvoiceViewSet.as_view({'get': 'pdf'})(request, pk=self.invoice_a.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')


class MyClientCurrentCycleViewTests(APITestCase):
    """The critical regression test for this feature: our own profit margin
    (trainer_cost/our_earning) must never reach a client-facing response. See
    MyClientCurrentCycleView's docstring and the KEEP/DROP list in the plan
    that introduced it."""

    def setUp(self):
        self.trainer = _make_trainer('current_cycle_client_trainer', Decimal('100'))
        self.course = Course.objects.create(name='Current Cycle Course', total_classes=24)
        self.client_user = get_user_model().objects.create_user(username='current_cycle_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Current Cycle Co', contact_phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        student = Student.objects.create(
            name='Current Cycle Kid', grade='5', source_type='B2B', client=self.client_obj,
        )
        enrollment = Enrollment.objects.create(
            student=student, course=self.course, trainer=self.trainer, start_date=datetime.date.today(),
            class_time='10:00', class_days='MON',
        )
        Attendance.objects.create(enrollment=enrollment, date=datetime.date.today(), status='present', marked_by=self.trainer)
        self.factory = APIRequestFactory()

    def test_non_client_user_is_forbidden(self):
        other_user = get_user_model().objects.create_user(username='not_a_client_for_billing', password='x')
        request = self.factory.get('/api/my-client-billing/current/')
        force_authenticate(request, user=other_user)
        response = MyClientCurrentCycleView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_response_never_includes_margin_fields(self):
        request = self.factory.get('/api/my-client-billing/current/')
        force_authenticate(request, user=self.client_user)
        response = MyClientCurrentCycleView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('our_earning', response.data)
        self.assertNotIn('trainer_cost', response.data)
        self.assertNotIn('current_earning', response.data)
        self.assertNotIn('total_earning', response.data)
        self.assertIn('billed_to_client', response.data)
        self.assertIn('pending_amount', response.data)
        self.assertIn('current_cycle_billed', response.data)
        self.assertEqual(response.data['current_classes'], 1)
        self.assertEqual(response.data['current_cycle_billed'], Decimal('200.00'))


class MyClientCurrentCycleViewOpenCyclesTests(APITestCase):
    """Regression test mirroring ClientViewSet.earnings' stale-open-cycle fix (see
    clients.tests.ClientEarningsShowsEveryOpenCycleTests) — a client's own
    ClientInvoicesPage.jsx must also surface a forgotten, never-closed older cycle
    rather than only ever showing today's, while every existing flat field on this
    response (consumed by ClientDashboard.jsx) keeps working unchanged, and margin
    fields (our_earning/trainer_cost) still never appear."""

    def setUp(self):
        self.trainer = _make_trainer('open_cycles_client_trainer', Decimal('100'))
        self.client_user = get_user_model().objects.create_user(username='open_cycles_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Open Cycles Co', contact_phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        course = Course.objects.create(name='Open Cycles Client Course', total_classes=24)
        student = Student.objects.create(name='Open Cycles Client Kid', grade='5', source_type='B2B', client=self.client_obj)
        enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 8, 16), class_time='10:00', class_days='MON',
        )
        self.stale_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 8, 16), cycle_end=datetime.date(2026, 8, 31), status='open',
        )
        Attendance.objects.create(enrollment=enrollment, date=datetime.date(2026, 8, 20), status='present', marked_by=self.trainer)
        self.factory = APIRequestFactory()

    def _get(self):
        request = self.factory.get('/api/my-client-billing/current/')
        force_authenticate(request, user=self.client_user)
        return MyClientCurrentCycleView.as_view()(request)

    def test_open_cycles_includes_the_stale_cycle_with_todays_first_and_no_margin_fields(self):
        todays_cycle, _ = get_or_create_cycle()
        response = self._get()
        self.assertEqual(response.status_code, 200)
        cycle_ranges = [(oc['cycle_start'], oc['cycle_end']) for oc in response.data['open_cycles']]
        self.assertIn((self.stale_cycle.cycle_start, self.stale_cycle.cycle_end), cycle_ranges)
        self.assertEqual(response.data['open_cycles'][0]['cycle_start'], todays_cycle.cycle_start)
        self.assertEqual(response.data['open_cycles'][-1]['cycle_start'], self.stale_cycle.cycle_start)
        stale_row = next(oc for oc in response.data['open_cycles'] if oc['cycle_start'] == self.stale_cycle.cycle_start)
        self.assertEqual(stale_row['current_classes'], 1)
        self.assertEqual(stale_row['current_cycle_billed'], Decimal('200.00'))
        for oc in response.data['open_cycles']:
            self.assertNotIn('our_earning', oc)
            self.assertNotIn('trainer_cost', oc)


class MyClientBillingHistoryViewTests(APITestCase):
    """Client-facing billing trend — see MyClientBillingHistoryView. Same margin-leak
    regression concern as MyClientCurrentCycleView, applied per-cycle."""

    def setUp(self):
        self.trainer = _make_trainer('billing_history_client_trainer', Decimal('100'))
        self.course = Course.objects.create(name='Billing History Course', total_classes=24)
        self.client_user = get_user_model().objects.create_user(username='billing_history_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Billing History Co', contact_phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        student = Student.objects.create(name='Billing History Kid', grade='5', source_type='B2B', client=self.client_obj)
        enrollment = Enrollment.objects.create(
            student=student, course=self.course, trainer=self.trainer, start_date=datetime.date.today(),
            class_time='10:00', class_days='MON',
        )
        Attendance.objects.create(enrollment=enrollment, date=datetime.date.today(), status='present', marked_by=self.trainer)
        # Unlike MyClientCurrentCycleView (which calls client_current_cycle_totals(client)
        # with no cycle= arg, implicitly creating today's cycle via get_or_create_cycle()),
        # this view only queries BillingCycle rows that already exist — so the test needs
        # to ensure one does, same as production traffic would have already done by the
        # time anyone visits a billing-history view.
        get_or_create_cycle()
        self.factory = APIRequestFactory()

    def test_non_client_user_is_forbidden(self):
        other_user = get_user_model().objects.create_user(username='not_a_client_for_billing_history', password='x')
        request = self.factory.get('/api/my-client-billing/history/')
        force_authenticate(request, user=other_user)
        response = MyClientBillingHistoryView.as_view()(request)
        self.assertEqual(response.status_code, 403)

    def test_rejects_a_malformed_limit(self):
        request = self.factory.get('/api/my-client-billing/history/?limit=abc')
        force_authenticate(request, user=self.client_user)
        response = MyClientBillingHistoryView.as_view()(request)
        self.assertEqual(response.status_code, 400)

    def test_response_never_includes_margin_fields(self):
        request = self.factory.get('/api/my-client-billing/history/?limit=1')
        force_authenticate(request, user=self.client_user)
        response = MyClientBillingHistoryView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        row = response.data[0]
        self.assertNotIn('our_earning', row)
        self.assertNotIn('trainer_cost', row)
        self.assertIn('total_revenue', row)
        self.assertIn('total_classes', row)
        self.assertEqual(row['total_classes'], 1)
        self.assertEqual(row['total_revenue'], Decimal('200.00'))

    def test_closed_cycle_includes_carried_forward_revenue(self):
        """Regression test: a closed cycle's history row must include any
        ClientInvoiceAdjustment applied to it (a late-approved class carried
        forward from an earlier, already-closed cycle) — same amount the real
        ClientInvoice for that cycle was actually generated with. Previously this
        view called client_totals() directly for closed cycles, which excludes
        carried-forward attendance entirely, under-reporting the cycle."""
        source_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        applied_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 16), cycle_end=datetime.date(2026, 1, 31), status='closed',
        )
        carried_attendance = Attendance.objects.create(
            enrollment=Enrollment.objects.create(
                student=Student.objects.create(name='Carried Kid', grade='5', source_type='B2B', client=self.client_obj),
                course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
                class_time='11:00', class_days='TUE',
            ),
            date=datetime.date(2026, 1, 10), status='present', marked_by=self.trainer,
        )
        ClientInvoiceAdjustment.objects.create(
            client=self.client_obj, attendance=carried_attendance, source_cycle=source_cycle,
            amount=Decimal('500.00'), trainer_cost=Decimal('250.00'), applied_cycle=applied_cycle,
        )

        request = self.factory.get('/api/my-client-billing/history/?limit=20')
        force_authenticate(request, user=self.client_user)
        response = MyClientBillingHistoryView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        row = next(r for r in response.data if r['cycle_start'] == applied_cycle.cycle_start)
        self.assertEqual(row['total_revenue'], Decimal('500.00'))
