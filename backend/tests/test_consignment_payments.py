
from datetime import date
from decimal import Decimal

from app import create_app
from app.extensions import db
from app.models import (
    Company, CompanyMembership, Supplier, SupplierConsignmentAgreement,
    ConsignmentSettlementStatement, ConsignmentSupplierPayment,
    ConsignmentSupplierPaymentAllocation, User,
)


def _client():
    app = create_app({
        "TESTING": True, "SECRET_KEY": "consignment-payment-tests",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False,
    })
    with app.app_context():
        db.create_all()
        user = User(email="pay-admin@example.test", email_verified=True)
        reviewer = User(email="pay-reviewer@example.test", email_verified=True)
        company = Company(name="Payment Test", slug="payment-test")
        db.session.add_all([user, reviewer, company])
        db.session.flush()
        db.session.add_all([
            CompanyMembership(user_id=user.id, company_id=company.id, role="admin", status="active"),
            CompanyMembership(user_id=reviewer.id, company_id=company.id, role="manager", status="active"),
        ])
        supplier = Supplier(
            company_id=company.id, legal_name="Payment Supplier", country="TZ",
            authorised_categories=["general"], authorised_brands=["Example"],
            authorised_territories=["tz"], licence_number="PAY-LIC-1",
            licence_issuer="Synthetic Authority", licence_valid_until=date.today(),
            submitted_by_user_id=user.id, reviewed_by_user_id=reviewer.id,
            status="approved",
        )
        db.session.add(supplier)
        db.session.flush()
        agreement = SupplierConsignmentAgreement(
            company_id=company.id, supplier_id=supplier.id,
            agreement_reference="PAY-AGREEMENT", effective_from=date.today(),
            currency="TZS", created_by_user_id=user.id,
        )
        db.session.add(agreement)
        db.session.flush()
        statement = ConsignmentSettlementStatement(
            company_id=company.id, agreement_id=agreement.id,
            period_start=date.today(), period_end=date.today(), currency="TZS",
            status="approved", total_amount=Decimal("100.00"),
            created_by_user_id=user.id, approved_by_user_id=user.id,
            approved_at=db.func.now(),
        )
        db.session.add(statement)
        db.session.commit()
        ids = (str(company.id), str(agreement.id), str(statement.id))
        user_id = str(user.id)
    client = app.test_client()
    # Set an authenticated test session with a real company membership.
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["company_id"] = ids[0]
        sess["auth_version"] = 1
    return app, client, ids


def test_partial_payment_and_overpayment_guard():
    app, client, (_company_id, agreement_id, statement_id) = _client()
    try:
        first = client.post(f"/api/consignment-agreements/{agreement_id}/payments", json={
            "payment_reference": "PAY-001", "payment_date": date.today().isoformat(),
            "payment_method": "bank_transfer", "amount": "40.00",
            "allocations": [{"statement_id": statement_id, "amount": "40.00"}],
        })
        assert first.status_code == 201, first.json
        balance = client.get(f"/api/consignment-settlements/{statement_id}/balance")
        assert balance.status_code == 200
        assert balance.json["payment_status"] == "partially_paid"
        assert balance.json["outstanding_amount"] == "60.00"

        over = client.post(f"/api/consignment-agreements/{agreement_id}/payments", json={
            "payment_reference": "PAY-002", "payment_date": date.today().isoformat(),
            "payment_method": "bank_transfer", "amount": "60.01",
            "allocations": [{"statement_id": statement_id, "amount": "60.01"}],
        })
        assert over.status_code == 400
        assert "outstanding balance" in over.json["error"]
        with app.app_context():
            assert db.session.query(ConsignmentSupplierPayment).count() == 1
            assert db.session.query(ConsignmentSupplierPaymentAllocation).count() == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_payment_rejects_draft_and_negative_credit_statements():
    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            statement = db.session.query(ConsignmentSettlementStatement).one()
            statement.status = "draft"
            db.session.commit()
        payload = {
            "payment_reference": "PAY-DRAFT", "payment_date": date.today().isoformat(),
            "payment_method": "cash", "amount": "1.00",
            "allocations": [{"statement_id": statement_id, "amount": "1.00"}],
        }
        draft = client.post(f"/api/consignment-agreements/{agreement_id}/payments", json=payload)
        assert draft.status_code == 400
        assert "approved statements" in draft.json["error"]
        with app.app_context():
            statement = db.session.query(ConsignmentSettlementStatement).one()
            statement.status = "approved"
            statement.total_amount = Decimal("-5.00")
            db.session.commit()
        payload["payment_reference"] = "PAY-CREDIT"
        credit = client.post(f"/api/consignment-agreements/{agreement_id}/payments", json=payload)
        assert credit.status_code == 400
        assert "credit adjustments" in credit.json["error"]
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_payment_can_allocate_statement_and_prevents_double_payment():
    from app.models import SupplierPayment, SupplierPaymentAllocation

    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            agreement = db.session.get(SupplierConsignmentAgreement, agreement_id)
            supplier_id = str(agreement.supplier_id)
        payload = {
            "payment_reference": "SUPPLIER-PAY-001",
            "payment_date": date.today().isoformat(),
            "payment_method": "bank_transfer",
            "currency": "TZS",
            "amount": "40.00",
            "allocations": [{"statement_id": statement_id, "amount": "40.00"}],
        }
        recorded = client.post(
            f"/api/suppliers/{supplier_id}/payments", json=payload
        )
        assert recorded.status_code == 201, recorded.json
        assert recorded.json["item"]["allocations"][0]["statement_id"] == statement_id

        balance = client.get(f"/api/consignment-settlements/{statement_id}/balance")
        assert balance.status_code == 200
        assert balance.json["allocated_amount"] == "40.00"
        assert balance.json["outstanding_amount"] == "60.00"
        assert balance.json["payment_status"] == "partially_paid"

        duplicate_ledger = client.post(
            f"/api/consignment-agreements/{agreement_id}/payments",
            json={
                "payment_reference": "SUPPLIER-PAY-001",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "amount": "1.00",
                "allocations": [{"statement_id": statement_id, "amount": "1.00"}],
            },
        )
        assert duplicate_ledger.status_code == 400
        assert "already recorded in the supplier payment ledger" in duplicate_ledger.json["error"]

        over = dict(payload)
        over["payment_reference"] = "SUPPLIER-PAY-002"
        over["amount"] = "60.01"
        over["allocations"] = [{"statement_id": statement_id, "amount": "60.01"}]
        rejected = client.post(
            f"/api/suppliers/{supplier_id}/payments", json=over
        )
        assert rejected.status_code == 400
        assert "outstanding balance" in rejected.json["error"]

        legacy_over = client.post(
            f"/api/consignment-agreements/{agreement_id}/payments",
            json={
                "payment_reference": "LEGACY-OVER-001",
                "payment_date": date.today().isoformat(),
                "payment_method": "cash",
                "amount": "60.01",
                "allocations": [{"statement_id": statement_id, "amount": "60.01"}],
            },
        )
        assert legacy_over.status_code == 400
        with app.app_context():
            assert db.session.query(SupplierPayment).count() == 1
            assert db.session.query(SupplierPaymentAllocation).count() == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_payment_requires_full_allocation_and_rejects_credit_statement():
    app, client, (_company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            supplier_id = str(db.session.get(SupplierConsignmentAgreement, agreement_id).supplier_id)
            statement = db.session.get(ConsignmentSettlementStatement, statement_id)
            statement.total_amount = Decimal("-5.00")
            db.session.commit()
        response = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "CREDIT-STATEMENT-PAY",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "1.00",
                "allocations": [{"statement_id": statement_id, "amount": "1.00"}],
            },
        )
        assert response.status_code == 400
        assert "credit statements" in response.json["error"]
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()
