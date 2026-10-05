from rest_framework import filters
from rest_framework.viewsets import ModelViewSet

from config.permissions import IsAdmin, IsAdminOrTrainer

from .models import Language
from .serializers import LanguageSerializer


class LanguageViewSet(ModelViewSet):
    queryset = Language.objects.all().order_by('name')
    serializer_class = LanguageSerializer
    # ?search= matches language name (case-insensitive substring) — same server-side
    # search pattern as CourseViewSet/TrainerViewSet.
    filter_backends = [filters.SearchFilter]
    search_fields = ['name']
    # No DELETE — languages are referenced by trainers/students and are never
    # hard-deleted, same reasoning as CourseViewSet.
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']

    def get_permissions(self):
        # Trainers need to read the language list for their own profile — only
        # creating/editing a language is admin-only, same split as CourseViewSet.
        if self.action in ('list', 'retrieve'):
            return [IsAdminOrTrainer()]
        return [IsAdmin()]
