from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from argon2 import PasswordHasher
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import create_app
from app.expiry_alerts import run_daily_expiry_digest
from app.extensions import db
from app.models import (
    AppNotification,
    Company,
    CompanyMembership,
    Product,
    StockBatch,
    StockMovement,
    User,
)


def make_expiry_app():
    application = create_app({
        "TESTING": True,
        "SECRET_KEY": "expiry-alert-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    with application.app_context():
        db.create_all()
        admin = User(
            email=f"admin-{uuid4()}@example.test",
            password_hash=PasswordHasher().hash("strong-test-password-123"),
            email_verified=True,
        )
        manager = User(
            email=f"manager-{uuid4()}@example.test",
            password_hash=PasswordHasher().hash("strong-test-password-123"),
            email_verified=True,
        )
        salesperson = User(
            email=f"sales-{uuid4()}@example.test",
            password_hash=PasswordHasher().hash("strong-test-password-123"),
            email_verified=True,
        )
        company = Company(name="Expiry Test", slug=f"expiry-{uuid4().hex}")
        db.session.add_all([admin, manager, salesperson, company])
        db.session.flush()
        db.session.add_all([
            CompanyMembership(
                company_id=company.id, user_id=admin.id,
                role="admin", status="active",
            ),
            CompanyMembership(
                company_id=company.id, user_id=manager.id,
                role="manager", status="active",
            ),
            CompanyMembership(
                company_id=company.id, user_id=salesperson.id,
                role="salesperson", status="active",
            ),
        ])
        db.session.flush()

        expiring_product = Product(
            company_id=company.id,
            sku="EXPIRING-1",
            name="Expiring item",
            unit_price=Decimal("10.00"),
            cost_price=Decimal("0.00"),
            minimum_selling_price=Decimal("0.00"),
            track_inventory=True,
            low_stock_threshold=Decimal("0.000"),
            currency="TZS",
            is_active=True,
            created_by_user_id=admin.id,
        )
        expired_product = Product(
            company_id=company.id,
            sku="EXPIRED-1",
            name="Expired item",
            unit_price=Decimal("10.00"),
            cost_price=Decimal("0.00"),
            minimum_selling_price=Decimal("0.00"),
            track_inventory=True,
            low_stock_threshold=Decimal("0.000"),
            currency="TZS",
            is_active=True,
            created_by_user_id=admin.id,
        )
        depleted_product = Product(
            company_id=company.id,
            sku="DEPLETED-1",
            name="Depleted item",
            unit_price=Decimal("10.00"),
            cost_price=Decimal("0.00"),
            minimum_selling_price=Decimal("0.00"),
            track_inventory=True,
            low_stock_threshold=Decimal("0.000"),
            currency="TZS",
            is_active=True,
            created_by_user_id=admin.id,
        )
        db.session.add_all([expiring_product, expired_product, depleted_product])
        db.session.flush()
        expiring_batch = StockBatch(
            company_id=company.id,
            product_id=expiring_product.id,
            batch_code="EXP-001",
            expiry_date=date(2026, 11, 30),
        )
        expired_batch = StockBatch(
            company_id=company.id,
            product_id=expired_product.id,
            batch_code="OLD-001",
            expiry_date=date(2026, 11, 29),
        )
        depleted_batch = StockBatch(
            company_id=company.id,
            product_id=depleted_product.id,
            batch_code="EMPTY-001",
            expiry_date=date(2026, 11, 29),
        )
        db.session.add_all([expiring_batch, expired_batch, depleted_batch])
        db.session.flush()
        db.session.add_all([
            StockMovement(
                company_id=company.id, product_id=expiring_product.id,
                batch_id=expiring_batch.id, actor_user_id=admin.id,
                movement_type="received", quantity=Decimal("5.000"),
                reason="Test receipt",
            ),
            StockMovement(
                company_id=company.id, product_id=expired_product.id,
                batch_id=expired_batch.id, actor_user_id=admin.id,
                movement_type="received", quantity=Decimal("3.000"),
                reason="Test receipt",
            ),
            StockMovement(
                company_id=company.id, product_id=depleted_product.id,
                batch_id=depleted_batch.id, actor_user_id=admin.id,
                movement_type="received", quantity=Decimal("2.000"),
                reason="Test receipt",
            ),
            StockMovement(
                company_id=company.id, product_id=depleted_product.id,
                batch_id=depleted_batch.id, actor_user_id=admin.id,
                movement_type="adjustment_decrease", quantity=Decimal("2.000"),
                reason="Test depletion",
            ),
        ])
        db.session.commit()
        identity = {
            "company_id": company.id,
            "admin_id": admin.id,
            "manager_id": manager.id,
            "salesperson_id": salesperson.id,
        }
    return application, identity


def test_daily_expiry_digest_is_deduplicated_and_only_admins_managers_receive_it():
    application, identity = make_expiry_app()
    today = date(2026, 11, 30)
    try:
        with application.app_context():
            with Session(db.engine) as worker_session:
                first = run_daily_expiry_digest(worker_session, today=today)
            assert first["companies_processed"] == 1
            assert first["batch_transitions"] == 2
            assert first["digest_notifications"] == 2

            notifications = db.session.scalars(
                select(AppNotification).order_by(AppNotification.recipient_user_id)
            ).all()
            assert len(notifications) == 2
            assert {item.recipient_user_id for item in notifications} == {
                identity["admin_id"], identity["manager_id"]
            }
            assert all(
                item.notification_type == "inventory_expiry_digest"
                for item in notifications
            )
            assert all("EXP-001" in item.message for item in notifications)
            assert all("OLD-001" in item.message for item in notifications)
            assert all("EMPTY-001" not in item.message for item in notifications)

            with Session(db.engine) as worker_session:
                repeated = run_daily_expiry_digest(worker_session, today=today)
            assert repeated["batch_transitions"] == 0
            assert repeated["digest_notifications"] == 0
            assert db.session.scalar(
                select(func.count()).select_from(AppNotification)
            ) == 2

            with Session(db.engine) as worker_session:
                next_day = run_daily_expiry_digest(
                    worker_session, today=today + timedelta(days=1)
                )
            # The first batch transitions from expiring-soon to expired.
            assert next_day["batch_transitions"] == 1
            assert next_day["digest_notifications"] == 2
            all_notifications = db.session.scalars(
                db.select(AppNotification)
            ).all()
            assert len(all_notifications) == 4
            expired_only_digests = sum(
                "1 expired, 0 nearing expiry" in item.title
                for item in all_notifications
            )
            assert expired_only_digests == 2
    finally:
        with application.app_context():
            db.session.remove()
            db.drop_all()
