from django.db import transaction
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from audit.services import log_action
from config.permissions import IsAdmin, IsAdminOrTrainer, IsClient
from enrollments.serializers import EnrollmentSerializer
from enrollments.services import notify_new_enrollment
from notifications.services import notify

from .models import DemoClass
from .serializers import DemoClassSerializer


class DemoClassViewSet(ModelViewSet):
    queryset = DemoClass.objects.select_related('student', 'course', 'trainer', 'enrollment').order_by('-date', '-time')
    serializer_class = DemoClassSerializer
    permission_classes = [IsAdmin]

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAdminOrTrainer()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            return qs.filter(trainer=self.request.user.trainer)
        trainer_id = self.request.query_params.get('trainer')
        if trainer_id:
            qs = qs.filter(trainer_id=trainer_id)
        return qs

    def perform_create(self, serializer):
        demo = serializer.save(created_by=self.request.user)
        notify(
            demo.trainer.user, 'demo_class_assigned',
            f'Demo class: {demo.student.name} — {demo.course.name}',
            body=f'{demo.date} at {demo.time}.', link='/trainer/demo-classes',
        )
        # B2C students have no client at all (Student.client is null) — only a B2B
        # student's client, if they have portal access set up, gets notified.
        if demo.student.client_id and demo.student.client.user_id:
            notify(
                demo.student.client.user, 'demo_class_scheduled',
                f'Demo class scheduled: {demo.student.name} — {demo.course.name}',
                body=f'{demo.date} at {demo.time} with {demo.trainer.name}.', link='/client/demo-classes',
            )

    def destroy(self, request, *args, **kwargs):
        if self.get_object().status == 'enrolled':
            return Response({'detail': "An enrolled demo class can't be deleted."}, status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        """The parent isn't enrolling — mark it declined so it drops out of
        the trainer's upcoming-demo-classes list."""
        demo = self.get_object()
        if demo.status != 'scheduled':
            return Response(
                {'detail': 'Only a scheduled demo class can be declined.'}, status=status.HTTP_400_BAD_REQUEST
            )
        demo.status = 'declined'
        demo.save(update_fields=['status'])
        log_action(request.user, 'demo_class_decline', f'{demo.student.name} — {demo.course.name}', '')
        return Response(self.get_serializer(demo).data)

    @action(detail=True, methods=['post'])
    def enroll(self, request, pk=None):
        """The parent liked it — create the real Enrollment. Delegates entirely
        to EnrollmentSerializer so schedule-conflict checks, rate defaulting,
        batch numbering and (for B2C) payment-plan creation all go through the
        exact same validated path as a normal new enrollment. Student and
        course come from the demo class itself; everything else (trainer,
        batch count, rates, schedule, payment plan) comes from the request.
        """
        demo = self.get_object()
        if demo.status != 'scheduled':
            return Response(
                {'detail': 'Only a scheduled demo class can be enrolled.'}, status=status.HTTP_400_BAD_REQUEST
            )

        payload = {
            'student': demo.student_id, 'course': demo.course_id,
            'trainer': request.data.get('trainer'),
            'class_time': request.data.get('class_time'),
            'class_days': request.data.get('class_days'),
            'classes_total': request.data.get('classes_total'),
        }
        for field in ('trainer_rate_per_class', 'client_rate_per_class', 'payment_type', 'discount_percent'):
            if request.data.get(field) not in (None, ''):
                payload[field] = request.data.get(field)

        serializer = EnrollmentSerializer(data=payload, context={'request': request})
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            enrollment = serializer.save()
            demo.status = 'enrolled'
            demo.enrollment = enrollment
            demo.save(update_fields=['status', 'enrollment'])
            log_action(
                request.user, 'demo_class_enroll',
                f'{demo.student.name} — {demo.course.name}', f'batch {enrollment.batch_number}',
            )
        notify_new_enrollment(enrollment)
        return Response(EnrollmentSerializer(enrollment).data, status=status.HTTP_201_CREATED)


class MyClientDemoClassesView(APIView):
    """Client-facing: every demo class booked for one of their own B2B students —
    read-only, same scoping pattern as MyClientEnrollmentsView (enrollments/views.py)."""

    permission_classes = [IsClient]

    def get(self, request):
        demo_classes = DemoClass.objects.filter(student__client=request.user.client).select_related(
            'student', 'course', 'trainer'
        )
        return Response(DemoClassSerializer(demo_classes, many=True).data)
