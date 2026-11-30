"""Daily, tenant-isolated stock expiry digest generation."""
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .models import (
    AppNotification,
    Company,
    CompanyMembership,
    InventoryExpiryAlertState,
    Product,
    StockBatch,
    StockMovement,
)

EAT = ZoneInfo("Africa/Dar_es_Salaam")


def run_daily_expiry_digest(session: Session, today: date | None = None) -> dict:
    """Record batch-state transitions and create one private digest per recipient.

    The caller must connect as sales_dash_expiry_worker. A per-company advisory
    lock serializes overlapping runs; state changes and digest inserts commit
    together so retries cannot send duplicate lifecycle alerts.
    """
    if session.get_bind().dialect.name != "postgresql":
        # SQLite is supported for deterministic unit tests only.
        pass
    today = today or datetime.now(EAT).date()
    companies = session.execute(
        select(Company.id, Company.expiry_warning_days, Company.is_active)
        .order_by(Company.id)
    ).all()
    session.commit()

    processed_companies = 0
    transitions = 0
    digests = 0
    for company_id, warning_days, company_active in companies:
        with session.begin():
            session.execute(
                text("SELECT set_config('app.current_company_id', :company_id, true)"),
                {"company_id": str(company_id)},
            )
            if session.get_bind().dialect.name == "postgresql":
                session.execute(
                    text(
                        "SELECT pg_advisory_xact_lock("
                        "hashtext('sales_dash_expiry_digest'), hashtext(:company_id))"
                    ),
                    {"company_id": str(company_id)},
                )

            products = session.scalars(
                select(Product).where(
                    Product.company_id == company_id,
                    Product.track_inventory.is_(True),
                ).order_by(Product.id)
            ).all()
            events = []
            for product in products:
                batches = session.scalars(
                    select(StockBatch).where(
                        StockBatch.company_id == company_id,
                        StockBatch.product_id == product.id,
                    ).order_by(StockBatch.id)
                ).all()
                if not batches:
                    continue
                batch_ids = [batch.id for batch in batches]
                movement_rows = session.execute(
                    select(
                        StockMovement.batch_id,
                        StockMovement.movement_type,
                        func.sum(StockMovement.quantity),
                    )
                    .where(
                        StockMovement.company_id == company_id,
                        StockMovement.product_id == product.id,
                        StockMovement.batch_id.in_(batch_ids),
                    )
                    .group_by(
                        StockMovement.batch_id, StockMovement.movement_type
                    )
                ).all()
                on_hand = {batch_id: Decimal("0.000") for batch_id in batch_ids}
                for batch_id, movement_type, total in movement_rows:
                    quantity = Decimal(str(total or 0))
                    if movement_type in {
                        "received", "returned", "adjustment_increase"
                    }:
                        on_hand[batch_id] += quantity
                    elif movement_type in {
                        "sold", "damaged", "adjustment_decrease"
                    }:
                        on_hand[batch_id] -= quantity

                for batch in batches:
                    quantity = max(on_hand[batch.id], Decimal("0.000"))
                    if (
                        not company_active or not product.is_active
                        or batch.expiry_date is None or quantity <= 0
                    ):
                        current_state = "inactive"
                    elif batch.expiry_date < today:
                        current_state = "expired"
                    elif batch.expiry_date <= today + timedelta(
                        days=max(1, min(int(warning_days), 180))
                    ):
                        current_state = "expiring_soon"
                    else:
                        current_state = "available"

                    state = session.get(
                        InventoryExpiryAlertState, (company_id, batch.id)
                    )
                    previous_state = state.alert_state if state else None
                    if state is None:
                        state = InventoryExpiryAlertState(
                            company_id=company_id,
                            batch_id=batch.id,
                            alert_state=current_state,
                        )
                        session.add(state)
                    else:
                        state.alert_state = current_state

                    if (
                        current_state in {"expiring_soon", "expired"}
                        and current_state != previous_state
                    ):
                        events.append({
                            "product": product,
                            "batch": batch,
                            "quantity": quantity,
                            "state": current_state,
                        })

            if events:
                recipients = session.scalars(
                    select(CompanyMembership).where(
                        CompanyMembership.company_id == company_id,
                        CompanyMembership.role.in_({"admin", "manager"}),
                        CompanyMembership.status == "active",
                    ).order_by(CompanyMembership.user_id)
                ).all()
                if recipients:
                    counts = Counter(event["state"] for event in events)
                    details = []
                    for event in events[:4]:
                        batch = event["batch"]
                        state_label = (
                            "EXPIRED" if event["state"] == "expired"
                            else "expiring soon"
                        )
                        details.append(
                            f"{event['product'].sku} / {batch.batch_code}: "
                            f"{state_label}, {batch.expiry_date.isoformat()}, "
                            f"{event['quantity']} units"
                        )
                    extra = max(0, len(events) - len(details))
                    message = (
                        f"{len(events)} stock batch update(s): "
                        + "; ".join(details)
                    )
                    if extra:
                        message += f"; and {extra} more. Open Inventory to review."
                    message = message[:500]
                    dedupe_key = f"expiry-digest:{today.isoformat()}"
                    for recipient in recipients:
                        session.add(AppNotification(
                            company_id=company_id,
                            recipient_user_id=recipient.user_id,
                            dedupe_key=dedupe_key,
                            notification_type="inventory_expiry_digest",
                            title=(
                                f"Stock expiry: {counts['expired']} expired, "
                                f"{counts['expiring_soon']} nearing expiry"
                            )[:160],
                            message=message,
                        ))
                    digests += len(recipients)
                    transitions += len(events)
            processed_companies += 1

    return {
        "companies_processed": processed_companies,
        "batch_transitions": transitions,
        "digest_notifications": digests,
        "run_date": today.isoformat(),
    }
