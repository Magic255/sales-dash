from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from app import create_app
from app.extensions import db
from app.models import (
    Company,
    CompanyMembership,
    ConsignmentSettlementStatement,
    ConsignmentSupplierPayment,
    ConsignmentSupplierPaymentAllocation,
    Supplier,
    SupplierConsignmentAgreement,
    User,
)


def _client():
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "consignment-payment-tests",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
        }
    )
    with app.app_context():
        db.create_all()
        user = User(email="pay-admin@example.test", email_verified=True)
        reviewer = User(email="pay-reviewer@example.test", email_verified=True)
        company = Company(name="Payment Test", slug="payment-test")
        db.session.add_all([user, reviewer, company])
        db.session.flush()
        db.session.add_all(
            [
                CompanyMembership(
                    user_id=user.id, company_id=company.id, role="admin", status="active"
                ),
                CompanyMembership(
                    user_id=reviewer.id, company_id=company.id, role="manager", status="active"
                ),
            ]
        )
        supplier = Supplier(
            company_id=company.id,
            legal_name="Payment Supplier",
            country="TZ",
            authorised_categories=["general"],
            authorised_brands=["Example"],
            authorised_territories=["tz"],
            licence_number="PAY-LIC-1",
            licence_issuer="Synthetic Authority",
            licence_valid_until=date.today(),
            submitted_by_user_id=user.id,
            reviewed_by_user_id=reviewer.id,
            status="approved",
        )
        db.session.add(supplier)
        db.session.flush()
        agreement = SupplierConsignmentAgreement(
            company_id=company.id,
            supplier_id=supplier.id,
            agreement_reference="PAY-AGREEMENT",
            effective_from=date.today(),
            currency="TZS",
            created_by_user_id=user.id,
        )
        db.session.add(agreement)
        db.session.flush()
        statement = ConsignmentSettlementStatement(
            company_id=company.id,
            agreement_id=agreement.id,
            period_start=date.today(),
            period_end=date.today(),
            currency="TZS",
            status="approved",
            total_amount=Decimal("100.00"),
            created_by_user_id=user.id,
            approved_by_user_id=user.id,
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
        first = client.post(
            f"/api/consignment-agreements/{agreement_id}/payments",
            json={
                "payment_reference": "PAY-001",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "amount": "40.00",
                "allocations": [{"statement_id": statement_id, "amount": "40.00"}],
            },
        )
        assert first.status_code == 201, first.json
        balance = client.get(f"/api/consignment-settlements/{statement_id}/balance")
        assert balance.status_code == 200
        assert balance.json["payment_status"] == "partially_paid"
        assert balance.json["outstanding_amount"] == "60.00"

        over = client.post(
            f"/api/consignment-agreements/{agreement_id}/payments",
            json={
                "payment_reference": "PAY-002",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "amount": "60.01",
                "allocations": [{"statement_id": statement_id, "amount": "60.01"}],
            },
        )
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
            "payment_reference": "PAY-DRAFT",
            "payment_date": date.today().isoformat(),
            "payment_method": "cash",
            "amount": "1.00",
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
        recorded = client.post(f"/api/suppliers/{supplier_id}/payments", json=payload)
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
        rejected = client.post(f"/api/suppliers/{supplier_id}/payments", json=over)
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
            supplier_id = str(
                db.session.get(SupplierConsignmentAgreement, agreement_id).supplier_id
            )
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


def test_pending_payout_reserves_balance_and_simulation_releases_without_payment():
    from app.models import (
        SupplierBeneficiary,
        SupplierPayment,
        SupplierPayoutAllocation,
        SupplierPayoutInstruction,
    )

    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            admin = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="admin")
                .one()
            )
            manager = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="manager")
                .one()
            )
            agreement = db.session.get(SupplierConsignmentAgreement, agreement_id)
            supplier_id = str(agreement.supplier_id)
            beneficiary = SupplierBeneficiary(
                company_id=company_id,
                supplier_id=agreement.supplier_id,
                channel="bank_transfer",
                provider_name="Synthetic Bank",
                beneficiary_name="Payment Supplier",
                destination_masked="****1234",
                currency="TZS",
                status="verified",
                created_by_user_id=manager.user_id,
                verified_by_user_id=admin.user_id,
                verified_at=datetime.now(timezone.utc),
            )
            db.session.add(beneficiary)
            db.session.commit()
            beneficiary_id = str(beneficiary.id)
            reviewer_id = str(manager.user_id)

        payout = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "60.00",
                "currency": "TZS",
                "purpose_reference": "STATEMENT-RESERVATION",
                "idempotency_key": "PAYOUT-RESERVE-001",
                "allocations": [{"statement_id": statement_id, "amount": "60.00"}],
            },
        )
        assert payout.status_code == 201, payout.json
        payout_id = payout.json["item"]["id"]
        assert payout.json["item"]["allocations"][0]["amount"] == "60.00"

        obligations = client.get(f"/api/suppliers/{supplier_id}/obligations")
        statement = obligations.json["items"]["consignment_statements"][0]
        assert statement["outstanding"] == "100.00"
        assert statement["reserved_for_payout"] == "60.00"
        assert statement["available_to_pay"] == "40.00"

        manual_over = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "MANUAL-RESERVED-OVER",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "40.01",
                "allocations": [{"statement_id": statement_id, "amount": "40.01"}],
            },
        )
        assert manual_over.status_code == 400
        assert "outstanding balance" in manual_over.json["error"]

        second_payout = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "40.01",
                "currency": "TZS",
                "purpose_reference": "SECOND-STATEMENT-RESERVATION",
                "idempotency_key": "PAYOUT-RESERVE-002",
                "allocations": [{"statement_id": statement_id, "amount": "40.01"}],
            },
        )
        assert second_payout.status_code == 400
        assert "available balance" in second_payout.json["error"]

        reviewer = app.test_client()
        with reviewer.session_transaction() as sess:
            sess["user_id"] = reviewer_id
            sess["company_id"] = company_id
            sess["auth_version"] = 1
        simulated = reviewer.post(f"/api/supplier-payouts/{payout_id}/approve-and-simulate")
        assert simulated.status_code == 200, simulated.json
        assert simulated.json["item"]["simulated"] is True

        obligations = client.get(f"/api/suppliers/{supplier_id}/obligations")
        statement = obligations.json["items"]["consignment_statements"][0]
        assert statement["outstanding"] == "100.00"
        assert statement["reserved_for_payout"] == "0"
        assert statement["available_to_pay"] == "100.00"
        with app.app_context():
            assert db.session.query(SupplierPayoutInstruction).one().status == "simulated_success"
            assert db.session.query(SupplierPayoutAllocation).count() == 1
            assert db.session.query(SupplierPayment).count() == 0

        actual = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "ACTUAL-AFTER-SIMULATION",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "100.00",
                "allocations": [{"statement_id": statement_id, "amount": "100.00"}],
            },
        )
        assert actual.status_code == 201, actual.json
        balance = client.get(f"/api/consignment-settlements/{statement_id}/balance")
        assert balance.json["outstanding_amount"] == "0.00"
        assert balance.json["available_to_pay"] == "0.00"
        with app.app_context():
            assert db.session.query(SupplierPayment).count() == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_cancelling_pending_payout_releases_reserved_statement_balance():
    from app.models import SupplierBeneficiary

    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            admin = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="admin")
                .one()
            )
            manager = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="manager")
                .one()
            )
            agreement = db.session.get(SupplierConsignmentAgreement, agreement_id)
            supplier_id = str(agreement.supplier_id)
            beneficiary = SupplierBeneficiary(
                company_id=company_id,
                supplier_id=agreement.supplier_id,
                channel="mobile_money",
                provider_name="Synthetic Mobile",
                beneficiary_name="Payment Supplier",
                destination_masked="***5678",
                currency="TZS",
                status="verified",
                created_by_user_id=manager.user_id,
                verified_by_user_id=admin.user_id,
                verified_at=datetime.now(timezone.utc),
            )
            db.session.add(beneficiary)
            db.session.commit()
            beneficiary_id = str(beneficiary.id)

        payout = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "25.00",
                "currency": "TZS",
                "purpose_reference": "CANCEL-RESERVATION",
                "idempotency_key": "PAYOUT-CANCEL-001",
                "allocations": [{"statement_id": statement_id, "amount": "25.00"}],
            },
        )
        assert payout.status_code == 201, payout.json
        cancelled = client.post(f"/api/supplier-payouts/{payout.json['item']['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json["item"]["status"] == "cancelled"
        obligations = client.get(f"/api/suppliers/{supplier_id}/obligations")
        statement = obligations.json["items"]["consignment_statements"][0]
        assert statement["reserved_for_payout"] == "0"
        assert statement["available_to_pay"] == "100.00"
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_negative_consignment_credit_offsets_a_later_statement_before_payment():
    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            agreement = db.session.get(SupplierConsignmentAgreement, agreement_id)
            supplier_id = str(agreement.supplier_id)
            user = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="admin")
                .one()
            )
            credit_statement = ConsignmentSettlementStatement(
                company_id=company_id,
                agreement_id=agreement_id,
                period_start=date.fromordinal(date.today().toordinal() - 1),
                period_end=date.fromordinal(date.today().toordinal() - 1),
                currency="TZS",
                status="approved",
                total_amount=Decimal("-25.00"),
                created_by_user_id=user.user_id,
                approved_by_user_id=user.user_id,
                approved_at=datetime.now(timezone.utc),
            )
            db.session.add(credit_statement)
            db.session.commit()

        obligations = client.get(f"/api/suppliers/{supplier_id}/obligations")
        positive = next(
            item
            for item in obligations.json["items"]["consignment_statements"]
            if item["statement_id"] == statement_id
        )
        assert positive["statement_total"] == "100.00"
        assert positive["credit_offset"] == "25.00"
        assert positive["net_payable"] == "75.00"
        assert positive["outstanding"] == "75.00"

        balance = client.get(f"/api/consignment-settlements/{statement_id}/balance")
        assert balance.status_code == 200
        assert balance.json["net_payable"] == "75.00"
        assert balance.json["outstanding_amount"] == "75.00"

        over = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "PAY-CREDIT-OFFSET-OVER",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "75.01",
                "allocations": [{"statement_id": statement_id, "amount": "75.01"}],
            },
        )
        assert over.status_code == 400
        assert "outstanding balance" in over.json["error"]
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_later_approved_credit_flags_previously_paid_consignment_statement_overpaid():
    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            supplier_id = str(
                db.session.get(SupplierConsignmentAgreement, agreement_id).supplier_id
            )
        paid = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "PAY-BEFORE-CONSIGN-CREDIT",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "100.00",
                "allocations": [{"statement_id": statement_id, "amount": "100.00"}],
            },
        )
        assert paid.status_code == 201, paid.json
        with app.app_context():
            user = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="admin")
                .one()
            )
            credit = ConsignmentSettlementStatement(
                company_id=company_id,
                agreement_id=agreement_id,
                period_start=date.fromordinal(date.today().toordinal() - 1),
                period_end=date.fromordinal(date.today().toordinal() - 1),
                currency="TZS",
                status="approved",
                total_amount=Decimal("-25.00"),
                created_by_user_id=user.user_id,
                approved_by_user_id=user.user_id,
                approved_at=datetime.now(timezone.utc),
            )
            db.session.add(credit)
            db.session.commit()
        balance = client.get(f"/api/consignment-settlements/{statement_id}/balance")
        assert balance.status_code == 200
        assert balance.json["net_payable"] == "75.00"
        assert balance.json["outstanding_amount"] == "0.00"
        assert balance.json["overpayment_amount"] == "25.00"
        assert balance.json["payment_status"] == "overpaid"
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_payout_requires_current_supplier_approval_at_preparation_and_approval():
    from app.models import (
        SupplierBeneficiary,
        SupplierPayoutInstruction,
    )

    app, client, (company_id, agreement_id, statement_id) = _client()
    try:
        with app.app_context():
            admin = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="admin")
                .one()
            )
            manager = (
                db.session.query(CompanyMembership)
                .filter_by(company_id=company_id, role="manager")
                .one()
            )
            agreement = db.session.get(SupplierConsignmentAgreement, agreement_id)
            supplier = db.session.get(Supplier, agreement.supplier_id)
            supplier_id = str(supplier.id)
            beneficiary = SupplierBeneficiary(
                company_id=company_id,
                supplier_id=supplier.id,
                channel="bank_transfer",
                provider_name="Synthetic Bank",
                beneficiary_name="Payment Supplier",
                destination_masked="****1234",
                currency="TZS",
                status="verified",
                created_by_user_id=manager.user_id,
                verified_by_user_id=admin.user_id,
                verified_at=datetime.now(timezone.utc),
            )
            supplier.licence_valid_until = date.today() - timedelta(days=1)
            db.session.add(beneficiary)
            db.session.commit()
            beneficiary_id = str(beneficiary.id)
            manager_id = str(manager.user_id)

        expired_prepare = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "25.00",
                "currency": "TZS",
                "purpose_reference": "EXPIRED-LICENCE-PREPARE",
                "idempotency_key": "PAYOUT-EXPIRED-PREPARE",
                "allocations": [{"statement_id": statement_id, "amount": "25.00"}],
            },
        )
        assert expired_prepare.status_code == 409
        assert "expired" in expired_prepare.json["error"]

        with app.app_context():
            supplier = db.session.get(Supplier, UUID(supplier_id))
            supplier.licence_valid_until = date.today()
            supplier.next_review_date = date.today() - timedelta(days=1)
            db.session.commit()

        overdue_review_prepare = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "25.00",
                "currency": "TZS",
                "purpose_reference": "OVERDUE-REVIEW-PREPARE",
                "idempotency_key": "PAYOUT-OVERDUE-REVIEW-PREPARE",
                "allocations": [{"statement_id": statement_id, "amount": "25.00"}],
            },
        )
        assert overdue_review_prepare.status_code == 409
        assert "review" in overdue_review_prepare.json["error"]

        with app.app_context():
            supplier = db.session.get(Supplier, UUID(supplier_id))
            supplier.next_review_date = None
            db.session.commit()

        prepared = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "25.00",
                "currency": "TZS",
                "purpose_reference": "LICENCE-EXPIRES-BEFORE-APPROVAL",
                "idempotency_key": "PAYOUT-EXPIRES-BEFORE-APPROVAL",
                "allocations": [{"statement_id": statement_id, "amount": "25.00"}],
            },
        )
        assert prepared.status_code == 201, prepared.json
        payout_id = prepared.json["item"]["id"]

        retry = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "25.00",
                "currency": "TZS",
                "purpose_reference": "LICENCE-EXPIRES-BEFORE-APPROVAL",
                "idempotency_key": "PAYOUT-EXPIRES-BEFORE-APPROVAL",
                "allocations": [{"statement_id": statement_id, "amount": "25.00"}],
            },
        )
        assert retry.status_code == 200, retry.json
        assert retry.json["item"]["id"] == payout_id

        conflicting_retry = client.post(
            f"/api/suppliers/{supplier_id}/payouts",
            json={
                "beneficiary_id": beneficiary_id,
                "amount": "24.00",
                "currency": "TZS",
                "purpose_reference": "LICENCE-EXPIRES-BEFORE-APPROVAL",
                "idempotency_key": "PAYOUT-EXPIRES-BEFORE-APPROVAL",
                "allocations": [{"statement_id": statement_id, "amount": "24.00"}],
            },
        )
        assert conflicting_retry.status_code == 409

        with app.app_context():
            supplier = db.session.get(Supplier, UUID(supplier_id))
            supplier.next_review_date = date.today() - timedelta(days=1)
            db.session.commit()

        reviewer = app.test_client()
        with reviewer.session_transaction() as sess:
            sess["user_id"] = manager_id
            sess["company_id"] = company_id
            sess["auth_version"] = 1
        approval = reviewer.post(
            f"/api/supplier-payouts/{payout_id}/approve-and-simulate"
        )
        assert approval.status_code == 409
        assert "expired" in approval.json["error"]
        with app.app_context():
            payout = db.session.get(SupplierPayoutInstruction, UUID(payout_id))
            assert payout.status == "pending_approval"
            assert payout.approved_by_user_id is None
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()
