"""Supplier consignment agreements and batch-level ownership reporting."""
from datetime import date
from decimal import Decimal
from uuid import UUID

from flask import Blueprint, jsonify, request, session
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .audit import record_audit_event
from .auth import login_required
from .extensions import db
from .models import (
    StockBatch,
    StockMovement,
    Supplier,
    SupplierConsignmentAgreement,
)
from .permissions import company_permission_required


consignment_bp = Blueprint("consignment", __name__, url_prefix="/api")


def _company_id():
    return UUID(session["company_id"])


def _text(data, key, limit, required=False):
    value = data.get(key)
    if value in (None, ""):
        if required:
            raise ValueError(f"{key.replace('_', ' ').capitalize()} is required.")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key.replace('_', ' ').capitalize()} must be text.")
    value = value.strip()
    if not value and required:
        raise ValueError(f"{key.replace('_', ' ').capitalize()} is required.")
    if len(value) > limit:
        raise ValueError(f"{key.replace('_', ' ').capitalize()} is too long.")
    return value or None


def _agreement_json(item):
    return {
        "id": str(item.id),
        "supplier_id": str(item.supplier_id),
        "agreement_reference": item.agreement_reference,
        "effective_from": item.effective_from.isoformat(),
        "effective_until": item.effective_until.isoformat() if item.effective_until else None,
        "currency": item.currency,
        "payment_terms": item.payment_terms,
        "notes": item.notes,
        "status": item.status,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }


@consignment_bp.get("/suppliers/<uuid:supplier_id>/consignment-agreements")
@login_required
@company_permission_required("manage_inventory")
def list_consignment_agreements(_user, supplier_id):
    company_id = _company_id()
    supplier = db.session.scalar(select(Supplier).where(
        Supplier.id == supplier_id, Supplier.company_id == company_id
    ))
    if supplier is None:
        return jsonify({"error": "Supplier not found."}), 404
    items = db.session.scalars(select(SupplierConsignmentAgreement).where(
        SupplierConsignmentAgreement.company_id == company_id,
        SupplierConsignmentAgreement.supplier_id == supplier.id,
    ).order_by(SupplierConsignmentAgreement.created_at.desc())).all()
    return jsonify({"items": [_agreement_json(item) for item in items]})


@consignment_bp.post("/suppliers/<uuid:supplier_id>/consignment-agreements")
@login_required
@company_permission_required("manage_inventory")
def create_consignment_agreement(user, supplier_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    company_id = _company_id()
    try:
        supplier = db.session.scalar(select(Supplier).where(
            Supplier.id == supplier_id, Supplier.company_id == company_id
        ).with_for_update())
        if supplier is None:
            return jsonify({"error": "Supplier not found."}), 404
        if supplier.status != "approved":
            raise ValueError("A consignment agreement requires an approved supplier.")
        reference = _text(data, "agreement_reference", 120, required=True)
        currency = _text(data, "currency", 3, required=True).upper()
        if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            raise ValueError("Currency must be a three-letter ISO currency code.")
        try:
            effective_from = date.fromisoformat(
                _text(data, "effective_from", 10, required=True)
            )
            until_raw = _text(data, "effective_until", 10)
            effective_until = date.fromisoformat(until_raw) if until_raw else None
        except ValueError:
            raise ValueError("Agreement dates must use YYYY-MM-DD.") from None
        if effective_until is not None and effective_until < effective_from:
            raise ValueError("Agreement end date cannot precede its start date.")
        item = SupplierConsignmentAgreement(
            company_id=company_id,
            supplier_id=supplier.id,
            agreement_reference=reference,
            effective_from=effective_from,
            effective_until=effective_until,
            currency=currency,
            payment_terms=_text(data, "payment_terms", 500),
            notes=_text(data, "notes", 1000),
            status="active",
            created_by_user_id=user.id,
        )
        db.session.add(item)
        db.session.flush()
        record_audit_event(
            db.session, user.id, "consignment_agreement_created", company_id,
            {
                "agreement_id": str(item.id),
                "supplier_id": str(supplier.id),
                "agreement_reference": reference,
                "currency": currency,
            },
        )
        result = _agreement_json(item)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Agreement reference already exists for this supplier."}), 409
    return jsonify({"item": result}), 201


@consignment_bp.post("/consignment-agreements/<uuid:agreement_id>/close")
@login_required
@company_permission_required("manage_inventory")
def close_consignment_agreement(user, agreement_id):
    company_id = _company_id()
    item = db.session.scalar(select(SupplierConsignmentAgreement).where(
        SupplierConsignmentAgreement.id == agreement_id,
        SupplierConsignmentAgreement.company_id == company_id,
    ).with_for_update())
    if item is None:
        return jsonify({"error": "Consignment agreement not found."}), 404
    if item.status == "closed":
        return jsonify({"error": "Consignment agreement is already closed."}), 409
    item.status = "closed"
    record_audit_event(
        db.session, user.id, "consignment_agreement_closed", company_id,
        {"agreement_id": str(item.id), "supplier_id": str(item.supplier_id)},
    )
    result = _agreement_json(item)
    db.session.commit()
    return jsonify({"item": result})


@consignment_bp.get("/consignment-agreements/<uuid:agreement_id>/stock")
@login_required
@company_permission_required("manage_inventory")
def consignment_stock_report(_user, agreement_id):
    company_id = _company_id()
    agreement = db.session.scalar(select(SupplierConsignmentAgreement).where(
        SupplierConsignmentAgreement.id == agreement_id,
        SupplierConsignmentAgreement.company_id == company_id,
    ))
    if agreement is None:
        return jsonify({"error": "Consignment agreement not found."}), 404
    batches = db.session.scalars(select(StockBatch).where(
        StockBatch.company_id == company_id,
        StockBatch.consignment_agreement_id == agreement.id,
    ).order_by(StockBatch.created_at, StockBatch.id)).all()
    batch_ids = [batch.id for batch in batches]
    movements = db.session.execute(select(
        StockMovement.batch_id,
        StockMovement.movement_type,
        func.sum(StockMovement.quantity),
    ).where(
        StockMovement.company_id == company_id,
        StockMovement.batch_id.in_(batch_ids),
    ).group_by(StockMovement.batch_id, StockMovement.movement_type)).all() if batch_ids else []
    totals = {batch_id: {"received": Decimal("0"), "sold": Decimal("0"),
                         "returned": Decimal("0"), "writeoffs": Decimal("0")}
              for batch_id in batch_ids}
    for batch_id, movement_type, quantity in movements:
        amount = Decimal(str(quantity or 0))
        if movement_type in {"received", "adjustment_increase"}:
            totals[batch_id]["received"] += amount
        elif movement_type == "returned":
            totals[batch_id]["returned"] += amount
        elif movement_type == "sold":
            totals[batch_id]["sold"] += amount
        elif movement_type in {"damaged", "adjustment_decrease"}:
            totals[batch_id]["writeoffs"] += amount
    items = []
    for batch in batches:
        balance = totals[batch.id]
        on_hand = balance["received"] + balance["returned"] - balance["sold"] - balance["writeoffs"]
        items.append({
            "batch_id": str(batch.id),
            "product_id": str(batch.product_id),
            "batch_code": batch.batch_code,
            "received_quantity": str(balance["received"]),
            "returned_quantity": str(balance["returned"]),
            "sold_quantity": str(balance["sold"]),
            "writeoff_quantity": str(balance["writeoffs"]),
            "supplier_owned_on_hand": str(on_hand),
            "compliance_status": batch.compliance_status,
        })
    return jsonify({
        "agreement": _agreement_json(agreement),
        "ownership": "supplier",
        "currency": agreement.currency,
        "batches": items,
        "totals": {
            "supplier_owned_on_hand": str(sum(
                (Decimal(item["supplier_owned_on_hand"]) for item in items),
                Decimal("0"),
            )),
            "sold_quantity": str(sum(
                (Decimal(item["sold_quantity"]) for item in items), Decimal("0")
            )),
        },
        "settlement_status": "not_settled",
    })
