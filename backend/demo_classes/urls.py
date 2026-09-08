from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import DemoClassViewSet, MyClientDemoClassesView

router = DefaultRouter()
router.register('demo-classes', DemoClassViewSet, basename='democlass')

urlpatterns = router.urls + [
    path('my-client-demo-classes/', MyClientDemoClassesView.as_view(), name='my-client-demo-classes'),
]
