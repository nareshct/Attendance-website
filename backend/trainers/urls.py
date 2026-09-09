from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import MyTrainerProfileView, TrainerCourseRateViewSet, TrainerViewSet

router = DefaultRouter()
router.register('trainers', TrainerViewSet, basename='trainer')
router.register('trainer-rates', TrainerCourseRateViewSet, basename='trainer-rate')

urlpatterns = router.urls + [
    path('my-trainer-profile/', MyTrainerProfileView.as_view(), name='my-trainer-profile'),
]
