from datetime import date
from decimal import Decimal

from argon2 import PasswordHasher

from app import create_app
from app.extensions import db
from app.models import Company, CompanyMembership, Customer, Sale, User


def make_client(role="manager", suffix="dashboard"):
    application = create_app({
        "TESTING": True,
        "SECRET_KEY": "dashboard-salespeople-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    with application.app_context():
        db.create_all()
        user = User(
            email=f"{role}-{suffix}@example.test",
            password_hash=PasswordHasher().hash("a-very-strong-test-password"),
            email_verified=True,
        )
        company = Company(
            name="Dashboard Company",
            slug=f"dashboard-{role}-{suffix}",
        )
        db.session.add_all([user, company])
        db.session.flush()
        db.session.add(CompanyMembership(
            user_id=user.id,
            company_id=company.id,
            role=role,
            status="active",
        ))
        company_id = str(company.id)
        db.session.commit()

    client = application.test_client()
    assert client.post("/api/auth/login", json={
        "email": f"{role}-{suffix}@example.test",
        "password": "a-very-strong-test-password",
    }).status_code == 200
    assert client.post(
        "/api/auth/company", json={"company_id": company_id}
    ).status_code == 200
    return application, client


def cleanup(application):
    with application.app_context():
        db.session.remove()
        db.drop_all()


def test_dashboard_salespeople_groups_completed_sales_by_currency_and_date():
    application, client = make_client()
    try:
        with application.app_context():
            manager = db.session.query(User).filter_by(
                email="manager-dashboard@example.test"
            ).one()
            company = db.session.query(Company).filter_by(
                slug="dashboard-manager-dashboard"
            ).one()
            customer = Customer(
                company_id=company.id,
                created_by_user_id=manager.id,
                name="Synthetic dashboard customer",
            )
            active_seller = User(
                email="active-seller@example.test",
                display_name="Active Seller",
                password_hash=PasswordHasher().hash("a-very-strong-test-password"),
                email_verified=True,
            )
            inactive_seller = User(
                email="inactive-seller@example.test",
                display_name="Inactive Seller",
                password_hash=PasswordHasher().hash("a-very-strong-test-password"),
                email_verified=True,
            )
            db.session.add_all([customer, active_seller, inactive_seller])
            db.session.flush()
            db.session.add_all([
                CompanyMembership(
                    user_id=active_seller.id,
                    company_id=company.id,
                    role="salesperson",
                    status="active",
                ),
                CompanyMembership(
                    user_id=inactive_seller.id,
                    company_id=company.id,
                    role="salesperson",
                    status="suspended",
                ),
            ])
            db.session.flush()

            def sale(number, seller_id, sale_date, currency, amount, status="completed"):
                return Sale(
                    company_id=company.id,
                    sale_number=number,
                    customer_id=customer.id,
                    salesperson_user_id=seller_id,
                    created_by_user_id=manager.id,
                    status=status,
                    sale_date=sale_date,
                    currency=currency,
                    total_amount=Decimal(amount),
                )

            db.session.add_all([
                sale("DASH-TZS-1", active_seller.id, date(2026, 11, 5), "TZS", "100.00"),
                sale("DASH-TZS-2", active_seller.id, date(2026, 11, 8), "TZS", "200.00"),
                sale("DASH-USD-1", active_seller.id, date(2026, 11, 9), "USD", "5.00"),
                sale("DASH-DRAFT", active_seller.id, date(2026, 11, 10), "TZS", "900.00", "draft"),
                sale("DASH-OUTSIDE", active_seller.id, date(2026, 10, 31), "TZS", "700.00"),
                sale("DASH-SUSPENDED", inactive_seller.id, date(2026, 11, 11), "TZS", "500.00"),
            ])
            db.session.commit()

        response = client.get(
            "/api/dashboard/salespeople?from=2026-11-01&to=2026-11-30"
        )
        assert response.status_code == 200
        assert response.json["from"] == "2026-11-01"
        assert response.json["to"] == "2026-11-30"
        assert len(response.json["salespeople"]) == 1
        seller = response.json["salespeople"][0]
        assert seller["name"] == "Active Seller"
        assert seller["by_currency"] == [
            {
                "currency": "TZS",
                "revenue": "300.00",
                "completed_sales": 2,
                "average_sale": "150.00",
            },
            {
                "currency": "USD",
                "revenue": "5.00",
                "completed_sales": 1,
                "average_sale": "5.00",
            },
        ]
    finally:
        cleanup(application)


def test_dashboard_salespeople_rejects_invalid_and_excessive_date_ranges():
    application, client = make_client()
    try:
        reversed_range = client.get(
            "/api/dashboard/salespeople?from=2026-12-01&to=2026-11-01"
        )
        excessive_range = client.get(
            "/api/dashboard/salespeople?from=2025-01-01&to=2026-11-18"
        )
        malformed_range = client.get(
            "/api/dashboard/salespeople?from=not-a-date"
        )
        assert reversed_range.status_code == 400
        assert excessive_range.status_code == 400
        assert malformed_range.status_code == 400
    finally:
        cleanup(application)


def test_salesperson_cannot_view_company_wide_salesperson_performance():
    application, client = make_client(role="salesperson", suffix="restricted")
    try:
        response = client.get("/api/dashboard/salespeople")
        assert response.status_code == 403
    finally:
        cleanup(application)
