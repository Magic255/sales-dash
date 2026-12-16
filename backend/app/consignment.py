"""Supplier consignment agreements and batch-level ownership reporting."""

from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from flask import Blueprint, jsonify, request, session
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from .audit import record_audit_event
from .auth import login_required
from .extensions import db
from .models import (
    ConsignmentSettlementLine,
    ConsignmentSettlementStatement,
    PurchaseOrderLine,
    PurchaseOrderReceiptLine,
    Sale,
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
    supplier = db.session.scalar(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.company_id == company_id)
    )
    if supplier is None:
        return jsonify({"error": "Supplier not found."}), 404
    items = db.session.scalars(
        select(SupplierConsignmentAgreement)
        .where(
            SupplierConsignmentAgreement.company_id == company_id,
            SupplierConsignmentAgreement.supplier_id == supplier.id,
        )
        .order_by(SupplierConsignmentAgreement.created_at.desc())
    ).all()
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
        supplier = db.session.scalar(
            select(Supplier)
            .where(Supplier.id == supplier_id, Supplier.company_id == company_id)
            .with_for_update()
        )
        if supplier is None:
            return jsonify({"error": "Supplier not found."}), 404
        if supplier.status != "approved":
            raise ValueError("A consignment agreement requires an approved supplier.")
        reference = _text(data, "agreement_reference", 120, required=True)
        currency = _text(data, "currency", 3, required=True).upper()
        if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
            raise ValueError("Currency must be a three-letter ISO currency code.")
        try:
            effective_from = date.fromisoformat(_text(data, "effective_from", 10, required=True))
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
            db.session,
            user.id,
            "consignment_agreement_created",
            company_id,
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
    item = db.session.scalar(
        select(SupplierConsignmentAgreement)
        .where(
            SupplierConsignmentAgreement.id == agreement_id,
            SupplierConsignmentAgreement.company_id == company_id,
        )
        .with_for_update()
    )
    if item is None:
        return jsonify({"error": "Consignment agreement not found."}), 404
    if item.status == "closed":
        return jsonify({"error": "Consignment agreement is already closed."}), 409
    item.status = "closed"
    record_audit_event(
        db.session,
        user.id,
        "consignment_agreement_closed",
        company_id,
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
    agreement = db.session.scalar(
        select(SupplierConsignmentAgreement).where(
            SupplierConsignmentAgreement.id == agreement_id,
            SupplierConsignmentAgreement.company_id == company_id,
        )
    )
    if agreement is None:
        return jsonify({"error": "Consignment agreement not found."}), 404
    batches = db.session.scalars(
        select(StockBatch)
        .where(
            StockBatch.company_id == company_id,
            StockBatch.consignment_agreement_id == agreement.id,
        )
        .order_by(StockBatch.created_at, StockBatch.id)
    ).all()
    batch_ids = [batch.id for batch in batches]
    movements = (
        db.session.execute(
            select(
                StockMovement.batch_id,
                StockMovement.movement_type,
                func.sum(StockMovement.quantity),
            )
            .where(
                StockMovement.company_id == company_id,
                StockMovement.batch_id.in_(batch_ids),
            )
            .group_by(StockMovement.batch_id, StockMovement.movement_type)
        ).all()
        if batch_ids
        else []
    )
    totals = {
        batch_id: {
            "received": Decimal("0"),
            "sold": Decimal("0"),
            "returned": Decimal("0"),
            "writeoffs": Decimal("0"),
        }
        for batch_id in batch_ids
    }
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
        items.append(
            {
                "batch_id": str(batch.id),
                "product_id": str(batch.product_id),
                "batch_code": batch.batch_code,
                "received_quantity": str(balance["received"]),
                "returned_quantity": str(balance["returned"]),
                "sold_quantity": str(balance["sold"]),
                "writeoff_quantity": str(balance["writeoffs"]),
                "supplier_owned_on_hand": str(on_hand),
                "compliance_status": batch.compliance_status,
            }
        )
    settlement_statements = db.session.scalars(
        select(ConsignmentSettlementStatement).where(
            ConsignmentSettlementStatement.company_id == company_id,
            ConsignmentSettlementStatement.agreement_id == agreement.id,
        )
    ).all()
    if not settlement_statements:
        settlement_status = "not_started"
    elif any(item.status == "draft" for item in settlement_statements):
        settlement_status = "review_required"
    else:
        settlement_status = "approved_not_paid"
    approved_total = sum(
        (item.total_amount for item in settlement_statements if item.status == "approved"),
        Decimal("0.00"),
    )
    return jsonify(
        {
            "agreement": _agreement_json(agreement),
            "ownership": "supplier",
            "currency": agreement.currency,
            "batches": items,
            "totals": {
                "supplier_owned_on_hand": str(
                    sum(
                        (Decimal(item["supplier_owned_on_hand"]) for item in items),
                        Decimal("0"),
                    )
                ),
                "sold_quantity": str(
                    sum((Decimal(item["sold_quantity"]) for item in items), Decimal("0"))
                ),
            },
            "settlement_status": settlement_status,
            "settlement_statement_count": len(settlement_statements),
            "approved_statement_total": str(approved_total),
        }
    )


def _settlement_json(statement, include_lines=False):
    result = {
        "id": str(statement.id),
        "agreement_id": str(statement.agreement_id),
        "period_start": statement.period_start.isoformat(),
        "period_end": statement.period_end.isoformat(),
        "currency": statement.currency,
        "status": statement.status,
        "total_amount": str(statement.total_amount),
        "created_by_user_id": str(statement.created_by_user_id),
        "approved_by_user_id": (
            str(statement.approved_by_user_id) if statement.approved_by_user_id else None
        ),
        "created_at": statement.created_at.isoformat() if statement.created_at else None,
        "approved_at": statement.approved_at.isoformat() if statement.approved_at else None,
    }
    if include_lines:
        lines = db.session.scalars(
            select(ConsignmentSettlementLine)
            .where(
                ConsignmentSettlementLine.company_id == statement.company_id,
                ConsignmentSettlementLine.statement_id == statement.id,
            )
            .order_by(ConsignmentSettlementLine.batch_id)
        ).all()
        result["lines"] = [
            {
                "batch_id": str(line.batch_id),
                "product_id": str(line.product_id),
                "sold_quantity": str(line.sold_quantity),
                "voided_quantity": str(line.voided_quantity),
                "net_sold_quantity": str(line.sold_quantity - line.voided_quantity),
                "unit_cost": str(line.unit_cost),
                "line_total": str(line.line_total),
            }
            for line in lines
        ]
    return result


@consignment_bp.get("/consignment-agreements/<uuid:agreement_id>/settlements")
@login_required
@company_permission_required("manage_inventory")
def list_consignment_settlements(_user, agreement_id):
    company_id = _company_id()
    agreement = db.session.scalar(
        select(SupplierConsignmentAgreement).where(
            SupplierConsignmentAgreement.id == agreement_id,
            SupplierConsignmentAgreement.company_id == company_id,
        )
    )
    if agreement is None:
        return jsonify({"error": "Consignment agreement not found."}), 404
    statements = db.session.scalars(
        select(ConsignmentSettlementStatement)
        .where(
            ConsignmentSettlementStatement.company_id == company_id,
            ConsignmentSettlementStatement.agreement_id == agreement.id,
        )
        .order_by(ConsignmentSettlementStatement.period_start.desc())
    ).all()
    return jsonify({"items": [_settlement_json(item) for item in statements]})


@consignment_bp.post("/consignment-agreements/<uuid:agreement_id>/settlements")
@login_required
@company_permission_required("manage_inventory")
def create_consignment_settlement(user, agreement_id):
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
        try:
            period_start = date.fromisoformat(_text(data, "period_start", 10, required=True))
            period_end = date.fromisoformat(_text(data, "period_end", 10, required=True))
        except ValueError:
            raise ValueError("Settlement dates must use YYYY-MM-DD.") from None
        if period_end < period_start:
            raise ValueError("Settlement end date cannot precede its start date.")
        if (period_end - period_start).days > 366:
            raise ValueError("A settlement period cannot exceed 367 calendar days.")
        if period_end > date.today():
            raise ValueError("A settlement period cannot end in the future.")
        if period_start < agreement.effective_from or (
            agreement.effective_until is not None and period_end > agreement.effective_until
        ):
            raise ValueError("Settlement period must fall within the agreement dates.")

        overlap = db.session.scalar(
            select(ConsignmentSettlementStatement.id)
            .where(
                ConsignmentSettlementStatement.company_id == company_id,
                ConsignmentSettlementStatement.agreement_id == agreement.id,
                ConsignmentSettlementStatement.period_start <= period_end,
                ConsignmentSettlementStatement.period_end >= period_start,
            )
            .limit(1)
        )
        if overlap is not None:
            raise ValueError("This settlement period overlaps an existing statement.")

        movement_rows = db.session.execute(
            select(
                StockMovement.batch_id,
                StockMovement.movement_type,
                func.sum(StockMovement.quantity),
            )
            .select_from(StockMovement)
            .join(
                Sale,
                and_(
                    Sale.company_id == StockMovement.company_id,
                    Sale.sale_number == StockMovement.reference,
                ),
            )
            .join(
                StockBatch,
                and_(
                    StockBatch.company_id == StockMovement.company_id,
                    StockBatch.id == StockMovement.batch_id,
                ),
            )
            .where(
                StockMovement.company_id == company_id,
                StockBatch.consignment_agreement_id == agreement.id,
                or_(
                    and_(
                        StockMovement.movement_type == "sold",
                        Sale.sale_date >= period_start,
                        Sale.sale_date <= period_end,
                    ),
                    and_(
                        StockMovement.movement_type == "returned",
                        StockMovement.created_at
                        >= datetime.combine(period_start, datetime.min.time(), timezone.utc),
                        StockMovement.created_at
                        < datetime.combine(
                            period_end + timedelta(days=1), datetime.min.time(), timezone.utc
                        ),
                        Sale.status == "void",
                    ),
                ),
            )
            .group_by(
                StockMovement.batch_id,
                StockMovement.movement_type,
            )
        ).all()

        sold_by_batch = {}
        voided_by_batch = {}
        for batch_id, movement_type, quantity in movement_rows:
            amount = Decimal(str(quantity or 0))
            if movement_type == "sold":
                sold_by_batch[batch_id] = sold_by_batch.get(batch_id, Decimal("0")) + amount
            elif movement_type == "returned":
                voided_by_batch[batch_id] = voided_by_batch.get(batch_id, Decimal("0")) + amount

        batch_ids = set(sold_by_batch) | set(voided_by_batch)
        cost_rows = (
            db.session.execute(
                select(
                    PurchaseOrderReceiptLine.batch_id,
                    PurchaseOrderLine.unit_cost,
                )
                .join(
                    PurchaseOrderLine,
                    and_(
                        PurchaseOrderLine.company_id == PurchaseOrderReceiptLine.company_id,
                        PurchaseOrderLine.id == PurchaseOrderReceiptLine.purchase_order_line_id,
                    ),
                )
                .where(
                    PurchaseOrderReceiptLine.company_id == company_id,
                    PurchaseOrderReceiptLine.batch_id.in_(batch_ids),
                )
            ).all()
            if batch_ids
            else []
        )
        costs = {}
        for batch_id, unit_cost in cost_rows:
            if batch_id in costs and costs[batch_id] != Decimal(str(unit_cost)):
                raise ValueError(
                    "A consigned batch has conflicting receipt costs; resolve it before settlement."
                )
            costs[batch_id] = Decimal(str(unit_cost))

        lines = []
        total = Decimal("0.00")
        for batch_id in sorted(batch_ids, key=str):
            sold_quantity = sold_by_batch.get(batch_id, Decimal("0"))
            voided_quantity = voided_by_batch.get(batch_id, Decimal("0"))
            net_quantity = sold_quantity - voided_quantity
            if batch_id not in costs:
                raise ValueError(
                    "A sold consigned batch has no matched purchase-order receipt cost."
                )
            unit_cost = costs[batch_id]
            line_total = (net_quantity * unit_cost).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            lines.append(
                ConsignmentSettlementLine(
                    company_id=company_id,
                    batch_id=batch_id,
                    product_id=db.session.scalar(
                        select(StockBatch.product_id).where(
                            StockBatch.company_id == company_id,
                            StockBatch.id == batch_id,
                        )
                    ),
                    sold_quantity=sold_quantity,
                    voided_quantity=voided_quantity,
                    unit_cost=unit_cost,
                    line_total=line_total,
                )
            )
            total += line_total
        if not lines:
            raise ValueError("No completed consigned sales were found in this period.")

        statement = ConsignmentSettlementStatement(
            company_id=company_id,
            agreement_id=agreement.id,
            period_start=period_start,
            period_end=period_end,
            currency=agreement.currency,
            status="draft",
            total_amount=total,
            created_by_user_id=user.id,
        )
        db.session.add(statement)
        db.session.flush()
        for line in lines:
            line.statement_id = statement.id
            db.session.add(line)
        record_audit_event(
            db.session,
            user.id,
            "consignment_settlement_statement_created",
            company_id,
            {
                "statement_id": str(statement.id),
                "agreement_id": str(agreement.id),
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "currency": agreement.currency,
                "total_amount": str(total),
                "line_count": len(lines),
            },
        )
        result = _settlement_json(statement, include_lines=True)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A settlement statement already exists for this period."}), 409
    return jsonify({"item": result}), 201


@consignment_bp.get("/consignment-settlements/<uuid:statement_id>")
@login_required
@company_permission_required("manage_inventory")
def get_consignment_settlement(_user, statement_id):
    company_id = _company_id()
    statement = db.session.scalar(
        select(ConsignmentSettlementStatement).where(
            ConsignmentSettlementStatement.id == statement_id,
            ConsignmentSettlementStatement.company_id == company_id,
        )
    )
    if statement is None:
        return jsonify({"error": "Settlement statement not found."}), 404
    return jsonify({"item": _settlement_json(statement, include_lines=True)})


@consignment_bp.post("/consignment-settlements/<uuid:statement_id>/approve")
@login_required
@company_permission_required("manage_inventory")
def approve_consignment_settlement(user, statement_id):
    company_id = _company_id()
    statement = db.session.scalar(
        select(ConsignmentSettlementStatement)
        .where(
            ConsignmentSettlementStatement.id == statement_id,
            ConsignmentSettlementStatement.company_id == company_id,
        )
        .with_for_update()
    )
    if statement is None:
        return jsonify({"error": "Settlement statement not found."}), 404
    if statement.status != "draft":
        return jsonify({"error": "Only draft settlement statements can be approved."}), 409
    statement.status = "approved"
    statement.approved_by_user_id = user.id
    statement.approved_at = datetime.now(timezone.utc)
    record_audit_event(
        db.session,
        user.id,
        "consignment_settlement_statement_approved",
        company_id,
        {
            "statement_id": str(statement.id),
            "agreement_id": str(statement.agreement_id),
            "total_amount": str(statement.total_amount),
            "currency": statement.currency,
        },
    )
    result = _settlement_json(statement, include_lines=True)
    db.session.commit()
    return jsonify({"item": result})
