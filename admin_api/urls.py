from django.urls import path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from .auth import HealthView, LoginView, ProfileView
from .licenses import LicenseViewSet
from .metrics import MetricsView
from .my_plan import (
    BillingPortalView,
    MyPlanCancelView,
    MyPlanChangeView,
    MyPlanResumeView,
    MyPlanView,
    RestaurantAccessView,
)
from .payments import PaymentListView, StripeSyncView
from .plans import PlanViewSet
from .tenants import TenantViewSet

router = DefaultRouter()
router.register('tenants', TenantViewSet, basename='tenant')
router.register('licenses', LicenseViewSet, basename='license')
router.register('plans', PlanViewSet, basename='plan')

urlpatterns = [
    path('health/', HealthView.as_view()),
    path('auth/login/', LoginView.as_view()),
    path('auth/refresh/', TokenRefreshView.as_view()),
    path('auth/me/', ProfileView.as_view()),
    path('metrics/', MetricsView.as_view()),
    path('my-plan/', MyPlanView.as_view()),
    path('my-plan/restaurant-access/', RestaurantAccessView.as_view()),
    path('my-plan/change/', MyPlanChangeView.as_view()),
    path('my-plan/cancel/', MyPlanCancelView.as_view()),
    path('my-plan/resume/', MyPlanResumeView.as_view()),
    path('my-plan/portal/', BillingPortalView.as_view()),
    path('payments/', PaymentListView.as_view()),
    path('stripe/sync/', StripeSyncView.as_view()),
    *router.urls,
]
