from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from students.models import Student

from .models import DAYS_OF_WEEK, Enrollment, PaymentInstallment, PaymentPlan, SubstituteAssignment
from .services import (
    availability_message,
    create_payment_plan,
    find_availability_conflict,
    find_schedule_conflict,
    recalculate_payment_plan,
    schedule_conflict_message,
    sync_enrollment_status_after_classes_total_change,
    total_amount_for_discount,
    trainer_assignment_blocker,
    upfront_payment_for,
)


class SubstituteAssignmentSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='enrollment.student.name', read_only=True)
    course_name = serializers.CharField(source='enrollment.course.name', read_only=True)
    original_trainer_name = serializers.CharField(source='enrollment.trainer.name', read_only=True)
    substitute_trainer_name = serializers.CharField(source='substitute_trainer.name', read_only=True)

    class Meta:
        model = SubstituteAssignment
        fields = [
            'id', 'enrollment', 'student_name', 'course_name', 'original_trainer_name',
            'substitute_trainer', 'substitute_trainer_name', 'start_date', 'end_date', 'created_at',
        ]
        read_only_fields = ['created_at']


class PaymentInstallmentSerializer(serializers.ModelSerializer):
    # Whether the parent should be asked to pay this now — mirrors the milestone check
    # used for the dashboard's "installments due" alert (billing/services.py) and the
    # trainer payment gate (enrollments/services.py trainer_payment_gate), so the
    # admin-facing student profile can show the same due/not-due distinction.
    is_due = serializers.SerializerMethodField()

    class Meta:
        model = PaymentInstallment
        fields = ['id', 'sequence', 'due_at_classes', 'amount', 'paid_status', 'paid_date', 'is_due']

    def get_is_due(self, obj):
        return obj.due_at_classes is None or obj.plan.enrollment.classes_completed >= obj.due_at_classes - 1


class PaymentPlanSerializer(serializers.ModelSerializer):
    plan_type_display = serializers.CharField(source='get_plan_type_display', read_only=True)
    installments = PaymentInstallmentSerializer(many=True, read_only=True)

    class Meta:
        model = PaymentPlan
        fields = [
            'id', 'plan_type', 'plan_type_display', 'total_amount', 'installments',
            'refunded_amount', 'refund_note',
        ]


class EnrollmentSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.name', read_only=True)
    # Lets the frontend decide things like "show a refund field" (B2C-only) without
    # needing the whole student list loaded just to look this one flag up — see
    # EnrollmentsPage.jsx's withdraw modal.
    student_source_type = serializers.CharField(source='student.source_type', read_only=True)
    course_name = serializers.CharField(source='course.name', read_only=True)
    trainer_name = serializers.CharField(source='trainer.name', read_only=True)
    # Per-day exceptions to class_time — see Enrollment.day_time_overrides. A plain
    # DictField(child=TimeField()) (not the model's raw JSONField) so each value is
    # validated/parsed as a real time the same way class_time is, and keys are checked
    # against the resolved class_days in validate() below.
    day_time_overrides = serializers.DictField(child=serializers.TimeField(), required=False)

    # Write-only, B2C-only payment plan input — see create(). Never serialized back out
    # of this endpoint (MyStudentsView reuses this serializer for trainers, who shouldn't
    # see billing data — see PaymentPlanSerializer usage in students/views.py instead).
    # The total course fee and upfront (first) installment are never taken from the
    # client as raw amounts — only a discount percentage is, and the actual rupee
    # figures are always computed server-side from the course rate. See
    # total_amount_for_discount() / upfront_payment_for().
    payment_type = serializers.ChoiceField(choices=PaymentPlan.PLAN_CHOICES, write_only=True, required=False)
    # Percentage discount off the course's standard price (rate_per_class x total_classes),
    # capped at 15 — the most this business ever discounts a B2C course fee.
    discount_percent = serializers.DecimalField(
        max_digits=5, decimal_places=2, write_only=True, required=False, default=Decimal('0.00'),
        min_value=Decimal('0'), max_value=Decimal('15'),
    )

    current_pause_start = serializers.SerializerMethodField()
    # The end_date of this enrollment's most recently closed pause — i.e. the date it
    # was last resumed, or None if it's never been paused/resumed. Lets the frontend
    # know whether there's a resume date to correct (see EnrollmentViewSet.
    # edit_resume_date) and what to prefill that form with.
    last_resume_date = serializers.SerializerMethodField()
    # Traceability back to the demo class that led to this enrollment, if any — see
    # demo_classes.models.DemoClass.enrollment (a plain FK, not OneToOne, so this
    # takes the first match; in practice DemoClassViewSet.enroll() only ever creates
    # one enrollment per demo, so there's never more than one).
    demo_source_date = serializers.SerializerMethodField()
    # Most recent 'present' Attendance date — comes from the `last_class_date` queryset
    # annotation on EnrollmentViewSet (see get_queryset()); None wherever that annotation
    # isn't present (e.g. the single-object serialization in demo_classes' enroll()).
    last_class_date = serializers.SerializerMethodField()

    class Meta:
        model = Enrollment
        fields = [
            'id', 'student', 'student_name', 'student_source_type', 'course', 'course_name', 'trainer', 'trainer_name',
            'batch_number', 'classes_completed', 'classes_total', 'start_date', 'status',
            'current_pause_start', 'last_resume_date', 'demo_source_date', 'last_class_date', 'class_time', 'class_days',
            'day_time_overrides', 'payment_type',
            'discount_percent', 'trainer_rate_per_class', 'client_rate_per_class',
        ]
        read_only_fields = ['batch_number', 'classes_completed', 'status']
        extra_kwargs = {
            'class_time': {'required': True, 'allow_null': False},
            'class_days': {'required': True},
            # Not required on create — create() always stamps it to today regardless of
            # what's sent (see create()). Writable so it can be corrected afterward.
            'start_date': {'required': False},
        }

    def get_current_pause_start(self, obj):
        if obj.status != 'paused':
            return None
        open_pause = obj.pauses.filter(end_date__isnull=True).order_by('-start_date').first()
        return open_pause.start_date if open_pause else None

    def get_last_resume_date(self, obj):
        closed_pause = obj.pauses.filter(end_date__isnull=False).order_by('-start_date').first()
        return closed_pause.end_date if closed_pause else None

    def get_demo_source_date(self, obj):
        # list(...) (not .first()) so this reads from prefetch_related('demo_class_source')
        # on the callers' querysets (EnrollmentViewSet, MyStudentsView) instead of running
        # one extra query per row — .first() would re-query and bypass that cache.
        sources = list(obj.demo_class_source.all())
        return sources[0].date if sources else None

    def get_last_class_date(self, obj):
        return getattr(obj, 'last_class_date', None)

    def validate_class_days(self, value):
        days = [d.strip().upper() for d in value.split(',') if d.strip()]
        if not days:
            raise serializers.ValidationError('Select at least one class day.')
        invalid = [d for d in days if d not in DAYS_OF_WEEK]
        if invalid:
            raise serializers.ValidationError(f'Invalid day(s): {", ".join(invalid)}. Use {", ".join(DAYS_OF_WEEK)}.')
        return ','.join(d for d in DAYS_OF_WEEK if d in days)

    def validate(self, attrs):
        # Reassigning the trainer on an existing enrollment has to go through
        # EnrollmentViewSet.transfer() — that's the only place that clears a stale
        # trainer_rate_per_class override (so the new trainer isn't silently paid the
        # old trainer's rate) and notifies both trainers. A plain PATCH changing this
        # field would skip both, so it's blocked here rather than just at create time.
        if (
            self.instance is not None
            and 'trainer' in attrs
            and attrs['trainer'].id != self.instance.trainer_id
        ):
            raise serializers.ValidationError(
                {'trainer': 'Use the Transfer action to reassign this enrollment to a different trainer.'}
            )

        trainer = attrs.get('trainer') or getattr(self.instance, 'trainer', None)
        course = attrs.get('course') or getattr(self.instance, 'course', None)
        student = attrs.get('student') or getattr(self.instance, 'student', None)
        if trainer:
            blocker = trainer_assignment_blocker(trainer, student=student, course=course)
            if blocker:
                raise serializers.ValidationError(blocker)

        # Block double-booking a trainer at the same day/time — the same check already
        # applied to Transfer and Substitute (see EnrollmentViewSet), just also enforced
        # here so a brand-new enrollment or a schedule edit can't create the clash in the
        # first place.
        class_time = attrs.get('class_time') or getattr(self.instance, 'class_time', None)
        class_days = attrs.get('class_days') or getattr(self.instance, 'class_days', None)
        day_time_overrides = attrs.get('day_time_overrides')
        if day_time_overrides is None:
            day_time_overrides = getattr(self.instance, 'day_time_overrides', None)
        if day_time_overrides and class_days:
            invalid = set(day_time_overrides) - set(class_days.split(','))
            if invalid:
                raise serializers.ValidationError(
                    {'day_time_overrides': f'{", ".join(sorted(invalid))} not in class_days.'}
                )
        if trainer and class_time and class_days:
            availability_conflict = find_availability_conflict(trainer, class_days, class_time, day_time_overrides)
            if availability_conflict:
                raise serializers.ValidationError(
                    availability_message(trainer, availability_conflict, 'Choose a different time or trainer.')
                )

            conflict = find_schedule_conflict(
                trainer, class_days, class_time, day_time_overrides=day_time_overrides,
                exclude_enrollment_id=self.instance.id if self.instance else None,
            )
            if conflict is not None:
                raise serializers.ValidationError(
                    schedule_conflict_message(trainer, conflict, 'Choose a different time or trainer.')
                )

        # start_date defaults to "today" at creation time (see create()) — often wrong
        # when an enrollment is entered into the system after classes already started
        # (backdated data entry). Allow correcting it afterward, but not past the first
        # class actually recorded, which would make attendance predate the enrollment.
        start_date = attrs.get('start_date')
        if start_date and self.instance is not None:
            first_attendance = self.instance.attendance_records.order_by('date').first()
            if first_attendance and start_date > first_attendance.date:
                raise serializers.ValidationError(
                    f"Start date can't be after the first recorded class ({first_attendance.date})."
                )

        # The batch count can be edited after creation (e.g. correcting a typo, or
        # extending a batch), but never below classes already taught — that would make
        # classes_completed exceed classes_total, which the attendance-marking checks
        # (see attendance/views.py) treat as "enrollment complete."
        if self.instance is not None and 'classes_total' in attrs and attrs['classes_total'] < self.instance.classes_completed:
            raise serializers.ValidationError(
                f'Batch count can\'t be less than the {self.instance.classes_completed} classes already completed.'
            )

        # Earnings/invoices are calculated by grouping live Attendance rows by
        # enrollment.course, not a rate snapshotted per-session — so changing the course
        # after any class has already been taught would retroactively re-bill those past
        # sessions at the new course's rate. Only allow it before the enrollment starts.
        if (
            self.instance is not None
            and 'course' in attrs
            and attrs['course'] != self.instance.course
            and self.instance.classes_completed > 0
        ):
            raise serializers.ValidationError(
                'This enrollment already has classes recorded, so its course can no longer be changed.'
            )

        # trainer_rate_per_class/client_rate_per_class stay freely editable at any time —
        # client_totals()/trainer_totals_for_range() read them live for every attendance
        # row in range (an enrollment-specific override that wins over everything else,
        # see their docstrings), not a per-class snapshot, so a correction here reprices
        # every class already taught in the enrollment's *current, still-open* cycle too.
        # That's fine: nothing in an open cycle has been paid/invoiced yet. A closed
        # cycle's Payout/ClientInvoice/CycleRevenueSnapshot rows are frozen permanently
        # at close time and are never recomputed from the enrollment again — the only way
        # to revisit a closed cycle's numbers at all is BillingCycleViewSet.reopen(),
        # which already refuses once anything from it has been paid/received. Blocking
        # the edit here too would be redundant with that check and, worse, would lock the
        # rate forever on any enrollment that has ever lived past a single cycle boundary,
        # even once every cycle it ever touched is long closed and irrelevant.

        student = attrs.get('student') or getattr(self.instance, 'student', None)

        client_rate_per_class = attrs.get('client_rate_per_class')
        if client_rate_per_class is not None and (student is None or student.source_type != 'B2B'):
            raise serializers.ValidationError('Client rate is only valid for B2B students.')

        payment_type = attrs.get('payment_type')
        # Payment plan fields are only meaningful — and only required — when creating a
        # new B2C enrollment. An update (e.g. editing class_time) shouldn't have to
        # resend them just because the student happens to be B2C.
        if self.instance is None and student and student.source_type == 'B2C':
            if not payment_type:
                raise serializers.ValidationError('B2C enrollments require: payment_type.')
            if not course:
                raise serializers.ValidationError('Select a course to set up the payment plan.')
            if not course.rate_per_class:
                raise serializers.ValidationError(
                    f'{course.name} has no B2C rate set — set one on the Courses page first.'
                )

            classes_total = attrs.get('classes_total') or course.total_classes
            discount_percent = attrs.get('discount_percent') or Decimal('0.00')
            total_amount = total_amount_for_discount(course, classes_total, discount_percent)

            upfront = upfront_payment_for(payment_type, total_amount, classes_total)
            if upfront > total_amount:
                raise serializers.ValidationError(
                    f'This plan requires ₹{upfront} upfront (before class 1), which is more than the '
                    f'discounted total course fee of ₹{total_amount}.'
                )
        elif payment_type and (student is None or student.source_type != 'B2C'):
            raise serializers.ValidationError('Payment plan fields are only valid for B2C students.')

        return attrs

    def create(self, validated_data):
        payment_type = validated_data.pop('payment_type', None)
        discount_percent = validated_data.pop('discount_percent', None) or Decimal('0.00')

        if not validated_data.get('classes_total'):
            validated_data['classes_total'] = validated_data['course'].total_classes

        # Both rates default to the trainer's/client's current rate for this course when
        # not explicitly overridden on the form. Not a mere display snapshot — see the
        # model field comments — this is the actual rate billing/payout math will use for
        # every class taught on this enrollment, which is exactly why validate() blocks
        # editing it again once classes_completed > 0.
        if validated_data.get('trainer_rate_per_class') is None:
            validated_data['trainer_rate_per_class'] = validated_data['trainer'].rate_for(validated_data['course'])
        if validated_data['student'].source_type == 'B2B' and validated_data.get('client_rate_per_class') is None:
            client = validated_data['student'].client
            if client is not None:
                validated_data['client_rate_per_class'] = client.rate_for(validated_data['course'])

        # Locked for the duration of this transaction so two concurrent enrollment
        # creations for the same student can't both read the same existing count and
        # be assigned the same batch_number — there's no existing Enrollment row to
        # lock when this is the student's first enrollment in the course, so the lock
        # is taken on the Student row itself, serializing creates for that student.
        with transaction.atomic():
            Student.objects.select_for_update().get(pk=validated_data['student'].pk)
            existing = Enrollment.objects.filter(
                student=validated_data['student'], course=validated_data['course']
            ).count()
            validated_data['batch_number'] = existing + 1
            validated_data['start_date'] = timezone.localdate()

            enrollment = super().create(validated_data)

        if payment_type:
            total_amount = total_amount_for_discount(enrollment.course, enrollment.classes_total, discount_percent)
            create_payment_plan(enrollment, payment_type, total_amount, discount_percent)

        return enrollment

    def update(self, instance, validated_data):
        new_course = validated_data.get('course')
        if new_course and new_course != instance.course:
            validated_data.setdefault('classes_total', new_course.total_classes)

        new_classes_total = validated_data.get('classes_total')
        if new_classes_total is not None and new_classes_total != instance.classes_total:
            old_classes_total = instance.classes_total
            plan = getattr(instance, 'payment_plan', None)
            user = self.context['request'].user
            with transaction.atomic():
                if plan is not None:
                    recalculate_payment_plan(plan, new_course or instance.course, new_classes_total, user)
                updated = super().update(instance, validated_data)
                sync_enrollment_status_after_classes_total_change(updated, old_classes_total, new_classes_total, user)
                return updated

        return super().update(instance, validated_data)
