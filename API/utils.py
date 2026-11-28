
import secrets
import hashlib
import hmac

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.cache import cache

from .tasks import send_email_task


# ==========================================
# OTP CONFIGURATION
# ==========================================

OTP_EXPIRY = 300             # 5 minutes
OTP_MAX_ATTEMPTS = 5         # Maximum incorrect attempts
OTP_RESEND_COOLDOWN = 60     # 60 seconds
RESET_VERIFIED_EXPIRY = 600  # 10 minutes


# ==========================================
# COMMON FUNCTIONS
# ==========================================

def normalize_email(email):
    return email.strip().lower()


def email_cache_id(email):
    email = normalize_email(email)

    return hashlib.sha256(
        email.encode()
    ).hexdigest()


def generate_otp():
    return str(secrets.randbelow(900000) + 100000)


def hash_otp(otp):
    return hmac.new(
        settings.SECRET_KEY.encode(),
        otp.encode(),
        hashlib.sha256
    ).hexdigest()


def check_otp(saved_otp, entered_otp):
    if not saved_otp or not entered_otp:
        return False

    return hmac.compare_digest(
        saved_otp,
        hash_otp(str(entered_otp))
    )


def registration_cache_keys(email):
    email_id = email_cache_id(email)

    return {
        "data": f"subbook:registration:{email_id}",
        "attempts": f"subbook:registration_attempts:{email_id}",
        "resend": f"subbook:registration_resend:{email_id}",
    }


def reset_cache_keys(email):
    email_id = email_cache_id(email)

    return {
        "otp": f"subbook:reset_otp:{email_id}",
        "attempts": f"subbook:reset_attempts:{email_id}",
        "verified": f"subbook:reset_verified:{email_id}",
        "resend": f"subbook:reset_resend:{email_id}",
    }


def increment_attempts(key):
    try:
        return cache.incr(key)

    except ValueError:
        cache.set(key, 1, timeout=OTP_EXPIRY)
        return 1


# ==========================================
# REGISTRATION OTP
# ==========================================

def start_registration(username, email, password):

    username = username.strip()
    email = normalize_email(email)

    if not username or not email or not password:
        raise ValueError("All registration fields are required.")

    keys = registration_cache_keys(email)

    # Check existing pending registration
    if cache.get(keys["data"]) is not None:
        return "already_pending"

    # Apply 60-second resend cooldown
    if not cache.add(
        keys["resend"],
        True,
        timeout=OTP_RESEND_COOLDOWN
    ):
        return "cooldown"

    otp = generate_otp()

    # Store temporary registration information in Redis
    registration_data = {
        "username": username,
        "email": email,
        "password_hash": make_password(password),
        "otp_hash": hash_otp(otp),
        "verified": False,
    }

    cache.set(
        keys["data"],
        registration_data,
        timeout=OTP_EXPIRY
    )

    cache.set(
        keys["attempts"],
        0,
        timeout=OTP_EXPIRY
    )

    subject = "Sub Book Storage - Email Verification"

    message = f"""
Hello {username},

Thank you for registering with Sub Book Storage.

Your email verification OTP is: {otp}

This OTP will expire in 5 minutes.

Do not share this OTP with anyone.

Thank you,
Sub Book Storage Team
"""

    try:
        send_email_task.delay(
            subject,
            message,
            email
        )

    except Exception:
        cache.delete(keys["data"])
        cache.delete(keys["attempts"])
        cache.delete(keys["resend"])
        raise

    return "sent"


# ==========================================
# VERIFY REGISTRATION OTP
# ==========================================

def verify_registration_otp(email, otp):

    email = normalize_email(email)
    keys = registration_cache_keys(email)

    registration_data = cache.get(keys["data"])

    if registration_data is None:
        return "expired"

    if registration_data.get("verified"):
        return "verified"

    attempts = cache.get(keys["attempts"], 0)

    if attempts >= OTP_MAX_ATTEMPTS:
        return "blocked"

    saved_otp = registration_data.get("otp_hash")

    if not check_otp(saved_otp, otp):

        attempts = increment_attempts(keys["attempts"])

        if attempts >= OTP_MAX_ATTEMPTS:
            return "blocked"

        return "invalid"

    # Mark registration as verified
    registration_data["verified"] = True

    # Remove OTP hash after successful verification
    registration_data.pop("otp_hash", None)

    # Keep verified registration data for 10 minutes
    cache.set(
        keys["data"],
        registration_data,
        timeout=RESET_VERIFIED_EXPIRY
    )

    cache.delete(keys["attempts"])

    return "verified"


# ==========================================
# GET VERIFIED REGISTRATION DATA
# ==========================================

def get_verified_registration(email):

    email = normalize_email(email)
    keys = registration_cache_keys(email)

    registration_data = cache.get(keys["data"])

    if registration_data is None:
        return None

    if not registration_data.get("verified"):
        return None

    return registration_data


# ==========================================
# RESEND REGISTRATION OTP
# ==========================================

def resend_registration_otp(email):

    email = normalize_email(email)
    keys = registration_cache_keys(email)

    registration_data = cache.get(keys["data"])

    if registration_data is None:
        return "not_found"

    if registration_data.get("verified"):
        return "already_verified"

    if not cache.add(
        keys["resend"],
        True,
        timeout=OTP_RESEND_COOLDOWN
    ):
        return "cooldown"

    otp = generate_otp()

    old_data = registration_data.copy()

    registration_data["otp_hash"] = hash_otp(otp)

    cache.set(
        keys["data"],
        registration_data,
        timeout=OTP_EXPIRY
    )

    cache.set(
        keys["attempts"],
        0,
        timeout=OTP_EXPIRY
    )

    subject = "Sub Book Storage - New Verification OTP"

    message = f"""
Hello {registration_data["username"]},

Your new email verification OTP is: {otp}

This OTP will expire in 5 minutes.

Do not share this OTP with anyone.

Thank you,
Sub Book Storage Team
"""

    try:
        send_email_task.delay(
            subject,
            message,
            email
        )

    except Exception:
        cache.set(
            keys["data"],
            old_data,
            timeout=OTP_EXPIRY
        )

        cache.delete(keys["resend"])
        raise

    return "sent"


# ==========================================
# CLEAR REGISTRATION DATA
# ==========================================

def clear_registration_data(email):

    keys = registration_cache_keys(email)

    cache.delete_many([
        keys["data"],
        keys["attempts"],
        keys["resend"],
    ])


# ==========================================
# PASSWORD RESET OTP
# ==========================================

def send_reset_otp_email(email):

    email = normalize_email(email)
    keys = reset_cache_keys(email)

    if not cache.add(
        keys["resend"],
        True,
        timeout=OTP_RESEND_COOLDOWN
    ):
        return "cooldown"

    otp = generate_otp()

    cache.set(
        keys["otp"],
        hash_otp(otp),
        timeout=OTP_EXPIRY
    )

    cache.set(
        keys["attempts"],
        0,
        timeout=OTP_EXPIRY
    )

    cache.delete(keys["verified"])

    subject = "Sub Book Storage - Password Reset OTP"

    message = f"""
Hello,

Your password reset OTP is: {otp}

This OTP will expire in 5 minutes.

Do not share this OTP with anyone.

Thank you,
Sub Book Storage Team
"""

    try:
        send_email_task.delay(
            subject,
            message,
            email
        )

    except Exception:
        cache.delete(keys["otp"])
        cache.delete(keys["attempts"])
        cache.delete(keys["resend"])
        raise

    return "sent"


# ==========================================
# VERIFY PASSWORD RESET OTP
# ==========================================

def verify_reset_otp(email, otp):

    email = normalize_email(email)
    keys = reset_cache_keys(email)

    saved_otp = cache.get(keys["otp"])

    if saved_otp is None:
        return "expired"

    attempts = cache.get(keys["attempts"], 0)

    if attempts >= OTP_MAX_ATTEMPTS:
        return "blocked"

    if not check_otp(saved_otp, otp):

        attempts = increment_attempts(keys["attempts"])

        if attempts >= OTP_MAX_ATTEMPTS:
            return "blocked"

        return "invalid"

    # OTP verified successfully
    cache.delete(keys["otp"])
    cache.delete(keys["attempts"])

    # Allow password reset for 10 minutes
    cache.set(
        keys["verified"],
        True,
        timeout=RESET_VERIFIED_EXPIRY
    )

    return "verified"


# ==========================================
# CHECK PASSWORD RESET VERIFICATION
# ==========================================

def reset_password_otp_verified(email):

    keys = reset_cache_keys(email)

    return bool(
        cache.get(keys["verified"])
    )


# ==========================================
# CLEAR PASSWORD RESET VERIFICATION
# ==========================================

def clear_reset_password_verification(email):

    keys = reset_cache_keys(email)

    cache.delete_many([
        keys["verified"],
        keys["otp"],
        keys["attempts"],
    ])
