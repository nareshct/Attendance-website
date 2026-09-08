import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from rest_framework.test import APIRequestFactory, APITestCase, force_authenticate

from billing.models import BillingCycle, ClientInvoiceAdjustment, PayoutAdjustment
from billing.services import get_or_create_cycle
from clients.models import Client
from courses.models import Course
from enrollments.models import Enrollment, SubstituteAssignment
from enrollments.services import pause_enrollment, resume_enrollment
from students.models import Student
from trainers.models import Trainer

from .models import Attendance, AttendanceRequest
from .views import AttendanceRequestViewSet, AttendanceViewSet


def _make_user(username, is_staff=False):
    return get_user_model().objects.create_user(username=username, password='x', is_staff=is_staff)


def _make_trainer(username, rate):
    user = _make_user(username)
    return Trainer.objects.create(user=user, name=username, phone_number='0000000000', place='Here', default_rate_per_class=rate)


class LateApprovalPricingTests(APITestCase):
    """A late-approved class (from an already-closed cycle) must bill at the
    rate that was in effect on the class's own date, not whatever the rate
    happens to be on the day admin approves it — see
    billing.services.historical_rate() and AttendanceRequestViewSet.approve().
    """

    def setUp(self):
        self.admin = _make_user('admin', is_staff=True)
        self.trainer = _make_trainer('trainer', Decimal('100'))
        self.client_obj = Client.objects.create(company_name='Client Co', contact_phone='123', rate_per_class=Decimal('200'))
        self.course = Course.objects.create(name='Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.closed_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        self.factory = APIRequestFactory()

    def test_approval_uses_the_historical_rate_not_todays(self):
        # The rate changes AFTER the cycle in question already closed.
        self.trainer.default_rate_per_class = Decimal('150')
        self.trainer.save()
        self.client_obj.rate_per_class = Decimal('500')
        self.client_obj.save()

        req = AttendanceRequest.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), topic_covered='late class',
            requested_by=self.trainer, status='pending',
        )
        request = self.factory.post(f'/api/attendance-requests/{req.id}/approve/')
        force_authenticate(request, user=self.admin)
        response = AttendanceRequestViewSet.as_view({'post': 'approve'})(request, pk=req.id)
        self.assertEqual(response.status_code, 200)

        attendance = Attendance.objects.get(enrollment=self.enrollment, date=datetime.date(2026, 1, 5))
        payout_adj = PayoutAdjustment.objects.get(attendance=attendance)
        invoice_adj = ClientInvoiceAdjustment.objects.get(attendance=attendance)

        current_cycle, _ = get_or_create_cycle()

        self.assertEqual(payout_adj.amount, Decimal('100.00'), 'must use the trainer rate from Jan, not the later 150')
        self.assertEqual(invoice_adj.amount, Decimal('200.00'), 'must use the client rate from Jan, not the later 500')
        self.assertEqual(payout_adj.applied_cycle, current_cycle, "money lands on today's current open cycle")
        self.assertEqual(payout_adj.source_cycle, self.closed_cycle, 'but is attributed back to its real cycle')


class ApprovalTargetCycleClosedRaceTests(APITestCase):
    """Regression test for a race between AttendanceRequestViewSet.approve() and a
    concurrent BillingCycleViewSet.close() on the same 'current' cycle a carried-
    forward adjustment would be attributed to. Simulated here by pre-closing today's
    cycle before calling approve() — same end state as if close() had won a race
    against approve() for that row's lock. The whole approval must roll back (no
    Attendance, no adjustment, request stays pending) rather than silently creating
    an adjustment on a cycle whose Payout/ClientInvoice totals are already frozen."""

    def setUp(self):
        self.admin = _make_user('admin_approval_race', is_staff=True)
        self.trainer = _make_trainer('trainer_approval_race', Decimal('100'))
        self.course = Course.objects.create(name='Race Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Race Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.closed_cycle = BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        self.factory = APIRequestFactory()

    def test_approval_rolls_back_if_the_target_cycle_was_just_closed(self):
        # Simulates close() having already won the race: today's cycle exists and is
        # already closed by the time approve() tries to attribute the adjustment to it.
        current_cycle, _ = get_or_create_cycle()
        current_cycle.status = 'closed'
        current_cycle.save(update_fields=['status'])

        req = AttendanceRequest.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), topic_covered='late class',
            requested_by=self.trainer, status='pending',
        )
        request = self.factory.post(f'/api/attendance-requests/{req.id}/approve/')
        force_authenticate(request, user=self.admin)
        response = AttendanceRequestViewSet.as_view({'post': 'approve'})(request, pk=req.id)

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Attendance.objects.filter(enrollment=self.enrollment, date=datetime.date(2026, 1, 5)).exists())
        self.assertFalse(PayoutAdjustment.objects.filter(source_cycle=self.closed_cycle).exists())
        req.refresh_from_db()
        self.assertEqual(req.status, 'pending')
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.classes_completed, 0)


class WithdrawnEnrollmentBlocksAttendanceTests(APITestCase):
    def test_cannot_mark_attendance_for_a_withdrawn_enrollment(self):
        trainer = _make_trainer('trainer2', Decimal('100'))
        course = Course.objects.create(name='Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Kid', grade='5', source_type='B2C')
        enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=trainer, status='withdrawn',
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )

        from .serializers import AttendanceSerializer

        class FakeRequest:
            user = trainer.user

        serializer = AttendanceSerializer(
            data={'enrollment': enrollment.id, 'date': '2026-01-05', 'topic_covered': 'x', 'status': 'present'},
            context={'request': FakeRequest()},
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('enrollment', serializer.errors)


class DuplicateAndOverCompletionGuardTests(APITestCase):
    """A completed enrollment can't take further classes past its course
    length — see AttendanceSerializer.validate_enrollment(). Create-time
    same-day duplicate handling now lives in the view (see
    SecondClassSameDayTests below), not the serializer.
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer3', Decimal('100'))
        self.course = Course.objects.create(name='Course', total_classes=24, rate_per_class=Decimal('300'))
        self.student = Student.objects.create(name='Kid', grade='5', source_type='B2C')

        class FakeRequest:
            user = self.trainer.user

        self.FakeRequest = FakeRequest

    def _serializer(self, enrollment, date, **overrides):
        from .serializers import AttendanceSerializer

        data = {'enrollment': enrollment.id, 'date': date, 'topic_covered': 'x', 'status': 'present', **overrides}
        return AttendanceSerializer(data=data, context={'request': self.FakeRequest()})

    def test_different_date_for_same_enrollment_is_allowed(self):
        enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        Attendance.objects.create(enrollment=enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer)

        serializer = self._serializer(enrollment, '2026-01-06')
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_cannot_mark_attendance_for_a_completed_enrollment(self):
        enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer, status='completed',
            classes_completed=24, classes_total=24,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )

        serializer = self._serializer(enrollment, '2026-02-01')
        self.assertFalse(serializer.is_valid())
        self.assertIn('enrollment', serializer.errors)


class DateRangeFilterTests(APITestCase):
    """?start=/?end= (both inclusive) let a caller ask for just the window it
    needs instead of a trainer's entire history — see AttendanceViewSet.
    get_queryset(). Added so MarkAttendancePage/MyEarningsPage/TrainerDashboard
    could stop fetching everything unbounded, which broke outright once a
    trainer's lifetime total passed the API's page size.
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer_date_range', Decimal('100'))
        course = Course.objects.create(name='Range Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Range Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        for day in (1, 10, 20):
            Attendance.objects.create(
                enrollment=self.enrollment, date=datetime.date(2026, 1, day), status='present', marked_by=self.trainer,
            )
        self.factory = APIRequestFactory()

    def _list(self, query=''):
        request = self.factory.get(f'/api/attendance/{query}')
        force_authenticate(request, user=self.trainer.user)
        response = AttendanceViewSet.as_view({'get': 'list'})(request)
        return [row['date'] for row in response.data['results']]

    def test_no_params_returns_everything(self):
        self.assertEqual(len(self._list()), 3)

    def test_start_excludes_earlier_dates(self):
        dates = self._list('?start=2026-01-10')
        self.assertEqual(sorted(dates), ['2026-01-10', '2026-01-20'])

    def test_end_excludes_later_dates(self):
        dates = self._list('?end=2026-01-10')
        self.assertEqual(sorted(dates), ['2026-01-01', '2026-01-10'])

    def test_start_and_end_together_bound_both_sides(self):
        dates = self._list('?start=2026-01-05&end=2026-01-15')
        self.assertEqual(dates, ['2026-01-10'])


class CrossTrainerEditBlockedTests(APITestCase):
    """A trainer can only edit/delete a class they personally marked_by —
    get_queryset()'s ?enrollment= branch deliberately broadens *read* access
    to a whole enrollment's history (including sessions from before a
    transfer), but that must never extend to write access. See
    AttendanceViewSet.perform_update/perform_destroy.
    """

    def setUp(self):
        self.trainer_a = _make_trainer('trainer_cross_a', Decimal('100'))
        self.trainer_b = _make_trainer('trainer_cross_b', Decimal('100'))
        course = Course.objects.create(name='Cross Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Cross Kid', grade='5', source_type='B2C')
        # Enrollment now belongs to trainer_b (simulating a transfer already happened),
        # but this specific class was marked_by trainer_a beforehand.
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer_b,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.attendance = Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer_a,
        )
        self.factory = APIRequestFactory()

    def test_new_trainer_cannot_edit_a_class_marked_by_the_previous_trainer(self):
        request = self.factory.patch(
            f'/api/attendance/{self.attendance.id}/?enrollment={self.enrollment.id}',
            {'topic_covered': 'hijacked'}, format='json',
        )
        force_authenticate(request, user=self.trainer_b.user)
        response = AttendanceViewSet.as_view({'patch': 'partial_update'})(request, pk=self.attendance.id)

        self.assertEqual(response.status_code, 403)
        self.attendance.refresh_from_db()
        self.assertNotEqual(self.attendance.topic_covered, 'hijacked')

    def test_new_trainer_cannot_delete_a_class_marked_by_the_previous_trainer(self):
        request = self.factory.delete(f'/api/attendance/{self.attendance.id}/?enrollment={self.enrollment.id}')
        force_authenticate(request, user=self.trainer_b.user)
        response = AttendanceViewSet.as_view({'delete': 'destroy'})(request, pk=self.attendance.id)

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Attendance.objects.filter(id=self.attendance.id).exists())

    def test_the_original_trainer_can_still_edit_their_own_class(self):
        # No ?enrollment= here — that branch of get_queryset() scopes to the
        # enrollment's *current* trainer (trainer_b, post-transfer), so trainer_a
        # reaches their own record the normal way instead: the marked_by fallback
        # branch, exactly how MarkAttendancePage.jsx's real edit/delete calls work.
        request = self.factory.patch(
            f'/api/attendance/{self.attendance.id}/',
            {'topic_covered': 'updated by original trainer'}, format='json',
        )
        force_authenticate(request, user=self.trainer_a.user)
        response = AttendanceViewSet.as_view({'patch': 'partial_update'})(request, pk=self.attendance.id)

        self.assertEqual(response.status_code, 200, response.data)
        self.attendance.refresh_from_db()
        self.assertEqual(self.attendance.topic_covered, 'updated by original trainer')


class DuplicatePendingAttendanceRequestTests(APITestCase):
    """Two pending AttendanceRequests for the same (enrollment, date) must never
    both reach approve() — a late_entry request expects zero existing Attendance
    rows for that pair, so the second approval would otherwise slip past the max-
    count guard. See AttendanceViewSet.create()'s dedupe check and
    AttendanceRequestViewSet.approve()'s guard.
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer_dup_pending', Decimal('100'))
        course = Course.objects.create(name='Dup Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Dup Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        self.factory = APIRequestFactory()

    def _submit(self):
        request = self.factory.post('/api/attendance/', {
            'enrollment': self.enrollment.id, 'date': '2026-01-05', 'topic_covered': 'late', 'status': 'present',
        }, format='json')
        force_authenticate(request, user=self.trainer.user)
        return AttendanceViewSet.as_view({'post': 'create'})(request)

    def test_resubmitting_the_same_closed_cycle_date_reuses_the_pending_request(self):
        first = self._submit()
        self.assertEqual(first.status_code, 202)
        second = self._submit()
        self.assertEqual(second.status_code, 202)
        self.assertEqual(first.data['request']['id'], second.data['request']['id'])


class StaffTrainerClosedCycleCreateTests(APITestCase):
    """Regression test: a trainer account that also happens to be is_staff must not
    be able to bypass the closed-cycle protection when creating attendance directly
    — see AttendanceViewSet.create()'s comment ('applies to admins too, not just
    trainers'), matching perform_update/perform_destroy's existing behavior for the
    same check. Only IsTrainer gates create() at all, so user.trainer is always safe
    to read here regardless of is_staff."""

    def setUp(self):
        user = get_user_model().objects.create_user(username='staff_trainer_closed_cycle', password='x', is_staff=True)
        self.trainer = Trainer.objects.create(
            user=user, name='Staff Trainer', phone_number='1', place='X', default_rate_per_class=Decimal('100'),
        )
        course = Course.objects.create(name='Staff Trainer Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Staff Trainer Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        BillingCycle.objects.create(
            cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed',
        )
        self.factory = APIRequestFactory()

    def test_staff_trainer_still_routes_through_approval_for_a_closed_cycle_date(self):
        request = self.factory.post('/api/attendance/', {
            'enrollment': self.enrollment.id, 'date': '2026-01-05', 'topic_covered': 'late', 'status': 'present',
        }, format='json')
        force_authenticate(request, user=self.trainer.user)
        response = AttendanceViewSet.as_view({'post': 'create'})(request)

        self.assertEqual(response.status_code, 202, response.data)
        self.assertTrue(response.data['pending_approval'])
        self.assertFalse(Attendance.objects.filter(enrollment=self.enrollment, date=datetime.date(2026, 1, 5)).exists())
        self.assertEqual(
            AttendanceRequest.objects.filter(enrollment=self.enrollment, date=datetime.date(2026, 1, 5)).count(), 1,
        )

    def test_approving_when_a_class_already_exists_returns_400_not_a_crash(self):
        req = AttendanceRequest.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), topic_covered='dup',
            requested_by=self.trainer, status='pending',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )

        admin = _make_user('admin_dup_pending', is_staff=True)
        request = self.factory.post(f'/api/attendance-requests/{req.id}/approve/')
        force_authenticate(request, user=admin)
        response = AttendanceRequestViewSet.as_view({'post': 'approve'})(request, pk=req.id)

        self.assertEqual(response.status_code, 400)
        req.refresh_from_db()
        self.assertEqual(req.status, 'pending')


class SecondClassSameDayTests(APITestCase):
    """A trainer can genuinely teach a student twice in one day. The first class
    marks directly as normal; a second attempt for the same (enrollment, date)
    is blocked with 409 unless the trainer explicitly confirms it, at which
    point it becomes an admin-approval request instead of a flat rejection. A
    third attempt is never allowed, approved or not. See AttendanceViewSet.
    create()/AttendanceRequestViewSet.approve().
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer_dup_day', Decimal('100'))
        self.admin = _make_user('admin_dup_day', is_staff=True)
        course = Course.objects.create(name='Dup Day Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Dup Day Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        self.factory = APIRequestFactory()

    def _mark(self, confirm_duplicate=False):
        data = {
            'enrollment': self.enrollment.id, 'date': '2026-01-05', 'topic_covered': 'x', 'status': 'present',
            'confirm_duplicate': confirm_duplicate,
        }
        request = self.factory.post('/api/attendance/', data, format='json')
        force_authenticate(request, user=self.trainer.user)
        return AttendanceViewSet.as_view({'post': 'create'})(request)

    def test_second_attempt_without_confirm_returns_409(self):
        first = self._mark()
        self.assertEqual(first.status_code, 201)

        second = self._mark()
        self.assertEqual(second.status_code, 409)
        self.assertTrue(second.data['duplicate_confirm_required'])
        self.assertEqual(Attendance.objects.filter(enrollment=self.enrollment, date=datetime.date(2026, 1, 5)).count(), 1)

    def test_second_attempt_with_confirm_creates_a_pending_request(self):
        self._mark()
        response = self._mark(confirm_duplicate=True)

        self.assertEqual(response.status_code, 202)
        req = AttendanceRequest.objects.get(enrollment=self.enrollment, date=datetime.date(2026, 1, 5))
        self.assertEqual(req.request_type, 'duplicate_day')
        self.assertEqual(req.status, 'pending')

    def test_admin_approving_creates_the_second_class_and_pays_it(self):
        self._mark()
        self._mark(confirm_duplicate=True)
        req = AttendanceRequest.objects.get(enrollment=self.enrollment, date=datetime.date(2026, 1, 5))

        self.enrollment.refresh_from_db()
        classes_before = self.enrollment.classes_completed

        request = self.factory.post(f'/api/attendance-requests/{req.id}/approve/')
        force_authenticate(request, user=self.admin)
        response = AttendanceRequestViewSet.as_view({'post': 'approve'})(request, pk=req.id)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Attendance.objects.filter(enrollment=self.enrollment, date=datetime.date(2026, 1, 5)).count(), 2)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.classes_completed, classes_before + 1)

    def test_third_attempt_is_hard_blocked_even_with_confirm(self):
        self._mark()
        self._mark(confirm_duplicate=True)
        req = AttendanceRequest.objects.get(enrollment=self.enrollment, date=datetime.date(2026, 1, 5))
        request = self.factory.post(f'/api/attendance-requests/{req.id}/approve/')
        force_authenticate(request, user=self.admin)
        AttendanceRequestViewSet.as_view({'post': 'approve'})(request, pk=req.id)

        third = self._mark(confirm_duplicate=True)
        self.assertEqual(third.status_code, 400)
        self.assertEqual(Attendance.objects.filter(enrollment=self.enrollment, date=datetime.date(2026, 1, 5)).count(), 2)


class SubstituteTrainerHistoryAccessTests(APITestCase):
    """get_queryset()'s ?enrollment= branch previously only matched
    enrollment__trainer=user.trainer, ignoring an active SubstituteAssignment — a
    trainer currently covering someone else's enrollment (and shown it in their own My
    Students list) got a silently empty history instead of what they're actually
    covering."""

    def setUp(self):
        self.owner = _make_trainer('sub_hist_owner', Decimal('100'))
        self.substitute = _make_trainer('sub_hist_sub', Decimal('100'))
        self.stranger = _make_trainer('sub_hist_stranger', Decimal('100'))
        course = Course.objects.create(name='Sub History Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Covered Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.owner,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.owner,
        )
        SubstituteAssignment.objects.create(
            enrollment=self.enrollment, substitute_trainer=self.substitute,
            start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 12, 31),
        )
        self.factory = APIRequestFactory()

    def _list_for(self, user):
        request = self.factory.get(f'/api/attendance/?enrollment={self.enrollment.id}')
        force_authenticate(request, user=user)
        return AttendanceViewSet.as_view({'get': 'list'})(request)

    def test_active_substitute_can_see_full_history(self):
        response = self._list_for(self.substitute.user)
        self.assertEqual(response.status_code, 200)
        results = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(results), 1)

    def test_unrelated_trainer_still_gets_nothing(self):
        response = self._list_for(self.stranger.user)
        self.assertEqual(response.status_code, 200)
        results = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(results), 0)

    def test_owning_trainer_still_sees_history(self):
        response = self._list_for(self.owner.user)
        self.assertEqual(response.status_code, 200)
        results = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(results), 1)


class PauseWindowBlocksAttendanceTests(APITestCase):
    """A pause blocks marking attendance from its start date onward (still
    open, or closed by a later resume) — but a date from before the pause
    started can still be backfilled, and a date on/after the resume date is
    markable again. See enrollment_blocked_for_date() /
    AttendanceSerializer.validate().
    """

    def setUp(self):
        self.trainer = _make_trainer('trainer_pause_attendance', Decimal('100'))
        course = Course.objects.create(name='Course', total_classes=24, rate_per_class=Decimal('300'))
        student = Student.objects.create(name='Kid', grade='5', source_type='B2C')
        self.enrollment = Enrollment.objects.create(
            student=student, course=course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        admin = _make_user('admin_pause_attendance', is_staff=True)
        self.admin = admin

        class FakeRequest:
            user = self.trainer.user

        self.FakeRequest = FakeRequest

    def _serializer(self, date):
        from .serializers import AttendanceSerializer

        data = {'enrollment': self.enrollment.id, 'date': date, 'topic_covered': 'x', 'status': 'present'}
        return AttendanceSerializer(data=data, context={'request': self.FakeRequest()})

    def test_backfilling_a_date_before_the_pause_is_allowed(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        serializer = self._serializer('2026-09-04')
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_date_on_or_after_the_pause_start_is_blocked_while_still_paused(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        serializer = self._serializer('2026-09-05')
        self.assertFalse(serializer.is_valid())
        self.assertIn('non_field_errors', serializer.errors)

    def test_date_before_resume_stays_blocked_even_after_resuming(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        serializer = self._serializer('2026-09-10')
        self.assertFalse(serializer.is_valid())

    def test_date_on_or_after_resume_is_allowed(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        serializer = self._serializer('2026-09-20')
        self.assertTrue(serializer.is_valid(), serializer.errors)
