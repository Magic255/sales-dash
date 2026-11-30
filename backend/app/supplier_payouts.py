"""Supplier beneficiary verification and offline maker-checker payouts."""
from decimal import Decimal, InvalidOperation
from uuid import UUID
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .audit import record_audit_event
from .auth import login_required
from .extensions import db
from .models import (\n    ConsignmentSettlementStatement, ConsignmentSupplierPaymentAllocation,\n    SupplierConsignmentAgreement,\n    Supplier, SupplierBeneficiary, SupplierCreditNote, SupplierInvoice,\n    SupplierPayoutInstruction,\n)
from .payment_providers import PayoutRequest, get_payment_provider
from .permissions import company_permission_required

supplier_payouts_bp = Blueprint("supplier_payouts", __name__, url_prefix="/api")


def _company():
    return UUID(session["company_id"])


def _text(data, key, limit, required=True):
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key.replace('_', ' ').capitalize()} must be text.")
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise ValueError(f"{key.replace('_', ' ').capitalize()} is invalid.")
    return value


def _beneficiary_json(item):
    return {
        "id": str(item.id), "supplier_id": str(item.supplier_id),
        "channel": item.channel, "provider_name": item.provider_name,
        "beneficiary_name": item.beneficiary_name,
        "destination_masked": item.destination_masked, "currency": item.currency,
        "status": item.status, "created_by_user_id": str(item.created_by_user_id),
        "verified_by_user_id": str(item.verified_by_user_id) if item.verified_by_user_id else None,
        "verified_at": item.verified_at.isoformat() if item.verified_at else None,
    }


def _payout_json(item):
    return {
        "id": str(item.id), "supplier_id": str(item.supplier_id),
        "beneficiary_id": str(item.beneficiary_id), "amount": str(item.amount),
        "currency": item.currency, "purpose_reference": item.purpose_reference,
        "status": item.status, "created_by_user_id": str(item.created_by_user_id),
        "approved_by_user_id": str(item.approved_by_user_id) if item.approved_by_user_id else None,
        "provider_transaction_id": item.provider_transaction_id,
        "simulated": item.simulated,
        "created_at": item.created_at.isoformat(),
    }


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/beneficiaries")
@login_required
@company_permission_required("manage_suppliers")
def list_beneficiaries(_user, supplier_id):
    rows = db.session.scalars(select(SupplierBeneficiary).where(
        SupplierBeneficiary.company_id == _company(),
        SupplierBeneficiary.supplier_id == supplier_id,
    ).order_by(SupplierBeneficiary.created_at.desc()).limit(100)).all()
    return jsonify({"items": [_beneficiary_json(x) for x in rows]})


@supplier_payouts_bp.post("/suppliers/<uuid:supplier_id>/beneficiaries")
@login_required
@company_permission_required("manage_suppliers")
def create_beneficiary(user, supplier_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    company_id = _company()
    supplier = db.session.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.company_id == company_id
    ))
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
            company_id=company_id, supplier_id=supplier_id, channel=channel,
            provider_name=_text(data, "provider_name", 80),
            beneficiary_name=_text(data, "beneficiary_name", 160),
            destination_masked=_text(data, "destination_masked", 160),
            currency=currency, status="pending_verification",
            created_by_user_id=user.id,
        )
        db.session.add(item)
        db.session.flush()
        record_audit_event(db.session,user.id,"supplier_beneficiary_created",company_id,
            {"supplier_id":str(supplier_id),"beneficiary_id":str(item.id),"channel":channel})
        result = _beneficiary_json(item)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        return jsonify({"error":str(error)}),400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error":"Beneficiary could not be saved."}),409
    return jsonify({"item":result}),201


@supplier_payouts_bp.post("/supplier-beneficiaries/<uuid:beneficiary_id>/verify")
@login_required
@company_permission_required("manage_suppliers")
def verify_beneficiary(user, beneficiary_id):
    item = db.session.scalar(select(SupplierBeneficiary).where(
        SupplierBeneficiary.id == beneficiary_id,
        SupplierBeneficiary.company_id == _company(),
    ).with_for_update())
    if item is None:
        return jsonify({"error":"Beneficiary not found."}),404
    if item.status != "pending_verification":
        return jsonify({"error":"Only pending beneficiaries can be verified."}),409
    if item.created_by_user_id == user.id:
        return jsonify({"error":"The beneficiary creator cannot verify the same beneficiary."}),403
    item.status="verified"
    item.verified_by_user_id=user.id
    item.verified_at=datetime.now(timezone.utc)
    record_audit_event(db.session,user.id,"supplier_beneficiary_verified",item.company_id,
        {"supplier_id":str(item.supplier_id),"beneficiary_id":str(item.id)})
    db.session.commit()
    return jsonify({"item":_beneficiary_json(item)})


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/payouts")
@login_required
@company_permission_required("manage_suppliers")
def list_supplier_payouts(_user, supplier_id):
    rows=db.session.scalars(select(SupplierPayoutInstruction).where(
        SupplierPayoutInstruction.company_id==_company(),
        SupplierPayoutInstruction.supplier_id==supplier_id,
    ).order_by(SupplierPayoutInstruction.created_at.desc()).limit(200)).all()
    return jsonify({"items":[_payout_json(x) for x in rows]})


@supplier_payouts_bp.post("/suppliers/<uuid:supplier_id>/payouts")
@login_required
@company_permission_required("manage_suppliers")
def request_supplier_payout(user, supplier_id):
    data=request.get_json(silent=True)
    if not isinstance(data,dict):
        return jsonify({"error":"Send a JSON object."}),400
    company_id=_company()
    supplier=db.session.scalar(select(Supplier).where(
        Supplier.id==supplier_id,Supplier.company_id==company_id))
    if supplier is None:
        return jsonify({"error":"Supplier not found."}),404
    if supplier.status!="approved":
        return jsonify({"error":"Supplier must be approved before payout preparation."}),409
    try:
        beneficiary_id=UUID(_text(data,"beneficiary_id",36))
        beneficiary=db.session.scalar(select(SupplierBeneficiary).where(
            SupplierBeneficiary.id==beneficiary_id,
            SupplierBeneficiary.company_id==company_id,
            SupplierBeneficiary.supplier_id==supplier_id,
        ))
        if beneficiary is None or beneficiary.status!="verified":
            return jsonify({"error":"A verified beneficiary for this supplier is required."}),409
        amount=Decimal(_text(data,"amount",32))
        if not amount.is_finite() or amount<=0 or amount.as_tuple().exponent < -2:
            raise ValueError("Amount must be positive with at most two decimal places.")
        currency=_text(data,"currency",3).upper()
        if currency!=beneficiary.currency:
            return jsonify({"error":"Payout currency must match the verified beneficiary."}),409
        key=_text(data,"idempotency_key",120)
        purpose=_text(data,"purpose_reference",160)
        item=SupplierPayoutInstruction(
            company_id=company_id,supplier_id=supplier_id,beneficiary_id=beneficiary.id,
            amount=amount,currency=currency,purpose_reference=purpose,
            idempotency_key=key,status="pending_approval",created_by_user_id=user.id,
        )
        db.session.add(item)
        db.session.flush()
        record_audit_event(db.session,user.id,"supplier_payout_requested",company_id,
            {"supplier_id":str(supplier_id),"payout_id":str(item.id),"amount":str(amount),"currency":currency})
        result=_payout_json(item)
        db.session.commit()
    except (ValueError,InvalidOperation) as error:
        db.session.rollback()
        return jsonify({"error":str(error)}),400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error":"Duplicate payout idempotency key or invalid payout reference."}),409
    return jsonify({"item":result}),201


@supplier_payouts_bp.post("/supplier-payouts/<uuid:payout_id>/approve-and-simulate")
@login_required
@company_permission_required("manage_suppliers")
def approve_and_simulate_payout(user,payout_id):
    company_id=_company()
    item=db.session.scalar(select(SupplierPayoutInstruction).where(
        SupplierPayoutInstruction.id==payout_id,
        SupplierPayoutInstruction.company_id==company_id,
    ).with_for_update())
    if item is None:
        return jsonify({"error":"Payout instruction not found."}),404
    if item.status!="pending_approval":
        return jsonify({"error":"Only pending payout instructions can be approved."}),409
    if item.created_by_user_id==user.id:
        return jsonify({"error":"The preparer cannot approve their own payout."}),403
    beneficiary=db.session.scalar(select(SupplierBeneficiary).where(
        SupplierBeneficiary.id==item.beneficiary_id,
        SupplierBeneficiary.company_id==company_id,
        SupplierBeneficiary.status=="verified",
    ))
    if beneficiary is None:
        return jsonify({"error":"Beneficiary is no longer verified."}),409
    supplier=db.session.scalar(select(Supplier).where(
        Supplier.id==item.supplier_id,Supplier.company_id==company_id))
    if supplier is None or supplier.status!="approved":
        return jsonify({"error":"Supplier is no longer approved."}),409
    try:
        adapter=get_payment_provider("simulation")
        result=adapter.submit(PayoutRequest(
            company_id=str(company_id),supplier_id=str(item.supplier_id),
            channel=beneficiary.channel,provider="simulation",
            destination_reference=beneficiary.destination_masked,
            amount=item.amount,currency=item.currency,idempotency_key=item.idempotency_key,
        ))
        item.approved_by_user_id=user.id
        item.approved_at=datetime.now(timezone.utc)
        item.provider_transaction_id=result.provider_transaction_id
        item.simulated=True
        item.status="simulated_success"
        record_audit_event(db.session,user.id,"supplier_payout_approved",company_id,
            {"supplier_id":str(item.supplier_id),"payout_id":str(item.id)})
        record_audit_event(db.session,user.id,"supplier_payout_simulated",company_id,
            {"supplier_id":str(item.supplier_id),"payout_id":str(item.id),
             "provider_transaction_id":result.provider_transaction_id,"simulated":True})
        payload=_payout_json(item)
        payload["message"]=result.message
        db.session.commit()
        return jsonify({"item":payload})
    except ValueError as error:
        db.session.rollback()
        return jsonify({"error":str(error)}),400


@supplier_payouts_bp.get("/suppliers/<uuid:supplier_id>/obligations")
@login_required
@company_permission_required("manage_suppliers")
def supplier_obligations(_user, supplier_id):
    """Read-only payable snapshot; simulated payouts never change these balances."""
    company_id = _company()
    supplier = db.session.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.company_id == company_id
    ))
    if supplier is None:
        return jsonify({"error": "Supplier not found."}), 404

    invoices = db.session.scalars(select(SupplierInvoice).where(
        SupplierInvoice.company_id == company_id,
        SupplierInvoice.supplier_id == supplier_id,
        SupplierInvoice.match_status == "matched",
    ).order_by(SupplierInvoice.invoice_date, SupplierInvoice.created_at)).all()
    invoice_ids = [row.id for row in invoices]
    credits = {}
    if invoice_ids:
        credit_rows = db.session.execute(select(
            SupplierCreditNote.invoice_id,
            func.coalesce(func.sum(SupplierCreditNote.total_amount), 0),
        ).where(
            SupplierCreditNote.company_id == company_id,
            SupplierCreditNote.supplier_id == supplier_id,
            SupplierCreditNote.invoice_id.in_(invoice_ids),
        ).group_by(SupplierCreditNote.invoice_id)).all()
        credits = {key: Decimal(str(value)) for key, value in credit_rows}

    statements = db.session.scalars(select(ConsignmentSettlementStatement).join(
        SupplierConsignmentAgreement,
        (SupplierConsignmentAgreement.company_id == ConsignmentSettlementStatement.company_id)
        & (SupplierConsignmentAgreement.id == ConsignmentSettlementStatement.agreement_id),
    ).where(
        ConsignmentSettlementStatement.company_id == company_id,
        SupplierConsignmentAgreement.supplier_id == supplier_id,
        ConsignmentSettlementStatement.status == "approved",
    ).order_by(ConsignmentSettlementStatement.period_start)).all()
    statement_ids = [row.id for row in statements]
    paid = {}
    if statement_ids:
        paid_rows = db.session.execute(select(
            ConsignmentSupplierPaymentAllocation.statement_id,
            func.coalesce(func.sum(ConsignmentSupplierPaymentAllocation.amount), 0),
        ).where(
            ConsignmentSupplierPaymentAllocation.company_id == company_id,
            ConsignmentSupplierPaymentAllocation.statement_id.in_(statement_ids),
        ).group_by(ConsignmentSupplierPaymentAllocation.statement_id)).all()
        paid = {key: Decimal(str(value)) for key, value in paid_rows}

    invoice_items = []
    statement_items = []
    totals = {}
    def add_total(currency, key, amount):
        totals.setdefault(currency, {"invoice_outstanding": Decimal("0"),
                                      "consignment_outstanding": Decimal("0")})
        totals[currency][key] += amount

    for row in invoices:
        credit = credits.get(row.id, Decimal("0"))
        outstanding = max(Decimal(row.total_amount) - credit, Decimal("0"))
        invoice_items.append({
            "invoice_id": str(row.id), "invoice_reference": row.invoice_reference,
            "invoice_date": row.invoice_date.isoformat(), "currency": row.currency,
            "invoice_total": str(row.total_amount), "credit_notes_total": str(credit),
            "outstanding_before_payments": str(outstanding),
            "payment_tracking": "not_yet_integrated",
        })
        add_total(row.currency, "invoice_outstanding", outstanding)

    for row in statements:
        allocated = paid.get(row.id, Decimal("0"))
        outstanding = max(Decimal(row.total_amount) - allocated, Decimal("0"))
        statement_items.append({
            "statement_id": str(row.id), "agreement_id": str(row.agreement_id),
            "period_start": row.period_start.isoformat(),
            "period_end": row.period_end.isoformat(), "currency": row.currency,
            "statement_total": str(row.total_amount), "recorded_payments": str(allocated),
            "outstanding": str(outstanding),
        })
        add_total(row.currency, "consignment_outstanding", outstanding)

    return jsonify({
        "supplier_id": str(supplier_id),
        "as_of": datetime.now(timezone.utc).isoformat(),
        "items": {"supplier_invoices": invoice_items,
                  "consignment_statements": statement_items},
        "totals_by_currency": {
            currency: {key: str(value) for key, value in amounts.items()}
            for currency, amounts in totals.items()
        },
        "limitations": [
            "Matched supplier invoices are shown net of recorded credit notes; invoice payment tracking is not yet integrated.",
            "Consignment balances subtract manually recorded and allocated supplier payments.",
            "Simulated supplier payouts are not payments and do not reduce either balance.",
            "Negative consignment statements are credit adjustments and are excluded from cash-payable balances.",
        ],
    })
