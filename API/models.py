from django.db import models
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

import os
import uuid

from storages.backends.s3 import S3Storage


ProfilePictureStorageBackend = (
    FileSystemStorage if settings.DEBUG else S3Storage
)


@deconstructible
class ProfilePictureStorage(ProfilePictureStorageBackend):
    if not settings.DEBUG:
        def get_available_name(self, name, max_length=None):
            # UUID keys avoid S3 HEAD checks when choosing an available name.
            return name


def profile_picture_upload_to(instance, filename):
    extension = os.path.splitext(filename)[1].lower()
    if len(extension) > 10 or (extension and not extension[1:].isalnum()):
        extension = ""
    return f"profile_pictures/{uuid.uuid4().hex}{extension}"


# ==============================
# PROFILE MODEL
# ==============================

class Profile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile"
    )
    phone = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=100, blank=True)
    profession = models.CharField(max_length=100, blank=True)
    bio = models.TextField(blank=True)
    profile_picture = models.ImageField(
        upload_to=profile_picture_upload_to,
        storage=ProfilePictureStorage(),
        blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.user.username


# ==============================
# SUBSCRIPTION PLAN MODEL
# ==============================

class SubscriptionPlan(models.Model):

    class BillingInterval(models.TextChoices):
        MONTHLY = "monthly", "Monthly"
        YEARLY = "yearly", "Yearly"

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )
    billing_interval = models.CharField(
        max_length=10,
        choices=BillingInterval.choices
    )
    storage_limit_mb = models.PositiveIntegerField()
    stripe_price_id = models.CharField(
        max_length=255,
        blank=True
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


# ==============================
# SUBSCRIPTION MODEL
# ==============================

class Subscription(models.Model):

    class Status(models.TextChoices):
        INCOMPLETE = "incomplete", "Incomplete"
        ACTIVE = "active", "Active"
        CANCELED = "canceled", "Canceled"
        PAST_DUE = "past_due", "Past Due"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="subscriptions"
    )
    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.PROTECT,
        related_name="subscriptions"
    )
    stripe_customer_id = models.CharField(
        max_length=255,
        blank=True
    )
    stripe_subscription_id = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.INCOMPLETE
    )
    start_date = models.DateTimeField(
        null=True,
        blank=True
    )
    end_date = models.DateTimeField(
        null=True,
        blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} - {self.plan.name}"


# ==============================
# PAYMENT MODEL
# ==============================

class Payment(models.Model):

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="payments"
    )
    subscription = models.ForeignKey(
        Subscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payments"
    )
    stripe_payment_intent_id = models.CharField(
        max_length=255,
        blank=True
    )
    stripe_checkout_session_id = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True
    )
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING
    )
    confirmation_email_queued = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} - {self.status}"


# ==============================
# STORED FILE MODEL
# ==============================

class StoredFile(models.Model):

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="stored_files"
    )
    file_name = models.CharField(max_length=255)
    file_key = models.CharField(
        max_length=500,
        unique=True
    )
    file_size = models.PositiveBigIntegerField()
    content_type = models.CharField(
        max_length=100,
        blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.file_name
