# ruff: noqa: I001
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from argon2 import PasswordHasher

from app import create_app, purchase_orders as purchase_order_routes
from app.extensions import db
from app.models import (
    Company, CompanyMembership, Product, PurchaseOrder, PurchaseOrderLine,
    PurchaseOrderReceipt, PurchaseOrderReceiptLine, StockBatch, StockMovement,
    Supplier, User,
)


def _app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "purchase-order-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    with app.app_context():
        db.create_all()
        password = PasswordHasher().hash("synthetic-purchase-order-password")
        admin = User(email="po-admin@example.test", password_hash=password, email_verified=True)
        manager = User(email="po-manager@example.test", password_hash=password, email_verified=True)
        company = Company(name="Synthetic Retailer", slug="synthetic-retailer-po")
        db.session.add_all([admin, manager, company])
        db.session.flush()
        db.session.add_all([
            CompanyMembership(
                user_id=admin.id, company_id=company.id, role="admin", status="active"
            ),
            CompanyMembership(
                user_id=manager.id, company_id=company.id, role="manager", status="active"
            ),
        ])
        supplier = Supplier(
            company_id=company.id,
            legal_name="Synthetic Approved Supplier",
            country="TZ",
            authorised_categories=["general"],
            authorised_brands=["Synthetic Brand"],
            authorised_territories=["TZ"],
            licence_number="SYNTH-LIC-001",
            licence_issuer="Synthetic Authority",
            licence_valid_until=date.today() + timedelta(days=120),
            submitted_by_user_id=admin.id,
            reviewed_by_user_id=manager.id,
            reviewed_at=datetime.now(timezone.utc),
            status="approved",
        )
        product = Product(
            company_id=company.id,
            sku="SYNTH-PO-001",
            name="Synthetic test stock",
            unit_price="20.00",
            cost_price="10.00",
            minimum_selling_price="10.00",
            currency="TZS",
            track_inventory=True,
            category_key="general",
            market_country="TZ",
            created_by_user_id=admin.id,
        )
        db.session.add_all([supplier, product])
        db.session.commit()
        ids = (str(company.id), str(supplier.id), str(product.id))
    return app, ids


def _login(client, company_id):
    response = client.post("/api/auth/login", json={
        "email": "po-admin@example.test",
        "password": "synthetic-purchase-order-password",
    })
    assert response.status_code == 200
    response = client.post("/api/auth/company", json={"company_id": company_id})
    assert response.status_code == 200


def _order(client, supplier_id, product_id, quantity="5.000"):
    return client.post("/api/purchase-orders", json={
        "supplier_id": supplier_id,
        "order_number": "PO-SYNTH-001",
        "currency": "TZS",
        "lines": [{
            "product_id": product_id,
            "ordered_quantity": quantity,
            "unit_cost": "10.00",
        }],
    })


def _receipt(client, order_id, line_id, delivery, quantity, batch,
             serial_reference=None, certificate_reference=None, origin="TZ"):
    line = {
        "purchase_order_line_id": line_id,
        "quantity": quantity,
        "batch_code": batch,
        "manufacturer_name": "Synthetic Manufacturer",
        "country_of_origin": origin,
    }
    if serial_reference:
        line["serial_reference"] = serial_reference
    if certificate_reference:
        line["certificate_reference"] = certificate_reference
    return client.post(f"/api/purchase-orders/{order_id}/receipts", json={
        "delivery_note_reference": delivery,
        "supplier_invoice_reference": "INV-SYNTH-001",
        "lines": [line],
    })


def test_purchase_order_supports_partial_receipts_and_quarantines_batches():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id)
        assert created.status_code == 201
        order = created.json["item"]
        line = order["lines"][0]
        assert order["status"] == "issued"

        first = _receipt(
            client, order["id"], line["id"], "DN-SYNTH-001", "2.000",
            "BATCH-PO-001", certificate_reference="CERT-DUP-SYNTH-001", origin="CN",
        )
        assert first.status_code == 201
        assert first.json["item"]["status"] == "partially_received"
        assert first.json["item"]["inventory_status"] == "quarantined_pending_compliance"

        second = _receipt(
            client, order["id"], line["id"], "DN-SYNTH-002", "3.000",
            "BATCH-PO-002", certificate_reference="CERT-DUP-SYNTH-001",
        )
        assert second.status_code == 201
        assert second.json["item"]["status"] == "received"
        assert second.json["item"]["lines"][0]["duplicate_certificate_reference"] is True
        assert second.json["purchase_order"]["lines"][0]["received_quantity"] == "5.000"

        with app.app_context():
            assert db.session.query(PurchaseOrder).one().status == "received"
            assert db.session.query(PurchaseOrderLine).one().received_quantity == 5
            assert db.session.query(PurchaseOrderReceipt).count() == 2
            assert db.session.query(PurchaseOrderReceiptLine).count() == 2
            assert db.session.query(StockMovement).filter_by(movement_type="received").count() == 2
            batches = db.session.query(StockBatch).order_by(StockBatch.batch_code).all()
            assert [batch.compliance_status for batch in batches] == [
                "pending_verification", "pending_verification",
            ]
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_purchase_order_receipt_cannot_exceed_ordered_quantity():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="2.000")
        order = created.json["item"]
        response = _receipt(
            client, order["id"], order["lines"][0]["id"],
            "DN-OVER-SYNTH", "2.001", "BATCH-OVER-SYNTH",
        )
        assert response.status_code == 400
        assert "exceeds the remaining" in response.json["error"]
        with app.app_context():
            assert db.session.query(PurchaseOrderReceipt).count() == 0
            assert db.session.query(StockBatch).count() == 0
            assert db.session.query(StockMovement).count() == 0
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_purchase_order_rejects_supplier_without_approved_status():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        with app.app_context():
            supplier = db.session.get(Supplier, UUID(supplier_id))
            supplier.status = "suspended"
            db.session.commit()
        client = app.test_client()
        _login(client, company_id)
        response = _order(client, supplier_id, product_id)
        assert response.status_code == 400
        assert "currently approved supplier" in response.json["error"]
        with app.app_context():
            assert db.session.query(PurchaseOrder).count() == 0
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()

def test_duplicate_serial_number_is_rejected_across_partial_receipts():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="2.000")
        order = created.json["item"]
        line_id = order["lines"][0]["id"]
        first = _receipt(
            client, order["id"], line_id, "DN-SERIAL-001", "1.000",
            "BATCH-SERIAL-001", serial_reference="SERIAL-SYNTH-001",
        )
        assert first.status_code == 201
        duplicate = _receipt(
            client, order["id"], line_id, "DN-SERIAL-002", "1.000",
            "BATCH-SERIAL-002", serial_reference="serial-synth-001",
        )
        assert duplicate.status_code == 409
        with app.app_context():
            assert db.session.query(StockBatch).filter(
                StockBatch.serial_reference == "SERIAL-SYNTH-001"
            ).count() == 1
            assert db.session.query(PurchaseOrderReceipt).count() == 1
            assert db.session.query(PurchaseOrderLine).one().received_quantity == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()



def test_purchase_order_rejects_supplier_outside_product_destination_market():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        with app.app_context():
            product = db.session.get(Product, UUID(product_id))
            product.market_country = "KE"
            db.session.commit()
        client = app.test_client()
        _login(client, company_id)
        response = _order(client, supplier_id, product_id)
        assert response.status_code == 400
        assert "destination market" in response.json["error"]
        with app.app_context():
            assert db.session.query(PurchaseOrder).count() == 0
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_purchase_order_supplier_gate_uses_east_africa_calendar(monkeypatch):
    class FrozenDateTime:
        @staticmethod
        def now(tz):
            return datetime(2026, 12, 16, 21, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(purchase_order_routes, "datetime", FrozenDateTime)
    supplier = type("SupplierRecord", (), {
        "status": "approved",
        "licence_valid_until": date(2026, 12, 16),
        "next_review_date": None,
    })()
    assert purchase_order_routes._business_today() == date(2026, 12, 17)
    assert purchase_order_routes._approved_supplier(supplier) is False
