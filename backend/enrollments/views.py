import re
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Max, Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import filters, status
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied
from rest_framework.generics import ListAPIView, get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from audit.services import log_action
from config.permissions import IsAdmin, IsAdminOrTrainer, IsClient, IsTrainer
from notifications.services import notify, notify_admins
from trainers.models import Trainer

from .certificate_pdf import render_certificate_pdf
from .models import DAYS_OF_WEEK, Enrollment, PaymentInstallment, SubstituteAssignment
from .report_pdf import render_student_report_pdf
from .serializers import EnrollmentSerializer, PaymentInstallmentSerializer, SubstituteAssignmentSerializer
from .services import (
    availability_message,
    edit_resume_date as edit_resume_date_service,
    find_availability_conflict,
    find_schedule_conflict,
    notify_new_enrollment,
    pause_enrollment,
    resume_enrollment,
    schedule_conflict_message,
    trainer_assignment_blocker,
    trainer_covers_enrollment,
    trainer_payment_gate,
)


class EnrollmentViewSet(ModelViewSet):
    queryset = Enrollment.objects.select_related('student__client', 'course', 'trainer').prefetch_related(
        'demo_class_source'
    ).annotate(
        last_class_date=Max('attendance_records__date', filter=Q(attendance_records__status='present'))
    ).order_by('-start_date')
    serializer_class = EnrollmentSerializer
    permission_classes = [IsAdmin]
    # ?search= matches student name OR course name OR trainer name (case-insensitive
    # substring) — mirrors EnrollmentsPage.jsx's search box, now run server-side so it
    # covers every enrollment, not just whichever page happens to be loaded.
    filter_backends = [filters.SearchFilter]
    search_fields = ['student__name', 'course__name', 'trainer__name']
    # No DELETE — enrollments are only ever withdrawn (see withdraw below), never
    # hard-deleted, so their attendance/payment history can never be lost.
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']

    def get_permissions(self):
        if self.action in ('report', 'certificate'):
            return [IsAdminOrTrainer()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        trainer_id = self.request.query_params.get('trainer')
        if trainer_id:
            qs = qs.filter(trainer_id=trainer_id)
        client_id = self.request.query_params.get('client')
        if client_id:
            qs = qs.filter(student__client_id=client_id)
        return qs

    def perform_create(self, serializer):
        enrollment = serializer.save()
        notify_new_enrollment(enrollment)

    def perform_update(self, serializer):
        # Captured before serializer.save() mutates this same instance in place —
        # see EnrollmentSerializer.update(), which sets attrs on `instance` then
        # calls instance.save(), so these three reads are the pre-edit values.
        instance = serializer.instance
        old_schedule = (instance.class_time, instance.class_days, dict(instance.day_time_overrides))

        enrollment = serializer.save()

        new_schedule = (enrollment.class_time, enrollment.class_days, dict(enrollment.day_time_overrides))
        if new_schedule != old_schedule:
            notify(
                enrollment.trainer.user, 'schedule_change',
                f'Schedule changed: {enrollment.student.name} — {enrollment.course.name}',
                body=f'{enrollment.class_days} at {enrollment.class_time}',
                link='/trainer/my-batches',
            )

    @action(detail=True, methods=['post'])
    def transfer(self, request, pk=None):
        """Reassign an ongoing enrollment to a different trainer, going forward.

        Past Attendance records keep their original `marked_by` trainer so
        historical payouts stay correct — only the enrollment's trainer changes.
        """
        enrollment = self.get_object()
        if enrollment.status != 'ongoing':
            return Response(
                {'detail': 'Only ongoing enrollments can be transferred.'}, status=status.HTTP_400_BAD_REQUEST
            )

        trainer = Trainer.objects.filter(id=request.data.get('trainer'), status='active').first()
        if trainer is None:
            return Response({'detail': 'Select an active trainer.'}, status=status.HTTP_400_BAD_REQUEST)
        if trainer.id == enrollment.trainer_id:
            return Response(
                {'detail': 'Student is already assigned to this trainer.'}, status=status.HTTP_400_BAD_REQUEST
            )
        blocker = trainer_assignment_blocker(trainer, student=enrollment.student, course=enrollment.course)
        if blocker:
            return Response({'detail': blocker}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # Locks this trainer's row for the duration of the check+write below, so two
            # concurrent transfer/assign_substitute requests both targeting `trainer`
            # can't both pass find_schedule_conflict() before either commits and
            # double-book the same time slot — the second request blocks here until the
            # first's transaction finishes, then sees the freshly created conflict.
            Trainer.objects.select_for_update().get(pk=trainer.id)

            # Also re-fetch and lock the enrollment itself — without this, two
            # concurrent transfer() calls on the SAME enrollment (targeting two
            # different new trainers) each lock a different trainer row, so neither
            # blocks the other: both pass the status/conflict checks and both save,
            # with the second write silently winning and no error to either caller.
            enrollment = Enrollment.objects.select_related('student', 'course', 'trainer').select_for_update().get(
                pk=enrollment.pk
            )
            if enrollment.status != 'ongoing':
                return Response(
                    {'detail': 'Only ongoing enrollments can be transferred.'}, status=status.HTTP_400_BAD_REQUEST
                )
            if trainer.id == enrollment.trainer_id:
                return Response(
                    {'detail': 'Student is already assigned to this trainer.'}, status=status.HTTP_400_BAD_REQUEST
                )

            availability_conflict = find_availability_conflict(
                trainer, enrollment.class_days, enrollment.class_time, enrollment.day_time_overrides,
            )
            if availability_conflict:
                return Response(
                    {'detail': availability_message(trainer, availability_conflict, 'Choose a different trainer.')},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            conflict = find_schedule_conflict(
                trainer, enrollment.class_days, enrollment.class_time,
                day_time_overrides=enrollment.day_time_overrides, exclude_enrollment_id=enrollment.id,
            )
            if conflict is not None:
                return Response(
                    {'detail': schedule_conflict_message(trainer, conflict, 'Choose a different trainer.')},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            previous_trainer = enrollment.trainer
            previous_trainer_name = previous_trainer.name
            # trainer_rate_per_class is snapshotted from whichever trainer was assigned
            # at enrollment-creation time (see EnrollmentSerializer.create()) and from
            # then on always wins over the live trainer rate for every attendance row on
            # this enrollment (see the field's docstring) — so left alone here, it would
            # keep paying `trainer` at the *previous* trainer's old rate/override forever.
            # Clearing it back to None on transfer restores the normal per-row resolution
            # (historical_rate() / trainer.rate_for(), the same path a brand-new
            # enrollment with no override takes) so `trainer` is paid their own rate going
            # forward. An admin who wants a deliberate enrollment-specific rate for the new
            # trainer can still set one afterwards via the enrollment edit form.
            previous_rate = enrollment.trainer_rate_per_class
            enrollment.trainer = trainer
            enrollment.trainer_rate_per_class = None
            enrollment.save(update_fields=['trainer', 'trainer_rate_per_class'])
            rate_note = f'; rate override ₹{previous_rate} cleared' if previous_rate is not None else ''
            log_action(
                request.user, 'enrollment_transfer',
                f'{enrollment.student.name} — {enrollment.course.name}',
                f'{previous_trainer_name} → {trainer.name}{rate_note}',
            )
            detail = f'{enrollment.student.name} — {enrollment.course.name}'
            notify(
                previous_trainer.user, 'enrollment_transferred',
                f'Transferred away from you: {detail}', body=f'Now with {trainer.name}.',
            )
            notify(
                trainer.user, 'new_enrollment', f'New enrollment: {detail}',
                body=f'Transferred from {previous_trainer_name}.', link='/trainer/my-batches',
            )
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def withdraw(self, request, pk=None):
        """The student is leaving before finishing the course. Attendance
        already taken stays exactly as it is — those classes happened and
        were already billed, so nothing about them gets undone. This just
        stops anything further: the enrollment can no longer take new
        classes, and for a B2C enrollment with a payment plan, any
        still-pending installments are cancelled (not deleted, so the
        original plan stays visible for the record) with an optional refund
        amount/note logged against it.
        """
        self.get_object()  # 404 if missing, runs the standard permission checks

        refund_amount = request.data.get('refund_amount')
        refund_note = (request.data.get('refund_note') or '').strip()
        if refund_amount not in (None, ''):
            try:
                refund_amount = Decimal(str(refund_amount))
            except InvalidOperation:
                return Response({'detail': 'refund_amount must be a number.'}, status=status.HTTP_400_BAD_REQUEST)
            if refund_amount < 0:
                return Response({'detail': 'refund_amount cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            refund_amount = None

        # Locked for the duration of this transaction so two concurrent "withdraw"
        # clicks can't both pass the status check before either writes — see
        # BillingCycleViewSet.close() for the same pattern.
        with transaction.atomic():
            enrollment = Enrollment.objects.select_related('student', 'course').select_for_update().get(pk=pk)
            if enrollment.status not in ('ongoing', 'paused'):
                return Response(
                    {'detail': 'Only ongoing or paused enrollments can be withdrawn.'}, status=status.HTTP_400_BAD_REQUEST
                )

            enrollment.status = 'withdrawn'
            enrollment.save(update_fields=['status'])

            detail = f'{enrollment.student.name} — {enrollment.course.name}'
            plan = getattr(enrollment, 'payment_plan', None)
            if plan is not None:
                cancelled = plan.installments.filter(paid_status='pending').update(paid_status='cancelled')
                if refund_amount is not None:
                    plan.refunded_amount = refund_amount
                    plan.refund_note = refund_note
                    plan.save(update_fields=['refunded_amount', 'refund_note'])
                    detail += f' — refunded ₹{refund_amount}'
                if cancelled:
                    detail += f' — {cancelled} pending installment(s) cancelled'

        log_action(request.user, 'enrollment_withdraw', detail, refund_note)
        notify(enrollment.trainer.user, 'enrollment_withdrawn', f'Withdrawn: {detail}', link='/trainer/my-batches')
        notify_admins('enrollment_withdrawn', f'Withdrawn: {detail}', link='/admin/enrollments')
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def pause(self, request, pk=None):
        """Put the enrollment on hold from a given date — see pause_enrollment()."""
        start_date = parse_date(request.data.get('start_date') or '')
        if start_date is None:
            return Response({'detail': 'A valid start_date is required.'}, status=status.HTTP_400_BAD_REQUEST)
        reason = (request.data.get('reason') or '').strip()

        with transaction.atomic():
            # Same lock pattern as withdraw() — two concurrent pause clicks can't
            # both pass the status check before either writes.
            enrollment = Enrollment.objects.select_related('student', 'course').select_for_update().get(pk=pk)
            pause_enrollment(enrollment, start_date, reason, request.user)
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def resume(self, request, pk=None):
        """Resume a paused enrollment as of a given date — see resume_enrollment()."""
        raw_resume_date = request.data.get('resume_date')
        resume_date = parse_date(raw_resume_date) if raw_resume_date else timezone.localdate()
        if resume_date is None:
            return Response({'detail': 'resume_date is not a valid date.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            enrollment = Enrollment.objects.select_related('student', 'course').select_for_update().get(pk=pk)
            # Also lock the trainer's row — same reasoning as transfer()/assign_substitute():
            # two concurrent requests that could each fill this time slot (e.g. a resume
            # racing a new enrollment being created for the same trainer) can't both pass
            # resume_enrollment()'s conflict check before either commits.
            Trainer.objects.select_for_update().get(pk=enrollment.trainer_id)
            resume_enrollment(enrollment, resume_date, request.user)
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'], url_path='edit-resume-date')
    def edit_resume_date(self, request, pk=None):
        """Correct a previously-set resume date — see edit_resume_date() in services.py."""
        raw_resume_date = request.data.get('resume_date')
        new_resume_date = parse_date(raw_resume_date) if raw_resume_date else None
        if new_resume_date is None:
            return Response({'detail': 'A valid resume_date is required.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            enrollment = Enrollment.objects.select_related('student', 'course').select_for_update().get(pk=pk)
            edit_resume_date_service(enrollment, new_resume_date, request.user)
        return Response(self.get_serializer(enrollment).data)

    @action(detail=True, methods=['post'])
    def assign_substitute(self, request, pk=None):
        """Temporarily hand this enrollment's classes to a different trainer
        for a date range — for a short absence, not a permanent handoff (see
        `transfer` for that). See SubstituteAssignment.
        """
        enrollment = self.get_object()
        if enrollment.status != 'ongoing':
            return Response(
                {'detail': 'Only ongoing enrollments can have a substitute assigned.'}, status=status.HTTP_400_BAD_REQUEST
            )

        substitute = Trainer.objects.filter(id=request.data.get('trainer'), status='active').first()
        if substitute is None:
            return Response({'detail': 'Select an active trainer.'}, status=status.HTTP_400_BAD_REQUEST)
        if substitute.id == enrollment.trainer_id:
            return Response(
                {'detail': 'This trainer already teaches this enrollment.'}, status=status.HTTP_400_BAD_REQUEST
            )
        blocker = trainer_assignment_blocker(substitute, student=enrollment.student, course=enrollment.course)
        if blocker:
            return Response({'detail': blocker}, status=status.HTTP_400_BAD_REQUEST)

        # Parsed as real dates, not compared as strings — every other date field in
        # this file goes through parse_date() (see pause()/resume()/edit_resume_date()
        # below); a raw string comparison here only happens to work for well-formed,
        # zero-padded YYYY-MM-DD input, and an unparseable value would otherwise reach
        # SubstituteAssignment.objects.create() below and raise an unhandled 500
        # instead of the clean 400 every other bad-input path in this file returns.
        start_date = parse_date(request.data.get('start_date') or '')
        end_date = parse_date(request.data.get('end_date') or '')
        if start_date is None or end_date is None:
            return Response({'detail': 'A valid start_date and end_date are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if end_date < start_date:
            return Response({'detail': 'end_date cannot be before start_date.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # See the matching lock in transfer() above — same race, same fix.
            Trainer.objects.select_for_update().get(pk=substitute.id)

            # Also re-fetch and lock the enrollment itself — see transfer()'s matching
            # comment for the race this closes (two concurrent assign_substitute calls
            # on the same enrollment, each locking a different substitute's row).
            enrollment = Enrollment.objects.select_related('student', 'course', 'trainer').select_for_update().get(
                pk=enrollment.pk
            )
            if enrollment.status != 'ongoing':
                return Response(
                    {'detail': 'Only ongoing enrollments can have a substitute assigned.'}, status=status.HTTP_400_BAD_REQUEST
                )
            if substitute.id == enrollment.trainer_id:
                return Response(
                    {'detail': 'This trainer already teaches this enrollment.'}, status=status.HTTP_400_BAD_REQUEST
                )

            availability_conflict = find_availability_conflict(
                substitute, enrollment.class_days, enrollment.class_time, enrollment.day_time_overrides,
            )
            if availability_conflict:
                return Response(
                    {'detail': availability_message(substitute, availability_conflict, 'Choose a different trainer or time.')},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            conflict = find_schedule_conflict(
                substitute, enrollment.class_days, enrollment.class_time,
                day_time_overrides=enrollment.day_time_overrides,
                exclude_enrollment_id=enrollment.id, date_range=(start_date, end_date),
            )
            if conflict is not None:
                return Response(
                    {'detail': schedule_conflict_message(substitute, conflict, 'Choose a different trainer or time.')},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            assignment = SubstituteAssignment.objects.create(
                enrollment=enrollment, substitute_trainer=substitute,
                start_date=start_date, end_date=end_date, created_by=request.user,
            )
            log_action(
                request.user, 'substitute_assign',
                f'{enrollment.student.name} — {enrollment.course.name}',
                f'{substitute.name} covering {start_date} to {end_date}',
            )
            notify(
                substitute.user, 'substitute_assigned',
                f'Covering {enrollment.student.name} — {enrollment.course.name}',
                body=f'{start_date} to {end_date}.', link='/trainer/my-batches',
            )
        return Response(SubstituteAssignmentSerializer(assignment).data, status=status.HTTP_201_CREATED)

    def _check_trainer_can_access(self, request, enrollment):
        # Own enrollment, or currently covering it as an active substitute (see
        # trainer_covers_enrollment) — MyStudentsView already surfaces a covered
        # enrollment to the substitute trainer, so report/certificate access should
        # match rather than always 403ing for them.
        if request.user.is_staff or enrollment.trainer_id == request.user.trainer.id:
            return
        if trainer_covers_enrollment(request.user.trainer, enrollment.id):
            return
        raise PermissionDenied('You can only download this for your own students.')

    @action(detail=True, methods=['get'])
    def report(self, request, pk=None):
        enrollment = self.get_object()
        self._check_trainer_can_access(request, enrollment)

        pdf_bytes = render_student_report_pdf(enrollment)
        slug = re.sub(r'[^A-Za-z0-9]+', '-', enrollment.student.name).strip('-').lower()
        filename = f'student-report-{slug}-batch{enrollment.batch_number}.pdf'

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    @action(detail=True, methods=['get'])
    def certificate(self, request, pk=None):
        enrollment = self.get_object()
        self._check_trainer_can_access(request, enrollment)
        if enrollment.status != 'completed':
            return Response(
                {'detail': 'A certificate is only available once this enrollment is completed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pdf_bytes = render_certificate_pdf(enrollment)
        slug = re.sub(r'[^A-Za-z0-9]+', '-', enrollment.student.name).strip('-').lower()
        filename = f'certificate-{slug}-{enrollment.course.name.lower().replace(" ", "-")}.pdf'

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class PaymentInstallmentViewSet(ModelViewSet):
    queryset = PaymentInstallment.objects.select_related('plan__enrollment')
    serializer_class = PaymentInstallmentSerializer
    permission_classes = [IsAdmin]
    http_method_names = ['get', 'post', 'head', 'options']

    def create(self, request, *args, **kwargs):
        # Installments are only ever built by create_payment_plan() when an enrollment
        # is created — PaymentInstallmentSerializer has no writable 'plan' field, so a
        # raw POST here would only ever fail with an IntegrityError. 'post' stays in
        # http_method_names for the mark_paid/revoke actions below.
        raise MethodNotAllowed('POST')

    @action(detail=True, methods=['post'])
    def mark_paid(self, request, pk=None):
        installment = self.get_object()
        installment.paid_status = 'paid'
        installment.paid_date = date.today()
        installment.save(update_fields=['paid_status', 'paid_date'])
        enrollment = installment.plan.enrollment
        log_action(
            request.user, 'installment_mark_paid',
            f'{enrollment.student.name} — installment #{installment.sequence}', f'₹{installment.amount}',
        )
        return Response(PaymentInstallmentSerializer(installment).data)

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        """Undo a mistaken mark_paid — back to pending, no paid_date."""
        installment = self.get_object()
        installment.paid_status = 'pending'
        installment.paid_date = None
        installment.save(update_fields=['paid_status', 'paid_date'])
        enrollment = installment.plan.enrollment
        log_action(
            request.user, 'installment_revoke',
            f'{enrollment.student.name} — installment #{installment.sequence}', f'₹{installment.amount}',
        )
        return Response(PaymentInstallmentSerializer(installment).data)


class SubstituteAssignmentViewSet(ModelViewSet):
    """Admin-facing: create goes through EnrollmentViewSet.assign_substitute
    (needs the conflict check tied to a specific enrollment) — this ViewSet is
    for listing current/upcoming coverage and cancelling one early (DELETE)
    if the original trainer comes back sooner than planned.
    """

    queryset = SubstituteAssignment.objects.select_related(
        'enrollment__student', 'enrollment__course', 'enrollment__trainer', 'substitute_trainer'
    ).order_by('-start_date')
    serializer_class = SubstituteAssignmentSerializer
    permission_classes = [IsAdmin]
    http_method_names = ['get', 'delete', 'head', 'options']

    def get_queryset(self):
        qs = super().get_queryset()
        enrollment_id = self.request.query_params.get('enrollment')
        if enrollment_id:
            qs = qs.filter(enrollment_id=enrollment_id)
        if self.action == 'list':
            # Per the class docstring, this listing is for current/upcoming coverage —
            # an assignment whose end_date has already passed isn't live scheduling
            # info anymore. Without this, the list grows forever (every substitute
            # assignment ever made stays in it) and the frontend's schedule-conflict
            # pre-check and "covering" badge (EnrollmentsPage.jsx) were both treating
            # long-expired coverage as if it were still active. The row itself is never
            # deleted (see the model docstring), so this only affects what's listed by
            # default — retrieve/destroy by id still work on an expired row.
            qs = qs.filter(end_date__gte=timezone.localdate())
        return qs

    def perform_destroy(self, instance):
        log_action(
            self.request.user, 'substitute_cancel',
            f'{instance.enrollment.student.name} — {instance.enrollment.course.name}',
            f'{instance.substitute_trainer.name} — was covering {instance.start_date} to {instance.end_date}',
        )
        instance.delete()


class MyClientEnrollmentsView(APIView):
    """Client-facing: every one of their own students' 1:1 enrollments (not
    collapsed to one "primary" row per student like MyClientStudentsView/
    client_students_with_progress — this is the full list, across every course
    a student has ever been enrolled in). Deliberately excludes
    trainer_rate_per_class/client_rate_per_class — EnrollmentSerializer
    includes those (what we pay the trainer, in particular), which must never
    reach a client — so this builds its own narrow row shape instead of
    reusing that serializer.
    """

    permission_classes = [IsClient]

    def get(self, request):
        enrollments = (
            Enrollment.objects.filter(student__client=request.user.client)
            .select_related('student', 'course', 'trainer')
            .order_by('-start_date')
        )
        return Response([
            {
                'id': e.id,
                'student': e.student_id,
                'student_name': e.student.name,
                'course_name': e.course.name,
                'trainer_name': e.trainer.name,
                'batch_number': e.batch_number,
                'classes_completed': e.classes_completed,
                'classes_total': e.classes_total,
                'status': e.status,
                'start_date': e.start_date,
                'class_time': e.class_time,
                'class_days': e.class_days,
            }
            for e in enrollments
        ])


class MyClientEnrollmentReportView(APIView):
    """Client-facing: download the same progress-report PDF the admin/trainer
    "Download PDF" button produces (render_student_report_pdf), scoped to the
    caller's own students only — enrollment__student__client=request.user.client
    is what keeps this from becoming another client's report; a mismatched or
    B2C enrollment id 404s here rather than ever reaching render_student_report_pdf.
    """

    permission_classes = [IsClient]

    def get(self, request, pk=None):
        enrollment = get_object_or_404(
            Enrollment.objects.select_related('student', 'course'),
            pk=pk, student__client=request.user.client,
        )
        pdf_bytes = render_student_report_pdf(enrollment)
        slug = re.sub(r'[^A-Za-z0-9]+', '-', enrollment.student.name).strip('-').lower()
        filename = f'student-report-{slug}-batch{enrollment.batch_number}.pdf'

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MyClientEnrollmentCertificateView(APIView):
    """Client-facing: download the same completion certificate the admin/trainer
    "Download certificate" button produces (render_certificate_pdf), scoped and
    404-safe the same way as MyClientEnrollmentReportView above. Only available
    once the enrollment is 'completed' — same rule EnrollmentViewSet.certificate
    enforces for admin/trainer."""

    permission_classes = [IsClient]

    def get(self, request, pk=None):
        enrollment = get_object_or_404(
            Enrollment.objects.select_related('student', 'course'),
            pk=pk, student__client=request.user.client,
        )
        if enrollment.status != 'completed':
            return Response(
                {'detail': 'A certificate is only available once this enrollment is completed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pdf_bytes = render_certificate_pdf(enrollment)
        slug = re.sub(r'[^A-Za-z0-9]+', '-', enrollment.student.name).strip('-').lower()
        filename = f'certificate-{slug}-{enrollment.course.name.lower().replace(" ", "-")}.pdf'

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MyStudentsView(ListAPIView):
    """Trainer-facing: their own allocated enrollments, plus anything they're
    currently covering as a substitute (see SubstituteAssignment) — those get
    a `covering_for` name so the frontend can label them distinctly.

    Excludes an archived student's non-completed enrollments — this is the
    single shared source for My Students, the trainer dashboard's weekly
    schedule/"Batches completed" count, and the attendance-marking picker, so
    filtering here removes an archived student from all three at once. A
    student can only be archived once none of their enrollments are ongoing
    (see StudentViewSet.archive), so in practice this only ever hides an
    already-withdrawn batch. A *completed* batch deliberately stays visible
    even after the student is archived — that's the trainer's own history of
    having taught it, and archiving is routine roster housekeeping on the
    admin side that shouldn't retroactively erase it.
    """

    serializer_class = EnrollmentSerializer
    permission_classes = [IsTrainer]

    def _active_substitute_map(self):
        today = timezone.localdate()
        return {
            assignment.enrollment_id: assignment
            for assignment in SubstituteAssignment.objects.filter(
                substitute_trainer=self.request.user.trainer, start_date__lte=today, end_date__gte=today,
            ).select_related('enrollment__trainer')
        }

    def get_queryset(self):
        substitute_enrollment_ids = self._active_substitute_map().keys()
        return (
            Enrollment.objects.select_related('student', 'course', 'trainer', 'payment_plan')
            .prefetch_related('payment_plan__installments', 'demo_class_source')
            .filter(Q(trainer=self.request.user.trainer) | Q(id__in=substitute_enrollment_ids))
            .exclude(Q(student__status='archived') & ~Q(status='completed'))
            # Powers the dashboard's "No recent class" alert without a separate,
            # unbounded /api/attendance/ fetch — see TrainerDashboard.jsx, which used
            # to pull every attendance record this trainer has ever marked just to
            # find each enrollment's most recent one. That broke outright once a
            # trainer's lifetime total passed the API's page size (see api/client.js's
            # unwrapPaginated) — an aggregate here needs one row per enrollment either
            # way, so it never has that problem.
            .annotate(last_class_date=Max('attendance_records__date', filter=Q(attendance_records__status='present')))
            .order_by('-start_date')
        )

    def list(self, request, *args, **kwargs):
        substitute_map = self._active_substitute_map()
        data = []
        for enrollment in self.get_queryset():
            gate = trainer_payment_gate(enrollment)
            if gate == 'hidden':
                continue
            row = self.get_serializer(enrollment).data
            row['payment_blocked'] = gate == 'blocked'
            row['last_class_date'] = enrollment.last_class_date
            if gate == 'blocked':
                row['class_time'] = None
                row['class_days'] = ''
                row['day_time_overrides'] = {}
            if enrollment.id in substitute_map:
                assignment = substitute_map[enrollment.id]
                row['covering_for'] = assignment.enrollment.trainer.name
                row['covering_until'] = assignment.end_date
            data.append(row)
        return Response(data)


class AdminScheduleView(APIView):
    """Admin-facing: every ongoing enrollment's class slots, plus every upcoming
    scheduled demo class, across *every* trainer in one flat list — unlike
    WeeklyScheduleGrid on the trainer detail page, which only ever shows one
    trainer's own schedule. Powers the admin Schedule page's cross-trainer view.

    Returns a dedicated, already-flattened shape (one row per enrollment x class day,
    using effective_time_for_day() for any day_time_overrides) rather than the raw
    enrollment list the frontend would otherwise have to fetch-all-and-expand itself —
    keeps the payload small and leaves out rate/billing fields this view has no use for.
    """

    permission_classes = [IsAdmin]

    def get(self, request):
        from demo_classes.models import DemoClass

        rows = []
        enrollments = (
            Enrollment.objects.filter(status='ongoing').exclude(class_days='')
            .select_related('student', 'course', 'trainer')
        )
        for enrollment in enrollments:
            for day in enrollment.class_days.split(','):
                effective_time = enrollment.effective_time_for_day(day)
                if not effective_time:
                    continue
                rows.append({
                    'trainer_id': enrollment.trainer_id,
                    'trainer_name': enrollment.trainer.name,
                    'student_name': enrollment.student.name,
                    'course_name': enrollment.course.name,
                    'day': day,
                    'time': effective_time.strftime('%H:%M:%S'),
                    'is_demo': False,
                })

        today = timezone.localdate()
        # Same "still undecided, not yet passed" filter as WeeklyScheduleGrid's own
        # buildScheduleGrid() on the trainer detail page.
        demo_classes = (
            DemoClass.objects.filter(status='scheduled', date__gte=today)
            .select_related('student', 'course', 'trainer')
        )
        for demo in demo_classes:
            if not demo.time:
                continue
            rows.append({
                'trainer_id': demo.trainer_id,
                'trainer_name': demo.trainer.name,
                'student_name': demo.student.name,
                'course_name': demo.course.name,
                # DAYS_OF_WEEK is MON..SUN, the same order as date.weekday() (Monday=0),
                # so indexing it directly gives the right code — no separate lookup table.
                'day': DAYS_OF_WEEK[demo.date.weekday()],
                'time': demo.time.strftime('%H:%M:%S'),
                'is_demo': True,
                'date': demo.date.isoformat(),
            })

        return Response(rows)
