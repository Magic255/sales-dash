from sqlalchemy import select

from app.models import PlatformOwner, User


def test_create_platform_owner_grants_global_role_without_company_access(tmp_path):
    from tests.test_operator_provisioning import make_provisioning_app

    application = make_provisioning_app(tmp_path)
    try:
        result = application.test_cli_runner().invoke(
            args=["create-platform-owner"],
            input="owner@example.test\nPlatform Owner\n",
        )
        assert result.exit_code == 0, result.output
        assert "Email verification is still required" in result.output
        with application.app_context():
            user = __import__("app.extensions", fromlist=["db"]).db.session.scalar(
                select(User).where(User.email == "owner@example.test")
            )
            assert user is not None
            assert user.email_verified is False
            assert __import__("app.extensions", fromlist=["db"]).db.session.get(
                PlatformOwner, user.id
            ) is not None
            assert user.memberships == []
    finally:
        with application.app_context():
            from app.extensions import db
            db.session.remove()
            db.drop_all()
