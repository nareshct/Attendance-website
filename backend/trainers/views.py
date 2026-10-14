from decimal import Decimal

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Count, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from rest_framework import filters, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from audit.services import log_action
from billing.models import BillingCycle, Payout
from billing.serializers import PayoutSerializer
from billing.services import (
    AlreadyDecidedCycleMismatch,
    current_cycle_summary,
    get_or_create_cycle,
    settle_trainer_current_cycle,
)
from config.models import AuthToken
from config.permissions import IsAdmin, IsTrainer
from students.models import Student

from .models import Trainer, TrainerCourseRate
from .serializers import TrainerCourseRateSerializer, TrainerSerializer
from .services import get_archive_blockers


class TrainerViewSet(ModelViewSet):
    serializer_class = TrainerSerializer
    permission_classes = [IsAdmin]
    # ?search= matches name OR trainer_id OR place (case-insensitive substring) — mirrors
    # TrainersPage.jsx's search box, now run server-side so it covers every trainer, not
    # just whichever page happens to be loaded.
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'trainer_id', 'place']
    # No DELETE — trainers are only ever archived (see archive/unarchive below), never
    # hard-deleted, so their attendance/payout history can never be lost.
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']

    def get_queryset(self):
        # prefetch_related('course_rates') because TrainerSerializer nests every trainer's
        # course-rate overrides — without it, listing trainers triggers one extra query per
        # row (same class of bug as StudentViewSet's client_name, see reports/scale_audit.py).
        # active_student_count is annotated for the same reason.
        #
        # pending_payout_amount is a Subquery rather than a second Sum/Count folded into
        # this same .annotate() — aggregating over two different reverse relations
        # (enrollments vs payouts) in one annotate() call multiplies rows before
        # aggregating (Django's multi-relation fan-out), which would silently inflate
        # active_student_count. A Subquery is independent of the outer join, so it
        # sidesteps that entirely — see ClientViewSet.get_queryset() for the same pattern.
        pending_payouts = (
            Payout.objects.filter(trainer=OuterRef('pk'), paid_status='pending')
            .order_by().values('trainer').annotate(total=Sum('total_amount')).values('total')
        )
        qs = Trainer.objects.all().order_by('name').prefetch_related('course_rates', 'qualified_courses', 'languages').annotate(
            active_student_count=Count('enrollments', filter=Q(enrollments__status='ongoing')),
            pending_payout_amount=Coalesce(Subquery(pending_payouts), Decimal('0.00')),
        )
        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param)
        course_param = self.request.query_params.get('course')
        if course_param:
            # Exists(), not a direct qualified_courses__id filter — joining straight
            # against qualified_courses here would multiply rows before the
            # active_student_count annotation aggregates, the same fan-out bug the
            # pending_payout_amount Subquery above already avoids. A trainer with no
            # qualified_courses set at all is unrestricted (matches every course — see
            # the model field comment), hence the OR on has_no_qualified_courses.
            has_this_course = Trainer.objects.filter(pk=OuterRef('pk'), qualified_courses__id=course_param)
            has_no_qualified_courses = Trainer.objects.filter(pk=OuterRef('pk'), qualified_courses__isnull=True)
            qs = qs.filter(Q(pk__in=Subquery(has_this_course.values('pk'))) | Q(pk__in=Subquery(has_no_qualified_courses.values('pk'))))
        # Same Exists()/Subquery fan-out-avoidance pattern as the course filter above —
        # TrainersPage.jsx's Language filter. A trainer with no languages set is
        # unrestricted (matches every language — see the model field comment), hence the
        # OR on has_no_languages, same as the qualified_courses case.
        language_param = self.request.query_params.get('language')
        if language_param:
            has_this_language = Trainer.objects.filter(pk=OuterRef('pk'), languages__id=language_param)
            has_no_languages_filter = Trainer.objects.filter(pk=OuterRef('pk'), languages__isnull=True)
            qs = qs.filter(Q(pk__in=Subquery(has_this_language.values('pk'))) | Q(pk__in=Subquery(has_no_languages_filter.values('pk'))))
        # Restricts to trainers who share a language with this student (see
        # Trainer.shares_language_with()) — same Exists()/Subquery fan-out-avoidance
        # pattern as the course filter above. A student with no languages set imposes no
        # restriction, same as a trainer with no languages set being unrestricted.
        student_param = self.request.query_params.get('student')
        if student_param:
            student = Student.objects.filter(pk=student_param).first()
            student_language_ids = list(student.languages.values_list('id', flat=True)) if student else []
            if student_language_ids:
                has_shared_language = Trainer.objects.filter(pk=OuterRef('pk'), languages__id__in=student_language_ids)
                has_no_languages = Trainer.objects.filter(pk=OuterRef('pk'), languages__isnull=True)
                qs = qs.filter(Q(pk__in=Subquery(has_shared_language.values('pk'))) | Q(pk__in=Subquery(has_no_languages.values('pk'))))
        return qs

    def perform_create(self, serializer):
        trainer = serializer.save()
        log_action(
            self.request.user, 'trainer_create', trainer.name,
            f'{trainer.trainer_id} — default rate ₹{trainer.default_rate_per_class}/class',
        )

    def perform_update(self, serializer):
        old_name = serializer.instance.name
        old_rate = serializer.instance.default_rate_per_class
        trainer = serializer.save()
        detail_parts = []
        if old_name != trainer.name:
            detail_parts.append(f'name {old_name} → {trainer.name}')
        if old_rate != trainer.default_rate_per_class:
            # See TrainerCourseRateViewSet's create/update for the per-course override
            # equivalent — this covers the flat default_rate_per_class only.
            detail_parts.append(f'default rate ₹{old_rate} → ₹{trainer.default_rate_per_class}')
        if detail_parts:
            log_action(self.request.user, 'trainer_edit', trainer.name, '; '.join(detail_parts))

    @action(detail=True, methods=['get'], url_path='archive-blockers')
    def archive_blockers(self, request, pk=None):
        """Everything still tying this trainer to active/unresolved work — the
        frontend fetches this to build the archive warning checklist, and
        `archive()` below re-checks the same thing server-side so it can't be
        bypassed by calling the API directly."""
        trainer = self.get_object()
        return Response(get_archive_blockers(trainer))

    @action(detail=True, methods=['post'], url_path='settle-current-cycle')
    def settle_current_cycle(self, request, pk=None):
        """Materializes this trainer's still-open current cycle into a real,
        immediately payable Payout row — see billing.services.settle_trainer_
        current_cycle. Resolves the 'current_cycle_earnings' archive blocker
        without waiting for the shared cycle to close for every trainer."""
        trainer = self.get_object()
        try:
            payout = settle_trainer_current_cycle(trainer)
        except AlreadyDecidedCycleMismatch as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if payout is None:
            return Response({'detail': 'No unpaid current-cycle earnings to settle.'}, status=status.HTTP_400_BAD_REQUEST)
        log_action(request.user, 'payout_settle_current_cycle', f'{trainer.name} — {payout.cycle}', f'₹{payout.total_amount}')
        return Response(PayoutSerializer(payout).data)

    @action(detail=True, methods=['post'])
    def archive(self, request, pk=None):
        trainer = self.get_object()
        blockers = get_archive_blockers(trainer)
        if any(blockers.values()):
            return Response(
                {
                    'detail': 'This trainer still has ongoing batches/enrollments, pending attendance '
                    'requests, or pending payouts — resolve them first.',
                    'blockers': blockers,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        trainer.status = 'archived'
        trainer.save(update_fields=['status'])
        # is_active=False both blocks a future login (authenticate()) and immediately
        # invalidates any session/token they're already logged in with (DRF's
        # TokenAuthentication rejects inactive users on every request) — an archived
        # trainer loses access right away, not just on their next login attempt.
        trainer.user.is_active = False
        trainer.user.save(update_fields=['is_active'])
        log_action(request.user, 'trainer_archive', trainer.name)
        return Response(TrainerSerializer(trainer).data)

    @action(detail=True, methods=['post'])
    def unarchive(self, request, pk=None):
        trainer = self.get_object()
        trainer.status = 'active'
        trainer.save(update_fields=['status'])
        trainer.user.is_active = True
        trainer.user.save(update_fields=['is_active'])
        log_action(request.user, 'trainer_unarchive', trainer.name)
        return Response(TrainerSerializer(trainer).data)

    @action(detail=True, methods=['post'], url_path='reset-password')
    def reset_password(self, request, pk=None):
        trainer = self.get_object()
        new_password = request.data.get('new_password')
        if not new_password:
            return Response({'detail': 'new_password is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            validate_password(new_password, user=trainer.user)
        except ValidationError as exc:
            return Response({'detail': ' '.join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        trainer.user.set_password(new_password)
        trainer.user.save(update_fields=['password'])
        # Kill every session (every device's token) the trainer is currently logged in
        # with — an admin-triggered reset (e.g. after a leaked password) should cut off
        # existing access immediately, not just block the old password going forward.
        # They'll get a fresh token on their next login (AuthToken.objects.create in
        # LoginView — see AuthToken's docstring for why it's one row per login).
        AuthToken.objects.filter(user=trainer.user).delete()
        log_action(request.user, 'trainer_reset_password', trainer.name)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['get'], url_path='current-cycle')
    def current_cycle(self, request, pk=None):
        """Admin-facing: live totals for every one of this trainer's still-open
        cycles, ahead of each closing into a Payout — not just today's. Normally
        there's only ever one open cycle (today's), but an older one is left
        'open' if nobody closed it before the next one started; without checking
        every open cycle here, that stale one's real earnings would silently
        never show up on this page even though nothing has been paid out for it.
        """
        trainer = self.get_object()
        # Guarantees today's cycle exists as a row even if nothing has touched it yet
        # today — current_cycle_summary(trainer) (no cycle= arg) used to do this
        # implicitly on every call; querying every open cycle by hand below doesn't,
        # so this replaces that guarantee explicitly.
        get_or_create_cycle()
        # Newest first — the actual "current" (today's) cycle always has the latest
        # cycle_start of any open cycle (a stale, never-closed one is always older),
        # so this keeps it pinned to the top with any forgotten older cycles trailing
        # after it, in the same newest-first order as the closed Payout rows below.
        open_cycles = BillingCycle.objects.filter(status='open').order_by('-cycle_start')
        return Response([current_cycle_summary(trainer, cycle=c) for c in open_cycles])


class MyTrainerProfileView(APIView):
    """Trainer-facing: their own profile. TrainerSerializer is safe to reuse
    directly here — it only carries the trainer's own rate/course-rate data
    (no client billing or margin figures mixed in), same reasoning as
    MyClientProfileView (clients/views.py)."""

    permission_classes = [IsTrainer]

    def get(self, request):
        return Response(TrainerSerializer(request.user.trainer).data)


class TrainerCourseRateViewSet(ModelViewSet):
    queryset = TrainerCourseRate.objects.select_related('trainer', 'course').all()
    serializer_class = TrainerCourseRateSerializer
    permission_classes = [IsAdmin]

    def get_queryset(self):
        qs = super().get_queryset()
        trainer_id = self.request.query_params.get('trainer')
        if trainer_id:
            if not trainer_id.isdigit():
                raise DRFValidationError({'trainer': 'Invalid trainer filter.'})
            qs = qs.filter(trainer_id=trainer_id)
        return qs

    def perform_create(self, serializer):
        rate = serializer.save()
        log_action(
            self.request.user, 'trainer_course_rate_create',
            f'{rate.trainer.name} — {rate.course.name}', f'₹{rate.rate_per_class}/class',
        )

    def perform_update(self, serializer):
        old_rate = serializer.instance.rate_per_class
        rate = serializer.save()
        if old_rate != rate.rate_per_class:
            log_action(
                self.request.user, 'trainer_course_rate_edit',
                f'{rate.trainer.name} — {rate.course.name}', f'₹{old_rate} → ₹{rate.rate_per_class}',
            )

    def perform_destroy(self, instance):
        log_action(
            self.request.user, 'trainer_course_rate_delete',
            f'{instance.trainer.name} — {instance.course.name}', f'₹{instance.rate_per_class}/class',
        )
        instance.delete()
