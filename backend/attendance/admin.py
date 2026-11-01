from django.contrib import admin

from .models import Attendance, AttendanceRequest


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'date', 'status', 'marked_by')
    list_filter = ('status', 'date', 'marked_by')
    search_fields = ('enrollment__student__name', 'topic_covered')
    date_hierarchy = 'date'


@admin.register(AttendanceRequest)
class AttendanceRequestAdmin(admin.ModelAdmin):
    list_display = ('enrollment', 'date', 'request_type', 'status', 'requested_by', 'created_at')
    list_filter = ('status', 'request_type', 'requested_by')
    search_fields = ('enrollment__student__name', 'topic_covered')
    date_hierarchy = 'created_at'
