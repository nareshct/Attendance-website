import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, APITestCase, force_authenticate

from attendance.models import Attendance
from attendance.views import AttendanceViewSet
from audit.models import AuditLog
from billing.models import BillingCycle
from clients.models import Client
from courses.models import Course
from students.models import Student
from trainers.models import Trainer

from .certificate_pdf import render_certificate_pdf
from .models import Enrollment, EnrollmentPause, SubstituteAssignment
from .report_pdf import render_student_report_pdf
from .serializers import EnrollmentSerializer
from .services import (
    create_payment_plan,
    enrollment_blocked_for_date,
    format_schedule,
    pause_enrollment,
    resume_enrollment,
    trainer_payment_gate,
    upfront_payment_for,
)
from .views import (
    EnrollmentViewSet,
    MyClientEnrollmentCertificateView,
    MyClientEnrollmentReportView,
    MyClientEnrollmentsView,
    MyStudentsView,
    PaymentInstallmentViewSet,
)


def _make_trainer(username='trainer'):
    user = get_user_model().objects.create_user(username=username, password='x')
    return Trainer.objects.create(user=user, name='Trainer', phone_number='0000000000', place='Here', default_rate_per_class=Decimal('100'))


def _make_enrollment(trainer, source_type='B2C', rate_per_class=Decimal('1000')):
    course = Course.objects.create(name='Course', total_classes=24, rate_per_class=rate_per_class)
    student = Student.objects.create(name='Kid', grade='5', source_type=source_type)
    return Enrollment.objects.create(
        student=student, course=course, trainer=trainer,
        start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
    )


class UpfrontPaymentTests(TestCase):
    """The upfront (first) installment is computed from this plan's own
    effective rate (total_amount / classes_total), not the course's flat
    rate_per_class — so a discounted total_amount lowers the upfront amount
    proportionally too. See upfront_payment_for()."""

    def test_two_installments_upfront_is_ten_classes_worth(self):
        # Effective rate 24000/24 = 1000/class -> upfront = 10 x 1000 = 10000.
        self.assertEqual(upfront_payment_for('two_installments', Decimal('24000'), 24), Decimal('10000.00'))

    def test_three_and_four_installments_upfront_is_six_classes_worth(self):
        self.assertEqual(upfront_payment_for('three_installments', Decimal('24000'), 24), Decimal('6000.00'))
        self.assertEqual(upfront_payment_for('four_installments', Decimal('24000'), 24), Decimal('6000.00'))

    def test_discounted_total_lowers_the_upfront_proportionally(self):
        # 20000/24 = 833.3333... effective rate/class; 10 classes' worth rounds to the nearest rupee.
        self.assertEqual(upfront_payment_for('two_installments', Decimal('20000'), 24), Decimal('8333.00'))


class CreatePaymentPlanTests(TestCase):
    """The installments must always sum to exactly total_amount, including
    when the split doesn't divide evenly (rounding is absorbed by the last
    installment)."""

    def setUp(self):
        self.trainer = _make_trainer()
        self.enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))

    def test_two_installments_even_split(self):
        # classes_total=24 -> effective rate 15000/24=625; upfront = 10 x 625 = 6250.
        plan = create_payment_plan(self.enrollment, 'two_installments', Decimal('15000'))
        installments = list(plan.installments.all())
        self.assertEqual(len(installments), 2)
        self.assertEqual(installments[0].due_at_classes, None)
        self.assertEqual(installments[0].amount, Decimal('6250.00'))
        self.assertEqual(installments[1].due_at_classes, 10)
        self.assertEqual(installments[1].amount, Decimal('8750.00'))
        self.assertEqual(sum(i.amount for i in installments), Decimal('15000.00'))

    def test_four_installments_uneven_split_absorbed_by_last(self):
        # classes_total=24 -> effective rate 7001/24; upfront (6 classes) rounds to 1750.
        # Remaining 5251 split across 3 -> 1750.33 + 1750.33 + 1750.34.
        plan = create_payment_plan(self.enrollment, 'four_installments', Decimal('7001'))
        installments = list(plan.installments.all())
        self.assertEqual(len(installments), 4)
        self.assertEqual(installments[0].amount, Decimal('1750.00'))
        self.assertEqual(sum(i.amount for i in installments), Decimal('7001.00'), 'rounding must not lose or gain money')
        self.assertEqual(installments[1].amount, Decimal('1750.33'))
        self.assertEqual(installments[2].amount, Decimal('1750.33'))
        self.assertEqual(installments[3].amount, Decimal('1750.34'))

    def test_four_installments_milestones(self):
        plan = create_payment_plan(self.enrollment, 'four_installments', Decimal('8000'))
        due_dates = [i.due_at_classes for i in plan.installments.all()]
        self.assertEqual(due_dates, [None, 6, 11, 18])


class TrainerPaymentGateTests(TestCase):
    """The three-state visibility gate a trainer sees for a B2C enrollment:
    hidden until the first payment is marked paid, blocked once a later
    milestone is reached with that installment still unpaid, clear otherwise."""

    def setUp(self):
        self.trainer = _make_trainer()
        self.enrollment = _make_enrollment(self.trainer, source_type='B2C', rate_per_class=Decimal('1000'))

    def test_no_payment_plan_is_clear(self):
        self.assertEqual(trainer_payment_gate(self.enrollment), 'clear')

    def test_hidden_until_first_payment_marked_paid(self):
        create_payment_plan(self.enrollment, 'three_installments', Decimal('9000'))
        self.assertEqual(trainer_payment_gate(self.enrollment), 'hidden')

    def test_clear_once_first_payment_paid_and_no_milestone_reached(self):
        plan = create_payment_plan(self.enrollment, 'three_installments', Decimal('9000'))
        first = plan.installments.get(sequence=1)
        first.paid_status = 'paid'
        first.save()
        self.assertEqual(trainer_payment_gate(self.enrollment), 'clear')

    def test_blocked_once_milestone_reached_with_next_installment_unpaid(self):
        plan = create_payment_plan(self.enrollment, 'three_installments', Decimal('9000'))
        first = plan.installments.get(sequence=1)
        first.paid_status = 'paid'
        first.save()

        # Second installment is due before class 6 -> reached once classes_completed >= 5.
        self.enrollment.classes_completed = 5
        self.enrollment.save()
        self.assertEqual(trainer_payment_gate(self.enrollment), 'blocked')

        # One class short of the milestone: not yet blocked.
        self.enrollment.classes_completed = 4
        self.enrollment.save()
        self.assertEqual(trainer_payment_gate(self.enrollment), 'clear')


class PaymentInstallmentIsDueSerializerTests(TestCase):
    """PaymentInstallmentSerializer.is_due must match the same milestone check
    used by the dashboard's "installments due" alert and the trainer payment
    gate, so the admin-facing student profile can show which installment is
    actually due right now (see StudentProfileView.jsx)."""

    def setUp(self):
        self.trainer = _make_trainer()
        self.enrollment = _make_enrollment(self.trainer, source_type='B2C', rate_per_class=Decimal('1000'))

    def test_first_installment_is_always_due(self):
        from .serializers import PaymentInstallmentSerializer

        plan = create_payment_plan(self.enrollment, 'three_installments', Decimal('9000'))
        first = plan.installments.get(sequence=1)
        self.assertTrue(PaymentInstallmentSerializer(first).data['is_due'])

    def test_later_installment_not_due_until_its_milestone(self):
        from .serializers import PaymentInstallmentSerializer

        plan = create_payment_plan(self.enrollment, 'three_installments', Decimal('9000'))
        second = plan.installments.get(sequence=2)  # due_at_classes=6

        self.assertFalse(PaymentInstallmentSerializer(second).data['is_due'])

        self.enrollment.classes_completed = 5
        self.enrollment.save()
        self.assertTrue(PaymentInstallmentSerializer(second).data['is_due'])


class B2CEnrollmentDiscountCapTests(APITestCase):
    """A B2C enrollment's discount_percent (applied to the course's standard
    price, rate_per_class x total_classes) may be at most 15 — see
    EnrollmentSerializer's discount_percent field and total_amount_for_discount()."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_discount', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_discount')
        self.course = Course.objects.create(name='Discount Course', total_classes=24, rate_per_class=Decimal('1000'))
        self.student = Student.objects.create(name='Discount Kid', grade='5', source_type='B2C')
        self.factory = APIRequestFactory()

    def _post(self, discount_percent=None, payment_type='two_installments'):
        body = {
            'student': self.student.id, 'course': self.course.id, 'trainer': self.trainer.id,
            'class_time': '10:00', 'class_days': 'MON',
            'payment_type': payment_type,
        }
        if discount_percent is not None:
            body['discount_percent'] = str(discount_percent)
        request = self.factory.post('/api/enrollments/', body, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'create'})(request)

    def test_exactly_15_percent_off_is_allowed(self):
        response = self._post(discount_percent=Decimal('15'))
        self.assertEqual(response.status_code, 201, response.data)

    def test_more_than_15_percent_off_is_rejected(self):
        response = self._post(discount_percent=Decimal('20'))
        self.assertEqual(response.status_code, 400)

    def test_no_discount_percent_given_defaults_to_no_discount(self):
        response = self._post(discount_percent=None)
        self.assertEqual(response.status_code, 201, response.data)
        from enrollments.models import PaymentPlan
        plan = PaymentPlan.objects.get(enrollment_id=response.data['id'])
        self.assertEqual(plan.total_amount, Decimal('24000.00'))

    def test_discount_is_applied_to_total_amount(self):
        # 24000 standard price, 10% off -> 21600.
        response = self._post(discount_percent=Decimal('10'))
        self.assertEqual(response.status_code, 201, response.data)
        from enrollments.models import PaymentPlan
        plan = PaymentPlan.objects.get(enrollment_id=response.data['id'])
        self.assertEqual(plan.total_amount, Decimal('21600.00'))


class ScheduleConflictOnCreateAndEditTests(APITestCase):
    """Double-booking a trainer at the same day/time must be rejected on enrollment
    create and on a schedule edit — not just on Transfer/Substitute (see
    EnrollmentSerializer.validate() / find_schedule_conflict())."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_conflict', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_conflict')
        self.course = Course.objects.create(name='Conflict Course', total_classes=24, rate_per_class=Decimal('1000'))
        self.factory = APIRequestFactory()

        # An existing ongoing enrollment: Monday 10:00 with this trainer.
        self.existing_student = Student.objects.create(name='Existing Kid', grade='5', source_type='B2C')
        self.existing = Enrollment.objects.create(
            student=self.existing_student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )

    def _create(self, student, class_time, class_days):
        request = self.factory.post('/api/enrollments/', {
            'student': student.id, 'course': self.course.id, 'trainer': self.trainer.id,
            'class_time': class_time, 'class_days': class_days,
            'payment_type': 'two_installments',
        }, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'create'})(request)

    def test_create_at_same_trainer_time_and_day_is_rejected(self):
        other_student = Student.objects.create(name='New Kid', grade='5', source_type='B2C')
        response = self._create(other_student, '10:00', 'MON')
        self.assertEqual(response.status_code, 400)

    def test_create_at_same_time_but_different_day_is_allowed(self):
        other_student = Student.objects.create(name='New Kid 2', grade='5', source_type='B2C')
        response = self._create(other_student, '10:00', 'TUE')
        self.assertEqual(response.status_code, 201, response.data)

    def test_create_with_overlapping_but_different_time_is_rejected(self):
        # Every class runs a full hour (CLASS_DURATION_MINUTES), so 10:00 and
        # 10:30 genuinely overlap even though neither start time matches the other.
        other_student = Student.objects.create(name='New Kid 4', grade='5', source_type='B2C')
        response = self._create(other_student, '10:30', 'MON')
        self.assertEqual(response.status_code, 400)

    def test_create_exactly_one_class_length_later_is_allowed(self):
        # Back-to-back classes (10:00-11:00, then 11:00-12:00) don't overlap —
        # the window is a strict less-than, not less-than-or-equal.
        other_student = Student.objects.create(name='New Kid 5', grade='5', source_type='B2C')
        response = self._create(other_student, '11:00', 'MON')
        self.assertEqual(response.status_code, 201, response.data)

    def test_editing_schedule_into_a_clash_is_rejected(self):
        other_student = Student.objects.create(name='New Kid 3', grade='5', source_type='B2C')
        other = Enrollment.objects.create(
            student=other_student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='11:00', class_days='WED',
        )
        request = self.factory.patch(f'/api/enrollments/{other.id}/', {
            'class_time': '10:00', 'class_days': 'MON',
        }, format='json')
        force_authenticate(request, user=self.admin)
        response = EnrollmentViewSet.as_view({'patch': 'partial_update'})(request, pk=other.id)
        self.assertEqual(response.status_code, 400)

    def test_editing_the_existing_enrollment_itself_is_not_a_self_conflict(self):
        # Re-saving the same enrollment with its own unchanged time/day must not
        # trip the conflict check against itself.
        request = self.factory.patch(f'/api/enrollments/{self.existing.id}/', {
            'class_time': '10:00', 'class_days': 'MON',
        }, format='json')
        force_authenticate(request, user=self.admin)
        response = EnrollmentViewSet.as_view({'patch': 'partial_update'})(request, pk=self.existing.id)
        self.assertEqual(response.status_code, 200, response.data)


class PerDayTimeOverrideConflictTests(APITestCase):
    """Once a day can carry its own time via day_time_overrides, a shared day only
    actually conflicts if THAT day's effective time overlaps — not the schedule's flat
    class_time. See find_schedule_conflict()'s per-day rewrite."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_override_conflict', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_override_conflict')
        self.course = Course.objects.create(name='Override Course', total_classes=24, rate_per_class=Decimal('1000'))
        self.factory = APIRequestFactory()

    def _create(self, student, class_time, class_days, day_time_overrides=None):
        request = self.factory.post('/api/enrollments/', {
            'student': student.id, 'course': self.course.id, 'trainer': self.trainer.id,
            'class_time': class_time, 'class_days': class_days,
            'day_time_overrides': day_time_overrides or {},
            'payment_type': 'two_installments',
        }, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'create'})(request)

    def test_override_creates_a_conflict_a_flat_time_check_would_have_missed(self):
        # Existing: Sunday 2pm only.
        existing_student = Student.objects.create(name='Existing Sun Kid', grade='5', source_type='B2C')
        Enrollment.objects.create(
            student=existing_student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='14:00', class_days='SUN',
        )
        # New: Mon/Wed/Fri at 3pm (no overlap with 2pm) but Sunday overridden to 2pm —
        # comparing only the flat 3pm default against the existing 2pm would miss this.
        other_student = Student.objects.create(name='New Kid', grade='5', source_type='B2C')
        response = self._create(other_student, '15:00', 'MON,WED,FRI,SUN', {'SUN': '14:00'})
        self.assertEqual(response.status_code, 400, response.data)

    def test_override_avoids_a_conflict_a_flat_time_check_would_have_wrongly_flagged(self):
        # Existing: Sunday at 3pm.
        existing_student = Student.objects.create(name='Existing Flat Kid', grade='5', source_type='B2C')
        Enrollment.objects.create(
            student=existing_student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='15:00', class_days='SUN',
        )
        # New: default class_time also 3pm (a flat check would wrongly flag this), but
        # Sunday itself is overridden to 2pm — an hour apart, no real overlap.
        other_student = Student.objects.create(name='New Kid 2', grade='5', source_type='B2C')
        response = self._create(other_student, '15:00', 'SUN', {'SUN': '14:00'})
        self.assertEqual(response.status_code, 201, response.data)

    def test_override_key_not_in_class_days_is_rejected(self):
        student = Student.objects.create(name='Bad Override Kid', grade='5', source_type='B2C')
        response = self._create(student, '15:00', 'MON', {'SUN': '14:00'})
        self.assertEqual(response.status_code, 400, response.data)

    def test_day_time_overrides_round_trips_on_the_response(self):
        student = Student.objects.create(name='Round Trip Kid', grade='5', source_type='B2C')
        response = self._create(student, '15:00', 'MON,SUN', {'SUN': '14:00'})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['day_time_overrides'], {'SUN': '14:00:00'})


class TrainerAvailabilityEnforcementTests(APITestCase):
    """An empty Trainer.availability is unrestricted (same convention as
    qualified_courses/languages); once set, assignment is blocked outside the
    configured windows. See Trainer.is_available_at() / find_availability_conflict()."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_availability', password='x', is_staff=True)
        self.course = Course.objects.create(name='Availability Course', total_classes=24, rate_per_class=Decimal('1000'))
        self.factory = APIRequestFactory()

    def _create(self, trainer, student, class_time, class_days):
        request = self.factory.post('/api/enrollments/', {
            'student': student.id, 'course': self.course.id, 'trainer': trainer.id,
            'class_time': class_time, 'class_days': class_days,
            'payment_type': 'two_installments',
        }, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'create'})(request)

    def test_unrestricted_trainer_accepts_any_day(self):
        trainer = _make_trainer(username='trainer_availability_unrestricted')
        student = Student.objects.create(name='Any Day Kid', grade='5', source_type='B2C')
        response = self._create(trainer, student, '10:00', 'MON')
        self.assertEqual(response.status_code, 201, response.data)

    def test_weekend_only_trainer_rejects_a_weekday(self):
        trainer = _make_trainer(username='trainer_availability_weekend')
        trainer.availability = {'SAT': [['09:00', '18:00']], 'SUN': [['09:00', '18:00']]}
        trainer.save(update_fields=['availability'])
        student = Student.objects.create(name='Weekday Kid', grade='5', source_type='B2C')
        response = self._create(trainer, student, '10:00', 'MON')
        self.assertEqual(response.status_code, 400, response.data)

    def test_weekend_only_trainer_accepts_a_weekend_day_inside_the_window(self):
        trainer = _make_trainer(username='trainer_availability_weekend_ok')
        trainer.availability = {'SAT': [['09:00', '18:00']], 'SUN': [['09:00', '18:00']]}
        trainer.save(update_fields=['availability'])
        student = Student.objects.create(name='Weekend Kid', grade='5', source_type='B2C')
        response = self._create(trainer, student, '10:00', 'SAT')
        self.assertEqual(response.status_code, 201, response.data)

    def test_time_window_rejects_outside_the_configured_hours(self):
        trainer = _make_trainer(username='trainer_availability_window')
        trainer.availability = {'SAT': [['09:00', '13:00']]}
        trainer.save(update_fields=['availability'])
        student = Student.objects.create(name='Evening Kid', grade='5', source_type='B2C')
        response = self._create(trainer, student, '15:00', 'SAT')
        self.assertEqual(response.status_code, 400, response.data)

    def test_time_window_accepts_inside_the_configured_hours(self):
        trainer = _make_trainer(username='trainer_availability_window_ok')
        trainer.availability = {'SAT': [['09:00', '13:00']]}
        trainer.save(update_fields=['availability'])
        student = Student.objects.create(name='Morning Kid', grade='5', source_type='B2C')
        response = self._create(trainer, student, '10:00', 'SAT')
        self.assertEqual(response.status_code, 201, response.data)


class AdminScheduleViewTests(APITestCase):
    """GET /api/admin-schedule/ flattens every ongoing enrollment's class days (using
    day_time_overrides where set) across every trainer into one list, plus upcoming
    scheduled demo classes. Admin-only. See AdminScheduleView."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_schedule', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_schedule')
        self.course = Course.objects.create(name='Schedule Course', total_classes=24, rate_per_class=Decimal('1000'))
        self.factory = APIRequestFactory()

    def _get(self, user):
        request = self.factory.get('/api/admin-schedule/')
        force_authenticate(request, user=user)
        from .views import AdminScheduleView
        return AdminScheduleView.as_view()(request)

    def test_non_admin_is_forbidden(self):
        trainer_user = get_user_model().objects.create_user(username='trainer_schedule_user', password='x')
        Trainer.objects.create(
            user=trainer_user, name='T', phone_number='0', place='Here', default_rate_per_class=Decimal('100'),
        )
        response = self._get(trainer_user)
        self.assertEqual(response.status_code, 403)

    def test_expands_one_row_per_class_day_using_overrides(self):
        student = Student.objects.create(name='Schedule Kid', grade='5', source_type='B2C')
        Enrollment.objects.create(
            student=student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='15:00', class_days='MON,WED,SUN',
            day_time_overrides={'SUN': '14:00:00'},
        )
        response = self._get(self.admin)
        self.assertEqual(response.status_code, 200)
        by_day = {row['day']: row['time'] for row in response.data if not row['is_demo']}
        self.assertEqual(by_day, {'MON': '15:00:00', 'WED': '15:00:00', 'SUN': '14:00:00'})

    def test_excludes_non_ongoing_enrollments(self):
        student = Student.objects.create(name='Withdrawn Kid', grade='5', source_type='B2C')
        Enrollment.objects.create(
            student=student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='15:00', class_days='MON', status='withdrawn',
        )
        response = self._get(self.admin)
        self.assertEqual(response.data, [])


class EnrollmentSearchTests(APITestCase):
    """?search= must match student name OR course name OR trainer name
    server-side (see EnrollmentViewSet.search_fields), so a match is found
    regardless of which page it would otherwise fall on.
    """

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_search_enrollment', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_search')
        self.factory = APIRequestFactory()
        self.enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))
        self.enrollment.student.name = 'Ishani Warrier'
        self.enrollment.student.save(update_fields=['name'])

    def _search(self, term):
        request = self.factory.get(f'/api/enrollments/?search={term}')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'get': 'list'})(request)

    def test_search_by_student_name_finds_the_enrollment(self):
        response = self._search('warrier')
        student_names = [row['student_name'] for row in response.data['results']]
        self.assertIn('Ishani Warrier', student_names)

    def test_search_with_no_match_returns_empty(self):
        response = self._search('nonexistent-name-xyz')
        self.assertEqual(response.data['results'], [])


class EnrollmentClientFilterTests(APITestCase):
    """?client= must return only enrollments whose student belongs to that
    client — powers ClientDetailPage's "Active students" popup. See
    EnrollmentViewSet.get_queryset().
    """

    def test_client_filter_returns_only_that_clients_enrollments(self):
        admin = get_user_model().objects.create_user(username='admin_enrollment_client_filter', password='x', is_staff=True)
        trainer = _make_trainer(username='trainer_enrollment_client_filter')
        client_a = Client.objects.create(company_name='Filter Co A', phone='1', rate_per_class=Decimal('200'))
        client_b = Client.objects.create(company_name='Filter Co B', phone='2', rate_per_class=Decimal('200'))
        course = Course.objects.create(name='Filter Course', total_classes=24)

        student_a = Student.objects.create(name='Kid A', grade='5', source_type='B2B', client=client_a)
        student_b = Student.objects.create(name='Kid B', grade='5', source_type='B2B', client=client_b)
        enrollment_a = Enrollment.objects.create(
            student=student_a, course=course, trainer=trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )
        Enrollment.objects.create(
            student=student_b, course=course, trainer=trainer,
            start_date=datetime.date(2026, 1, 1), class_time='11:00', class_days='TUE',
        )

        factory = APIRequestFactory()
        request = factory.get(f'/api/enrollments/?client={client_a.id}')
        force_authenticate(request, user=admin)
        response = EnrollmentViewSet.as_view({'get': 'list'})(request)

        ids = [row['id'] for row in response.data['results']]
        self.assertEqual(ids, [enrollment_a.id])


class PaymentPlanRecalculationTests(APITestCase):
    """Editing an ongoing B2C enrollment's classes_total must reprice its PaymentPlan
    (see EnrollmentSerializer.update() / services.recalculate_payment_plan()) — already
    paid installments are frozen, and the difference is spread across the still-pending
    ones, rounding remainder on the last."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_recalc', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_recalc')
        self.factory = APIRequestFactory()

    def _patch_classes_total(self, enrollment, classes_total):
        request = self.factory.patch(
            f'/api/enrollments/{enrollment.id}/', {'classes_total': classes_total}, format='json',
        )
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'patch': 'partial_update'})(request, pk=enrollment.id)

    def test_extending_classes_total_spreads_difference_across_unpaid_with_rounding(self):
        # rate 833.33/class chosen so the recalculated difference doesn't split evenly
        # in cents, to exercise the remainder-on-last rounding.
        enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('833.33'))
        plan = create_payment_plan(enrollment, 'three_installments', Decimal('19999.92'))
        first, second, third = plan.installments.order_by('sequence')
        first.paid_status = 'paid'
        first.save(update_fields=['paid_status'])

        response = self._patch_classes_total(enrollment, 29)
        self.assertEqual(response.status_code, 200, response.data)

        plan.refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()
        third.refresh_from_db()

        self.assertEqual(plan.total_amount, Decimal('24166.57'))
        # Paid installment is untouched — same amount, same status.
        self.assertEqual(first.amount, Decimal('5000.00'))
        self.assertEqual(first.paid_status, 'paid')
        # The 4166.65 increase splits across the two unpaid installments, with the
        # 1-paisa rounding remainder landing on the last one.
        self.assertEqual(second.amount, Decimal('9583.29'))
        self.assertEqual(third.amount, Decimal('9583.28'))
        self.assertEqual(first.amount + second.amount + third.amount, plan.total_amount)

    def test_fully_paid_plan_rejects_classes_total_edit(self):
        enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))
        plan = create_payment_plan(enrollment, 'two_installments', Decimal('24000'))
        for installment in plan.installments.all():
            installment.paid_status = 'paid'
            installment.save(update_fields=['paid_status'])

        response = self._patch_classes_total(enrollment, 28)
        self.assertEqual(response.status_code, 400)
        self.assertIn('fully paid', str(response.data))

        # Nothing changed — the whole update rolled back.
        plan.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(plan.total_amount, Decimal('24000.00'))
        self.assertEqual(enrollment.classes_total, 24)

    def test_shrinking_below_pending_total_is_rejected(self):
        enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))
        plan = create_payment_plan(enrollment, 'two_installments', Decimal('24000'))
        first, second = plan.installments.order_by('sequence')
        first.paid_status = 'paid'
        first.save(update_fields=['paid_status'])
        # unpaid = second, worth 14000.00

        # New total at 1 class would be 1000 — reducing from 24000 needs 23000 out of
        # only 14000 of pending installments, which would floor below 0. Must be rejected.
        response = self._patch_classes_total(enrollment, 1)
        self.assertEqual(response.status_code, 400)
        self.assertIn('Handle this manually', str(response.data))

        plan.refresh_from_db()
        second.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(plan.total_amount, Decimal('24000.00'))
        self.assertEqual(second.amount, Decimal('14000.00'))
        self.assertEqual(enrollment.classes_total, 24)

    def test_shrinking_within_pending_total_succeeds(self):
        enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))
        plan = create_payment_plan(enrollment, 'two_installments', Decimal('24000'))
        first, second = plan.installments.order_by('sequence')
        first.paid_status = 'paid'
        first.save(update_fields=['paid_status'])
        # unpaid = second, worth 14000.00

        # New total at 20 classes is 20000 — a 4000 reduction, comfortably absorbed by
        # the single 14000 pending installment.
        response = self._patch_classes_total(enrollment, 20)
        self.assertEqual(response.status_code, 200, response.data)

        plan.refresh_from_db()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(plan.total_amount, Decimal('20000.00'))
        self.assertEqual(first.amount, Decimal('10000.00'))
        self.assertEqual(first.paid_status, 'paid')
        self.assertEqual(second.amount, Decimal('10000.00'))


class RateCorrectionEditTests(APITestCase):
    """trainer_rate_per_class/client_rate_per_class are writable on update (not in
    EnrollmentSerializer.read_only_fields) — locks in the backend behavior the admin
    "rate correction" fields in EnrollmentsPage.jsx's edit-schedule modal depend on."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_rate_correction', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_rate_correction')
        self.factory = APIRequestFactory()

    def _patch(self, enrollment, **body):
        request = self.factory.patch(f'/api/enrollments/{enrollment.id}/', body, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'patch': 'partial_update'})(request, pk=enrollment.id)

    def test_can_correct_a_mistyped_trainer_rate(self):
        enrollment = _make_enrollment(self.trainer)
        response = self._patch(enrollment, trainer_rate_per_class='150.00')
        self.assertEqual(response.status_code, 200, response.data)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.trainer_rate_per_class, Decimal('150.00'))

    def test_can_correct_a_mistyped_client_rate_for_a_b2b_student(self):
        client_obj = Client.objects.create(company_name='Rate Correction Co', phone='123', rate_per_class=Decimal('200'))
        enrollment = _make_enrollment(self.trainer, source_type='B2B')
        enrollment.student.client = client_obj
        enrollment.student.save(update_fields=['client'])

        response = self._patch(enrollment, client_rate_per_class='225.00')
        self.assertEqual(response.status_code, 200, response.data)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.client_rate_per_class, Decimal('225.00'))


class EnrollmentStatusSyncOnClassesTotalChangeTests(APITestCase):
    """Extending a completed enrollment's batch count must reopen it (status back to
    'ongoing') so the trainer can mark the newly added classes — see
    Enrollment.sync_completion_status() and
    services.sync_enrollment_status_after_classes_total_change(). Shrinking it while
    classes_completed still meets the new, lower total must leave status untouched."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_status_sync', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_status_sync')
        self.course = Course.objects.create(name='Status Sync Course', total_classes=24, rate_per_class=Decimal('1000'))
        self.student = Student.objects.create(name='Status Sync Kid', grade='5', source_type='B2C')
        self.factory = APIRequestFactory()

    def _patch_classes_total(self, enrollment, classes_total):
        request = self.factory.patch(
            f'/api/enrollments/{enrollment.id}/', {'classes_total': classes_total}, format='json',
        )
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'patch': 'partial_update'})(request, pk=enrollment.id)

    def test_extending_a_completed_enrollment_reopens_it_and_allows_marking_the_new_class(self):
        enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer, status='completed',
            classes_completed=24, classes_total=24,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )

        response = self._patch_classes_total(enrollment, 28)
        self.assertEqual(response.status_code, 200, response.data)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, 'ongoing')
        self.assertEqual(enrollment.classes_total, 28)

        log = AuditLog.objects.filter(action='enrollment_status_change').latest('created_at')
        self.assertIn('completed → ongoing', log.detail)
        self.assertIn('classes_total 24 → 28', log.detail)

        # The trainer can now mark the 25th class — previously blocked forever by
        # AttendanceSerializer.validate_enrollment() rejecting a 'completed' enrollment.
        attendance_request = self.factory.post('/api/attendance/', {
            'enrollment': enrollment.id, 'date': '2026-02-01', 'topic_covered': 'Class 25', 'status': 'present',
        }, format='json')
        force_authenticate(attendance_request, user=self.trainer.user)
        attendance_response = AttendanceViewSet.as_view({'post': 'create'})(attendance_request)
        self.assertEqual(attendance_response.status_code, 201, attendance_response.data)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.classes_completed, 25)
        self.assertEqual(enrollment.status, 'ongoing')

    def test_lowering_classes_total_while_still_at_or_above_classes_completed_stays_completed(self):
        # Constructed directly (not a normally-reachable state) to exercise the "should
        # stay completed" branch specifically: classes_completed already meets the new,
        # lower classes_total, so the edit must not disturb status.
        enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer, status='completed',
            classes_completed=24, classes_total=28,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )

        response = self._patch_classes_total(enrollment, 24)
        self.assertEqual(response.status_code, 200, response.data)

        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, 'completed')
        self.assertEqual(enrollment.classes_total, 24)
        self.assertFalse(AuditLog.objects.filter(action='enrollment_status_change').exists())


class PdfGenerationEscapesUserTextTests(TestCase):
    """A name containing markup-like characters must not break PDF generation — see
    certificate_pdf.py/report_pdf.py's use of xml.sax.saxutils.escape() before passing
    user text into ReportLab's Paragraph(), which otherwise interprets a small
    HTML-like markup subset and would raise a parse error on malformed input like an
    unclosed tag.
    """

    def setUp(self):
        self.trainer = _make_trainer(username='trainer_pdf_escape')
        self.trainer.name = 'Trainer <b>Bold</b> & Co'
        self.trainer.save(update_fields=['name'])

    def test_certificate_pdf_survives_a_malicious_student_name(self):
        enrollment = _make_enrollment(self.trainer)
        enrollment.student.name = '<script>alert(1)</script> <unclosed'
        enrollment.student.save(update_fields=['name'])
        enrollment.classes_completed = enrollment.classes_total
        enrollment.status = 'completed'
        enrollment.save(update_fields=['classes_completed', 'status'])

        pdf_bytes = render_certificate_pdf(enrollment)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))

    def test_student_report_pdf_survives_a_malicious_student_name(self):
        enrollment = _make_enrollment(self.trainer)
        enrollment.student.name = '<font size="999">HUGE</font> <unclosed'
        enrollment.student.save(update_fields=['name'])

        pdf_bytes = render_student_report_pdf(enrollment)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))


class TransferActionTests(APITestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_transfer', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_transfer_from')
        self.trainer.name = 'Original Trainer'
        self.trainer.save(update_fields=['name'])
        self.new_trainer = _make_trainer(username='trainer_transfer_to')
        self.new_trainer.name = 'New Trainer'
        self.new_trainer.save(update_fields=['name'])
        self.enrollment = _make_enrollment(self.trainer)
        self.factory = APIRequestFactory()

    def _transfer(self, trainer_id):
        request = self.factory.post(
            f'/api/enrollments/{self.enrollment.id}/transfer/', {'trainer': trainer_id}, format='json',
        )
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'transfer'})(request, pk=self.enrollment.id)

    def test_transfer_reassigns_the_trainer_and_logs_it(self):
        response = self._transfer(self.new_trainer.id)
        self.assertEqual(response.status_code, 200, response.data)

        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.trainer_id, self.new_trainer.id)

        log = AuditLog.objects.filter(action='enrollment_transfer').latest('created_at')
        self.assertIn('Original Trainer', log.detail)
        self.assertIn('New Trainer', log.detail)

    def test_cannot_transfer_a_non_ongoing_enrollment(self):
        self.enrollment.status = 'completed'
        self.enrollment.save(update_fields=['status'])

        response = self._transfer(self.new_trainer.id)
        self.assertEqual(response.status_code, 400)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.trainer_id, self.trainer.id)

    def test_cannot_transfer_to_a_trainer_not_qualified_for_the_course(self):
        other_course = Course.objects.create(name='Transfer QC Other Course', total_classes=24)
        self.new_trainer.qualified_courses.set([other_course])

        response = self._transfer(self.new_trainer.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('not listed as qualified', str(response.data))
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.trainer_id, self.trainer.id)

    def test_can_transfer_to_a_trainer_qualified_for_the_course(self):
        self.new_trainer.qualified_courses.set([self.enrollment.course])

        response = self._transfer(self.new_trainer.id)
        self.assertEqual(response.status_code, 200, response.data)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.trainer_id, self.new_trainer.id)


class WithdrawActionTests(APITestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_withdraw', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_withdraw')
        self.enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))
        self.plan = create_payment_plan(self.enrollment, 'two_installments', Decimal('24000'))
        self.factory = APIRequestFactory()

    def _withdraw(self, **body):
        request = self.factory.post(f'/api/enrollments/{self.enrollment.id}/withdraw/', body, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'withdraw'})(request, pk=self.enrollment.id)

    def test_withdraw_cancels_pending_installments_and_logs_refund(self):
        response = self._withdraw(refund_amount='5000', refund_note='parent requested refund')
        self.assertEqual(response.status_code, 200, response.data)

        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'withdrawn')

        self.plan.refresh_from_db()
        self.assertEqual(self.plan.refunded_amount, Decimal('5000.00'))
        self.assertEqual(self.plan.refund_note, 'parent requested refund')
        self.assertFalse(self.plan.installments.filter(paid_status='pending').exists())
        self.assertEqual(self.plan.installments.filter(paid_status='cancelled').count(), 2)

        log = AuditLog.objects.filter(action='enrollment_withdraw').latest('created_at')
        self.assertIn('refunded ₹5000', log.object_repr)
        self.assertIn('installment(s) cancelled', log.object_repr)
        self.assertEqual(log.detail, 'parent requested refund')

    def test_withdraw_without_refund_amount_leaves_refunded_amount_at_zero(self):
        response = self._withdraw()
        self.assertEqual(response.status_code, 200, response.data)

        self.plan.refresh_from_db()
        self.assertEqual(self.plan.refunded_amount, Decimal('0.00'))
        self.assertEqual(self.plan.installments.filter(paid_status='cancelled').count(), 2)

    def test_cannot_withdraw_a_non_ongoing_enrollment(self):
        self.enrollment.status = 'withdrawn'
        self.enrollment.save(update_fields=['status'])

        response = self._withdraw()
        self.assertEqual(response.status_code, 400)

    def test_negative_refund_amount_is_rejected(self):
        response = self._withdraw(refund_amount='-500')

        self.assertEqual(response.status_code, 400)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'ongoing')
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.refunded_amount, Decimal('0.00'))


class AssignSubstituteActionTests(APITestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_assign_sub', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_sub_owner')
        self.substitute = _make_trainer(username='trainer_sub_covering')
        self.enrollment = _make_enrollment(self.trainer)
        self.factory = APIRequestFactory()

    def _assign(self, **body):
        request = self.factory.post(
            f'/api/enrollments/{self.enrollment.id}/assign_substitute/', body, format='json',
        )
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'assign_substitute'})(request, pk=self.enrollment.id)

    def test_assign_substitute_creates_coverage_and_logs_it(self):
        response = self._assign(trainer=self.substitute.id, start_date='2026-02-01', end_date='2026-02-07')
        self.assertEqual(response.status_code, 201, response.data)

        self.assertTrue(SubstituteAssignment.objects.filter(
            enrollment=self.enrollment, substitute_trainer=self.substitute,
            start_date=datetime.date(2026, 2, 1), end_date=datetime.date(2026, 2, 7),
        ).exists())
        self.assertTrue(AuditLog.objects.filter(action='substitute_assign').exists())

    def test_cannot_assign_substitute_to_a_non_ongoing_enrollment(self):
        self.enrollment.status = 'completed'
        self.enrollment.save(update_fields=['status'])

        response = self._assign(trainer=self.substitute.id, start_date='2026-02-01', end_date='2026-02-07')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(SubstituteAssignment.objects.filter(enrollment=self.enrollment).exists())

    def test_cannot_assign_a_substitute_not_qualified_for_the_course(self):
        other_course = Course.objects.create(name='Substitute QC Other Course', total_classes=24)
        self.substitute.qualified_courses.set([other_course])

        response = self._assign(trainer=self.substitute.id, start_date='2026-02-01', end_date='2026-02-07')
        self.assertEqual(response.status_code, 400)
        self.assertIn('not listed as qualified', str(response.data))
        self.assertFalse(SubstituteAssignment.objects.filter(enrollment=self.enrollment).exists())

    def test_can_assign_a_substitute_qualified_for_the_course(self):
        self.substitute.qualified_courses.set([self.enrollment.course])

        response = self._assign(trainer=self.substitute.id, start_date='2026-02-01', end_date='2026-02-07')
        self.assertEqual(response.status_code, 201, response.data)


class InstallmentMarkPaidRevokeTests(APITestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_installment', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_installment')
        self.enrollment = _make_enrollment(self.trainer, rate_per_class=Decimal('1000'))
        self.plan = create_payment_plan(self.enrollment, 'two_installments', Decimal('24000'))
        self.installment = self.plan.installments.get(sequence=1)
        self.factory = APIRequestFactory()

    def test_mark_paid_flips_status_sets_paid_date_and_logs_it(self):
        request = self.factory.post(f'/api/installments/{self.installment.id}/mark_paid/')
        force_authenticate(request, user=self.admin)
        response = PaymentInstallmentViewSet.as_view({'post': 'mark_paid'})(request, pk=self.installment.id)
        self.assertEqual(response.status_code, 200, response.data)

        self.installment.refresh_from_db()
        self.assertEqual(self.installment.paid_status, 'paid')
        self.assertEqual(self.installment.paid_date, datetime.date.today())
        self.assertTrue(AuditLog.objects.filter(action='installment_mark_paid').exists())

    def test_revoke_reverts_to_pending_and_clears_paid_date(self):
        self.installment.paid_status = 'paid'
        self.installment.paid_date = datetime.date.today()
        self.installment.save(update_fields=['paid_status', 'paid_date'])

        request = self.factory.post(f'/api/installments/{self.installment.id}/revoke/')
        force_authenticate(request, user=self.admin)
        response = PaymentInstallmentViewSet.as_view({'post': 'revoke'})(request, pk=self.installment.id)
        self.assertEqual(response.status_code, 200, response.data)

        self.installment.refresh_from_db()
        self.assertEqual(self.installment.paid_status, 'pending')
        self.assertIsNone(self.installment.paid_date)
        self.assertTrue(AuditLog.objects.filter(action='installment_revoke').exists())


class MyStudentsExcludesArchivedStudentsTests(APITestCase):
    """An archived student's ongoing/withdrawn enrollments disappear from a
    trainer's own view — My Students, the dashboard's weekly schedule/"Batches
    completed" count, and the attendance-marking picker all read from this
    same endpoint. A *completed* enrollment is the one exception: it stays
    visible even after the student is archived, since that's the trainer's own
    teaching history, not something archiving (routine admin housekeeping)
    should erase. See MyStudentsView.get_queryset().
    """

    def _list(self, trainer):
        factory = APIRequestFactory()
        request = factory.get('/api/my-students/')
        force_authenticate(request, user=trainer.user)
        return MyStudentsView.as_view()(request)

    def test_archived_students_ongoing_enrollment_is_excluded(self):
        trainer = _make_trainer(username='trainer_archived_student_check')
        enrollment = _make_enrollment(trainer)
        enrollment.student.status = 'archived'
        enrollment.student.save(update_fields=['status'])

        response = self._list(trainer)

        self.assertEqual(response.data, [])

    def test_archived_students_completed_enrollment_still_shows(self):
        trainer = _make_trainer(username='trainer_archived_completed_check')
        enrollment = _make_enrollment(trainer)
        enrollment.status = 'completed'
        enrollment.student.status = 'archived'
        enrollment.save(update_fields=['status'])
        enrollment.student.save(update_fields=['status'])

        response = self._list(trainer)

        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['status'], 'completed')

    def test_active_students_enrollment_still_shows(self):
        trainer = _make_trainer(username='trainer_active_student_check')
        _make_enrollment(trainer)

        response = self._list(trainer)

        self.assertEqual(len(response.data), 1)


class MyStudentsLastClassDateTests(APITestCase):
    """last_class_date is a per-enrollment annotation (most recent 'present'
    Attendance date), not a full history fetch — powers the trainer
    dashboard's "No recent class" alert without a separate, unbounded
    /api/attendance/ call. See MyStudentsView.get_queryset().
    """

    def _list(self, trainer):
        factory = APIRequestFactory()
        request = factory.get('/api/my-students/')
        force_authenticate(request, user=trainer.user)
        return MyStudentsView.as_view()(request)

    def test_reports_the_most_recent_present_date(self):
        trainer = _make_trainer(username='trainer_last_class_date')
        enrollment = _make_enrollment(trainer)
        Attendance.objects.create(enrollment=enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=trainer)
        Attendance.objects.create(enrollment=enrollment, date=datetime.date(2026, 1, 20), status='present', marked_by=trainer)

        response = self._list(trainer)

        self.assertEqual(response.data[0]['last_class_date'], datetime.date(2026, 1, 20))

    def test_null_for_an_enrollment_with_no_attendance_yet(self):
        trainer = _make_trainer(username='trainer_last_class_date_none')
        _make_enrollment(trainer)

        response = self._list(trainer)

        self.assertIsNone(response.data[0]['last_class_date'])


class SubstituteTrainerReportCertificateAccessTests(APITestCase):
    """report/certificate previously only checked enrollment.trainer_id, ignoring an
    active SubstituteAssignment — a trainer covering someone else's enrollment (and
    shown it in their own My Students list) always got a 403 trying to download either
    PDF for that student."""

    def setUp(self):
        self.factory = APIRequestFactory()
        owner_user = get_user_model().objects.create_user(username='sub_pdf_owner', password='x')
        self.owner = Trainer.objects.create(
            user=owner_user, name='Owner', phone_number='0000000000', place='Here', default_rate_per_class=Decimal('100'),
        )
        sub_user = get_user_model().objects.create_user(username='sub_pdf_sub', password='x')
        self.substitute = Trainer.objects.create(
            user=sub_user, name='Substitute', phone_number='0000000000', place='Here', default_rate_per_class=Decimal('100'),
        )
        stranger_user = get_user_model().objects.create_user(username='sub_pdf_stranger', password='x')
        self.stranger = Trainer.objects.create(
            user=stranger_user, name='Stranger', phone_number='0000000000', place='Here', default_rate_per_class=Decimal('100'),
        )
        self.enrollment = _make_enrollment(self.owner)
        SubstituteAssignment.objects.create(
            enrollment=self.enrollment, substitute_trainer=self.substitute,
            start_date=datetime.date(2026, 1, 1), end_date=datetime.date(2026, 12, 31),
        )

    def _get(self, action, user):
        request = self.factory.get(f'/api/enrollments/{self.enrollment.id}/{action}/')
        force_authenticate(request, user=user)
        return EnrollmentViewSet.as_view({'get': action})(request, pk=self.enrollment.id)

    def test_active_substitute_can_download_report(self):
        response = self._get('report', self.substitute.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_unrelated_trainer_cannot_download_report(self):
        response = self._get('report', self.stranger.user)
        self.assertEqual(response.status_code, 403)

    def test_active_substitute_can_download_certificate_once_completed(self):
        self.enrollment.status = 'completed'
        self.enrollment.save(update_fields=['status'])
        response = self._get('certificate', self.substitute.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')


class MyClientEnrollmentReportViewTests(APITestCase):
    """Client-facing progress-report download — see MyClientEnrollmentReportView."""

    def setUp(self):
        trainer_user = get_user_model().objects.create_user(username='client_report_trainer', password='x')
        self.trainer = Trainer.objects.create(
            user=trainer_user, name='Client Report Trainer', phone_number='1', place='X', default_rate_per_class=Decimal('100'),
        )
        self.course = Course.objects.create(name='Client Report Course', total_classes=24)

        self.client_user = get_user_model().objects.create_user(username='client_report_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Client Report Co', phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        self.other_client_user = get_user_model().objects.create_user(username='other_client_report_client', password='x')
        self.other_client = Client.objects.create(
            company_name='Other Client Report Co', phone='123', rate_per_class=Decimal('200'), user=self.other_client_user,
        )

        self.student = Student.objects.create(name='Report Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
            class_time='10:00', class_days='MON',
        )
        self.factory = APIRequestFactory()

    def _get(self, user):
        request = self.factory.get(f'/api/my-client-enrollments/{self.enrollment.id}/report/')
        force_authenticate(request, user=user)
        return MyClientEnrollmentReportView.as_view()(request, pk=self.enrollment.id)

    def test_client_can_download_their_own_students_report(self):
        response = self._get(self.client_user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_client_cannot_download_another_clients_student_report(self):
        response = self._get(self.other_client_user)
        self.assertEqual(response.status_code, 404)

    def test_non_client_user_is_forbidden(self):
        stranger = get_user_model().objects.create_user(username='client_report_stranger', password='x')
        response = self._get(stranger)
        self.assertEqual(response.status_code, 403)


class MyClientEnrollmentsViewTests(APITestCase):
    """Client-facing full enrollments list — see MyClientEnrollmentsView."""

    def setUp(self):
        trainer_user = get_user_model().objects.create_user(username='client_enrollments_trainer', password='x')
        self.trainer = Trainer.objects.create(
            user=trainer_user, name='Client Enrollments Trainer', phone_number='1', place='X', default_rate_per_class=Decimal('100'),
        )
        self.course = Course.objects.create(name='Client Enrollments Course', total_classes=24)

        self.client_user = get_user_model().objects.create_user(username='client_enrollments_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Client Enrollments Co', phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        self.other_client_user = get_user_model().objects.create_user(username='other_client_enrollments_client', password='x')
        self.other_client = Client.objects.create(
            company_name='Other Client Enrollments Co', phone='123', rate_per_class=Decimal('200'), user=self.other_client_user,
        )
        self.factory = APIRequestFactory()

    def _get(self, user):
        request = self.factory.get('/api/my-client-enrollments/')
        force_authenticate(request, user=user)
        return MyClientEnrollmentsView.as_view()(request)

    def test_non_client_user_is_forbidden(self):
        stranger = get_user_model().objects.create_user(username='client_enrollments_stranger', password='x')
        response = self._get(stranger)
        self.assertEqual(response.status_code, 403)

    def test_client_only_sees_their_own_students_enrollments(self):
        mine = Student.objects.create(name='Mine', grade='5', source_type='B2B', client=self.client_obj)
        theirs = Student.objects.create(name='Theirs', grade='5', source_type='B2B', client=self.other_client)
        Enrollment.objects.create(
            student=mine, course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
            class_time='10:00', class_days='MON',
        )
        Enrollment.objects.create(
            student=theirs, course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
            class_time='10:00', class_days='MON',
        )

        response = self._get(self.client_user)

        names = [row['student_name'] for row in response.data]
        self.assertEqual(names, ['Mine'])

    def test_response_never_includes_rate_fields(self):
        student = Student.objects.create(name='Rate Check Kid', grade='5', source_type='B2B', client=self.client_obj)
        Enrollment.objects.create(
            student=student, course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
            class_time='10:00', class_days='MON',
        )

        response = self._get(self.client_user)

        row = response.data[0]
        self.assertNotIn('trainer_rate_per_class', row)
        self.assertNotIn('client_rate_per_class', row)
        self.assertIn('status', row)
        self.assertIn('course_name', row)

    def test_includes_every_status_not_just_ongoing(self):
        student = Student.objects.create(name='Status Check Kid', grade='5', source_type='B2B', client=self.client_obj)
        Enrollment.objects.create(
            student=student, course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
            class_time='10:00', class_days='MON', status='completed',
        )

        response = self._get(self.client_user)

        self.assertEqual(response.data[0]['status'], 'completed')


class MyClientEnrollmentCertificateViewTests(APITestCase):
    """Client-facing certificate download — see MyClientEnrollmentCertificateView."""

    def setUp(self):
        trainer_user = get_user_model().objects.create_user(username='client_cert_trainer', password='x')
        self.trainer = Trainer.objects.create(
            user=trainer_user, name='Client Cert Trainer', phone_number='1', place='X', default_rate_per_class=Decimal('100'),
        )
        self.course = Course.objects.create(name='Client Cert Course', total_classes=24)

        self.client_user = get_user_model().objects.create_user(username='client_cert_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Client Cert Co', phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        self.other_client_user = get_user_model().objects.create_user(username='other_client_cert_client', password='x')
        self.other_client = Client.objects.create(
            company_name='Other Client Cert Co', phone='123', rate_per_class=Decimal('200'), user=self.other_client_user,
        )

        self.student = Student.objects.create(name='Cert Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.student, course=self.course, trainer=self.trainer, start_date=datetime.date(2026, 1, 1),
            class_time='10:00', class_days='MON', status='completed',
        )
        self.factory = APIRequestFactory()

    def _get(self, user, enrollment_id):
        request = self.factory.get(f'/api/my-client-enrollments/{enrollment_id}/certificate/')
        force_authenticate(request, user=user)
        return MyClientEnrollmentCertificateView.as_view()(request, pk=enrollment_id)

    def test_client_can_download_their_own_students_certificate(self):
        response = self._get(self.client_user, self.enrollment.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_certificate_unavailable_until_completed(self):
        self.enrollment.status = 'ongoing'
        self.enrollment.save(update_fields=['status'])
        response = self._get(self.client_user, self.enrollment.id)
        self.assertEqual(response.status_code, 400)

    def test_client_cannot_download_another_clients_certificate(self):
        response = self._get(self.other_client_user, self.enrollment.id)
        self.assertEqual(response.status_code, 404)

    def test_non_client_user_is_forbidden(self):
        stranger = get_user_model().objects.create_user(username='client_cert_stranger', password='x')
        response = self._get(stranger, self.enrollment.id)
        self.assertEqual(response.status_code, 403)


class EnrollmentRateChangeGuardTests(TestCase):
    """trainer_rate_per_class/client_rate_per_class stay freely editable at any time —
    see EnrollmentSerializer.validate() for why a rate correction is always safe: it
    only ever reprices the enrollment's current, still-open cycle (nothing there has
    been paid/invoiced yet); a closed cycle's Payout/ClientInvoice/CycleRevenueSnapshot
    rows are frozen at close time and can only be revisited via
    BillingCycleViewSet.reopen(), which has its own paid/received checks."""

    def setUp(self):
        self.trainer = _make_trainer('rate_guard_trainer')
        self.client_obj = Client.objects.create(company_name='Rate Guard Co', phone='123', rate_per_class=Decimal('200'))
        self.course = Course.objects.create(name='Rate Guard Course', total_classes=24)
        self.b2b_student = Student.objects.create(name='Rate Guard Kid', grade='5', source_type='B2B', client=self.client_obj)
        self.enrollment = Enrollment.objects.create(
            student=self.b2b_student, course=self.course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
            trainer_rate_per_class=Decimal('100'), client_rate_per_class=Decimal('200'),
        )

    def test_trainer_rate_can_change_while_classes_are_only_in_the_open_cycle(self):
        BillingCycle.objects.create(cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='open')
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )
        self.enrollment.classes_completed = 1
        self.enrollment.save(update_fields=['classes_completed'])

        serializer = EnrollmentSerializer(
            instance=self.enrollment, data={'trainer_rate_per_class': '150.00'}, partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_trainer_rate_can_still_change_once_an_old_class_is_in_a_closed_cycle(self):
        # An enrollment that has lived past one cycle boundary (e.g. started months
        # ago) shouldn't have its rate locked forever just because that old cycle
        # closed — only today's cycle status/payout state matters.
        BillingCycle.objects.create(cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed')
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )
        self.enrollment.classes_completed = 1
        self.enrollment.save(update_fields=['classes_completed'])

        serializer = EnrollmentSerializer(
            instance=self.enrollment, data={'trainer_rate_per_class': '150.00'}, partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_client_rate_can_still_change_once_an_old_class_is_in_a_closed_cycle(self):
        BillingCycle.objects.create(cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed')
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )
        self.enrollment.classes_completed = 1
        self.enrollment.save(update_fields=['classes_completed'])

        serializer = EnrollmentSerializer(
            instance=self.enrollment, data={'client_rate_per_class': '250.00'}, partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_rate_can_still_be_corrected_before_any_class_is_taught(self):
        serializer = EnrollmentSerializer(
            instance=self.enrollment, data={'trainer_rate_per_class': '150.00'}, partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_saving_other_fields_without_touching_rate_is_unaffected(self):
        BillingCycle.objects.create(cycle_start=datetime.date(2026, 1, 1), cycle_end=datetime.date(2026, 1, 15), status='closed')
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 1, 5), status='present', marked_by=self.trainer,
        )
        self.enrollment.classes_completed = 1
        self.enrollment.save(update_fields=['classes_completed'])

        serializer = EnrollmentSerializer(
            instance=self.enrollment, data={'trainer_rate_per_class': '100.00'}, partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)


class EnrollmentTrainerQualifiedCoursesTests(TestCase):
    """Trainer.qualified_courses restricts which course a trainer can be assigned to
    on an enrollment — but only once an admin has actually opted them into a specific
    list (see EnrollmentSerializer.validate() and the model field comment)."""

    def setUp(self):
        self.trainer = _make_trainer('qc_enrollment_trainer')
        self.course_a = Course.objects.create(name='QC Enrollment Course A', total_classes=24)
        self.course_b = Course.objects.create(name='QC Enrollment Course B', total_classes=24)
        self.client_obj = Client.objects.create(company_name='QC Enrollment Co', phone='123', rate_per_class=Decimal('200'))
        self.student = Student.objects.create(name='QC Enrollment Kid', grade='5', source_type='B2B', client=self.client_obj)

    def test_unrestricted_trainer_can_be_assigned_to_any_course(self):
        serializer = EnrollmentSerializer(data={
            'student': self.student.id, 'course': self.course_a.id, 'trainer': self.trainer.id,
            'start_date': '2026-01-01', 'class_time': '10:00', 'class_days': 'MON', 'classes_total': 24,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_trainer_qualified_for_the_course_is_allowed(self):
        self.trainer.qualified_courses.set([self.course_a])
        serializer = EnrollmentSerializer(data={
            'student': self.student.id, 'course': self.course_a.id, 'trainer': self.trainer.id,
            'start_date': '2026-01-01', 'class_time': '10:00', 'class_days': 'MON', 'classes_total': 24,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_trainer_not_qualified_for_the_course_is_rejected(self):
        self.trainer.qualified_courses.set([self.course_b])
        serializer = EnrollmentSerializer(data={
            'student': self.student.id, 'course': self.course_a.id, 'trainer': self.trainer.id,
            'start_date': '2026-01-01', 'class_time': '10:00', 'class_days': 'MON', 'classes_total': 24,
        })
        self.assertFalse(serializer.is_valid())
        self.assertIn('not listed as qualified', str(serializer.errors))


class FormatScheduleTests(TestCase):
    """Mirrors formatDays()/formatTime() in frontend/src/utils/schedule.js —
    used to name the actual clashing slot in schedule-conflict messages."""

    def test_multiple_days_and_am_time(self):
        self.assertEqual(format_schedule(datetime.time(3, 0), 'TUE,WED,THU,FRI'), 'Tue, Wed, Thu, Fri · 3:00 AM')

    def test_single_day_and_pm_time(self):
        self.assertEqual(format_schedule(datetime.time(14, 30), 'MON'), 'Mon · 2:30 PM')

    def test_noon_and_midnight(self):
        self.assertEqual(format_schedule(datetime.time(12, 0), 'SUN'), 'Sun · 12:00 PM')
        self.assertEqual(format_schedule(datetime.time(0, 0), 'SUN'), 'Sun · 12:00 AM')

    def test_day_order_follows_week_order_not_input_order(self):
        self.assertEqual(format_schedule(datetime.time(9, 0), 'SAT,MON,WED'), 'Mon, Wed, Sat · 9:00 AM')


class PauseResumeServiceTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_pause_service', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_pause_service')
        self.enrollment = _make_enrollment(self.trainer)

    def test_pause_sets_status_and_creates_open_pause(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), 'traveling', self.admin)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'paused')
        pause = self.enrollment.pauses.get()
        self.assertEqual(pause.start_date, datetime.date(2026, 9, 5))
        self.assertIsNone(pause.end_date)
        self.assertEqual(pause.reason, 'traveling')

        log = AuditLog.objects.filter(action='enrollment_pause').latest('created_at')
        self.assertIn('traveling', log.detail)

    def test_pause_rejected_when_not_ongoing(self):
        self.enrollment.status = 'completed'
        self.enrollment.save(update_fields=['status'])
        with self.assertRaises(Exception):
            pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)

    def test_pause_rejected_before_enrollment_start_date(self):
        with self.assertRaises(Exception):
            pause_enrollment(self.enrollment, datetime.date(2025, 12, 31), '', self.admin)

    def test_resume_closes_pause_and_sets_ongoing(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'ongoing')
        pause = self.enrollment.pauses.get()
        self.assertEqual(pause.end_date, datetime.date(2026, 9, 20))

    def test_resume_rejected_when_not_paused(self):
        with self.assertRaises(Exception):
            resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)

    def test_resume_rejected_before_pause_start(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        with self.assertRaises(Exception):
            resume_enrollment(self.enrollment, datetime.date(2026, 9, 1), self.admin)

    def test_resume_rejected_when_trainer_now_has_a_conflicting_class(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()

        # A paused enrollment doesn't occupy the trainer's slot (see
        # find_schedule_conflict), so a new ongoing enrollment could legitimately be
        # booked into the exact same time/day while this one was paused.
        other_course = Course.objects.create(name='Other Course', total_classes=24, rate_per_class=Decimal('1000'))
        other_student = Student.objects.create(name='Other Kid', grade='5', source_type='B2C')
        Enrollment.objects.create(
            student=other_student, course=other_course, trainer=self.trainer,
            start_date=datetime.date(2026, 1, 1), class_time='10:00', class_days='MON',
        )

        with self.assertRaises(Exception) as ctx:
            resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        self.assertIn('Mon at 10:00 AM', str(ctx.exception))
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'paused')
        self.assertIsNone(self.enrollment.pauses.get().end_date)

    def test_resume_flips_to_completed_when_classes_already_done(self):
        self.enrollment.classes_total = 5
        self.enrollment.classes_completed = 5
        self.enrollment.save(update_fields=['classes_total', 'classes_completed'])
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'completed')

    def test_sync_completion_status_never_touches_paused(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        self.enrollment.classes_completed = self.enrollment.classes_total
        self.enrollment.save(update_fields=['classes_completed'])
        result = self.enrollment.sync_completion_status()
        self.assertIsNone(result)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'paused')

    def test_enrollment_blocked_for_date_covers_open_and_closed_windows(self):
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        self.assertFalse(enrollment_blocked_for_date(self.enrollment, datetime.date(2026, 9, 4)))
        self.assertTrue(enrollment_blocked_for_date(self.enrollment, datetime.date(2026, 9, 5)))
        self.assertTrue(enrollment_blocked_for_date(self.enrollment, datetime.date(2026, 12, 1)))

        resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        self.enrollment.refresh_from_db()
        self.assertTrue(enrollment_blocked_for_date(self.enrollment, datetime.date(2026, 9, 10)))
        self.assertFalse(enrollment_blocked_for_date(self.enrollment, datetime.date(2026, 9, 20)))
        self.assertFalse(enrollment_blocked_for_date(self.enrollment, datetime.date(2026, 9, 4)))


class PauseActionTests(APITestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_pause_action', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_pause_action')
        self.enrollment = _make_enrollment(self.trainer)
        self.factory = APIRequestFactory()

    def _pause(self, **body):
        request = self.factory.post(f'/api/enrollments/{self.enrollment.id}/pause/', body, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'pause'})(request, pk=self.enrollment.id)

    def test_pause_via_api(self):
        response = self._pause(start_date='2026-09-05', reason='traveling')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'paused')
        self.assertEqual(str(response.data['current_pause_start']), '2026-09-05')

    def test_missing_start_date_is_rejected(self):
        response = self._pause()
        self.assertEqual(response.status_code, 400)

    def test_cannot_pause_a_non_ongoing_enrollment(self):
        self.enrollment.status = 'withdrawn'
        self.enrollment.save(update_fields=['status'])
        response = self._pause(start_date='2026-09-05')
        self.assertEqual(response.status_code, 400)


class ResumeActionTests(APITestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_resume_action', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_resume_action')
        self.enrollment = _make_enrollment(self.trainer)
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        self.factory = APIRequestFactory()

    def _resume(self, **body):
        request = self.factory.post(f'/api/enrollments/{self.enrollment.id}/resume/', body, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'resume'})(request, pk=self.enrollment.id)

    def test_resume_via_api(self):
        response = self._resume(resume_date='2026-09-20')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'ongoing')

    def test_cannot_resume_a_non_paused_enrollment(self):
        self.enrollment.status = 'ongoing'
        self.enrollment.save(update_fields=['status'])
        response = self._resume(resume_date='2026-09-20')
        self.assertEqual(response.status_code, 400)


class EditResumeDateActionTests(APITestCase):
    """Correcting a mistaken resume date after the fact — see edit_resume_date() in
    services.py. Pause started 2026-09-05, resumed (closed) on 2026-09-20."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_edit_resume', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_edit_resume')
        self.enrollment = _make_enrollment(self.trainer)
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        resume_enrollment(self.enrollment, datetime.date(2026, 9, 20), self.admin)
        self.enrollment.refresh_from_db()
        self.factory = APIRequestFactory()

    def _edit(self, **body):
        request = self.factory.post(f'/api/enrollments/{self.enrollment.id}/edit-resume-date/', body, format='json')
        force_authenticate(request, user=self.admin)
        return EnrollmentViewSet.as_view({'post': 'edit_resume_date'})(request, pk=self.enrollment.id)

    def test_corrects_the_resume_date(self):
        response = self._edit(resume_date='2026-09-18')
        self.assertEqual(response.status_code, 200, response.data)
        pause = self.enrollment.pauses.get()
        self.assertEqual(pause.end_date, datetime.date(2026, 9, 18))

    def test_rejected_before_the_pause_started(self):
        response = self._edit(resume_date='2026-09-01')
        self.assertEqual(response.status_code, 400)
        pause = self.enrollment.pauses.get()
        self.assertEqual(pause.end_date, datetime.date(2026, 9, 20))

    def test_pushing_the_date_later_is_rejected_if_classes_already_marked_in_between(self):
        Attendance.objects.create(
            enrollment=self.enrollment, date=datetime.date(2026, 9, 21), status='present', marked_by=self.trainer,
        )
        response = self._edit(resume_date='2026-09-25')
        self.assertEqual(response.status_code, 400)
        pause = self.enrollment.pauses.get()
        self.assertEqual(pause.end_date, datetime.date(2026, 9, 20))

    def test_pushing_the_date_later_is_allowed_when_nothing_marked_in_between(self):
        response = self._edit(resume_date='2026-09-25')
        self.assertEqual(response.status_code, 200, response.data)
        pause = self.enrollment.pauses.get()
        self.assertEqual(pause.end_date, datetime.date(2026, 9, 25))

    def test_no_closed_pause_to_edit(self):
        other_trainer = _make_trainer(username='trainer_edit_resume_none')
        other_enrollment = _make_enrollment(other_trainer)
        request = self.factory.post(
            f'/api/enrollments/{other_enrollment.id}/edit-resume-date/', {'resume_date': '2026-09-20'}, format='json'
        )
        force_authenticate(request, user=self.admin)
        response = EnrollmentViewSet.as_view({'post': 'edit_resume_date'})(request, pk=other_enrollment.id)
        self.assertEqual(response.status_code, 400)


class WithdrawFromPausedTests(APITestCase):
    """Withdrawing directly from 'paused' is allowed — a paused student
    quitting shouldn't require resuming first. See EnrollmentViewSet.withdraw."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='admin_withdraw_paused', password='x', is_staff=True)
        self.trainer = _make_trainer(username='trainer_withdraw_paused')
        self.enrollment = _make_enrollment(self.trainer)
        pause_enrollment(self.enrollment, datetime.date(2026, 9, 5), '', self.admin)
        self.enrollment.refresh_from_db()
        self.factory = APIRequestFactory()

    def test_can_withdraw_a_paused_enrollment(self):
        request = self.factory.post(f'/api/enrollments/{self.enrollment.id}/withdraw/', {}, format='json')
        force_authenticate(request, user=self.admin)
        response = EnrollmentViewSet.as_view({'post': 'withdraw'})(request, pk=self.enrollment.id)
        self.assertEqual(response.status_code, 200, response.data)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, 'withdrawn')


class RegularEnrollmentPaymentTests(TestCase):
    """Every B2C enrollment requires a payment plan now that the demo-class
    payment-plan exemption has moved to the standalone DemoClass app (see
    demo_classes.views.DemoClassViewSet.enroll, which still goes through this
    same serializer once the parent decides to enroll)."""

    def setUp(self):
        self.trainer = _make_trainer(username='trainer_regular_payment')
        self.course = Course.objects.create(name='Regular Course', total_classes=24, rate_per_class=Decimal('1000'))

    def test_b2c_requires_payment_type(self):
        student = Student.objects.create(name='Regular Kid', grade='5', source_type='B2C')
        serializer = EnrollmentSerializer(data={
            'student': student.id, 'course': self.course.id, 'trainer': self.trainer.id,
            'class_time': '10:00', 'class_days': 'MON',
        })
        self.assertFalse(serializer.is_valid())
        self.assertIn('non_field_errors', serializer.errors)


class DemoSourceDateSerializerTests(TestCase):
    """An enrollment created via DemoClassViewSet.enroll() links back to the demo
    class that produced it (demo_classes.models.DemoClass.enrollment) — see
    EnrollmentSerializer.get_demo_source_date()."""

    def test_enrollment_from_a_demo_class_reports_its_source_date(self):
        from demo_classes.models import DemoClass

        trainer = _make_trainer(username='trainer_demo_source')
        enrollment = _make_enrollment(trainer)
        DemoClass.objects.create(
            student=enrollment.student, course=enrollment.course, trainer=trainer,
            date=datetime.date(2026, 8, 1), time='09:00', status='enrolled', enrollment=enrollment,
        )
        data = EnrollmentSerializer(enrollment).data
        self.assertEqual(data['demo_source_date'], datetime.date(2026, 8, 1))

    def test_regular_enrollment_has_no_demo_source_date(self):
        trainer = _make_trainer(username='trainer_no_demo_source')
        enrollment = _make_enrollment(trainer)
        data = EnrollmentSerializer(enrollment).data
        self.assertIsNone(data['demo_source_date'])
