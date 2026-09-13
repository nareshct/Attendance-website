import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from clients.models import Client
from courses.models import Course
from students.models import Student
from trainers.models import Trainer

from .models import DemoClass
from .views import DemoClassViewSet, MyClientDemoClassesView


def _make_trainer(username='demo_trainer', rate=Decimal('100')):
    user = get_user_model().objects.create_user(username=username, password='x')
    return Trainer.objects.create(user=user, name='Trainer', phone_number='0000000000', place='Here', default_rate_per_class=rate)


def _make_demo(trainer, source_type='B2C', status='scheduled'):
    course = Course.objects.create(name='Demo Course', total_classes=24, rate_per_class=Decimal('1000'))
    student = Student.objects.create(name='Demo Kid', grade='5', source_type=source_type)
    return DemoClass.objects.create(
        student=student, course=course, trainer=trainer,
        date=datetime.date(2026, 9, 20), time='11:00', status=status,
    )


class DemoClassActionTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='demo_admin', password='x', is_staff=True)
        self.trainer = _make_trainer()
        self.factory = APIRequestFactory()

    def _decline(self, demo):
        request = self.factory.post(f'/api/demo-classes/{demo.id}/decline/', {}, format='json')
        force_authenticate(request, user=self.admin)
        return DemoClassViewSet.as_view({'post': 'decline'})(request, pk=demo.id)

    def _enroll(self, demo, **body):
        request = self.factory.post(f'/api/demo-classes/{demo.id}/enroll/', body, format='json')
        force_authenticate(request, user=self.admin)
        return DemoClassViewSet.as_view({'post': 'enroll'})(request, pk=demo.id)

    def _destroy(self, demo):
        request = self.factory.delete(f'/api/demo-classes/{demo.id}/')
        force_authenticate(request, user=self.admin)
        return DemoClassViewSet.as_view({'delete': 'destroy'})(request, pk=demo.id)

    def _patch(self, demo, **body):
        request = self.factory.patch(f'/api/demo-classes/{demo.id}/', body, format='json')
        force_authenticate(request, user=self.admin)
        return DemoClassViewSet.as_view({'patch': 'partial_update'})(request, pk=demo.id)

    def test_can_reschedule_a_scheduled_demo_class(self):
        demo = _make_demo(self.trainer)
        response = self._patch(demo, date='2026-09-25', time='16:00')
        self.assertEqual(response.status_code, 200, response.data)
        demo.refresh_from_db()
        self.assertEqual(str(demo.date), '2026-09-25')
        self.assertEqual(str(demo.time), '16:00:00')

    def test_cannot_reschedule_a_decided_demo_class(self):
        demo = _make_demo(self.trainer, status='declined')
        response = self._patch(demo, date='2026-09-25')
        self.assertEqual(response.status_code, 400)

    def test_decline_a_scheduled_demo_class(self):
        demo = _make_demo(self.trainer)
        response = self._decline(demo)
        self.assertEqual(response.status_code, 200, response.data)
        demo.refresh_from_db()
        self.assertEqual(demo.status, 'declined')

    def test_cannot_decline_an_already_declined_demo_class(self):
        demo = _make_demo(self.trainer, status='declined')
        response = self._decline(demo)
        self.assertEqual(response.status_code, 400)

    def test_enroll_b2c_demo_class_creates_enrollment_with_payment_plan(self):
        demo = _make_demo(self.trainer, 'B2C')
        response = self._enroll(
            demo, trainer=self.trainer.id, class_time='14:00', class_days='WED',
            classes_total=24, payment_type='two_installments', discount_percent='0',
        )
        self.assertEqual(response.status_code, 201, response.data)

        demo.refresh_from_db()
        self.assertEqual(demo.status, 'enrolled')
        self.assertIsNotNone(demo.enrollment)
        self.assertTrue(hasattr(demo.enrollment, 'payment_plan'))
        self.assertEqual(demo.enrollment.student_id, demo.student_id)
        self.assertEqual(demo.enrollment.course_id, demo.course_id)
        self.assertEqual(demo.enrollment.classes_total, 24)

    def test_enroll_b2b_demo_class_needs_no_payment_plan(self):
        demo = _make_demo(self.trainer, 'B2B')
        response = self._enroll(demo, trainer=self.trainer.id, class_time='14:00', class_days='WED', classes_total=24)
        self.assertEqual(response.status_code, 201, response.data)
        demo.refresh_from_db()
        self.assertEqual(demo.status, 'enrolled')
        self.assertFalse(hasattr(demo.enrollment, 'payment_plan'))

    def test_enroll_b2c_without_payment_type_is_rejected(self):
        demo = _make_demo(self.trainer, 'B2C')
        response = self._enroll(demo, trainer=self.trainer.id, class_time='14:00', class_days='WED', classes_total=24)
        self.assertEqual(response.status_code, 400)
        demo.refresh_from_db()
        self.assertEqual(demo.status, 'scheduled')

    def test_enroll_surfaces_schedule_conflict_like_a_normal_enrollment(self):
        demo = _make_demo(self.trainer, 'B2B')
        # Give the trainer an existing ongoing enrollment at the same day/time.
        self._enroll(_make_demo(self.trainer, 'B2B'), trainer=self.trainer.id, class_time='09:00', class_days='WED', classes_total=24)
        response = self._enroll(demo, trainer=self.trainer.id, class_time='09:00', class_days='WED', classes_total=24)
        self.assertEqual(response.status_code, 400)
        self.assertIn('already has a class', str(response.data))

    def test_cannot_enroll_a_non_scheduled_demo_class(self):
        demo = _make_demo(self.trainer, 'B2B', status='declined')
        response = self._enroll(demo, trainer=self.trainer.id, class_time='14:00', class_days='WED', classes_total=24)
        self.assertEqual(response.status_code, 400)

    def test_enrolled_demo_class_cannot_be_deleted(self):
        demo = _make_demo(self.trainer, 'B2B')
        self._enroll(demo, trainer=self.trainer.id, class_time='14:00', class_days='WED', classes_total=24)
        response = self._destroy(demo)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(DemoClass.objects.filter(pk=demo.pk).exists())

    def test_scheduled_demo_class_can_be_deleted(self):
        demo = _make_demo(self.trainer, 'B2B')
        response = self._destroy(demo)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(DemoClass.objects.filter(pk=demo.pk).exists())


class DemoClassQualifiedCoursesTests(TestCase):
    """Mirrors EnrollmentTrainerQualifiedCoursesTests (enrollments/tests.py) —
    Trainer.qualified_courses restricts which course a trainer can be booked for on a
    demo class too, only once an admin has actually opted them into a specific list."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user(username='demo_qc_admin', password='x', is_staff=True)
        self.trainer = _make_trainer(username='demo_qc_trainer')
        self.course_a = Course.objects.create(name='Demo QC Course A', total_classes=24)
        self.course_b = Course.objects.create(name='Demo QC Course B', total_classes=24)
        self.student = Student.objects.create(name='Demo QC Kid', grade='5', source_type='B2C')
        self.factory = APIRequestFactory()

    def _create(self, course):
        request = self.factory.post('/api/demo-classes/', {
            'student': self.student.id, 'course': course.id, 'trainer': self.trainer.id,
            'date': '2026-09-20', 'time': '11:00',
        }, format='json')
        force_authenticate(request, user=self.admin)
        return DemoClassViewSet.as_view({'post': 'create'})(request)

    def test_unrestricted_trainer_can_be_booked_for_any_course(self):
        response = self._create(self.course_a)
        self.assertEqual(response.status_code, 201, response.data)

    def test_trainer_qualified_for_the_course_is_allowed(self):
        self.trainer.qualified_courses.set([self.course_a])
        response = self._create(self.course_a)
        self.assertEqual(response.status_code, 201, response.data)

    def test_trainer_not_qualified_for_the_course_is_rejected(self):
        self.trainer.qualified_courses.set([self.course_b])
        response = self._create(self.course_a)
        self.assertEqual(response.status_code, 400)


class DemoClassTrainerScopingTests(TestCase):
    def setUp(self):
        self.trainer_a = _make_trainer(username='trainer_a')
        self.trainer_b = _make_trainer(username='trainer_b')
        self.factory = APIRequestFactory()

    def test_trainer_only_sees_their_own_demo_classes(self):
        mine = _make_demo(self.trainer_a, 'B2B')
        _make_demo(self.trainer_b, 'B2B')

        request = self.factory.get('/api/demo-classes/')
        force_authenticate(request, user=self.trainer_a.user)
        response = DemoClassViewSet.as_view({'get': 'list'})(request)
        self.assertEqual(response.status_code, 200, response.data)
        ids = [row['id'] for row in response.data['results']]
        self.assertEqual(ids, [mine.id])

    def test_admin_can_filter_by_trainer(self):
        mine = _make_demo(self.trainer_a, 'B2B')
        _make_demo(self.trainer_b, 'B2B')
        admin = get_user_model().objects.create_user(username='demo_scope_admin', password='x', is_staff=True)

        request = self.factory.get(f'/api/demo-classes/?trainer={self.trainer_a.id}')
        force_authenticate(request, user=admin)
        response = DemoClassViewSet.as_view({'get': 'list'})(request)
        self.assertEqual(response.status_code, 200, response.data)
        ids = [row['id'] for row in response.data['results']]
        self.assertEqual(ids, [mine.id])


class MyClientDemoClassesViewTests(TestCase):
    """Client-facing demo class visibility — see MyClientDemoClassesView."""

    def setUp(self):
        self.trainer = _make_trainer(username='client_demo_trainer')
        self.course = Course.objects.create(name='Client Demo Course', total_classes=24)

        self.client_user = get_user_model().objects.create_user(username='client_demo_client', password='x')
        self.client_obj = Client.objects.create(
            company_name='Client Demo Co', phone='123', rate_per_class=Decimal('200'), user=self.client_user,
        )
        self.other_client_user = get_user_model().objects.create_user(username='other_client_demo_client', password='x')
        self.other_client = Client.objects.create(
            company_name='Other Client Demo Co', phone='123', rate_per_class=Decimal('200'), user=self.other_client_user,
        )
        self.factory = APIRequestFactory()

    def _get(self, user):
        request = self.factory.get('/api/my-client-demo-classes/')
        force_authenticate(request, user=user)
        return MyClientDemoClassesView.as_view()(request)

    def test_non_client_user_is_forbidden(self):
        stranger = get_user_model().objects.create_user(username='client_demo_stranger', password='x')
        response = self._get(stranger)
        self.assertEqual(response.status_code, 403)

    def test_client_only_sees_their_own_students_demo_classes(self):
        my_student = Student.objects.create(name='My Kid', grade='5', source_type='B2B', client=self.client_obj)
        other_student = Student.objects.create(name='Other Kid', grade='5', source_type='B2B', client=self.other_client)
        mine = DemoClass.objects.create(
            student=my_student, course=self.course, trainer=self.trainer,
            date=datetime.date(2026, 9, 20), time='10:00',
        )
        DemoClass.objects.create(
            student=other_student, course=self.course, trainer=self.trainer,
            date=datetime.date(2026, 9, 20), time='11:00',
        )

        response = self._get(self.client_user)
        self.assertEqual(response.status_code, 200, response.data)
        ids = [row['id'] for row in response.data]
        self.assertEqual(ids, [mine.id])
