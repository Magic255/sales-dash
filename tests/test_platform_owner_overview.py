"""PostgreSQL tests for the platform-owner metadata boundary."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import create_app
from app.extensions import db
from app.models import Company, CompanyMembership, PlatformOwner, User
from app.tenancy import set_user_context


@pytest.fixture
def platform_postgres_app():
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "platform-metadata-test-secret",
            "SQLALCHEMY_DATABASE_URI": os.environ.get("DATABASE_URL", "sqlite://"),
        }
    )
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Platform metadata security tests require PostgreSQL.")
        yield app


def test_platform_owner_summary_is_metadata_only_and_owner_gated(platform_postgres_app):
    with platform_postgres_app.app_context():
        suffix = uuid4().hex
        owner = User(email=f"platform-owner-{suffix}@example.test")
        member = User(email=f"company-member-{suffix}@example.test")
        company = Company(name=f"Metadata Company {suffix}", slug=f"metadata-{suffix}")
        db.session.add_all([owner, member, company])
        db.session.flush()
        db.session.add_all(
            [
                PlatformOwner(user_id=owner.id, granted_by="test"),
                CompanyMembership(
                    user_id=member.id,
                    company_id=company.id,
                    role="admin",
                    status="active",
                ),
            ]
        )
        db.session.commit()
        owner_id = owner.id
        company_name = company.name

        set_user_context(db.session, owner_id)
        summary = db.session.execute(
            text("SELECT public.platform_owner_summary()")
        ).scalar_one()

        assert summary["companies"]["total"] >= 1
        assert summary["users"]["total"] >= 2
        account = next(
            item for item in summary["company_accounts"]
            if item["name"] == company_name
        )
        assert account["status"] == "active"
        assert account["member_count"] == 1
        assert account["active_member_count"] == 1
        assert any(
            role["role"] == "admin" and role["count"] >= 1
            for role in summary["membership_roles"]
        )
        assert "email" not in summary
        assert "sales" not in summary
        assert "customers" not in summary

        outsider = User(email=f"not-platform-owner-{suffix}@example.test")
        db.session.commit()
        db.session.add(outsider)
        db.session.commit()
        outsider_id = outsider.id
        set_user_context(db.session, outsider_id)
        with pytest.raises(DBAPIError):
            db.session.execute(
                text("SELECT public.platform_owner_summary()")
            ).scalar_one()
        db.session.rollback()
