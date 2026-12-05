
from celery import shared_task
from django.core.mail import send_mail
from django.conf import settings


# ==========================================
# COMMON EMAIL FUNCTION
# ==========================================

def send_project_email(subject, message, recipient):

    recipient = recipient.strip().lower()

    sent_count = send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [recipient],
        fail_silently=False,
    )

    if sent_count != 1:
        raise RuntimeError("Email backend did not send the message.")

    return sent_count


# ==========================================
# SEND OTP EMAIL
# ==========================================

@shared_task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_email_task(subject, message, recipient):

    return send_project_email(
        subject,
        message,
        recipient,
    )


# ==========================================
# ACCOUNT CREATED EMAIL
# ==========================================

@shared_task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_welcome_email_task(name, email):

    subject = "Welcome to Sub Book Storage"

    message = f"""
Hello {name},

Congratulations!

Your email has been successfully verified.
Your Sub Book Storage account has been created successfully.

You can now log in to your account.

Thank you for choosing Sub Book Storage!

Sub Book Storage Team
"""

    return send_project_email(
        subject,
        message,
        email,
    )


# ==========================================
# PASSWORD RESET CONFIRMATION EMAIL
# ==========================================

@shared_task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_password_reset_confirmation_task(name, email):

    subject = "Password Reset Successful - Sub Book Storage"

    message = f"""
Hello {name},

Your Sub Book Storage account password
has been reset successfully.

You can now log in using your new password.

If you did not make this change,
please contact us immediately.

Thank you,
Sub Book Storage Team
"""

    return send_project_email(
        subject,
        message,
        email,
    )


# ==========================================
# LOGIN NOTIFICATION EMAIL
# ==========================================

@shared_task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_login_notification_task(name, email):

    subject = "New Login - Sub Book Storage"

    message = f"""
Hello {name},

A login to your Sub Book Storage account
was recently detected.

If this was you, no action is required.

If you did not log in,
please reset your password immediately.

Thank you,
Sub Book Storage Team
"""

    return send_project_email(
        subject,
        message,
        email,
    )


# ==========================================
# SUBSCRIPTION CONFIRMATION EMAIL
# ==========================================

@shared_task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_subscription_notification_task(name, email, plan_name):

    subject = "Subscription Activated - Sub Book Storage"

    message = f"""
Hello {name},

Congratulations!

Your Sub Book Storage subscription
has been activated successfully.

Subscription Plan: {plan_name}

You can now use your subscription benefits,
including file upload, download and deletion.

Thank you for choosing Sub Book Storage!

Sub Book Storage Team
"""

    return send_project_email(
        subject,
        message,
        email,
    )


# ==========================================
# PAYMENT SUCCESS EMAIL
# ==========================================

@shared_task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_payment_success_email_task(
    name,
    email,
    plan_name,
    amount,
    currency,
    billing_interval,
):
    subject = "Payment Successful - MAX File Storage"
    message = f"""
Hello {name},

Your payment was successful and your subscription is active.

Plan: {plan_name}
Amount paid: {currency} {amount}
Billing interval: {billing_interval}

Thank you for choosing MAX File Storage.

MAX File Storage Team
"""

    return send_project_email(subject, message, email)
