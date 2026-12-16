from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ReadOnlyModelViewSet

from .models import Notification
from .serializers import NotificationSerializer
from .services import check_cycles_ready_to_close


class NotificationViewSet(ReadOnlyModelViewSet):
    """Every role's own notification feed — scoped to request.user, so a
    trainer/admin can only ever see and mark-read their own rows. Capped at 50,
    same "no pagination, just a sane cap" convention as AuditLogViewSet.
    """

    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]

    def _own_notifications(self):
        if self.request.user.is_staff:
            # Lazy, request-time check — see check_cycles_ready_to_close()'s docstring.
            check_cycles_ready_to_close()
        return Notification.objects.filter(recipient=self.request.user).order_by('-created_at')

    def get_queryset(self):
        qs = self._own_notifications()
        # Only the list endpoint needs the 50-row cap — get_object() (used by
        # mark_read, a detail route) calls this too, and slicing a queryset
        # makes it un-filterable, which would break its .get(pk=...) lookup.
        return qs[:50] if self.action == 'list' else qs

    @action(detail=False, methods=['get'])
    def unread_count(self, request):
        return Response({'count': self._own_notifications().filter(is_read=False).count()})

    @action(detail=True, methods=['post'], url_path='mark-read')
    def mark_read(self, request, pk=None):
        notification = self.get_object()
        if not notification.is_read:
            notification.is_read = True
            notification.save(update_fields=['is_read'])
        return Response(NotificationSerializer(notification).data)

    @action(detail=False, methods=['post'], url_path='mark-all-read')
    def mark_all_read(self, request):
        self._own_notifications().filter(is_read=False).update(is_read=True)
        return Response({'detail': 'ok'})
