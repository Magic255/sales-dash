"""Record and reconcile completed supplier payments for consignment statements."""

from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from flask import Blueprint, jsonify, request, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .audit import record_audit_event
from .auth import login_required
from .extensions import db
from .models import (
    ConsignmentSettlementStatement,
    ConsignmentSupplierPayment,
    ConsignmentSupplierPaymentAllocation,
    Supplier,
    SupplierConsignmentAgreement,
    SupplierPayment,
    SupplierPaymentAllocation,
    SupplierPayoutAllocation,
    SupplierPayoutInstruction,
)
from .permissions import company_permission_required
from .supplier_balances import consignment_net_payables

consignment_payments_bp = Blueprint("consignment_payments", __name__, url_prefix="/api")


def _company_id():
    return UUID(session["company_id"])


def _money(value, field):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{field} must be a valid amount.") from None
    if not amount.is_finite() or amount <= 0 or amount > Decimal("999999999999.99"):
        raise ValueError(f"{field} must be greater than zero.")
    if amount.as_tuple().exponent < -2:
        raise ValueError(f"{field} must use no more than two decimal places.")
    return amount.quantize(Decimal("0.01"))


def _payment_json(payment, allocations=None):
    if allocations is None:
        allocations = db.session.scalars(
            select(ConsignmentSupplierPaymentAllocation)
            .where(
                ConsignmentSupplierPaymentAllocation.company_id == payment.company_id,
                ConsignmentSupplierPaymentAllocation.payment_id == payment.id,
            )
            .order_by(ConsignmentSupplierPaymentAllocation.id)
        ).all()
    return {
        "id": str(payment.id),
        "agreement_id": str(payment.agreement_id),
        "supplier_id": str(payment.supplier_id),
        "payment_reference": payment.payment_reference,
        "payment_date": payment.payment_date.isoformat(),
        "payment_method": payment.payment_method,
        "currency": payment.currency,
        "amount": str(payment.amount),
        "evidence_reference": payment.evidence_reference,
        "notes": payment.notes,
        "created_at": payment.created_at.isoformat() if payment.created_at else None,
        "allocations": [
            {"statement_id": str(row.statement_id), "amount": str(row.amount)}
            for row in allocations
        ],
    }


def _statement_balances(company_id, statement_ids):
    rows = db.session.execute(
        select(
            ConsignmentSupplierPaymentAllocation.statement_id,
            func.coalesce(func.sum(ConsignmentSupplierPaymentAllocation.amount), 0),
        )
        .where(
            ConsignmentSupplierPaymentAllocation.company_id == company_id,
            ConsignmentSupplierPaymentAllocation.statement_id.in_(statement_ids),
        )
        .group_by(ConsignmentSupplierPaymentAllocation.statement_id)
    ).all()
    totals = {statement_id: Decimal(str(amount)) for statement_id, amount in rows}
    supplier_rows = db.session.execute(
        select(
            SupplierPaymentAllocation.statement_id,
            func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0),
        )
        .where(
            SupplierPaymentAllocation.company_id == company_id,
            SupplierPaymentAllocation.statement_id.in_(statement_ids),
        )
        .group_by(SupplierPaymentAllocation.statement_id)
    ).all()
    for statement_id, amount in supplier_rows:
        totals[statement_id] = totals.get(statement_id, Decimal("0")) + Decimal(str(amount))
    return totals


@consignment_payments_bp.get("/consignment-agreements/<uuid:agreement_id>/payments")
@login_required
@company_permission_required("manage_inventory")
def list_consignment_payments(_user, agreement_id):
    company_id = _company_id()
    agreement = db.session.scalar(
        select(SupplierConsignmentAgreement).where(
            SupplierConsignmentAgreement.id == agreement_id,
            SupplierConsignmentAgreement.company_id == company_id,
        )
    )
    if agreement is None:
        return jsonify({"error": "Consignment agreement not found."}), 404
    payments = db.session.scalars(
        select(ConsignmentSupplierPayment)
        .where(
            ConsignmentSupplierPayment.company_id == company_id,
            ConsignmentSupplierPayment.agreement_id == agreement.id,
        )
        .order_by(
            ConsignmentSupplierPayment.payment_date.desc(),
            ConsignmentSupplierPayment.created_at.desc(),
        )
    ).all()
    return jsonify({"items": [_payment_json(item) for item in payments]})


@consignment_payments_bp.post("/consignment-agreements/<uuid:agreement_id>/payments")
@login_required
@company_permission_required("manage_inventory")
def record_consignment_payment(user, agreement_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    company_id = _company_id()
    try:
        agreement = db.session.scalar(
            select(SupplierConsignmentAgreement)
            .where(
                SupplierConsignmentAgreement.id == agreement_id,
                SupplierConsignmentAgreement.company_id == company_id,
            )
            .with_for_update()
        )
        if agreement is None:
            return jsonify({"error": "Consignment agreement not found."}), 404
        supplier = db.session.scalar(
            select(Supplier)
            .where(
                Supplier.id == agreement.supplier_id,
                Supplier.company_id == company_id,
            )
            .with_for_update()
        )
        if supplier is None:
            return jsonify({"error": "Supplier not found."}), 404
        reference = data.get("payment_reference")
        method = data.get("payment_method")
        evidence = data.get("evidence_reference")
        notes = data.get("notes")
        if not isinstance(reference, str) or not reference.strip() or len(reference.strip()) > 120:
            raise ValueError("Payment reference is required and must be 120 characters or fewer.")
        unified_duplicate = db.session.scalar(
            select(SupplierPayment.id).where(
                SupplierPayment.company_id == company_id,
                SupplierPayment.supplier_id == agreement.supplier_id,
                SupplierPayment.payment_reference == reference.strip(),
            )
        )
        if unified_duplicate is not None:
            raise ValueError(
                "This payment reference is already recorded in the supplier payment ledger."
            )
        if not isinstance(method, str) or not method.strip() or len(method.strip()) > 40:
            raise ValueError("Payment method is required and must be 40 characters or fewer.")
        for field, value, limit in (("evidence reference", evidence, 500), ("notes", notes, 1000)):
            if value is not None and (not isinstance(value, str) or len(value.strip()) > limit):
                raise ValueError(f"{field.title()} must be {limit} characters or fewer.")
        try:
            payment_date = date.fromisoformat(data.get("payment_date", ""))
        except (ValueError, TypeError):
            raise ValueError("Payment date must use YYYY-MM-DD.") from None
        if payment_date > date.today():
            raise ValueError("Payment date cannot be in the future.")
        amount = _money(data.get("amount"), "Payment amount")
        allocations_payload = data.get("allocations")
        if (
            not isinstance(allocations_payload, list)
            or not allocations_payload
            or len(allocations_payload) > 100
        ):
            raise ValueError("Provide between one and 100 statement allocations.")
        parsed = []
        seen = set()
        for entry in allocations_payload:
            if not isinstance(entry, dict):
                raise ValueError("Each allocation must be an object.")
            try:
                statement_id = UUID(str(entry.get("statement_id")))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("Each allocation requires a valid statement ID.") from None
            if statement_id in seen:
                raise ValueError("A statement may appear only once per payment.")
            seen.add(statement_id)
            parsed.append((statement_id, _money(entry.get("amount"), "Allocation amount")))

        statement_ids = [item[0] for item in parsed]
        statements = db.session.scalars(
            select(ConsignmentSettlementStatement)
            .where(
                ConsignmentSettlementStatement.company_id == company_id,
                ConsignmentSettlementStatement.agreement_id == agreement.id,
                ConsignmentSettlementStatement.id.in_(statement_ids),
            )
            .order_by(ConsignmentSettlementStatement.id)
            .with_for_update()
        ).all()
        if len(statements) != len(statement_ids):
            raise ValueError("Every statement must belong to this company and agreement.")
        statement_map = {item.id: item for item in statements}
        if any(item.status != "approved" for item in statements):
            raise ValueError("Payments can only be allocated to approved statements.")
        net_payables, _, _ = consignment_net_payables(company_id, agreement.supplier_id)
        if any(net_payables.get(item.id, Decimal(item.total_amount)) <= 0 for item in statements):
            raise ValueError("Negative or credit-adjusted statements are not cash-payable.")
        if any(item.currency != agreement.currency for item in statements):
            raise ValueError("Statement currency does not match the agreement.")
        if sum((value for _, value in parsed), Decimal("0")) != amount:
            raise ValueError("Payment amount must equal the sum of its statement allocations.")
        balances = _statement_balances(company_id, statement_ids)
        reserved_rows = db.session.execute(
            select(
                SupplierPayoutAllocation.statement_id,
                func.coalesce(func.sum(SupplierPayoutAllocation.amount), 0),
            )
            .join(
                SupplierPayoutInstruction,
                (SupplierPayoutInstruction.company_id == SupplierPayoutAllocation.company_id)
                & (SupplierPayoutInstruction.id == SupplierPayoutAllocation.payout_id),
            )
            .where(
                SupplierPayoutAllocation.company_id == company_id,
                SupplierPayoutAllocation.statement_id.in_(statement_ids),
                SupplierPayoutInstruction.status.in_(("pending_approval", "approved")),
            )
            .group_by(SupplierPayoutAllocation.statement_id)
        ).all()
        reserved = {key: Decimal(str(value)) for key, value in reserved_rows}
        for statement_id, allocation_amount in parsed:
            statement = statement_map[statement_id]
            payable = net_payables.get(
                statement_id, max(Decimal(statement.total_amount), Decimal("0"))
            )
            outstanding = (
                payable
                - balances.get(statement_id, Decimal("0"))
                - reserved.get(statement_id, Decimal("0"))
            )
            if allocation_amount > outstanding:
                raise ValueError(
                    f"Allocation exceeds the outstanding balance for statement {statement_id}."
                )

        payment = ConsignmentSupplierPayment(
            company_id=company_id,
            agreement_id=agreement.id,
            supplier_id=agreement.supplier_id,
            payment_reference=reference.strip(),
            payment_date=payment_date,
            payment_method=method.strip(),
            currency=agreement.currency,
            amount=amount,
            evidence_reference=evidence.strip() if evidence else None,
            notes=notes.strip() if notes else None,
            created_by_user_id=user.id,
        )
        db.session.add(payment)
        db.session.flush()
        allocation_rows = [
            ConsignmentSupplierPaymentAllocation(
                company_id=company_id,
                payment_id=payment.id,
                statement_id=statement_id,
                amount=allocation_amount,
            )
            for statement_id, allocation_amount in parsed
        ]
        db.session.add_all(allocation_rows)
        record_audit_event(
            db.session,
            user.id,
            "consignment_supplier_payment_recorded",
            company_id,
            {
                "payment_id": str(payment.id),
                "agreement_id": str(agreement.id),
                "supplier_id": str(agreement.supplier_id),
                "payment_reference": payment.payment_reference,
                "amount": str(amount),
                "currency": agreement.currency,
                "statement_count": len(parsed),
            },
        )
        result = _payment_json(payment, allocation_rows)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Payment reference or allocation already exists."}), 409
    return jsonify({"item": result}), 201


@consignment_payments_bp.get("/consignment-settlements/<uuid:statement_id>/balance")
@login_required
@company_permission_required("manage_inventory")
def consignment_statement_balance(_user, statement_id):
    company_id = _company_id()
    statement = db.session.scalar(
        select(ConsignmentSettlementStatement).where(
            ConsignmentSettlementStatement.id == statement_id,
            ConsignmentSettlementStatement.company_id == company_id,
        )
    )
    if statement is None:
        return jsonify({"error": "Consignment settlement statement not found."}), 404
    allocated = _statement_balances(company_id, [statement.id]).get(statement.id, Decimal("0"))
    agreement = db.session.get(SupplierConsignmentAgreement, statement.agreement_id)
    net_payables, credit_offsets, _ = consignment_net_payables(company_id, agreement.supplier_id)
    payable = net_payables.get(statement.id, max(Decimal(statement.total_amount), Decimal("0")))
    credit_offset = credit_offsets.get(statement.id, Decimal("0"))
    reserved_row = db.session.execute(
        select(func.coalesce(func.sum(SupplierPayoutAllocation.amount), 0))
        .join(
            SupplierPayoutInstruction,
            (SupplierPayoutInstruction.company_id == SupplierPayoutAllocation.company_id)
            & (SupplierPayoutInstruction.id == SupplierPayoutAllocation.payout_id),
        )
        .where(
            SupplierPayoutAllocation.company_id == company_id,
            SupplierPayoutAllocation.statement_id == statement.id,
            SupplierPayoutInstruction.status.in_(("pending_approval", "approved")),
        )
    ).scalar_one()
    reserved = Decimal(str(reserved_row or 0))
    outstanding = max(payable - allocated, Decimal("0"))
    available = max(outstanding - reserved, Decimal("0"))
    return jsonify(
        {
            "statement_id": str(statement.id),
            "status": statement.status,
            "currency": statement.currency,
            "approved_amount": str(statement.total_amount),
            "credit_offset": str(credit_offset),
            "net_payable": str(payable),
            "allocated_amount": str(allocated),
            "outstanding_amount": str(outstanding),
            "reserved_for_payout": str(reserved),
            "available_to_pay": str(available),
            "overpayment_amount": str(max(allocated - payable, Decimal("0"))),
            "credit_balance": str(max(-Decimal(statement.total_amount), Decimal("0"))),
            "payment_status": (
                "not_payable"
                if payable == 0 and allocated == 0
                else "overpaid"
                if allocated > payable
                else "unpaid"
                if allocated == 0
                else "paid"
                if allocated == payable
                else "partially_paid"
            ),
        }
    )
