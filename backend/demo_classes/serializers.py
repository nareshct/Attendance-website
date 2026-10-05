from rest_framework import serializers

from .models import DemoClass


class DemoClassSerializer(serializers.ModelSerializer):
    student_name = serializers.CharField(source='student.name', read_only=True)
    # Lets the frontend's Enroll modal decide whether to show B2C payment-plan
    # fields or the B2B client-rate field, without a separate student lookup —
    # same pattern as EnrollmentSerializer.student_source_type.
    student_source_type = serializers.CharField(source='student.source_type', read_only=True)
    course_name = serializers.CharField(source='course.name', read_only=True)
    trainer_name = serializers.CharField(source='trainer.name', read_only=True)

    class Meta:
        model = DemoClass
        fields = [
            'id', 'student', 'student_name', 'student_source_type', 'course', 'course_name',
            'trainer', 'trainer_name', 'date', 'time', 'status', 'enrollment', 'created_at',
        ]
        read_only_fields = ['status', 'enrollment', 'created_at']

    def validate(self, attrs):
        # Rescheduling (student/course/trainer/date/time) is only meaningful while
        # nothing's been decided yet — once enrolled or declined, the row is history
        # and editing it would rewrite that record after the fact.
        if self.instance is not None and self.instance.status != 'scheduled':
            raise serializers.ValidationError('Only a scheduled demo class can be edited.')

        trainer = attrs.get('trainer') or getattr(self.instance, 'trainer', None)
        course = attrs.get('course') or getattr(self.instance, 'course', None)
        student = attrs.get('student') or getattr(self.instance, 'student', None)
        # An empty qualified_courses list means "not configured yet" — every course is
        # allowed, same as EnrollmentSerializer's identical check.
        if trainer and course and trainer.qualified_courses.exists() and not trainer.qualified_courses.filter(pk=course.pk).exists():
            raise serializers.ValidationError(
                f'{trainer.name} is not listed as qualified to teach {course.name}.'
            )
        if trainer and student and not trainer.shares_language_with(student):
            raise serializers.ValidationError(
                f'{trainer.name} does not share a language with {student.name}.'
            )
        return attrs
