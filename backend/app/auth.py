"""Session-based authentication and company selection endpoints."""

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from flask import Blueprint, current_app, jsonify, request, session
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
        return jsonify({"error": "Email or password is incorrect."}), 401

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

    from .models import PlatformOwner

    is_platform_owner = db.session.get(PlatformOwner, user.id) is not None
    return jsonify(
        {
            "authenticated": True,
            "user": {
                "id": str(user.id),
                "email": user.email,
                "display_name": user.display_name,
                "is_platform_owner": is_platform_owner,
            },
            "is_platform_owner": is_platform_owner,
            "companies": companies,
            "selected_company": selected_company,
        }
    )



def _platform_deployments(target: str) -> dict:
    """Read deployment metadata from Vercel without exposing the access token."""
    token = current_app.config.get("VERCEL_ACCESS_TOKEN") or current_app.config.get(
        "VERCEL_TOKEN"
    )
    project_id = current_app.config.get("VERCEL_PROJECT_ID")
    team_id = current_app.config.get("VERCEL_TEAM_ID")
    team_slug = current_app.config.get("VERCEL_TEAM_SLUG")
    if not token or not project_id or not (team_id or team_slug):
        return {"status": "not_configured", "items": []}

    params = {"projectId": project_id, "limit": 20, "target": target}
    if team_id:
        params["teamId"] = team_id
    elif team_slug:
        params["slug"] = team_slug
    request_url = "https://api.vercel.com/v6/deployments?" + urlencode(params)
    request = Request(
        request_url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=6) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        current_app.logger.warning("Platform owner deployment metadata is unavailable.")
        return {"status": "unavailable", "items": []}

    items = []
    for deployment in payload.get("deployments", []):
        hostname = deployment.get("url")
        if not isinstance(hostname, str) or not hostname.endswith(".vercel.app"):
            continue
        meta = deployment.get("meta") or {}
        items.append(
            {
                "id": deployment.get("uid") or deployment.get("id"),
                "url": f"https://{hostname}",
                "state": deployment.get("state", "UNKNOWN"),
                "created_at": deployment.get("createdAt"),
                "branch": meta.get("githubCommitRef"),
                "commit": meta.get("githubCommitSha"),
                "message": meta.get("githubCommitMessage"),
                "environment": target,
            }
        )
    return {"status": "connected", "items": items}


UUID_REPOSITORY = __import__("re").compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")



def _github_items(path: str) -> dict:
    """Read public repository issue or pull-request metadata; never fetch source data."""
    repository = current_app.config.get("GITHUB_REPOSITORY", "Magic255/sales-dash")
    token = current_app.config.get("GITHUB_READ_TOKEN")
    if not isinstance(repository, str) or not UUID_REPOSITORY.fullmatch(repository):
        return {"status": "not_configured", "items": []}
    request = Request(
        f"https://api.github.com/repos/{repository}/{path}?state=open&per_page=8",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "sales-dash-platform-overview",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with urlopen(request, timeout=6) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        current_app.logger.warning("Platform owner development metadata is unavailable.")
        return {"status": "unavailable", "items": []}
    items = []
    for item in payload if isinstance(payload, list) else []:
        if path == "issues" and item.get("pull_request"):
            continue
        if path == "pulls":
            items.append(
                {
                    "number": item.get("number"),
                    "title": item.get("title"),
                    "url": item.get("html_url"),
                    "branch": (item.get("head") or {}).get("ref"),
                    "updated_at": item.get("updated_at"),
                }
            )
        else:
            items.append(
                {
                    "number": item.get("number"),
                    "title": item.get("title"),
                    "url": item.get("html_url"),
                    "updated_at": item.get("updated_at"),
                }
            )
    return {"status": "connected", "items": items}


@auth_bp.get("/platform/overview")
@login_required
def platform_owner_overview(user):
    """Return platform operations metadata only; never query tenant business records."""
    from .models import PlatformOwner

    if db.session.get(PlatformOwner, user.id) is None:
        return jsonify({"error": "Platform owner access required."}), 403

    modules = [
        {"name": "Customers", "category": "Business", "status": "available"},
        {"name": "Products", "category": "Business", "status": "available"},
        {"name": "Inventory", "category": "Operations", "status": "available"},
        {"name": "Sales", "category": "Business", "status": "available"},
        {"name": "Reports & analytics", "category": "Insights", "status": "available"},
        {"name": "Team management", "category": "Administration", "status": "available"},
        {"name": "Discount approvals", "category": "Administration", "status": "available"},
        {"name": "Company settings", "category": "Administration", "status": "available"},
        {"name": "Notifications", "category": "Operations", "status": "available"},
        {"name": "Platform owner dashboard", "category": "Platform", "status": "in_progress"},
        {"name": "Vercel deployment monitoring", "category": "Platform", "status": "in_progress"},
    ]
    try:
        db.session.execute(text("SELECT 1"))
        system_health = {"status": "healthy", "database": "connected"}
    except Exception:
        db.session.rollback()
        system_health = {"status": "degraded", "database": "unavailable"}
    return jsonify(
        {
            "modules": modules,
            "system_health": system_health,
            "development": {
                "pull_requests": _github_items("pulls"),
                "issues": _github_items("issues"),
            },
            "deployments": {
                "preview": _platform_deployments("preview"),
                "production": _platform_deployments("production"),
            },
            "security_boundary": (
                "Platform oversight includes application and deployment metadata only. "
                "Company customer, sales, inventory, and supplier records remain tenant-isolated."
            ),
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

@login_required
def platform_owner_overview(user):
    """Return platform operations metadata only; never query tenant business records."""
    from .models import PlatformOwner

    if db.session.get(PlatformOwner, user.id) is None:
        return jsonify({"error": "Platform owner access required."}), 403

    modules = [
        {"name": "Customers", "category": "Business", "status": "available"},
        {"name": "Products", "category": "Business", "status": "available"},
        {"name": "Inventory", "category": "Operations", "status": "available"},
        {"name": "Sales", "category": "Business", "status": "available"},
        {"name": "Reports & analytics", "category": "Insights", "status": "available"},
        {"name": "Team management", "category": "Administration", "status": "available"},
        {"name": "Discount approvals", "category": "Administration", "status": "available"},
        {"name": "Company settings", "category": "Administration", "status": "available"},
        {"name": "Notifications", "category": "Operations", "status": "available"},
        {"name": "Platform owner dashboard", "category": "Platform", "status": "in_progress"},
        {"name": "Vercel deployment monitoring", "category": "Platform", "status": "in_progress"},
    ]
    return jsonify(
        {
            "modules": modules,
            "deployments": {
                "preview": _platform_deployments("preview"),
                "production": _platform_deployments("production"),
            },
            "security_boundary": (
                "Platform oversight includes application and deployment metadata only. "
                "Company customer, sales, inventory, and supplier records remain tenant-isolated."
            ),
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
