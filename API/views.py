from django.shortcuts import render

# Create your views here.

import logging
import secrets
import uuid
from decimal import Decimal

import stripe
from botocore.exceptions import BotoCoreError, ClientError

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.hashers import make_password, check_password
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db import transaction, IntegrityError
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from django.utils.text import get_valid_filename
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator

from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.exceptions import ValidationError

from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError

from drf_spectacular.utils import extend_schema

from .models import (
    Profile,
    SubscriptionPlan,
    Subscription,
    Payment,
    StoredFile,
)

from .serializer import (
    RegisterSerializer,
    VerifyOTPSerializer,
    ResendOTPSerializer,
    LoginSerializer,
    LogoutSerializer,
    ForgotPasswordSerializer,
    VerifyResetOTPSerializer,
    ResetPasswordSerializer,
    UserSerializer,
    AccountStatusSerializer,
    ProfileSerializer,
    SubscriptionPlanSerializer,
    SubscriptionSerializer,
    PaymentSerializer,
    StoredFileSerializer,
    FileUploadSerializer,
    SubscriptionCheckoutSerializer,
)

from .tasks import send_email_task, send_payment_success_email_task


logger = logging.getLogger(__name__)

stripe.api_key = settings.STRIPE_SECRET_KEY


class IsSuperuser(BasePermission):
    message = "Superuser access required."

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.is_superuser
        )


def _delete_user_data(user):
    file_keys = list(
        StoredFile.objects.filter(user=user).values_list("file_key", flat=True)
    )
    profile = Profile.objects.filter(user=user).first()
    if profile and profile.profile_picture:
        file_keys.append(profile.profile_picture.name)

    for file_key in file_keys:
        default_storage.delete(file_key)

    user.delete()


def _can_remove_active_superuser(user):
    if not user.is_superuser or not user.is_active:
        return True
    return User.objects.filter(
        is_superuser=True,
        is_active=True,
    ).exclude(pk=user.pk).exists()


# ============================================================
# EMAIL HELPER
# ============================================================

def send_notification_email(email, subject, message):

    if not email:
        return False

    try:
        send_email_task.delay(
            subject,
            message,
            email,
        )
        return True

    except Exception:
        logger.exception("Email could not be queued for %s.", email)
        return False


# ============================================================
# OTP HELPERS - REDIS
# ============================================================

OTP_EXPIRY = 300
OTP_RESEND_COOLDOWN = 60
OTP_MAX_ATTEMPTS = 5


def generate_otp():
    return str(secrets.randbelow(900000) + 100000)


def send_registration_otp(email, registration_data=None):

    otp = generate_otp()

    if registration_data is None:
        registration_data = cache.get(
            f"registration:{email}"
        )

    if not registration_data:
        return False

    registration_data["otp"] = make_password(otp)
    registration_data["attempts"] = 0

    cache.set(
        f"registration:{email}",
        registration_data,
        timeout=OTP_EXPIRY,
    )

    cache.set(
        f"otp_resend:{email}",
        True,
        timeout=OTP_RESEND_COOLDOWN,
    )

    email_sent = send_notification_email(
        email,
        "Email Verification OTP",
        (
            f"Your verification OTP is {otp}.\n\n"
            f"This OTP will expire in 5 minutes."
        ),
    )

    if not email_sent:
        cache.delete(f"otp_resend:{email}")

    return email_sent


def verify_registration_otp(email, otp):

    key = f"registration:{email}"
    data = cache.get(key)

    if not data:
        return "expired", None

    if data.get("attempts", 0) >= OTP_MAX_ATTEMPTS:
        cache.delete(key)
        return "blocked", None

    if not check_password(otp, data["otp"]):
        data["attempts"] = data.get("attempts", 0) + 1

        # Preserve the remaining Redis TTL instead of resetting it.
        try:
            ttl = cache.ttl(key)
        except AttributeError:
            ttl = OTP_EXPIRY

        if ttl is None or ttl <= 0:
            cache.delete(key)
            return "expired", None

        cache.set(key, data, timeout=ttl)
        return "invalid", None

    return "success", data


# ============================================================
# PASSWORD RESET OTP HELPERS
# ============================================================

def send_password_reset_otp(email):

    otp = generate_otp()

    data = {
        "otp": make_password(otp),
        "attempts": 0,
    }

    cache.set(
        f"password_reset:{email}",
        data,
        timeout=OTP_EXPIRY,
    )

    cache.set(
        f"password_reset_resend:{email}",
        True,
        timeout=OTP_RESEND_COOLDOWN,
    )

    send_notification_email(
        email,
        "Password Reset OTP",
        (
            f"Your password reset OTP is {otp}.\n\n"
            f"This OTP will expire in 5 minutes."
        ),
    )


def verify_password_reset_otp(email, otp):

    key = f"password_reset:{email}"
    data = cache.get(key)

    if not data:
        return "expired"

    if data.get("attempts", 0) >= OTP_MAX_ATTEMPTS:
        cache.delete(key)
        return "blocked"

    if not check_password(otp, data["otp"]):
        data["attempts"] = data.get("attempts", 0) + 1

        try:
            ttl = cache.ttl(key)
        except AttributeError:
            ttl = OTP_EXPIRY

        if ttl is None or ttl <= 0:
            cache.delete(key)
            return "expired"

        cache.set(key, data, timeout=ttl)
        return "invalid"

    cache.set(
        f"password_reset_verified:{email}",
        True,
        timeout=300,
    )

    cache.delete(key)
    return "success"


# ============================================================
# AUTHENTICATION VIEWSET
# ============================================================

class AuthViewSet(viewsets.ViewSet):

    @action(
        detail=False,
        methods=["get"],
        permission_classes=[IsAuthenticated],
    )
    def me(self, request):
        return Response(
            {
                "user": UserSerializer(request.user).data,
                "is_superuser": request.user.is_superuser,
            }
        )

    @action(
        detail=False,
        methods=["get"],
        permission_classes=[IsSuperuser],
    )
    def accounts(self, request):
        users = User.objects.order_by("-date_joined")
        return Response(
            [
                {
                    **UserSerializer(user).data,
                    "is_staff": user.is_staff,
                    "is_superuser": user.is_superuser,
                    "is_active": user.is_active,
                    "date_joined": user.date_joined,
                }
                for user in users
            ]
        )

    @action(
        detail=False,
        methods=["patch", "delete"],
        url_path=r"accounts/(?P<user_id>[^/.]+)",
        permission_classes=[IsSuperuser],
    )
    def account_detail(self, request, user_id=None):
        try:
            user = User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return Response(
                {"detail": "Account not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if request.method == "PATCH":
            serializer = AccountStatusSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            is_active = serializer.validated_data["is_active"]
            if not is_active and user.pk == request.user.pk:
                return Response(
                    {"detail": "You cannot disable your own account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not is_active and not _can_remove_active_superuser(user):
                return Response(
                    {"detail": "The last active superuser cannot be disabled."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            user.is_active = is_active
            user.save(update_fields=["is_active"])
            return Response(
                {
                    **UserSerializer(user).data,
                    "is_staff": user.is_staff,
                    "is_superuser": user.is_superuser,
                    "is_active": user.is_active,
                    "date_joined": user.date_joined,
                }
            )

        if user.pk == request.user.pk:
            return Response(
                {"detail": "Use the self-service account deletion endpoint."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not _can_remove_active_superuser(user):
            return Response(
                {"detail": "The last active superuser cannot be deleted."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            _delete_user_data(user)
        except (BotoCoreError, ClientError, OSError):
            logger.exception("Could not remove data for account %s.", user.pk)
            return Response(
                {"detail": "Could not delete the account's stored data."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(
        detail=False,
        methods=["delete"],
        permission_classes=[IsAuthenticated],
    )
    def delete_account(self, request):
        if not _can_remove_active_superuser(request.user):
            return Response(
                {"detail": "The last active superuser cannot delete their account."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            _delete_user_data(request.user)
        except (BotoCoreError, ClientError, OSError):
            logger.exception("Could not remove data for account %s.", request.user.pk)
            return Response(
                {"detail": "Could not delete the account's stored data."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    # REGISTER API
    @extend_schema(request=RegisterSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def register(self, request):

        serializer = RegisterSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        username = serializer.validated_data["username"]
        email = serializer.validated_data["email"].lower()
        password = serializer.validated_data["password"]

        if User.objects.filter(email__iexact=email).exists():
            return Response(
                {"message": "Email already registered."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if User.objects.filter(username__iexact=username).exists():
            return Response(
                {"message": "Username already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        registration_data = {
            "username": username,
            "email": email,
            "password": make_password(password),
            "attempts": 0,
        }

        cache.set(
            f"registration:{email}",
            registration_data,
            timeout=OTP_EXPIRY,
        )

        if not send_registration_otp(email, registration_data):
            cache.delete(f"registration:{email}")
            cache.delete(f"otp_resend:{email}")
            return Response(
                {"message": "Unable to send OTP. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {
                "message": (
                    "OTP queued successfully. "
                    "Check your email shortly to create your account."
                )
            },
            status=status.HTTP_201_CREATED,
        )

    # VERIFY OTP API
    @extend_schema(request=VerifyOTPSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def verify_otp(self, request):

        serializer = VerifyOTPSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = serializer.validated_data["email"].lower()
        otp = serializer.validated_data["otp"]

        result, data = verify_registration_otp(email, otp)

        if result == "expired":
            return Response(
                {"message": "OTP expired. Please register again."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if result == "blocked":
            return Response(
                {"message": "Too many incorrect attempts. Register again."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if result == "invalid":
            return Response(
                {"message": "Invalid OTP."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():

                if User.objects.filter(email__iexact=email).exists():
                    return Response(
                        {"message": "Email already registered."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if User.objects.filter(
                    username__iexact=data["username"]
                ).exists():
                    return Response(
                        {"message": "Username already exists."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                user = User(
                    username=data["username"],
                    email=email,
                    is_active=True,
                )

                # Password is already hashed in Redis.
                user.password = data["password"]
                user.save()

                Profile.objects.get_or_create(user=user)

                transaction.on_commit(
                    lambda: send_notification_email(
                        user.email,
                        "Account Created Successfully",
                        (
                            f"Hello {user.username},\n\n"
                            f"Your account has been created successfully."
                        ),
                    )
                )

        except IntegrityError:
            return Response(
                {"message": "Email or username already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cache.delete(f"registration:{email}")
        cache.delete(f"otp_resend:{email}")

        return Response(
            {
                "message": "Email verified and account created successfully."
            },
            status=status.HTTP_201_CREATED,
        )

    # RESEND OTP API
    @extend_schema(request=ResendOTPSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def resend_otp(self, request):

        serializer = ResendOTPSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = serializer.validated_data["email"].lower()
        data = cache.get(f"registration:{email}")

        if not data:
            return Response(
                {"message": "Registration expired. Please register again."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if cache.get(f"otp_resend:{email}"):
            return Response(
                {"message": "Please wait before requesting another OTP."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        if not send_registration_otp(email, data):
            return Response(
                {"message": "Unable to send OTP. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {"message": "New OTP queued successfully."},
            status=status.HTTP_200_OK,
        )

    # LOGIN API
    @extend_schema(request=LoginSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def login(self, request):

        serializer = LoginSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = serializer.validated_data["email"].lower()
        password = serializer.validated_data["password"]

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return Response(
                {"message": "Invalid email or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not user.check_password(password):
            return Response(
                {"message": "Invalid email or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not user.is_active:
            return Response(
                {"message": "Please verify your email first."},
                status=status.HTTP_403_FORBIDDEN,
            )

        refresh = RefreshToken.for_user(user)

        send_notification_email(
            user.email,
            "New Login Notification",
            (
                f"Hello {user.username},\n\n"
                f"A new login to your account was detected."
            ),
        )

        return Response(
            {
                "message": "Login successful.",
                "refresh": str(refresh),
                "access": str(refresh.access_token),
            },
            status=status.HTTP_200_OK,
        )

    # LOGOUT API
    @extend_schema(request=LogoutSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[IsAuthenticated],
    )
    def logout(self, request):

        serializer = LogoutSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            token = RefreshToken(
                serializer.validated_data["refresh"]
            )

            if str(token.get("user_id")) != str(request.user.pk):
                return Response(
                    {"message": "This token does not belong to you."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            token.blacklist()

            return Response(
                {"message": "Logout successful."},
                status=status.HTTP_200_OK,
            )

        except (TokenError, KeyError, TypeError, ValueError):
            return Response(
                {"message": "Invalid or expired refresh token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

    # FORGOT PASSWORD API
    @extend_schema(request=ForgotPasswordSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def forgot_password(self, request):

        serializer = ForgotPasswordSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = serializer.validated_data["email"].lower()

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return Response(
                {"message": "User not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not user.is_active:
            return Response(
                {"message": "Please verify your email first."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if cache.get(f"password_reset_resend:{email}"):
            return Response(
                {"message": "Please wait before requesting another OTP."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        send_password_reset_otp(email)

        return Response(
            {"message": "Password reset OTP sent successfully."},
            status=status.HTTP_200_OK,
        )

    # VERIFY RESET OTP API
    @extend_schema(request=VerifyResetOTPSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def verify_reset_otp(self, request):

        serializer = VerifyResetOTPSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = serializer.validated_data["email"].lower()
        otp = serializer.validated_data["otp"]

        result = verify_password_reset_otp(email, otp)

        if result != "success":
            messages = {
                "expired": "OTP expired. Please request a new OTP.",
                "blocked": "Too many incorrect attempts.",
                "invalid": "Invalid OTP.",
            }

            return Response(
                {"message": messages.get(result, "OTP verification failed.")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {"message": "OTP verified. You can now reset your password."},
            status=status.HTTP_200_OK,
        )

    # RESET PASSWORD API
    @extend_schema(request=ResetPasswordSerializer)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[AllowAny],
    )
    def reset_password(self, request):

        serializer = ResetPasswordSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = serializer.validated_data["email"].lower()
        new_password = serializer.validated_data["new_password"]

        if not cache.get(f"password_reset_verified:{email}"):
            return Response(
                {"message": "Please verify your reset OTP first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return Response(
                {"message": "User not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        user.set_password(new_password)
        user.save(update_fields=["password"])

        cache.delete(f"password_reset_verified:{email}")

        send_notification_email(
            user.email,
            "Password Changed",
            "Your account password has been changed successfully.",
        )

        return Response(
            {"message": "Password reset successfully."},
            status=status.HTTP_200_OK,
        )


# ============================================================
# PROFILE VIEWSET
# ============================================================

class ProfileViewSet(viewsets.ModelViewSet):

    serializer_class = ProfileSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Profile.objects.filter(
            user=self.request.user
        ).select_related("user")

    def get_object(self):
        profile, created = Profile.objects.get_or_create(
            user=self.request.user
        )
        return profile

    def perform_create(self, serializer):
        raise ValidationError(
            {"message": "Profile is created automatically with your account."}
        )


# ============================================================
# SUBSCRIPTION PLAN VIEWSET
# ============================================================

class SubscriptionPlanViewSet(viewsets.ModelViewSet):
    serializer_class = SubscriptionPlanSerializer
    stripe_intervals = {
        "monthly": "month",
        "yearly": "year",
    }

    def get_permissions(self):
        permission_classes = (
            [AllowAny]
            if self.action in ["list", "retrieve"]
            else [IsSuperuser]
        )
        return [permission() for permission in permission_classes]

    def get_queryset(self):
        plans = SubscriptionPlan.objects.all().order_by("price")
        if self.request.user.is_superuser:
            return plans
        return plans.filter(is_active=True)

    def _create_stripe_price(self, plan_data, product_id=None):
        if not product_id:
            product_data = {"name": plan_data["name"]}
            if plan_data.get("description"):
                product_data["description"] = plan_data["description"]
            product_id = stripe.Product.create(**product_data).id

        price = stripe.Price.create(
            product=product_id,
            unit_amount=int(Decimal(str(plan_data["price"])) * 100),
            currency="usd",
            recurring={
                "interval": self.stripe_intervals[plan_data["billing_interval"]]
            },
        )
        return price

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        plan = serializer.save()

        try:
            price = self._create_stripe_price(serializer.validated_data)
        except stripe.StripeError:
            logger.exception("Could not create Stripe price for plan %s.", plan.pk)
            plan.delete()
            return Response(
                {"detail": "Could not create the plan's Stripe price."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        plan.stripe_price_id = price.id
        plan.save(update_fields=["stripe_price_id"])
        return Response(
            self.get_serializer(plan).data,
            status=status.HTTP_201_CREATED,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        plan = self.get_object()
        original_name = plan.name
        serializer = self.get_serializer(
            plan,
            data=request.data,
            partial=partial,
        )
        serializer.is_valid(raise_exception=True)
        updates = serializer.validated_data

        price_changed = (
            ("price" in updates and updates["price"] != plan.price)
            or (
                "billing_interval" in updates
                and updates["billing_interval"] != plan.billing_interval
            )
            or not plan.stripe_price_id
        )

        try:
            if price_changed:
                product_id = None
                if plan.stripe_price_id:
                    old_price = _stripe_as_dict(
                        stripe.Price.retrieve(plan.stripe_price_id)
                    )
                    product = old_price.get("product")
                    product_id = product.get("id") if isinstance(product, dict) else product

                plan_data = {
                    "name": updates.get("name", plan.name),
                    "description": updates.get("description", plan.description),
                    "price": updates.get("price", plan.price),
                    "billing_interval": updates.get(
                        "billing_interval",
                        plan.billing_interval,
                    ),
                }
                new_price = self._create_stripe_price(plan_data, product_id)
                if product_id and plan_data["name"] != original_name:
                    stripe.Product.modify(product_id, name=plan_data["name"])
                if plan.stripe_price_id:
                    stripe.Price.modify(plan.stripe_price_id, active=False)
                plan = serializer.save(stripe_price_id=new_price.id)
            else:
                new_name = updates.get("name", original_name)
                if new_name != original_name and plan.stripe_price_id:
                    old_price = _stripe_as_dict(
                        stripe.Price.retrieve(plan.stripe_price_id)
                    )
                    product = old_price.get("product")
                    product_id = product.get("id") if isinstance(product, dict) else product
                    if product_id:
                        stripe.Product.modify(product_id, name=new_name)
                plan = serializer.save()
        except stripe.StripeError:
            logger.exception("Could not update Stripe price for plan %s.", plan.pk)
            return Response(
                {"detail": "Could not update the plan's Stripe price."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(self.get_serializer(plan).data)

    def destroy(self, request, *args, **kwargs):
        plan = self.get_object()
        if Subscription.objects.filter(plan=plan).exists():
            return Response(
                {"detail": "Plans with subscription history cannot be deleted."},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            if plan.stripe_price_id:
                stripe.Price.modify(plan.stripe_price_id, active=False)
        except stripe.StripeError:
            logger.exception("Could not deactivate Stripe price for plan %s.", plan.pk)
            return Response(
                {"detail": "Could not deactivate the plan's Stripe price."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        try:
            plan.delete()
        except ProtectedError:
            return Response(
                {"detail": "Plans with subscription history cannot be deleted."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


# ============================================================
# STRIPE CHECKOUT COMPLETION HELPER
# ============================================================

def _stripe_as_dict(obj):
    """
    Normalizes a Stripe SDK object (or an already-plain dict, e.g. from a
    webhook payload) into a plain dict. Newer stripe-python versions no
    longer support `.get()` on their objects (only `obj["key"]` / attribute
    access), so this keeps the rest of the code simple and SDK-version safe.
    """

    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return dict(obj)


def record_stripe_checkout_completion(session):
    """
    Shared by the Stripe webhook and the client-side `confirm_checkout`
    endpoint. Given a completed Stripe Checkout Session (dict-like; its
    `subscription` key may already be an expanded object or just an id),
    creates/updates the local Subscription and Payment rows and returns
    (subscription, payment).

    Webhooks need a publicly reachable URL, which `localhost` is not in
    local development, so `confirm_checkout` lets the frontend trigger
    this same logic right after the Stripe redirect, using the session id.
    """

    session = _stripe_as_dict(session)

    if session.get("mode") != "subscription":
        return None, None

    subscription_ref = session.get("subscription")

    if not subscription_ref:
        return None, None

    if isinstance(subscription_ref, str):
        stripe_subscription = _stripe_as_dict(stripe.Subscription.retrieve(subscription_ref))
    else:
        stripe_subscription = _stripe_as_dict(subscription_ref)

    metadata = stripe_subscription.get("metadata") or {}
    user_id = metadata.get("user_id")
    plan_id = metadata.get("plan_id")

    if not user_id or not plan_id:
        logger.error("Stripe subscription metadata missing.")
        return None, None

    user = User.objects.get(pk=user_id)
    plan = SubscriptionPlan.objects.get(pk=plan_id)

    status_map = {
        "active": Subscription.Status.ACTIVE,
        "trialing": Subscription.Status.ACTIVE,
        "past_due": Subscription.Status.PAST_DUE,
        "canceled": Subscription.Status.CANCELED,
        "incomplete": Subscription.Status.INCOMPLETE,
        "unpaid": Subscription.Status.PAST_DUE,
    }

    subscription_status = status_map.get(
        stripe_subscription.get("status"),
        Subscription.Status.INCOMPLETE,
    )

    subscription, _ = Subscription.objects.update_or_create(
        stripe_subscription_id=stripe_subscription["id"],
        defaults={
            "user": user,
            "plan": plan,
            "stripe_customer_id": stripe_subscription["customer"],
            "status": subscription_status,
            "start_date": timezone.now(),
        },
    )

    payment = None

    if session.get("payment_status") == "paid":
        with transaction.atomic():
            payment, _ = Payment.objects.select_for_update().update_or_create(
                stripe_checkout_session_id=session["id"],
                defaults={
                    "user": user,
                    "subscription": subscription,
                    "amount": (session.get("amount_total", 0) or 0) / 100,
                    "status": Payment.Status.SUCCESS,
                },
            )
            if not payment.confirmation_email_queued:
                try:
                    send_payment_success_email_task.delay(
                        user.get_username(),
                        user.email,
                        plan.name,
                        f"{payment.amount:.2f}",
                        (session.get("currency") or "usd").upper(),
                        plan.billing_interval,
                    )
                except Exception:
                    logger.exception(
                        "Could not queue payment confirmation email for user %s.",
                        user.pk,
                    )
                else:
                    payment.confirmation_email_queued = True
                    payment.save(update_fields=["confirmation_email_queued"])

    return subscription, payment


# ============================================================
# SUBSCRIPTION VIEWSET
# ============================================================

class SubscriptionViewSet(viewsets.ViewSet):

    permission_classes = [IsAuthenticated]

    @action(
        detail=False,
        methods=["get"],
        permission_classes=[IsSuperuser],
    )
    def admin_list(self, request):
        subscriptions = Subscription.objects.select_related(
            "user",
            "plan",
        ).order_by("-created_at")
        return Response(
            SubscriptionSerializer(subscriptions, many=True).data
        )

    # CURRENT SUBSCRIPTION
    @action(detail=False, methods=["get"])
    def current(self, request):

        subscription = Subscription.objects.filter(
            user=request.user,
            status=Subscription.Status.ACTIVE,
        ).select_related("plan").order_by("-created_at").first()

        if not subscription:
            return Response(
                {"message": "You do not have an active subscription."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = SubscriptionSerializer(subscription)

        return Response(serializer.data)

    # SUBSCRIPTION HISTORY
    @action(detail=False, methods=["get"])
    def history(self, request):

        subscriptions = Subscription.objects.filter(
            user=request.user
        ).select_related("plan").order_by("-created_at")

        serializer = SubscriptionSerializer(
            subscriptions,
            many=True,
        )

        return Response(serializer.data)

    # STRIPE CHECKOUT
    @extend_schema(request=SubscriptionCheckoutSerializer)
    @action(detail=False, methods=["post"])
    def checkout(self, request):

        serializer = SubscriptionCheckoutSerializer(
            data=request.data
        )

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        plan_id = serializer.validated_data["plan_id"]

        try:
            plan = SubscriptionPlan.objects.get(pk=plan_id, is_active=True)
        except SubscriptionPlan.DoesNotExist:
            return Response(
                {"message": "Subscription plan not found."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not plan.stripe_price_id:
            return Response(
                {"message": "Stripe price is not configured for this plan."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            customer = stripe.Customer.create(
                email=request.user.email,
                name=request.user.username,
                metadata={
                    "user_id": str(request.user.pk),
                },
            )

            session = stripe.checkout.Session.create(
                mode="subscription",
                customer=customer.id,
                line_items=[
                    {
                        "price": plan.stripe_price_id,
                        "quantity": 1,
                    }
                ],
                success_url=settings.STRIPE_SUCCESS_URL,
                cancel_url=settings.STRIPE_CANCEL_URL,
                metadata={
                    "user_id": str(request.user.pk),
                    "plan_id": str(plan.pk),
                },
                subscription_data={
                    "metadata": {
                        "user_id": str(request.user.pk),
                        "plan_id": str(plan.pk),
                    }
                },
            )

            return Response(
                {
                    "message": "Stripe checkout session created.",
                    "checkout_url": session.url,
                },
                status=status.HTTP_200_OK,
            )

        except stripe.StripeError:
            logger.exception("Stripe checkout session creation failed.")

            return Response(
                {"message": "Unable to create Stripe checkout session."},
                status=status.HTTP_400_BAD_REQUEST,
            )

    # CONFIRM CHECKOUT (client-side fallback for local dev, where Stripe's
    # webhook cannot reach a plain `localhost` backend)
    @action(detail=False, methods=["post"])
    def confirm_checkout(self, request):

        session_id = request.data.get("session_id")

        if not session_id:
            return Response(
                {"message": "session_id is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            session = stripe.checkout.Session.retrieve(
                session_id,
                expand=["subscription"],
            )
        except stripe.StripeError:
            return Response(
                {"message": "Invalid or expired checkout session."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        session = _stripe_as_dict(session)

        session_user_id = (session.get("metadata") or {}).get("user_id")

        if session_user_id and str(session_user_id) != str(request.user.pk):
            return Response(
                {"message": "This checkout session does not belong to you."},
                status=status.HTTP_403_FORBIDDEN,
            )

        if session.get("payment_status") != "paid":
            return Response(
                {
                    "message": "Payment has not completed yet.",
                    "payment_status": session.get("payment_status"),
                },
                status=status.HTTP_202_ACCEPTED,
            )

        try:
            subscription, _ = record_stripe_checkout_completion(session)
        except (User.DoesNotExist, SubscriptionPlan.DoesNotExist):
            return Response(
                {"message": "Related user or plan not found."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not subscription:
            return Response(
                {"message": "This checkout session is not a subscription."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "message": "Subscription activated successfully.",
                "subscription": SubscriptionSerializer(subscription).data,
            },
            status=status.HTTP_200_OK,
        )


# ============================================================
# PAYMENT VIEWSET
# ============================================================

class PaymentViewSet(viewsets.ReadOnlyModelViewSet):

    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        payments = Payment.objects.select_related(
            "user",
            "subscription",
        ).order_by("-created_at")
        if self.request.user.is_superuser:
            return payments
        return payments.filter(user=self.request.user)


# ============================================================
# STRIPE WEBHOOK
# ============================================================

@method_decorator(csrf_exempt, name="dispatch")
class StripeWebhookView(APIView):

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):

        payload = request.body
        signature = request.META.get("HTTP_STRIPE_SIGNATURE")

        try:
            event = stripe.Webhook.construct_event(
                payload,
                signature,
                settings.STRIPE_WEBHOOK_SECRET,
            )

        except (ValueError, stripe.SignatureVerificationError):
            return Response(
                {"message": "Invalid Stripe webhook."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        event_type = event["type"]
        data = _stripe_as_dict(event["data"]["object"])

        try:

            # Checkout completed: creates/updates Subscription + Payment.
            # (Same code path `confirm_checkout` uses as a local-dev fallback.)
            if event_type == "checkout.session.completed":
                record_stripe_checkout_completion(data)

            # Subscription status updates from Stripe.
            elif event_type in [
                "customer.subscription.updated",
                "customer.subscription.deleted",
            ]:

                stripe_status = data.get("status")

                if event_type == "customer.subscription.deleted":
                    subscription_status = Subscription.Status.CANCELED
                else:
                    status_map = {
                        "active": Subscription.Status.ACTIVE,
                        "trialing": Subscription.Status.ACTIVE,
                        "past_due": Subscription.Status.PAST_DUE,
                        "canceled": Subscription.Status.CANCELED,
                        "incomplete": Subscription.Status.INCOMPLETE,
                        "unpaid": Subscription.Status.PAST_DUE,
                    }

                    subscription_status = status_map.get(
                        stripe_status,
                        Subscription.Status.INCOMPLETE,
                    )

                Subscription.objects.filter(
                    stripe_subscription_id=data["id"]
                ).update(
                    status=subscription_status,
                    end_date=(
                        timezone.now()
                        if subscription_status in [
                            Subscription.Status.CANCELED,
                            Subscription.Status.EXPIRED,
                        ]
                        else None
                    ),
                )

        except (User.DoesNotExist, SubscriptionPlan.DoesNotExist):
            logger.exception("Stripe webhook related record not found.")
            return Response(
                {"message": "Related user or plan not found."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        except Exception:
            logger.exception("Stripe webhook processing failed.")
            return Response(
                {"message": "Webhook processing failed."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {"received": True},
            status=status.HTTP_200_OK,
        )


# ============================================================
# FILE STORAGE VIEWSET
# ============================================================

class StoredFileViewSet(viewsets.ModelViewSet):

    serializer_class = StoredFileSerializer
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "post", "delete", "head", "options"]

    parser_classes = [
        MultiPartParser,
        FormParser,
    ]

    def get_queryset(self):

        return StoredFile.objects.filter(
            user=self.request.user
        ).order_by("-created_at")

    def get_active_subscription(self):

        return Subscription.objects.filter(
            user=self.request.user,
            status=Subscription.Status.ACTIVE,
        ).select_related("plan").order_by("-created_at").first()

    def check_active_subscription(self):

        subscription = self.get_active_subscription()

        if not subscription:
            return None

        return subscription

    @extend_schema(request=FileUploadSerializer)
    def create(self, request, *args, **kwargs):
        return self._upload_file(request)

    # UPLOAD FILE
    @extend_schema(request=FileUploadSerializer)
    @action(
        detail=False,
        methods=["post"],
        parser_classes=[MultiPartParser, FormParser],
    )
    def upload(self, request):
        return self._upload_file(request)

    def _upload_file(self, request):
        subscription = self.check_active_subscription()

        if not subscription:
            return Response(
                {
                    "message": (
                        "Active subscription required to upload files."
                    )
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = FileUploadSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        uploaded_file = serializer.validated_data["file"]

        storage_limit = (
            subscription.plan.storage_limit_mb * 1024 * 1024
        )

        used_storage = sum(
            StoredFile.objects.filter(
                user=request.user
            ).values_list("file_size", flat=True)
        )

        if used_storage + uploaded_file.size > storage_limit:
            return Response(
                {"message": "Your subscription storage limit is exceeded."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        safe_name = get_valid_filename(uploaded_file.name)
        file_key = (
            f"users/{request.user.pk}/"
            f"{uuid.uuid4().hex}_{safe_name}"
        )

        try:
            saved_key = default_storage.save(
                file_key,
                uploaded_file,
            )

            stored_file = StoredFile.objects.create(
                user=request.user,
                file_name=safe_name,
                file_key=saved_key,
                file_size=uploaded_file.size,
                content_type=(
                    uploaded_file.content_type
                    or "application/octet-stream"
                ),
            )

        except Exception:
            logger.exception("File upload failed.")
            return Response(
                {"message": "File upload failed."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        response_serializer = StoredFileSerializer(stored_file)

        return Response(
            {
                "message": "File uploaded successfully.",
                "file": response_serializer.data,
            },
            status=status.HTTP_201_CREATED,
        )

    # DOWNLOAD FILE
    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):

        subscription = self.check_active_subscription()

        if not subscription:
            return Response(
                {"message": "Active subscription required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        stored_file = self.get_object()

        try:
            file_url = default_storage.url(stored_file.file_key)

            return Response(
                {
                    "file_name": stored_file.file_name,
                    "download_url": file_url,
                },
                status=status.HTTP_200_OK,
            )

        except Exception:
            logger.exception("File download URL generation failed.")
            return Response(
                {"message": "Unable to generate file URL."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    # DELETE FILE
    def destroy(self, request, *args, **kwargs):

        subscription = self.check_active_subscription()

        if not subscription:
            return Response(
                {"message": "Active subscription required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        stored_file = self.get_object()

        try:
            default_storage.delete(stored_file.file_key)
            stored_file.delete()

            return Response(
                {"message": "File deleted successfully."},
                status=status.HTTP_200_OK,
            )

        except Exception:
            logger.exception("File deletion failed.")
            return Response(
                {"message": "Unable to delete file."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
