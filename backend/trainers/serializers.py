from datetime import datetime

from django.contrib.auth.models import User
from rest_framework import serializers

from courses.models import Course
from languages.models import Language

from .models import Trainer, TrainerCourseRate

_VALID_DAYS = {'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'}


class TrainerCourseRateSerializer(serializers.ModelSerializer):
    course_name = serializers.CharField(source='course.name', read_only=True)

    class Meta:
        model = TrainerCourseRate
        fields = ['id', 'trainer', 'course', 'course_name', 'rate_per_class']


class TrainerCourseRateInputSerializer(serializers.Serializer):
    """Used only nested inside TrainerSerializer.create() — no `trainer` yet."""

    course = serializers.PrimaryKeyRelatedField(queryset=Course.objects.all())
    rate_per_class = serializers.DecimalField(max_digits=8, decimal_places=2)


class TrainerSerializer(serializers.ModelSerializer):
    username = serializers.CharField(write_only=True, required=False)
    password = serializers.CharField(write_only=True, required=False, style={'input_type': 'password'})
    # The trainer's own recovery email (see config.views.UpdateEmailView) — lives on the
    # linked User, not Trainer itself, same reasoning as MeView's email field.
    email = serializers.CharField(source='user.email', read_only=True)
    course_rates = TrainerCourseRateSerializer(many=True, read_only=True)
    rates = TrainerCourseRateInputSerializer(many=True, write_only=True, required=False)
    qualified_courses = serializers.PrimaryKeyRelatedField(many=True, queryset=Course.objects.all(), required=False)
    qualified_course_names = serializers.SerializerMethodField()
    languages = serializers.PrimaryKeyRelatedField(many=True, queryset=Language.objects.all(), required=False)
    language_names = serializers.SerializerMethodField()
    # Annotated on TrainerViewSet.get_queryset() — fall back to a live query for callers
    # that build a Trainer instance outside that queryset (e.g. serializer.save() in create()).
    active_student_count = serializers.SerializerMethodField()
    payout_pending = serializers.SerializerMethodField()
    enrollment_rate_overrides = serializers.SerializerMethodField()

    class Meta:
        model = Trainer
        fields = [
            'id', 'trainer_id', 'name', 'phone_number', 'place', 'status', 'default_rate_per_class',
            'username', 'password', 'email', 'course_rates', 'rates', 'qualified_courses',
            'qualified_course_names', 'languages', 'language_names', 'availability',
            'active_student_count', 'payout_pending', 'enrollment_rate_overrides',
        ]
        read_only_fields = ['trainer_id', 'status']

    def validate_availability(self, value):
        for day, windows in value.items():
            if day not in _VALID_DAYS:
                raise serializers.ValidationError(f'Invalid day "{day}". Use {", ".join(sorted(_VALID_DAYS))}.')
            if not isinstance(windows, list):
                raise serializers.ValidationError(f'{day}: expected a list of [start, end] time ranges.')
            for window in windows:
                if not (isinstance(window, list) and len(window) == 2):
                    raise serializers.ValidationError(f'{day}: each window must be a [start, end] pair.')
                start, end = window
                try:
                    start_time = datetime.strptime(start, '%H:%M').time()
                    end_time = datetime.strptime(end, '%H:%M').time()
                except (ValueError, TypeError):
                    raise serializers.ValidationError(f'{day}: times must be in HH:MM format.')
                if start_time >= end_time:
                    raise serializers.ValidationError(f'{day}: start time must be before end time.')
        return value

    def get_qualified_course_names(self, obj):
        return [c.name for c in obj.qualified_courses.all()]

    def get_language_names(self, obj):
        return [lang.name for lang in obj.languages.all()]

    def get_active_student_count(self, obj):
        if isinstance(getattr(obj, 'active_student_count', None), int):
            return obj.active_student_count
        return obj.enrollments.filter(status__in=['ongoing', 'paused']).count()

    def get_payout_pending(self, obj):
        """Unpaid closed-cycle payouts only — deliberately excludes the live, still-open
        current cycle, since that amount isn't due yet (a cycle has to close before it
        becomes an actual Payout an admin can mark paid)."""
        from decimal import Decimal

        from django.db.models import Sum

        pending_closed = getattr(obj, 'pending_payout_amount', None)
        if pending_closed is None:
            pending_closed = obj.payouts.filter(paid_status='pending').aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00')
        return pending_closed

    def get_enrollment_rate_overrides(self, obj):
        """Ongoing/paused enrollments where trainer_rate_per_class was set to
        something other than this trainer's normal rate_for(course) at
        enrollment time — a one-off rate for that specific enrollment, distinct
        from both the flat default and any course-wide TrainerCourseRate.

        Skipped on the trainer list endpoint — nothing there renders this, and
        computing it per row would mean a query per trainer (plus one more per
        that trainer's enrollment, since rate_for() doesn't use the prefetched
        course_rates cache). Only the single-trainer views (admin detail page,
        my-trainer-profile) pay that cost, which is bounded by one trainer's
        own enrollment count.
        """
        if self.context.get('view') and getattr(self.context['view'], 'action', None) == 'list':
            return []
        overrides = []
        enrollments = obj.enrollments.filter(status__in=['ongoing', 'paused']).select_related('student', 'course')
        for enrollment in enrollments:
            if enrollment.trainer_rate_per_class is None:
                continue
            if enrollment.trainer_rate_per_class == obj.rate_for(enrollment.course):
                continue
            overrides.append({
                'enrollment': enrollment.id,
                'student_name': enrollment.student.name,
                'course_name': enrollment.course.name,
                'batch_number': enrollment.batch_number,
                'rate_per_class': enrollment.trainer_rate_per_class,
            })
        return overrides

    def create(self, validated_data):
        username = validated_data.pop('username', None)
        password = validated_data.pop('password', None)
        rates = validated_data.pop('rates', [])
        # Trainer.objects.create() can't take a many-to-many field as a kwarg — has to
        # be .set() after the row exists, same as DRF's own default create() would do.
        qualified_courses = validated_data.pop('qualified_courses', [])
        languages = validated_data.pop('languages', [])

        if not username or not password:
            raise serializers.ValidationError(
                {'username': 'username and password are required to onboard a trainer.'}
            )
        if validated_data.get('default_rate_per_class') is None:
            raise serializers.ValidationError(
                {'default_rate_per_class': 'A default rate per class is required.'}
            )
        if User.objects.filter(username=username).exists():
            raise serializers.ValidationError({'username': 'A user with this username already exists.'})

        user = User.objects.create_user(username=username, password=password)
        trainer = Trainer.objects.create(user=user, **validated_data)
        trainer.qualified_courses.set(qualified_courses)
        trainer.languages.set(languages)

        TrainerCourseRate.objects.bulk_create([
            TrainerCourseRate(trainer=trainer, course=r['course'], rate_per_class=r['rate_per_class'])
            for r in rates
        ])
        return trainer

    def update(self, instance, validated_data):
        validated_data.pop('username', None)
        validated_data.pop('password', None)
        validated_data.pop('rates', None)
        return super().update(instance, validated_data)
