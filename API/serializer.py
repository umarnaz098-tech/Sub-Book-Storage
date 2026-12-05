
from django.contrib.auth.models import User
from rest_framework import serializers

from .models import (
    Profile,
    SubscriptionPlan,
    Subscription,
    Payment,
    StoredFile,
)


# ============================================================
# AUTHENTICATION SERIALIZERS
# ============================================================

class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(
        write_only=True,
        min_length=8
    )

    def validate_username(self, value):
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError(
                "Username already exists."
            )
        return value

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "Email already registered."
            )
        return value.lower()


class VerifyOTPSerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(
        max_length=6,
        min_length=6
    )


class ResendOTPSerializer(serializers.Serializer):
    email = serializers.EmailField()


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class VerifyResetOTPSerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(
        max_length=6,
        min_length=6
    )


class ResetPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()
    new_password = serializers.CharField(
        write_only=True,
        min_length=8
    )


# ============================================================
# USER SERIALIZER
# ============================================================

class UserSerializer(serializers.ModelSerializer):

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
        ]
        read_only_fields = fields


class AccountStatusSerializer(serializers.Serializer):

    is_active = serializers.BooleanField()


# ============================================================
# PROFILE SERIALIZER
# ============================================================

class ProfileSerializer(serializers.ModelSerializer):

    user = serializers.SlugRelatedField(
        read_only=True,
        slug_field="username"
    )

    class Meta:
        model = Profile
        fields = "__all__"
        read_only_fields = [
            "id",
            "user",
            "created_at",
        ]


# ============================================================
# SUBSCRIPTION PLAN SERIALIZER
# ============================================================

class SubscriptionPlanSerializer(serializers.ModelSerializer):

    class Meta:
        model = SubscriptionPlan
        fields = [
            "id",
            "name",
            "description",
            "price",
            "billing_interval",
            "storage_limit_mb",
            "is_active",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "created_at",
        ]


# ============================================================
# SUBSCRIPTION SERIALIZER
# ============================================================

class SubscriptionSerializer(serializers.ModelSerializer):

    user = serializers.SlugRelatedField(
        read_only=True,
        slug_field="username"
    )

    plan = SubscriptionPlanSerializer(read_only=True)

    class Meta:
        model = Subscription
        fields = "__all__"
        read_only_fields = [
            "id",
            "user",
            "status",
            "stripe_customer_id",
            "stripe_subscription_id",
            "start_date",
            "end_date",
            "created_at",
        ]


# ============================================================
# PAYMENT SERIALIZER
# ============================================================

class PaymentSerializer(serializers.ModelSerializer):

    user = serializers.SlugRelatedField(
        read_only=True,
        slug_field="username"
    )

    class Meta:
        model = Payment
        fields = "__all__"
        read_only_fields = [
            "id",
            "user",
            "subscription",
            "stripe_payment_intent_id",
            "stripe_checkout_session_id",
            "status",
            "created_at",
        ]


# ============================================================
# FILE STORAGE SERIALIZER
# ============================================================

class StoredFileSerializer(serializers.ModelSerializer):

    user = serializers.SlugRelatedField(
        read_only=True,
        slug_field="username"
    )

    class Meta:
        model = StoredFile
        fields = [
            "id",
            "user",
            "file_name",
            "file_key",
            "file_size",
            "content_type",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "user",
            "file_key",
            "file_size",
            "content_type",
            "created_at",
        ]


# ============================================================
# FILE UPLOAD SERIALIZER
# ============================================================

class FileUploadSerializer(serializers.Serializer):

    file = serializers.FileField()


# ============================================================
# SUBSCRIPTION CHECKOUT SERIALIZER
# ============================================================

class SubscriptionCheckoutSerializer(serializers.Serializer):

    plan_id = serializers.IntegerField()

    def validate_plan_id(self, value):
        if not SubscriptionPlan.objects.filter(
            id=value,
            is_active=True
        ).exists():
            raise serializers.ValidationError(
                "Subscription plan not found."
            )

        return value
