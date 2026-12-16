"""Supplier beneficiary verification and offline maker-checker payouts."""

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID

from flask import Blueprint, current_app, jsonify, request, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from .audit import record_audit_event
from .auth import login_required
from .extensions import db
from .models import (
    ConsignmentSettlementStatement,
    ConsignmentSupplierPayment,
    ConsignmentSupplierPaymentAllocation,
    Supplier,
    SupplierBeneficiary,
    SupplierConsignmentAgreement,
    SupplierCreditNote,
    SupplierInvoice,
    SupplierPayment,
    SupplierPaymentAllocation,
    SupplierPayoutAllocation,
    SupplierPayoutInstruction,
)
from .payment_providers import PayoutRequest, get_payment_provider
from .permissions import company_permission_required
from .supplier_balances import consignment_net_payables

supplier_payouts_bp = Blueprint("supplier_payouts", __name__, url_prefix="/api")

@supplier_payouts_bp.errorhandler(Exception)
def _handle_unexpected_supplier_payout_error(error):
    """Return a safe response instead of exposing exception details or tracebacks."""
    if isinstance(error, HTTPException):
        return error
    db.session.rollback()
    current_app.logger.error(
        "Unhandled supplier payout request failure (%s)", type(error).__name__
    )
    return jsonify({"error": "Supplier payment request could not be completed."}), 500



def _company():
    return UUID(session["company_id"])


def _supplier_is_currently_approved(supplier):
    today = date.today()
    return (
        supplier.status == "approved"
        and (supplier.licence_valid_until is None or supplier.licence_valid_until >= today)
        and (supplier.next_review_date is None or supplier.next_review_date >= today)
    )


def _text(data, key, limit, required=True):
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key.replace('_', ' ').capitalize()} must be text.")
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise ValueError(f"{key.replace('_', ' ').capitalize()} is invalid.")
    return value



def _masked_destination(data):
    value = _text(data, "destination_masked", 160)
    digits = sum(character.isdigit() for character in value)
    folded = value.casefold()
    has_ending_digits = False
    for index in range(len(value)):
        phrase_length = 0
        if folded.startswith("ending", index):
            phrase_length = len("ending")
        elif folded.startswith("ends", index):
            cursor = index + len("ends")
            while cursor < len(value) and value[cursor] in " \t":
                cursor += 1
            if folded.startswith("in", cursor):
                phrase_length = cursor + len("in") - index
        if not phrase_length:
            continue
        cursor = index + phrase_length
        while cursor < len(value) and value[cursor] in " \t":
            cursor += 1
        if cursor < len(value) and value[cursor] in ":#-":
            cursor += 1
        while cursor < len(value) and value[cursor] in " \t":
            cursor += 1
        digits = 0
        while cursor + digits < len(value) and value[cursor + digits].isdigit() and digits < 5:
            digits += 1
        if 1 <= digits <= 4 and (
            cursor + digits == len(value) or not value[cursor + digits].isdigit()
        ):
            has_ending_digits = True
            break
    has_mask = (
        any(marker in value for marker in ("*", "•", "●"))
        or "xx" in folded
        or has_ending_digits
    )
    if not has_mask or digits > 4:
        raise ValueError(
            "Enter only a masked destination reference, such as 'Account ending 1234'. "
            "Full bank-account or wallet numbers are not accepted."
        )
    return value


def _beneficiary_json(item):
    return {
        "id": str(item.id),
        "supplier_id": str(item.supplier_id),
        "channel": item.channel,
        "provider_name": item.provider_name,
        "beneficiary_name": item.beneficiary_name,
        "destination_masked": item.destination_masked,
        "currency": item.currency,
        "status": item.status,
        "created_by_user_id": str(item.created_by_user_id),
        "verified_by_user_id": str(item.verified_by_user_id) if item.verified_by_user_id else None,
        "verified_at": item.verified_at.isoformat() if item.verified_at else None,
    }


def _payout_json(item):
    allocations = db.session.scalars(
        select(SupplierPayoutAllocation)
        .where(
            SupplierPayoutAllocation.company_id == item.company_id,
            SupplierPayoutAllocation.payout_id == item.id,
        )
        .order_by(SupplierPayoutAllocation.id)
    ).all()
    return {
        "id": str(item.id),
        "supplier_id": str(item.supplier_id),
        "beneficiary_id": str(item.beneficiary_id),
        "amount": str(item.amount),
        "currency": item.currency,
        "purpose_reference": item.purpose_reference,
        "status": item.status,
        "created_by_user_id": str(item.created_by_user_id),
        "approved_by_user_id": str(item.approved_by_user_id) if item.approved_by_user_id else None,
        "provider_transaction_id": item.provider_transaction_id,
        "simulated": item.simulated,
        "created_at": item.created_at.isoformat(),
        "allocations": [
            {
                "invoice_id": str(row.invoice_id) if row.invoice_id else None,
                "statement_id": str(row.statement_id) if row.statement_id else None,
                "amount": str(row.amount),
            }
            for row in allocations
        ],
    }


def _existing_payout_response(
    company_id, key, supplier_id, beneficiary_id, amount, currency, purpose, user_id, parsed
):
    existing = db.session.scalar(
        select(SupplierPayoutInstruction).where(
            SupplierPayoutInstruction.company_id == company_id,
            SupplierPayoutInstruction.idempotency_key == key,
        )
    )
    if existing is None:
        return None

    existing_rows = db.session.scalars(
        select(SupplierPayoutAllocation).where(
            SupplierPayoutAllocation.company_id == company_id,
            SupplierPayoutAllocation.payout_id == existing.id,
        )
    ).all()
    requested_allocations = sorted(
        (kind, str(source_id), allocation_amount)
        for kind, source_id, allocation_amount in parsed
    )
    stored_allocations = sorted(
        (
            "invoice" if row.invoice_id else "statement",
            str(row.invoice_id or row.statement_id),
            Decimal(row.amount),
        )
        for row in existing_rows
    )
    matches = (
        existing.supplier_id == supplier_id
        and existing.beneficiary_id == beneficiary_id
        and existing.amount == amount
        and existing.currency == currency
        and existing.purpose_reference == purpose
        and existing.created_by_user_id == user_id
        and stored_allocations == requested_allocations
    )
    if not matches:
        return jsonify(
            {"error": "This idempotency key was already used for a different payout request."}
        ), 409
    return jsonify({"item": _payout_json(existing)}), 200


def _reserved_payout_balances(company_id, invoice_ids=None, statement_ids=None):
    invoice_reserved, statement_reserved = {}, {}
    active_statuses = ("pending_approval", "approved")
    if invoice_ids:
        rows = db.session.execute(
            select(
                SupplierPayoutAllocation.invoice_id,
                func.coalesce(func.sum(SupplierPayoutAllocation.amount), 0),
            )
            .join(
                SupplierPayoutInstruction,
                (SupplierPayoutInstruction.company_id == SupplierPayoutAllocation.company_id)
                & (SupplierPayoutInstruction.id == SupplierPayoutAllocation.payout_id),
            )
            .where(
                SupplierPayoutAllocation.company_id == company_id,
                SupplierPayoutAllocation.invoice_id.in_(invoice_ids),
                SupplierPayoutInstruction.status.in_(active_statuses),
            )
            .group_by(SupplierPayoutAllocation.invoice_id)
        ).all()
        invoice_reserved = {key: Decimal(str(value)) for key, value in rows}
    if statement_ids:
        rows = db.session.execute(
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
                SupplierPayoutInstruction.status.in_(active_statuses),
            )
            .group_by(SupplierPayoutAllocation.statement_id)
        ).all()
        statement_reserved = {key: Decimal(str(value)) for key, value in rows}
    return invoice_reserved, statement_reserved


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/beneficiaries")
@login_required
@company_permission_required("manage_suppliers")
def list_beneficiaries(_user, supplier_id):
    rows = db.session.scalars(
        select(SupplierBeneficiary)
        .where(
            SupplierBeneficiary.company_id == _company(),
            SupplierBeneficiary.supplier_id == supplier_id,
        )
        .order_by(SupplierBeneficiary.created_at.desc())
        .limit(100)
    ).all()
    return jsonify({"items": [_beneficiary_json(x) for x in rows]})


@supplier_payouts_bp.post("/suppliers/<uuid:supplier_id>/beneficiaries")
@login_required
@company_permission_required("manage_suppliers")
def create_beneficiary(user, supplier_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    company_id = _company()
    supplier = db.session.scalar(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.company_id == company_id)
    )
    if supplier is None:
        return jsonify({"error": "Supplier not found."}), 404
    if supplier.status != "approved":
        return jsonify({"error": "Only approved suppliers can have payout beneficiaries."}), 409
    try:
        channel = _text(data, "channel", 24)
        if channel not in {"bank_transfer", "mobile_money"}:
            raise ValueError("Channel must be bank_transfer or mobile_money.")
        currency = _text(data, "currency", 3).upper()
        if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            raise ValueError("Currency must be a three-letter code.")
        item = SupplierBeneficiary(
            company_id=company_id,
            supplier_id=supplier_id,
            channel=channel,
            provider_name=_text(data, "provider_name", 80),
            beneficiary_name=_text(data, "beneficiary_name", 160),
            destination_masked=_masked_destination(data),
            currency=currency,
            status="pending_verification",
            created_by_user_id=user.id,
        )
        db.session.add(item)
        db.session.flush()
        record_audit_event(
            db.session,
            user.id,
            "supplier_beneficiary_created",
            company_id,
            {"supplier_id": str(supplier_id), "beneficiary_id": str(item.id), "channel": channel},
        )
        result = _beneficiary_json(item)
        db.session.commit()
    except ValueError:
        db.session.rollback()
        return jsonify({"error": "Invalid beneficiary details."}), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Beneficiary could not be saved."}), 409
    return jsonify({"item": result}), 201


@supplier_payouts_bp.post("/supplier-beneficiaries/<uuid:beneficiary_id>/verify")
@login_required
@company_permission_required("manage_suppliers")
def verify_beneficiary(user, beneficiary_id):
    item = db.session.scalar(
        select(SupplierBeneficiary)
        .where(
            SupplierBeneficiary.id == beneficiary_id,
            SupplierBeneficiary.company_id == _company(),
        )
        .with_for_update()
    )
    if item is None:
        return jsonify({"error": "Beneficiary not found."}), 404
    if item.status != "pending_verification":
        return jsonify({"error": "Only pending beneficiaries can be verified."}), 409
    if item.created_by_user_id == user.id:
        return jsonify(
            {"error": "The beneficiary creator cannot verify the same beneficiary."}
        ), 403
    item.status = "verified"
    item.verified_by_user_id = user.id
    item.verified_at = datetime.now(timezone.utc)
    record_audit_event(
        db.session,
        user.id,
        "supplier_beneficiary_verified",
        item.company_id,
        {"supplier_id": str(item.supplier_id), "beneficiary_id": str(item.id)},
    )
    db.session.commit()
    return jsonify({"item": _beneficiary_json(item)})


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/payouts")
@login_required
@company_permission_required("manage_suppliers")
def list_supplier_payouts(_user, supplier_id):
    rows = db.session.scalars(
        select(SupplierPayoutInstruction)
        .where(
            SupplierPayoutInstruction.company_id == _company(),
            SupplierPayoutInstruction.supplier_id == supplier_id,
        )
        .order_by(SupplierPayoutInstruction.created_at.desc())
        .limit(200)
    ).all()
    return jsonify({"items": [_payout_json(x) for x in rows]})


@supplier_payouts_bp.post("/suppliers/<uuid:supplier_id>/payouts")
@login_required
@company_permission_required("manage_suppliers")
def request_supplier_payout(user, supplier_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    company_id = _company()
    try:
        supplier = db.session.scalar(
            select(Supplier)
            .where(Supplier.id == supplier_id, Supplier.company_id == company_id)
            .with_for_update()
        )
        if supplier is None:
            return jsonify({"error": "Supplier not found."}), 404
        beneficiary_id = UUID(_text(data, "beneficiary_id", 36))
        beneficiary = db.session.scalar(
            select(SupplierBeneficiary)
            .where(
                SupplierBeneficiary.id == beneficiary_id,
                SupplierBeneficiary.company_id == company_id,
                SupplierBeneficiary.supplier_id == supplier_id,
            )
            .with_for_update()
        )
        if beneficiary is None:
            return jsonify({"error": "A beneficiary for this supplier is required."}), 409

        amount = _payment_money(data.get("amount"), "Payout amount")
        currency = _text(data, "currency", 3).upper()
        key = _text(data, "idempotency_key", 120)
        purpose = _text(data, "purpose_reference", 160)
        payload = data.get("allocations")
        if not isinstance(payload, list) or not payload or len(payload) > 100:
            raise ValueError("Provide between one and 100 invoice or statement payout allocations.")

        parsed, seen = [], set()
        for entry in payload:
            if not isinstance(entry, dict):
                raise ValueError("Each payout allocation must be an object.")
            has_invoice = bool(entry.get("invoice_id"))
            has_statement = bool(entry.get("statement_id"))
            if has_invoice == has_statement:
                raise ValueError(
                    "Each payout allocation must identify exactly one invoice or statement."
                )
            source_type = "invoice" if has_invoice else "statement"
            try:
                source_id = UUID(str(entry.get("invoice_id" if has_invoice else "statement_id")))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("Each payout allocation requires a valid source ID.") from None
            source_key = (source_type, source_id)
            if source_key in seen:
                raise ValueError("A payable source may appear only once per payout.")
            seen.add(source_key)
            parsed.append(
                (
                    source_type,
                    source_id,
                    _payment_money(entry.get("amount"), "Payout allocation amount"),
                )
            )
        if sum((row[2] for row in parsed), Decimal("0")) != amount:
            raise ValueError("Payout amount must equal the sum of its payable allocations.")

        replay = _existing_payout_response(
            company_id, key, supplier_id, beneficiary_id, amount, currency, purpose, user.id, parsed
        )
        if replay is not None:
            return replay

        if not _supplier_is_currently_approved(supplier):
            return jsonify(
                {"error": "Supplier approval is expired or its review is overdue."}
            ), 409
        if beneficiary.status != "verified":
            return jsonify({"error": "A verified beneficiary for this supplier is required."}), 409
        if currency != beneficiary.currency:
            return jsonify({"error": "Payout currency must match the verified beneficiary."}), 409

        invoice_ids = [source_id for kind, source_id, _ in parsed if kind == "invoice"]
        statement_ids = [source_id for kind, source_id, _ in parsed if kind == "statement"]
        invoices = (
            db.session.scalars(
                select(SupplierInvoice)
                .where(
                    SupplierInvoice.company_id == company_id,
                    SupplierInvoice.supplier_id == supplier_id,
                    SupplierInvoice.id.in_(invoice_ids),
                )
                .order_by(SupplierInvoice.id)
                .with_for_update()
            ).all()
            if invoice_ids
            else []
        )
        if len(invoices) != len(invoice_ids):
            raise ValueError("Every payout invoice must belong to this supplier and company.")
        statements = (
            db.session.scalars(
                select(ConsignmentSettlementStatement)
                .join(
                    SupplierConsignmentAgreement,
                    (
                        SupplierConsignmentAgreement.company_id
                        == ConsignmentSettlementStatement.company_id
                    )
                    & (
                        SupplierConsignmentAgreement.id
                        == ConsignmentSettlementStatement.agreement_id
                    ),
                )
                .where(
                    ConsignmentSettlementStatement.company_id == company_id,
                    SupplierConsignmentAgreement.supplier_id == supplier_id,
                    ConsignmentSettlementStatement.id.in_(statement_ids),
                )
                .order_by(ConsignmentSettlementStatement.id)
                .with_for_update()
            ).all()
            if statement_ids
            else []
        )
        if len(statements) != len(statement_ids):
            raise ValueError("Every payout statement must belong to this supplier and company.")
        if any(row.match_status != "matched" for row in invoices):
            raise ValueError("Payouts can only target matched supplier invoices.")
        if any(row.status != "approved" or row.total_amount <= 0 for row in statements):
            raise ValueError(
                "Payouts can only target approved positive statements; credit statements are not cash payables."  # noqa: E501
            )
        sources = {("invoice", row.id): row for row in invoices}
        sources.update({("statement", row.id): row for row in statements})
        if any(row.currency != currency for row in sources.values()):
            raise ValueError("Payout currency must match every allocated payable source.")

        credits, paid_invoices, paid_statements = {}, {}, {}
        if invoice_ids:
            rows = db.session.execute(
                select(
                    SupplierCreditNote.invoice_id,
                    func.coalesce(func.sum(SupplierCreditNote.total_amount), 0),
                )
                .where(
                    SupplierCreditNote.company_id == company_id,
                    SupplierCreditNote.supplier_id == supplier_id,
                    SupplierCreditNote.invoice_id.in_(invoice_ids),
                )
                .group_by(SupplierCreditNote.invoice_id)
            ).all()
            credits = {key: Decimal(str(value)) for key, value in rows}
            rows = db.session.execute(
                select(
                    SupplierPaymentAllocation.invoice_id,
                    func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0),
                )
                .where(
                    SupplierPaymentAllocation.company_id == company_id,
                    SupplierPaymentAllocation.invoice_id.in_(invoice_ids),
                )
                .group_by(SupplierPaymentAllocation.invoice_id)
            ).all()
            paid_invoices = {key: Decimal(str(value)) for key, value in rows}
        if statement_ids:
            old_rows = db.session.execute(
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
            new_rows = db.session.execute(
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
            paid_statements = {key: Decimal(str(value)) for key, value in old_rows}
            for source_id, paid in new_rows:
                paid_statements[source_id] = paid_statements.get(source_id, Decimal("0")) + Decimal(
                    str(paid)
                )

        reserved_invoices, reserved_statements = _reserved_payout_balances(
            company_id, invoice_ids, statement_ids
        )
        statement_net_payables, _, _ = consignment_net_payables(company_id, supplier_id)
        for kind, source_id, allocation_amount in parsed:
            row = sources[(kind, source_id)]
            if kind == "invoice":
                payable = max(
                    Decimal(row.total_amount) - credits.get(source_id, Decimal("0")),
                    Decimal("0"),
                )
                already_paid = paid_invoices.get(source_id, Decimal("0"))
                reserved = reserved_invoices.get(source_id, Decimal("0"))
            else:
                payable = statement_net_payables.get(
                    source_id, max(Decimal(row.total_amount), Decimal("0"))
                )
                already_paid = paid_statements.get(source_id, Decimal("0"))
                reserved = reserved_statements.get(source_id, Decimal("0"))
            available = max(payable - already_paid - reserved, Decimal("0"))
            if allocation_amount > available:
                raise ValueError(
                    f"Payout allocation exceeds the available balance for {kind} {source_id}."
                )

        item = SupplierPayoutInstruction(
            company_id=company_id,
            supplier_id=supplier_id,
            beneficiary_id=beneficiary.id,
            amount=amount,
            currency=currency,
            purpose_reference=purpose,
            idempotency_key=key,
            status="pending_approval",
            created_by_user_id=user.id,
        )
        db.session.add(item)
        db.session.flush()
        allocation_rows = [
            SupplierPayoutAllocation(
                company_id=company_id,
                payout_id=item.id,
                invoice_id=source_id if kind == "invoice" else None,
                statement_id=source_id if kind == "statement" else None,
                amount=allocation_amount,
            )
            for kind, source_id, allocation_amount in parsed
        ]
        db.session.add_all(allocation_rows)
        db.session.flush()
        record_audit_event(
            db.session,
            user.id,
            "supplier_payout_requested",
            company_id,
            {
                "supplier_id": str(supplier_id),
                "payout_id": str(item.id),
                "amount": str(amount),
                "currency": currency,
                "allocation_count": len(allocation_rows),
            },
        )
        result = _payout_json(item)
        db.session.commit()
    except (ValueError, InvalidOperation):
        db.session.rollback()
        return jsonify({"error": "Invalid payout instruction details."}), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify(
            {"error": "Duplicate payout idempotency key or invalid payout allocation."}
        ), 409
    return jsonify({"item": result}), 201


@supplier_payouts_bp.post("/supplier-payouts/<uuid:payout_id>/approve-and-simulate")
@login_required
@company_permission_required("manage_suppliers")
def approve_and_simulate_payout(user, payout_id):
    company_id = _company()
    item = db.session.scalar(
        select(SupplierPayoutInstruction)
        .where(
            SupplierPayoutInstruction.id == payout_id,
            SupplierPayoutInstruction.company_id == company_id,
        )
        .with_for_update()
    )
    if item is None:
        return jsonify({"error": "Payout instruction not found."}), 404
    if item.status != "pending_approval":
        return jsonify({"error": "Only pending payout instructions can be approved."}), 409
    if item.created_by_user_id == user.id:
        return jsonify({"error": "The preparer cannot approve their own payout."}), 403
    beneficiary = db.session.scalar(
        select(SupplierBeneficiary)
        .where(
            SupplierBeneficiary.id == item.beneficiary_id,
            SupplierBeneficiary.company_id == company_id,
            SupplierBeneficiary.status == "verified",
        )
        .with_for_update()
    )
    if beneficiary is None:
        return jsonify({"error": "Beneficiary is no longer verified."}), 409
    supplier = db.session.scalar(
        select(Supplier)
        .where(Supplier.id == item.supplier_id, Supplier.company_id == company_id)
        .with_for_update()
    )
    if supplier is None or not _supplier_is_currently_approved(supplier):
        return jsonify(
            {"error": "Supplier approval is expired or its review is overdue."}
        ), 409
    try:
        adapter = get_payment_provider("simulation")
        result = adapter.submit(
            PayoutRequest(
                company_id=str(company_id),
                supplier_id=str(item.supplier_id),
                channel=beneficiary.channel,
                provider="simulation",
                destination_reference=beneficiary.destination_masked,
                amount=item.amount,
                currency=item.currency,
                idempotency_key=item.idempotency_key,
            )
        )
        item.approved_by_user_id = user.id
        item.approved_at = datetime.now(timezone.utc)
        item.provider_transaction_id = result.provider_transaction_id
        item.simulated = True
        item.status = "simulated_success"
        record_audit_event(
            db.session,
            user.id,
            "supplier_payout_approved",
            company_id,
            {"supplier_id": str(item.supplier_id), "payout_id": str(item.id)},
        )
        record_audit_event(
            db.session,
            user.id,
            "supplier_payout_simulated",
            company_id,
            {
                "supplier_id": str(item.supplier_id),
                "payout_id": str(item.id),
                "provider_transaction_id": result.provider_transaction_id,
                "simulated": True,
            },
        )
        payload = _payout_json(item)
        payload["message"] = result.message
        db.session.commit()
        return jsonify({"item": payload})
    except ValueError:
        db.session.rollback()
        return jsonify({"error": "Payout simulation could not be completed."}), 400


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/obligations")
@login_required
@company_permission_required("manage_suppliers")
def supplier_obligations(_user, supplier_id):
    """Read-only payable snapshot; simulated payouts never change these balances."""
    company_id = _company()
    supplier = db.session.scalar(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.company_id == company_id)
    )
    if supplier is None:
        return jsonify({"error": "Supplier not found."}), 404

    invoices = db.session.scalars(
        select(SupplierInvoice)
        .where(
            SupplierInvoice.company_id == company_id,
            SupplierInvoice.supplier_id == supplier_id,
            SupplierInvoice.match_status == "matched",
        )
        .order_by(SupplierInvoice.invoice_date, SupplierInvoice.created_at)
    ).all()
    invoice_ids = [row.id for row in invoices]
    credits = {}
    if invoice_ids:
        credit_rows = db.session.execute(
            select(
                SupplierCreditNote.invoice_id,
                func.coalesce(func.sum(SupplierCreditNote.total_amount), 0),
            )
            .where(
                SupplierCreditNote.company_id == company_id,
                SupplierCreditNote.supplier_id == supplier_id,
                SupplierCreditNote.invoice_id.in_(invoice_ids),
            )
            .group_by(SupplierCreditNote.invoice_id)
        ).all()
        credits = {key: Decimal(str(value)) for key, value in credit_rows}

    statements = db.session.scalars(
        select(ConsignmentSettlementStatement)
        .join(
            SupplierConsignmentAgreement,
            (SupplierConsignmentAgreement.company_id == ConsignmentSettlementStatement.company_id)
            & (SupplierConsignmentAgreement.id == ConsignmentSettlementStatement.agreement_id),
        )
        .where(
            ConsignmentSettlementStatement.company_id == company_id,
            SupplierConsignmentAgreement.supplier_id == supplier_id,
            ConsignmentSettlementStatement.status == "approved",
        )
        .order_by(ConsignmentSettlementStatement.period_start)
    ).all()
    statement_ids = [row.id for row in statements]
    statement_net_payables, statement_credit_offsets, unapplied_credits = consignment_net_payables(
        company_id, supplier_id
    )
    paid = {}
    if statement_ids:
        old_paid = db.session.execute(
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
        new_paid = db.session.execute(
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
        paid = {key: Decimal(str(value)) for key, value in old_paid}
        for key, value in new_paid:
            paid[key] = paid.get(key, Decimal("0")) + Decimal(str(value))

    invoice_items = []
    statement_items = []
    totals = {}

    def add_total(currency, key, amount):
        totals.setdefault(
            currency,
            {
                "invoice_outstanding": Decimal("0"),
                "invoice_available_to_pay": Decimal("0"),
                "consignment_outstanding": Decimal("0"),
                "consignment_available_to_pay": Decimal("0"),
            },
        )
        totals[currency][key] += amount

    invoice_paid = {}
    if invoice_ids:
        paid_rows = db.session.execute(
            select(
                SupplierPaymentAllocation.invoice_id,
                func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0),
            )
            .where(
                SupplierPaymentAllocation.company_id == company_id,
                SupplierPaymentAllocation.invoice_id.in_(invoice_ids),
            )
            .group_by(SupplierPaymentAllocation.invoice_id)
        ).all()
        invoice_paid = {key: Decimal(str(value)) for key, value in paid_rows}
    reserved_invoices, reserved_statements = _reserved_payout_balances(
        company_id, invoice_ids, statement_ids
    )

    for row in invoices:
        credit = credits.get(row.id, Decimal("0"))
        payable = max(Decimal(row.total_amount) - credit, Decimal("0"))
        allocated = invoice_paid.get(row.id, Decimal("0"))
        outstanding = max(payable - allocated, Decimal("0"))
        reserved = reserved_invoices.get(row.id, Decimal("0"))
        available = max(outstanding - reserved, Decimal("0"))
        invoice_items.append(
            {
                "invoice_id": str(row.id),
                "invoice_reference": row.invoice_reference,
                "invoice_date": row.invoice_date.isoformat(),
                "currency": row.currency,
                "invoice_total": str(row.total_amount),
                "credit_notes_total": str(credit),
                "allocated_payments": str(allocated),
                "outstanding": str(outstanding),
                "reserved_for_payout": str(reserved),
                "available_to_pay": str(available),
                "overpayment_amount": str(max(allocated - payable, Decimal("0"))),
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
        add_total(row.currency, "invoice_outstanding", outstanding)
        add_total(row.currency, "invoice_available_to_pay", available)

    for row in statements:
        allocated = paid.get(row.id, Decimal("0"))
        net_payable = statement_net_payables.get(
            row.id, max(Decimal(row.total_amount), Decimal("0"))
        )
        outstanding = max(net_payable - allocated, Decimal("0"))
        reserved = reserved_statements.get(row.id, Decimal("0"))
        available = max(outstanding - reserved, Decimal("0"))
        statement_items.append(
            {
                "statement_id": str(row.id),
                "agreement_id": str(row.agreement_id),
                "period_start": row.period_start.isoformat(),
                "period_end": row.period_end.isoformat(),
                "currency": row.currency,
                "statement_total": str(row.total_amount),
                "credit_offset": str(statement_credit_offsets.get(row.id, Decimal("0"))),
                "credit_balance": str(max(-Decimal(row.total_amount), Decimal("0"))),
                "net_payable": str(net_payable),
                "recorded_payments": str(allocated),
                "outstanding": str(outstanding),
                "reserved_for_payout": str(reserved),
                "available_to_pay": str(available),
                "overpayment_amount": str(max(allocated - net_payable, Decimal("0"))),
                "payment_status": (
                    "not_payable"
                    if net_payable == 0 and allocated == 0
                    else "overpaid"
                    if allocated > net_payable
                    else "unpaid"
                    if allocated == 0
                    else "paid"
                    if allocated == net_payable
                    else "partially_paid"
                ),
            }
        )
        add_total(row.currency, "consignment_outstanding", outstanding)
        add_total(row.currency, "consignment_available_to_pay", available)

    return jsonify(
        {
            "supplier_id": str(supplier_id),
            "as_of": datetime.now(timezone.utc).isoformat(),
            "items": {
                "supplier_invoices": invoice_items,
                "consignment_statements": statement_items,
            },
            "totals_by_currency": {
                currency: {key: str(value) for key, value in amounts.items()}
                for currency, amounts in totals.items()
            },
            "unapplied_consignment_credits": [
                {"agreement_id": str(agreement_id), "currency": currency, "amount": str(amount)}
                for (agreement_id, currency), amount in unapplied_credits.items()
                if amount > 0
            ],
            "limitations": [
                "Matched supplier invoices are shown net of recorded credit notes and recorded supplier payment allocations.",  # noqa: E501
                "Consignment balances include both legacy consignment payment allocations and unified supplier payment allocations.",  # noqa: E501
                "Simulated supplier payouts are not payments and do not reduce either balance.",
                "Negative approved consignment statements offset later positive statements in the same agreement and currency; unused credits are reported separately.",  # noqa: E501
            ],
        }
    )


def _payment_money(value, field):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{field} must be a valid amount.") from None
    if (
        not amount.is_finite()
        or amount <= 0
        or amount > Decimal("999999999999.99")
        or amount.as_tuple().exponent < -2
    ):
        raise ValueError(f"{field} must be positive and use no more than two decimal places.")
    return amount.quantize(Decimal("0.01"))


def _supplier_payment_json(item, allocations=None):
    if allocations is None:
        allocations = db.session.scalars(
            select(SupplierPaymentAllocation)
            .where(
                SupplierPaymentAllocation.company_id == item.company_id,
                SupplierPaymentAllocation.payment_id == item.id,
            )
            .order_by(SupplierPaymentAllocation.id)
        ).all()
    return {
        "id": str(item.id),
        "supplier_id": str(item.supplier_id),
        "payment_reference": item.payment_reference,
        "payment_date": item.payment_date.isoformat(),
        "payment_method": item.payment_method,
        "currency": item.currency,
        "amount": str(item.amount),
        "evidence_reference": item.evidence_reference,
        "notes": item.notes,
        "created_by_user_id": str(item.created_by_user_id),
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "allocations": [
            {
                "invoice_id": str(row.invoice_id) if row.invoice_id else None,
                "statement_id": str(row.statement_id) if row.statement_id else None,
                "amount": str(row.amount),
            }
            for row in allocations
        ],
    }


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/payments")
@login_required
@company_permission_required("manage_suppliers")
def list_supplier_payments(_user, supplier_id):
    company_id = _company()
    supplier = db.session.scalar(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.company_id == company_id)
    )
    if supplier is None:
        return jsonify({"error": "Supplier not found."}), 404
    rows = db.session.scalars(
        select(SupplierPayment)
        .where(
            SupplierPayment.company_id == company_id,
            SupplierPayment.supplier_id == supplier_id,
        )
        .order_by(SupplierPayment.payment_date.desc(), SupplierPayment.created_at.desc())
        .limit(200)
    ).all()
    items = [_supplier_payment_json(row) for row in rows]
    legacy_rows = db.session.scalars(
        select(ConsignmentSupplierPayment)
        .where(
            ConsignmentSupplierPayment.company_id == company_id,
            ConsignmentSupplierPayment.supplier_id == supplier_id,
        )
        .order_by(
            ConsignmentSupplierPayment.payment_date.desc(),
            ConsignmentSupplierPayment.created_at.desc(),
        )
        .limit(200)
    ).all()
    for payment in legacy_rows:
        allocations = db.session.scalars(
            select(ConsignmentSupplierPaymentAllocation)
            .where(
                ConsignmentSupplierPaymentAllocation.company_id == company_id,
                ConsignmentSupplierPaymentAllocation.payment_id == payment.id,
            )
            .order_by(ConsignmentSupplierPaymentAllocation.id)
        ).all()
        items.append(
            {
                "id": str(payment.id),
                "supplier_id": str(payment.supplier_id),
                "payment_reference": payment.payment_reference,
                "payment_date": payment.payment_date.isoformat(),
                "payment_method": payment.payment_method,
                "currency": payment.currency,
                "amount": str(payment.amount),
                "evidence_reference": payment.evidence_reference,
                "notes": payment.notes,
                "created_by_user_id": str(payment.created_by_user_id),
                "created_at": payment.created_at.isoformat() if payment.created_at else None,
                "legacy_consignment_entry": True,
                "allocations": [
                    {
                        "invoice_id": None,
                        "statement_id": str(row.statement_id),
                        "amount": str(row.amount),
                    }
                    for row in allocations
                ],
            }
        )
    items.sort(key=lambda row: (row["payment_date"], row.get("created_at") or ""), reverse=True)
    return jsonify({"items": items[:200]})


@supplier_payouts_bp.post("/suppliers/<uuid:supplier_id>/payments")
@login_required
@company_permission_required("manage_suppliers")
def record_supplier_payment(user, supplier_id):
    """Record a completed payment and allocate every cent to open payable sources."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    company_id = _company()
    try:
        supplier = db.session.scalar(
            select(Supplier)
            .where(Supplier.id == supplier_id, Supplier.company_id == company_id)
            .with_for_update()
        )
        if supplier is None:
            return jsonify({"error": "Supplier not found."}), 404
        if supplier.status != "approved":
            return jsonify({"error": "Only approved suppliers can receive recorded payments."}), 409

        reference = _text(data, "payment_reference", 120)
        legacy_duplicate = db.session.scalar(
            select(ConsignmentSupplierPayment.id).where(
                ConsignmentSupplierPayment.company_id == company_id,
                ConsignmentSupplierPayment.supplier_id == supplier_id,
                ConsignmentSupplierPayment.payment_reference == reference,
            )
        )
        if legacy_duplicate is not None:
            raise ValueError(
                "This payment reference is already recorded in the consignment payment ledger."
            )
        method = _text(data, "payment_method", 40)
        currency = _text(data, "currency", 3).upper()
        if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            raise ValueError("Currency must be a three-letter code.")
        try:
            payment_date = date.fromisoformat(data.get("payment_date", ""))
        except (ValueError, TypeError):
            raise ValueError("Payment date must use YYYY-MM-DD.") from None
        if payment_date > date.today():
            raise ValueError("Payment date cannot be in the future.")
        evidence = data.get("evidence_reference")
        notes = data.get("notes")
        for field, value, limit in (("evidence reference", evidence, 500), ("notes", notes, 1000)):
            if value is not None and (not isinstance(value, str) or len(value.strip()) > limit):
                raise ValueError(f"{field.title()} must be {limit} characters or fewer.")

        amount = _payment_money(data.get("amount"), "Payment amount")
        payload = data.get("allocations")
        if not isinstance(payload, list) or not payload or len(payload) > 100:
            raise ValueError("Provide between one and 100 invoice or statement allocations.")
        parsed, seen = [], set()
        for entry in payload:
            if not isinstance(entry, dict):
                raise ValueError("Each allocation must be an object.")
            has_invoice = bool(entry.get("invoice_id"))
            has_statement = bool(entry.get("statement_id"))
            if has_invoice == has_statement:
                raise ValueError("Each allocation must identify exactly one invoice or statement.")
            source_type = "invoice" if has_invoice else "statement"
            try:
                source_id = UUID(str(entry.get("invoice_id" if has_invoice else "statement_id")))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("Each allocation requires a valid source ID.") from None
            key = (source_type, source_id)
            if key in seen:
                raise ValueError("A payable source may appear only once per payment.")
            seen.add(key)
            parsed.append(
                (source_type, source_id, _payment_money(entry.get("amount"), "Allocation amount"))
            )

        if sum((row[2] for row in parsed), Decimal("0")) != amount:
            raise ValueError("Payment amount must equal the sum of all allocations.")

        invoice_ids = [source_id for kind, source_id, _ in parsed if kind == "invoice"]
        statement_ids = [source_id for kind, source_id, _ in parsed if kind == "statement"]
        invoices = (
            db.session.scalars(
                select(SupplierInvoice)
                .where(
                    SupplierInvoice.company_id == company_id,
                    SupplierInvoice.supplier_id == supplier_id,
                    SupplierInvoice.id.in_(invoice_ids),
                )
                .order_by(SupplierInvoice.id)
                .with_for_update()
            ).all()
            if invoice_ids
            else []
        )
        if len(invoices) != len(invoice_ids):
            raise ValueError("Every invoice must belong to this supplier and company.")
        statements = (
            db.session.scalars(
                select(ConsignmentSettlementStatement)
                .join(
                    SupplierConsignmentAgreement,
                    (
                        SupplierConsignmentAgreement.company_id
                        == ConsignmentSettlementStatement.company_id
                    )
                    & (
                        SupplierConsignmentAgreement.id
                        == ConsignmentSettlementStatement.agreement_id
                    ),
                )
                .where(
                    ConsignmentSettlementStatement.company_id == company_id,
                    SupplierConsignmentAgreement.supplier_id == supplier_id,
                    ConsignmentSettlementStatement.id.in_(statement_ids),
                )
                .order_by(ConsignmentSettlementStatement.id)
                .with_for_update()
            ).all()
            if statement_ids
            else []
        )
        if len(statements) != len(statement_ids):
            raise ValueError("Every statement must belong to this supplier and company.")
        if any(row.match_status != "matched" for row in invoices):
            raise ValueError("Payments can only be allocated to matched supplier invoices.")
        if any(row.status != "approved" or row.total_amount <= 0 for row in statements):
            raise ValueError(
                "Payments can only be allocated to approved positive statements; credit statements are not cash payables."  # noqa: E501
            )
        sources = {("invoice", row.id): row for row in invoices}
        sources.update({("statement", row.id): row for row in statements})
        if any(row.currency != currency for row in sources.values()):
            raise ValueError("Payment currency must match every allocated payable source.")

        credits = {}
        if invoice_ids:
            credit_rows = db.session.execute(
                select(
                    SupplierCreditNote.invoice_id,
                    func.coalesce(func.sum(SupplierCreditNote.total_amount), 0),
                )
                .where(
                    SupplierCreditNote.company_id == company_id,
                    SupplierCreditNote.supplier_id == supplier_id,
                    SupplierCreditNote.invoice_id.in_(invoice_ids),
                )
                .group_by(SupplierCreditNote.invoice_id)
            ).all()
            credits = {key: Decimal(str(value)) for key, value in credit_rows}

        paid_invoices = {}
        if invoice_ids:
            paid_rows = db.session.execute(
                select(
                    SupplierPaymentAllocation.invoice_id,
                    func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0),
                )
                .where(
                    SupplierPaymentAllocation.company_id == company_id,
                    SupplierPaymentAllocation.invoice_id.in_(invoice_ids),
                )
                .group_by(SupplierPaymentAllocation.invoice_id)
            ).all()
            paid_invoices = {key: Decimal(str(value)) for key, value in paid_rows}

        paid_statements = {}
        if statement_ids:
            old_paid = db.session.execute(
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
            new_paid = db.session.execute(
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
            paid_statements = {key: Decimal(str(value)) for key, value in old_paid}
            for key, value in new_paid:
                paid_statements[key] = paid_statements.get(key, Decimal("0")) + Decimal(str(value))

        reserved_invoices, reserved_statements = _reserved_payout_balances(
            company_id, invoice_ids, statement_ids
        )
        statement_net_payables, _, _ = consignment_net_payables(company_id, supplier_id)
        for kind, source_id, allocation_amount in parsed:
            row = sources[(kind, source_id)]
            if kind == "invoice":
                payable = max(
                    Decimal(row.total_amount) - credits.get(source_id, Decimal("0")), Decimal("0")
                )
                already_paid = paid_invoices.get(source_id, Decimal("0"))
                reserved = reserved_invoices.get(source_id, Decimal("0"))
            else:
                payable = statement_net_payables.get(
                    source_id, max(Decimal(row.total_amount), Decimal("0"))
                )
                already_paid = paid_statements.get(source_id, Decimal("0"))
                reserved = reserved_statements.get(source_id, Decimal("0"))
            outstanding = max(payable - already_paid - reserved, Decimal("0"))
            if allocation_amount > outstanding:
                raise ValueError(
                    f"Allocation exceeds the outstanding balance for {kind} {source_id}."
                )

        payment = SupplierPayment(
            company_id=company_id,
            supplier_id=supplier_id,
            payment_reference=reference,
            payment_date=payment_date,
            payment_method=method,
            currency=currency,
            amount=amount,
            evidence_reference=evidence.strip() if evidence else None,
            notes=notes.strip() if notes else None,
            created_by_user_id=user.id,
        )
        db.session.add(payment)
        db.session.flush()
        allocation_rows = [
            SupplierPaymentAllocation(
                company_id=company_id,
                payment_id=payment.id,
                invoice_id=source_id if kind == "invoice" else None,
                statement_id=source_id if kind == "statement" else None,
                amount=allocation_amount,
            )
            for kind, source_id, allocation_amount in parsed
        ]
        db.session.add_all(allocation_rows)
        record_audit_event(
            db.session,
            user.id,
            "supplier_payment_recorded",
            company_id,
            {
                "payment_id": str(payment.id),
                "supplier_id": str(supplier_id),
                "payment_reference": reference,
                "amount": str(amount),
                "currency": currency,
                "allocation_count": len(parsed),
            },
        )
        result = _supplier_payment_json(payment, allocation_rows)
        db.session.commit()
    except ValueError:
        db.session.rollback()
        return jsonify({"error": "Invalid supplier payment details."}), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Payment reference or allocation already exists."}), 409
    return jsonify({"item": result}), 201


@supplier_payouts_bp.get("/supplier-invoices/<uuid:invoice_id>/balance")
@login_required
@company_permission_required("manage_suppliers")
def supplier_invoice_balance(_user, invoice_id):
    company_id = _company()
    invoice = db.session.scalar(
        select(SupplierInvoice).where(
            SupplierInvoice.id == invoice_id, SupplierInvoice.company_id == company_id
        )
    )
    if invoice is None:
        return jsonify({"error": "Supplier invoice not found."}), 404
    credit = db.session.scalar(
        select(func.coalesce(func.sum(SupplierCreditNote.total_amount), 0)).where(
            SupplierCreditNote.company_id == company_id,
            SupplierCreditNote.invoice_id == invoice.id,
        )
    )
    paid = db.session.scalar(
        select(func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0)).where(
            SupplierPaymentAllocation.company_id == company_id,
            SupplierPaymentAllocation.invoice_id == invoice.id,
        )
    )
    payable = (
        max(Decimal(invoice.total_amount) - Decimal(str(credit or 0)), Decimal("0"))
        if invoice.match_status == "matched"
        else Decimal("0")
    )
    allocated = Decimal(str(paid or 0))
    outstanding = max(payable - allocated, Decimal("0"))
    reserved, _ = _reserved_payout_balances(company_id, [invoice.id], [])
    reserved_amount = reserved.get(invoice.id, Decimal("0"))
    available = max(outstanding - reserved_amount, Decimal("0"))
    return jsonify(
        {
            "invoice_id": str(invoice.id),
            "match_status": invoice.match_status,
            "currency": invoice.currency,
            "invoice_total": str(invoice.total_amount),
            "credit_notes_total": str(credit or 0),
            "allocated_payments": str(allocated),
            "outstanding_amount": str(outstanding),
            "reserved_for_payout": str(reserved_amount),
            "available_to_pay": str(available),
            "overpayment_amount": str(max(allocated - payable, Decimal("0"))),
            "payment_status": (
                "not_payable"
                if invoice.match_status != "matched" or (payable == 0 and allocated == 0)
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


@supplier_payouts_bp.post("/supplier-payouts/<uuid:payout_id>/cancel")
@login_required
@company_permission_required("manage_suppliers")
def cancel_supplier_payout(user, payout_id):
    company_id = _company()
    item = db.session.scalar(
        select(SupplierPayoutInstruction)
        .where(
            SupplierPayoutInstruction.id == payout_id,
            SupplierPayoutInstruction.company_id == company_id,
        )
        .with_for_update()
    )
    if item is None:
        return jsonify({"error": "Payout instruction not found."}), 404
    if item.status != "pending_approval":
        return jsonify({"error": "Only pending payout instructions can be cancelled."}), 409
    item.status = "cancelled"
    record_audit_event(
        db.session,
        user.id,
        "supplier_payout_cancelled",
        company_id,
        {
            "supplier_id": str(item.supplier_id),
            "payout_id": str(item.id),
        },
    )
    result = _payout_json(item)
    db.session.commit()
    return jsonify({"item": result})
