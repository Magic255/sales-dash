"""Shared payable calculations for supplier consignment statements."""

from decimal import Decimal

from sqlalchemy import select

from .extensions import db
from .models import ConsignmentSettlementStatement, SupplierConsignmentAgreement


def consignment_net_payables(company_id, supplier_id):
    """Apply approved negative statements as credits to later statements in the same agreement/currency."""  # noqa: E501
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
        .order_by(
            ConsignmentSettlementStatement.agreement_id,
            ConsignmentSettlementStatement.currency,
            ConsignmentSettlementStatement.period_start,
            ConsignmentSettlementStatement.period_end,
            ConsignmentSettlementStatement.created_at,
            ConsignmentSettlementStatement.id,
        )
    ).all()

    credit_carry = {}
    net_payables = {}
    credit_offsets = {}
    for statement in statements:
        key = (statement.agreement_id, statement.currency)
        credit = credit_carry.get(key, Decimal("0"))
        total = Decimal(statement.total_amount)
        if total < 0:
            credit_carry[key] = credit - total
            net_payables[statement.id] = Decimal("0")
            credit_offsets[statement.id] = Decimal("0")
            continue
        offset = min(total, credit)
        credit_carry[key] = credit - offset
        net_payables[statement.id] = total - offset
        credit_offsets[statement.id] = offset
    return net_payables, credit_offsets, credit_carry
