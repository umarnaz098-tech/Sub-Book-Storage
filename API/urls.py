
from django.urls import path, include
from rest_framework.routers import DefaultRouter

from .views import (
    AuthViewSet,
    ProfileViewSet,
    SubscriptionPlanViewSet,
    SubscriptionViewSet,
    PaymentViewSet,
    StripeWebhookView,
    StoredFileViewSet,
)


router = DefaultRouter()

# Authentication APIs
router.register(
    "auth",
    AuthViewSet,
    basename="auth",
)

# User Profile API
router.register(
    "profiles",
    ProfileViewSet,
    basename="profiles",
)

# Subscription Plans API
router.register(
    "plans",
    SubscriptionPlanViewSet,
    basename="subscription-plans",
)

# User Subscriptions API
router.register(
    "subscriptions",
    SubscriptionViewSet,
    basename="subscriptions",
)

# Payment History API
router.register(
    "payments",
    PaymentViewSet,
    basename="payments",
)

# File Storage APIs
router.register(
    "files",
    StoredFileViewSet,
    basename="files",
)


urlpatterns = [

    # Stripe Webhook
    path(
        "stripe/webhook/",
        StripeWebhookView.as_view(),
        name="stripe-webhook",
    ),

    # All Router APIs
    path("", include(router.urls)),

]
