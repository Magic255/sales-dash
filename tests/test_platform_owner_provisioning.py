from sqlalchemy import select

from app import create_app
from app.extensions import db
from app.models import CompanyMembership, PlatformOwner, User


def test_create_platform_owner_grants_global_role_without_company_access(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'platform-owner.sqlite'}"
    application = create_app({
        "TESTING": True,
        "SECRET_KEY": "platform-owner-test-secret",
        "SQLALCHEMY_DATABASE_URI": database_url,
        "ADMIN_DATABASE_URL": database_url,
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    with application.app_context():
        db.create_all()
    try:
        result = application.test_cli_runner().invoke(
            args=["create-platform-owner"],
            input="owner@example.test\nPlatform Owner\n",
        )
        assert result.exit_code == 0, result.output
        assert "Email verification and private password setup are still required" in result.output
        with application.app_context():
            user = db.session.scalar(
                select(User).where(User.email == "owner@example.test")
            )
            assert user is not None
            assert user.email_verified is False
            assert db.session.get(PlatformOwner, user.id) is not None
            assert db.session.query(CompanyMembership).filter_by(
                user_id=user.id
            ).count() == 0
    finally:
        with application.app_context():
            db.session.remove()
            db.drop_all()
