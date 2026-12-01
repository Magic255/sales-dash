"""Session-based authentication and company selection endpoints."""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import Blueprint, current_app, jsonify, request, session
from flask_limiter.util import get_remote_address
from redis import Redis
from sqlalchemy import bindparam, delete, select, text, update
from sqlalchemy.orm import joinedload

from . import limiter
from .extensions import db
from .models import CompanyMembership, EmailVerificationToken, PasswordResetToken, User
from .tenancy import (
    TenantAccessDenied,
    activate_app_role,
    find_login_user,
    set_tenant_context,
    set_user_context,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")
password_hasher = PasswordHasher()
# Verify unknown email addresses against a real Argon2 hash too, reducing timing leaks.
_DUMMY_PASSWORD_HASH = password_hasher.hash("not-a-real-sales-dash-password")


def _login_account_rate_limit_key():
    """Rate-limit each normalized account identifier without storing raw email in Redis."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    email = str(data.get("email", "")).strip().lower()
    secret = current_app.config["SECRET_KEY"]
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    digest = hmac.new(secret, email.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"login-account:{digest}"


def _login_failure_keys(email: str):
    """Build account-and-IP scoped Redis keys without storing raw email addresses."""
    secret = current_app.config["SECRET_KEY"]
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    identity = f"{email}\0{get_remote_address()}"
    digest = hmac.new(secret, identity.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"login-failures:{digest}", f"login-lockout:{digest}"


def _login_failure_store():
    """Create one Redis client per app worker when Redis-backed rate limiting is enabled."""
    store = current_app.extensions.get("login_failure_store")
    if store is not None:
        return store
    uri = str(current_app.config.get("RATELIMIT_STORAGE_URI", ""))
    if not uri.startswith(("redis://", "rediss://")):
        return None
    store = Redis.from_url(
        uri,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    current_app.extensions["login_failure_store"] = store
    return store


def _login_lockout_response(email: str):
    """Return a 429 response while this account/IP pair is in its 15-minute cooldown."""
    store = _login_failure_store()
    if store is None:
        return None
    _failures_key, lockout_key = _login_failure_keys(email)
    remaining = store.ttl(lockout_key)
    if remaining and remaining > 0:
        return (
            jsonify(
                {"error": "Too many failed sign-in attempts. Please wait before trying again."}
            ),
            429,
            {"Retry-After": str(remaining)},
        )
    return None


def _record_failed_login(email: str):
    """Lock this account/IP pair for 15 minutes after five failed password attempts."""
    store = _login_failure_store()
    if store is None:
        return None
    failures_key, lockout_key = _login_failure_keys(email)
    script = (
        "local blocked = redis.call('TTL', KEYS[2]); "
        "if blocked > 0 then return blocked end; "
        "local count = redis.call('INCR', KEYS[1]); "
        "if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end; "
        "if count >= tonumber(ARGV[2]) then "
        "redis.call('SET', KEYS[2], '1', 'EX', ARGV[3]); "
        "redis.call('DEL', KEYS[1]); return -1 end; return 0"
    )
    result = store.eval(script, 2, failures_key, lockout_key, 900, 5, 900)
    if result == -1:
        remaining = store.ttl(lockout_key)
        return (
            jsonify(
                {"error": "Too many failed sign-in attempts. Please wait before trying again."}
            ),
            429,
            {"Retry-After": str(max(1, remaining))},
        )
    if result > 0:
        return (
            jsonify(
                {"error": "Too many failed sign-in attempts. Please wait before trying again."}
            ),
            429,
            {"Retry-After": str(result)},
        )
    return None


def _clear_login_failures(email: str):
    """Clear the account/IP failure counter after a successful sign-in."""
    store = _login_failure_store()
    if store is not None:
        failures_key, lockout_key = _login_failure_keys(email)
        store.delete(failures_key, lockout_key)


def _current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    try:
        user = set_user_context(db.session, UUID(user_id))
        if session.get("auth_version") != user.auth_version:
            session.clear()
            return None
        return user
    except (TenantAccessDenied, ValueError, TypeError):
        session.clear()
        return None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = _current_user()
        if user is None:
            return jsonify({"error": "Authentication required."}), 401
        return view(user, *args, **kwargs)

    return wrapped


@auth_bp.get("/csrf")
def csrf_token():
    from flask_wtf.csrf import generate_csrf

    return jsonify({"csrf_token": generate_csrf()})



def _verification_rate_limit_key():
    """Rate-limit verification requests by a keyed digest, never raw email."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    email = str(data.get("email", "")).strip().lower()
    secret = current_app.config["SECRET_KEY"]
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    digest = hmac.new(secret, email.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"email-verification:{digest}"


def _verification_link(token: str) -> str:
    base_url = (current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if not base_url or "\r" in base_url or "\n" in base_url:
        raise RuntimeError("Public application URL is not configured.")
    if current_app.config.get("APP_ENV") == "production" and not base_url.startswith("https://"):
        raise RuntimeError("Production email links must use HTTPS.")
    return f"{base_url}/#verify_email={token}"


@auth_bp.post("/verification/resend")
@limiter.limit("3 per hour", key_func=_verification_rate_limit_key)
@limiter.limit("10 per hour")
def resend_verification():
    """Send a new verification link without revealing whether an account exists."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    email = str(data.get("email", "")).strip().lower()
    if not email or len(email) > 320 or "@" not in email:
        return jsonify({"message": "If the account needs verification, an email will be sent."})

    user = find_login_user(db.session, email)
    if user and user.is_active:
        verified = bool(
            db.session.scalar(
                select(User.email_verified).where(User.id == user.id)
            )
        )
        if not verified:
            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            now = datetime.now(timezone.utc)
            try:
                # A resend invalidates every earlier outstanding link for this account.
                db.session.execute(
                    delete(EmailVerificationToken).where(
                        EmailVerificationToken.user_id == user.id
                    )
                )
                db.session.add(
                    EmailVerificationToken(
                        user_id=user.id,
                        token_hash=token_hash,
                        expires_at=now + timedelta(hours=24),
                    )
                )
                recipient = user.email
                db.session.commit()
                from .email import send_email

                link = _verification_link(raw_token)
                send_email(
                    recipient,
                    "Verify your SALES DASH email",
                    "Use this link to verify your SALES DASH email address. "
                    "It expires in 24 hours and can be used once:\n\n"
                    f"{link}\n\n"
                    "If you did not request this, you can ignore this message.",
                )
            except Exception:
                db.session.rollback()
                current_app.logger.warning("Email verification delivery failed.")
    return jsonify({"message": "If the account needs verification, an email will be sent."})


@auth_bp.post("/verification/confirm")
@limiter.limit("10 per hour")
def confirm_email_verification():
    """Consume a valid token once, then mark only its owning account verified."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    raw_token = data.get("token", "")
    if not isinstance(raw_token, str) or not 32 <= len(raw_token) <= 128:
        return (
            jsonify({"error": "This verification link is invalid or has expired."}),
            400,
        )

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    try:
        if db.session.get_bind().dialect.name == "postgresql":
            activate_app_role(db.session)
            db.session.execute(
                text("SELECT set_config('app.email_verification_token_hash', :token_hash, true)"),
                {"token_hash": token_hash},
            )
        user_id = db.session.execute(
            update(EmailVerificationToken)
            .where(
                EmailVerificationToken.token_hash == token_hash,
                EmailVerificationToken.consumed_at.is_(None),
                EmailVerificationToken.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(EmailVerificationToken.user_id)
        ).scalar_one_or_none()
        if user_id is None:
            db.session.rollback()
            return (
                jsonify({"error": "This verification link is invalid or has expired."}),
                400,
            )

        user_id = UUID(str(user_id))
        set_user_context(db.session, user_id)
        verification_update = text(
            "UPDATE users SET email_verified = TRUE WHERE id = :user_id"
        ).bindparams(bindparam("user_id", type_=User.id.type))
        db.session.execute(verification_update, {"user_id": user_id})
        from .audit import record_audit_event

        record_audit_event(db.session, user_id, "email_verified")
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Email verification could not be completed.")
        return (
            jsonify({"error": "This verification link is invalid or has expired."}),
            400,
        )

    return jsonify(
        {
            "email_verified": True,
            "message": "Your email is verified. You can now sign in.",
        }
    )


def _password_reset_rate_limit_key():
    """Rate-limit reset requests by a keyed account digest, never raw email."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    email = str(data.get("email", "")).strip().lower()
    secret = current_app.config["SECRET_KEY"]
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    digest = hmac.new(secret, email.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"password-reset:{digest}"


def _password_reset_link(token: str) -> str:
    base_url = (current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if not base_url or "\r" in base_url or "\n" in base_url:
        raise RuntimeError("Public application URL is not configured.")
    if current_app.config.get("APP_ENV") == "production" and not base_url.startswith("https://"):
        raise RuntimeError("Production email links must use HTTPS.")
    return f"{base_url}/#reset_password={token}"


@auth_bp.post("/password/reset/request")
@limiter.limit("3 per hour", key_func=_password_reset_rate_limit_key)
@limiter.limit("10 per hour")
def request_password_reset():
    """Send a reset link without revealing whether an account exists."""
    generic = {"message": "If the account is eligible, a password reset email will be sent."}
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    email = str(data.get("email", "")).strip().lower()
    if not email or len(email) > 320 or "@" not in email:
        return jsonify(generic)

    user = find_login_user(db.session, email)
    if user and user.is_active and user.email_verified and user.password_hash:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        recipient = user.email
        try:
            db.session.execute(
                delete(PasswordResetToken).where(PasswordResetToken.user_id == user.id)
            )
            db.session.add(
                PasswordResetToken(
                    user_id=user.id,
                    token_hash=token_hash,
                    expires_at=now + timedelta(minutes=30),
                )
            )
            db.session.commit()
            from .email import send_email

            link = _password_reset_link(raw_token)
            send_email(
                recipient,
                "Reset your SALES DASH password",
                "A password reset was requested for your SALES DASH account. "
                "Use this link within 30 minutes. It can be used once:\n\n"
                f"{link}\n\n"
                "If you did not request this, you can ignore this message.",
            )
        except Exception:
            db.session.rollback()
            # If delivery failed, invalidate the token so no unusable reset remains.
            try:
                find_login_user(db.session, email)
                db.session.execute(
                    delete(PasswordResetToken).where(
                        PasswordResetToken.token_hash == token_hash
                    )
                )
                db.session.commit()
            except Exception:
                db.session.rollback()
            current_app.logger.warning("Password reset email delivery failed.")
    return jsonify(generic)


@auth_bp.post("/password/reset/confirm")
@limiter.limit("10 per hour")
def confirm_password_reset():
    """Consume one valid reset token and revoke every active account session."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    raw_token = data.get("token", "")
    new_password = data.get("new_password", "")
    if (
        not isinstance(raw_token, str)
        or not 32 <= len(raw_token) <= 128
        or not isinstance(new_password, str)
        or not 12 <= len(new_password) <= 1024
    ):
        return (
            jsonify(
                {"error": "The reset link is invalid or expired, or the password is too short."}
            ),
            400,
        )

    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    try:
        if db.session.get_bind().dialect.name == "postgresql":
            activate_app_role(db.session)
            db.session.execute(
                text("SELECT set_config('app.password_reset_token_hash', :token_hash, true)"),
                {"token_hash": token_hash},
            )
        user_id = db.session.execute(
            update(PasswordResetToken)
            .where(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.consumed_at.is_(None),
                PasswordResetToken.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(PasswordResetToken.user_id)
        ).scalar_one_or_none()
        if user_id is None:
            db.session.rollback()
            return jsonify({"error": "The reset link is invalid or has expired."}), 400

        user_id = UUID(str(user_id))
        user = set_user_context(db.session, user_id)
        if not user.is_active or not user.email_verified or not user.password_hash:
            db.session.rollback()
            return jsonify({"error": "The reset link is invalid or has expired."}), 400
        try:
            password_hasher.verify(user.password_hash, new_password)
        except VerifyMismatchError:
            pass
        else:
            db.session.rollback()
            return (
                jsonify({"error": "Choose a password different from your current password."}),
                400,
            )

        user.password_hash = password_hasher.hash(new_password)
        user.auth_version += 1
        from .audit import record_audit_event

        record_audit_event(db.session, user.id, "password_reset")
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Password reset could not be completed.")
        return jsonify({"error": "The reset link is invalid or has expired."}), 400

    session.clear()
    return jsonify(
        {
            "password_reset": True,
            "message": "Your password has been reset. Sign in with your new password.",
        }
    )



@auth_bp.post("/login")
@limiter.limit("10 per hour", key_func=_login_account_rate_limit_key)
@limiter.limit("5 per minute; 20 per hour")
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    email = str(data.get("email", "")).strip().lower()
    password = data.get("password", "")
    if (
        not email
        or len(email) > 320
        or not isinstance(password, str)
        or not password
        or len(password) > 1024
    ):
        return jsonify({"error": "Enter your email and password."}), 400

    try:
        lockout_response = _login_lockout_response(email)
    except Exception:
        current_app.logger.warning("Login security store is unavailable.")
        return jsonify({"error": "Sign-in is temporarily unavailable. Please try again."}), 503
    if lockout_response is not None:
        return lockout_response

    user = find_login_user(db.session, email)
    stored_hash = (
        user.password_hash
        if user and user.is_active and user.password_hash
        else _DUMMY_PASSWORD_HASH
    )
    try:
        password_valid = password_hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        password_valid = False

    email_verified = False
    if user and user.is_active:
        email_verified = bool(
            db.session.scalar(
                select(User.email_verified).where(User.id == user.id),
            )
        )

    if (
        not user
        or not user.is_active
        or not user.password_hash
        or not password_valid
        or not email_verified
    ):
        try:
            lockout_response = _record_failed_login(email)
        except Exception:
            current_app.logger.warning("Login failure counter could not be updated.")
            return jsonify({"error": "Sign-in is temporarily unavailable. Please try again."}), 503
        if lockout_response is not None:
            return lockout_response
        return jsonify({"error": "Email or password is incorrect."}), 401

    try:
        _clear_login_failures(email)
    except Exception:
        current_app.logger.warning("Login failure counter could not be cleared.")
        return jsonify({"error": "Sign-in is temporarily unavailable. Please try again."}), 503

    user_id = user.id
    auth_version = user.auth_version
    from .mfa import is_mfa_enabled

    try:
        if is_mfa_enabled(user_id):
            session.clear()
            session["mfa_pending_user_id"] = str(user_id)
            session["mfa_pending_auth_version"] = auth_version
            session["mfa_pending_at"] = int(datetime.now(timezone.utc).timestamp())
            session.permanent = True
            return jsonify({"mfa_required": True})
        set_user_context(db.session, user_id)
        from .audit import record_audit_event

        record_audit_event(db.session, user_id, "login_succeeded")
        db.session.commit()
    except TenantAccessDenied:
        db.session.rollback()
        return jsonify({"error": "Unable to sign in. Contact your administrator."}), 401

    session.clear()
    session["user_id"] = str(user_id)
    session["auth_version"] = auth_version
    session.permanent = True
    return jsonify({"authenticated": True})


@auth_bp.post("/password")
@login_required
@limiter.limit("5 per hour")
def change_password(user):
    """Change the current password and revoke every existing account session."""
    data = request.get_json(silent=True) or {}
    current_password = data.get("current_password", "")
    new_password = data.get("new_password", "")
    if (
        not isinstance(current_password, str)
        or not current_password
        or len(current_password) > 1024
        or not isinstance(new_password, str)
        or len(new_password) < 12
        or len(new_password) > 1024
    ):
        return (
            jsonify(
                {
                    "error": (
                        "Enter your current password and a new password of at least "
                        "12 characters."
                    )
                }
            ),
            400,
        )

    if not user.password_hash:
        return (
            jsonify(
                {"error": "Complete password setup before changing your password."}
            ),
            403,
        )

    try:
        password_hasher.verify(user.password_hash, current_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return jsonify({"error": "Current password is incorrect."}), 403

    if user.password_hash:
        try:
            password_hasher.verify(user.password_hash, new_password)
        except VerifyMismatchError:
            pass
        else:
            return (
                jsonify(
                    {"error": "Choose a password different from your current password."}
                ),
                400,
            )

    user.password_hash = password_hasher.hash(new_password)
    user.auth_version += 1
    from .audit import record_audit_event

    record_audit_event(db.session, user.id, "password_changed")
    db.session.commit()
    session.clear()
    return jsonify({"password_changed": True, "authenticated": False})


@auth_bp.get("/me")
def me():
    user = _current_user()
    if user is None:
        return jsonify({"authenticated": False})

    memberships = db.session.scalars(
        select(CompanyMembership)
        .options(joinedload(CompanyMembership.company))
        .where(
            CompanyMembership.user_id == user.id,
            CompanyMembership.status == "active",
        )
        .order_by(CompanyMembership.created_at, CompanyMembership.company_id)
    ).unique().all()

    companies = [
        {
            "id": str(item.company.id),
            "name": item.company.name,
            "role": item.role,
        }
        for item in memberships
        if item.company.is_active
    ]

    selected_company_id = session.get("company_id")
    selected_company = None
    if selected_company_id:
        try:
            membership = set_tenant_context(
                db.session, user.id, UUID(selected_company_id)
            )
            selected_company = {
                "id": str(membership.company_id),
                "name": membership.company.name,
                "role": membership.role,
            }
        except (TenantAccessDenied, ValueError, TypeError):
            session.pop("company_id", None)

    return jsonify(
        {
            "authenticated": True,
            "user": {"id": str(user.id), "email": user.email, "display_name": user.display_name},
            "companies": companies,
            "selected_company": selected_company,
        }
    )


@auth_bp.post("/company")
@login_required
def select_company(user):
    data = request.get_json(silent=True) or {}
    try:
        company_id = UUID(str(data.get("company_id", "")))
        membership = set_tenant_context(db.session, user.id, company_id)
    except (ValueError, TypeError, TenantAccessDenied):
        db.session.rollback()
        return jsonify({"error": "You do not have access to that company."}), 403

    selected_company = {
        "id": str(membership.company_id),
        "name": membership.company.name,
        "role": membership.role,
    }
    from .audit import record_audit_event

    record_audit_event(db.session, user.id, "company_selected", company_id=company_id)
    db.session.commit()
    session["company_id"] = selected_company["id"]
    return jsonify({"selected_company": selected_company})


@auth_bp.post("/logout")
def logout():
    user = _current_user()
    if user is not None:
        from .audit import record_audit_event

        record_audit_event(db.session, user.id, "logout")
        db.session.commit()
    session.clear()
    return jsonify({"authenticated": False})
