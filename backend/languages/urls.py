from rest_framework.routers import DefaultRouter

from .views import LanguageViewSet

router = DefaultRouter()
router.register('languages', LanguageViewSet, basename='language')

urlpatterns = router.urls
