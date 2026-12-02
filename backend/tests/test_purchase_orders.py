# ruff: noqa: I001
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from argon2 import PasswordHasher

from app import create_app
from app.extensions import db
from app.models import (
    Company,
    CompanyMembership,
    Customer,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
    StockBatch,
    StockMovement,
    Sale,
    Supplier,
    SupplierInvoice,
    SupplierCreditNote,
    User,
)


def _app():
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "purchase-order-test-secret",
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
        }
    )
    with app.app_context():
        db.create_all()
        password = PasswordHasher().hash("synthetic-purchase-order-password")
        admin = User(email="po-admin@example.test", password_hash=password, email_verified=True)
        manager = User(email="po-manager@example.test", password_hash=password, email_verified=True)
        company = Company(name="Synthetic Retailer", slug="synthetic-retailer-po")
        db.session.add_all([admin, manager, company])
        db.session.flush()
        db.session.add_all(
            [
                CompanyMembership(
                    user_id=admin.id, company_id=company.id, role="admin", status="active"
                ),
                CompanyMembership(
                    user_id=manager.id, company_id=company.id, role="manager", status="active"
                ),
            ]
        )
        supplier = Supplier(
            company_id=company.id,
            legal_name="Synthetic Approved Supplier",
            country="TZ",
            authorised_categories=["general"],
            authorised_brands=["Synthetic Brand"],
            authorised_territories=["tz"],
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
            created_by_user_id=admin.id,
        )
        db.session.add_all([supplier, product])
        db.session.commit()
        ids = (str(company.id), str(supplier.id), str(product.id))
    return app, ids


def _login(client, company_id):
    response = client.post(
        "/api/auth/login",
        json={
            "email": "po-admin@example.test",
            "password": "synthetic-purchase-order-password",
        },
    )
    assert response.status_code == 200
    response = client.post("/api/auth/company", json={"company_id": company_id})
    assert response.status_code == 200


def _order(client, supplier_id, product_id, quantity="5.000"):
    return client.post(
        "/api/purchase-orders",
        json={
            "supplier_id": supplier_id,
            "order_number": "PO-SYNTH-001",
            "currency": "TZS",
            "lines": [
                {
                    "product_id": product_id,
                    "ordered_quantity": quantity,
                    "unit_cost": "10.00",
                }
            ],
        },
    )


def _receipt(
    client,
    order_id,
    line_id,
    delivery,
    quantity,
    batch,
    serial_reference=None,
    certificate_reference=None,
):
    line = {
        "purchase_order_line_id": line_id,
        "quantity": quantity,
        "batch_code": batch,
        "manufacturer_name": "Synthetic Manufacturer",
        "country_of_origin": "TZ",
    }
    if serial_reference:
        line["serial_reference"] = serial_reference
    if certificate_reference:
        line["certificate_reference"] = certificate_reference
    return client.post(
        f"/api/purchase-orders/{order_id}/receipts",
        json={
            "delivery_note_reference": delivery,
            "supplier_invoice_reference": "INV-SYNTH-001",
            "lines": [line],
        },
    )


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
            client,
            order["id"],
            line["id"],
            "DN-SYNTH-001",
            "2.000",
            "BATCH-PO-001",
            certificate_reference="CERT-DUP-SYNTH-001",
        )
        assert first.status_code == 201
        assert first.json["item"]["status"] == "partially_received"
        assert first.json["item"]["inventory_status"] == "quarantined_pending_compliance"

        second = _receipt(
            client,
            order["id"],
            line["id"],
            "DN-SYNTH-002",
            "3.000",
            "BATCH-PO-002",
            certificate_reference="CERT-DUP-SYNTH-001",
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
                "pending_verification",
                "pending_verification",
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
            client,
            order["id"],
            order["lines"][0]["id"],
            "DN-OVER-SYNTH",
            "2.001",
            "BATCH-OVER-SYNTH",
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
            client,
            order["id"],
            line_id,
            "DN-SERIAL-001",
            "1.000",
            "BATCH-SERIAL-001",
            serial_reference="SERIAL-SYNTH-001",
        )
        assert first.status_code == 201
        duplicate = _receipt(
            client,
            order["id"],
            line_id,
            "DN-SERIAL-002",
            "1.000",
            "BATCH-SERIAL-002",
            serial_reference="serial-synth-001",
        )
        assert duplicate.status_code == 409
        with app.app_context():
            assert (
                db.session.query(StockBatch)
                .filter(StockBatch.serial_reference == "SERIAL-SYNTH-001")
                .count()
                == 1
            )
            assert db.session.query(PurchaseOrderReceipt).count() == 1
            assert db.session.query(PurchaseOrderLine).one().received_quantity == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def _supplier_invoice(client, order_id, line_id, reference, quantity, unit_price="10.00"):
    return client.post(
        f"/api/purchase-orders/{order_id}/supplier-invoices",
        json={
            "invoice_reference": reference,
            "invoice_date": date.today().isoformat(),
            "currency": "TZS",
            "tax_amount": "0.00",
            "lines": [
                {
                    "purchase_order_line_id": line_id,
                    "quantity": quantity,
                    "unit_price": unit_price,
                }
            ],
        },
    )


def test_supplier_invoice_three_way_match_waits_for_receipt_and_matches_price():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="5.000")
        order = created.json["item"]
        line_id = order["lines"][0]["id"]
        received = _receipt(
            client,
            order["id"],
            line_id,
            "DN-INVOICE-001",
            "2.000",
            "BATCH-INVOICE-001",
        )
        assert received.status_code == 201

        matched = _supplier_invoice(client, order["id"], line_id, "INV-MATCHED-001", "2.000")
        assert matched.status_code == 201
        assert matched.json["item"]["match_status"] == "matched"
        assert matched.json["item"]["subtotal"] == "20.00"
        assert matched.json["item"]["total_amount"] == "20.00"

        pending = _supplier_invoice(client, order["id"], line_id, "INV-PENDING-001", "3.000")
        assert pending.status_code == 201
        assert pending.json["item"]["match_status"] == "pending_receipt"

        second_receipt = _receipt(
            client,
            order["id"],
            line_id,
            "DN-INVOICE-003",
            "3.000",
            "BATCH-INVOICE-003",
        )
        assert second_receipt.status_code == 201
        listed = client.get(f"/api/purchase-orders/{order['id']}/supplier-invoices")
        assert listed.status_code == 200
        assert len(listed.json["items"]) == 2
        pending_after_receipt = next(
            item for item in listed.json["items"] if item["invoice_reference"] == "INV-PENDING-001"
        )
        assert pending_after_receipt["match_status"] == "matched"
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_invoice_price_variance_is_disputed_and_cumulative_overbilling_rejected():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="2.000")
        order = created.json["item"]
        line_id = order["lines"][0]["id"]
        received = _receipt(
            client,
            order["id"],
            line_id,
            "DN-INVOICE-002",
            "2.000",
            "BATCH-INVOICE-002",
        )
        assert received.status_code == 201

        disputed = _supplier_invoice(
            client, order["id"], line_id, "INV-DISPUTED-001", "1.000", "11.00"
        )
        assert disputed.status_code == 201
        assert disputed.json["item"]["match_status"] == "disputed"

        overbilled = _supplier_invoice(client, order["id"], line_id, "INV-OVERBILLED-001", "2.000")
        assert overbilled.status_code == 400
        assert "Cumulative invoiced quantity exceeds" in overbilled.json["error"]
        with app.app_context():
            assert db.session.query(SupplierInvoice).count() == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_invoice_rejects_client_calculated_totals_and_duplicate_reference():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="2.000")
        order = created.json["item"]
        line_id = order["lines"][0]["id"]
        body = {
            "invoice_reference": "INV-TOTAL-001",
            "invoice_date": date.today().isoformat(),
            "currency": "TZS",
            "tax_amount": "0.00",
            "total_amount": "999.00",
            "lines": [
                {
                    "purchase_order_line_id": line_id,
                    "quantity": "1.000",
                    "unit_price": "10.00",
                }
            ],
        }
        invalid_total = client.post(
            f"/api/purchase-orders/{order['id']}/supplier-invoices", json=body
        )
        assert invalid_total.status_code == 400
        assert "server-calculated" in invalid_total.json["error"]

        body["total_amount"] = "10.00"
        created_invoice = client.post(
            f"/api/purchase-orders/{order['id']}/supplier-invoices", json=body
        )
        assert created_invoice.status_code == 201
        duplicate = client.post(f"/api/purchase-orders/{order['id']}/supplier-invoices", json=body)
        assert duplicate.status_code == 409
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def _supplier_credit_note(
    client,
    invoice_id,
    reference,
    reason,
    invoice_line_id,
    quantity,
    credit_amount,
    tax_amount="0.00",
):
    return client.post(
        f"/api/supplier-invoices/{invoice_id}/credit-notes",
        json={
            "credit_reference": reference,
            "credit_date": date.today().isoformat(),
            "reason": reason,
            "tax_amount": tax_amount,
            "lines": [
                {
                    "invoice_line_id": invoice_line_id,
                    "quantity": quantity,
                    "credit_amount": credit_amount,
                }
            ],
        },
    )


def test_supplier_credit_notes_record_returns_and_price_adjustments_with_caps():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="3.000")
        order = created.json["item"]
        line_id = order["lines"][0]["id"]
        invoice_body = {
            "invoice_reference": "INV-CREDIT-001",
            "invoice_date": date.today().isoformat(),
            "currency": "TZS",
            "tax_amount": "6.00",
            "lines": [
                {
                    "purchase_order_line_id": line_id,
                    "quantity": "3.000",
                    "unit_price": "10.00",
                }
            ],
        }
        invoice_response = client.post(
            f"/api/purchase-orders/{order['id']}/supplier-invoices",
            json=invoice_body,
        )
        assert invoice_response.status_code == 201
        invoice = invoice_response.json["item"]
        invoice_line_id = invoice["lines"][0]["id"]

        returned = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-RETURN-001",
            "return",
            invoice_line_id,
            "1.000",
            "10.00",
            "2.00",
        )
        assert returned.status_code == 201
        assert returned.json["item"]["subtotal"] == "10.00"
        assert returned.json["item"]["total_amount"] == "12.00"

        price_adjustment = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-PRICE-001",
            "pricing_adjustment",
            invoice_line_id,
            "0",
            "2.00",
            "3.00",
        )
        assert price_adjustment.status_code == 201
        assert price_adjustment.json["item"]["total_amount"] == "5.00"

        listed = client.get(f"/api/supplier-invoices/{invoice['id']}/credit-notes")
        assert listed.status_code == 200
        assert len(listed.json["items"]) == 2

        over_quantity = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-OVER-QTY",
            "return",
            invoice_line_id,
            "3.000",
            "10.00",
        )
        assert over_quantity.status_code == 400
        assert "credited quantity exceeds" in over_quantity.json["error"]

        over_amount = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-OVER-AMOUNT",
            "pricing_adjustment",
            invoice_line_id,
            "0",
            "20.00",
        )
        assert over_amount.status_code == 400
        assert "line credits exceed" in over_amount.json["error"]

        over_tax = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-OVER-TAX",
            "other",
            invoice_line_id,
            "0",
            "1.00",
            "2.00",
        )
        assert over_tax.status_code == 400
        assert "tax credits exceed" in over_tax.json["error"]
        with app.app_context():
            assert db.session.query(SupplierCreditNote).count() == 2
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_credit_note_reference_is_unique_per_supplier():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        created = _order(client, supplier_id, product_id, quantity="2.000")
        order = created.json["item"]
        invoice_response = client.post(
            f"/api/purchase-orders/{order['id']}/supplier-invoices",
            json={
                "invoice_reference": "INV-CREDIT-DUP-001",
                "invoice_date": date.today().isoformat(),
                "currency": "TZS",
                "lines": [
                    {
                        "purchase_order_line_id": order["lines"][0]["id"],
                        "quantity": "2.000",
                        "unit_price": "10.00",
                    }
                ],
            },
        )
        assert invoice_response.status_code == 201
        invoice = invoice_response.json["item"]
        line_id = invoice["lines"][0]["id"]
        first = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-DUP-001",
            "return",
            line_id,
            "1.000",
            "10.00",
        )
        assert first.status_code == 201
        duplicate = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-DUP-001",
            "return",
            line_id,
            "1.000",
            "10.00",
        )
        assert duplicate.status_code == 409
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_consignment_agreement_tracks_supplier_owned_receipts_and_blocks_closed_agreement():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        agreement_response = client.post(
            f"/api/suppliers/{supplier_id}/consignment-agreements",
            json={
                "agreement_reference": "CONSIGN-SYNTH-001",
                "effective_from": date.today().isoformat(),
                "currency": "TZS",
                "payment_terms": "Settle sold units monthly",
            },
        )
        assert agreement_response.status_code == 201
        agreement = agreement_response.json["item"]
        order_response = _order(client, supplier_id, product_id, quantity="4.000")
        assert order_response.status_code == 201
        order = order_response.json["item"]
        receipt = client.post(
            f"/api/purchase-orders/{order['id']}/receipts",
            json={
                "delivery_note_reference": "DN-CONSIGN-001",
                "consignment_agreement_id": agreement["id"],
                "lines": [
                    {
                        "purchase_order_line_id": order["lines"][0]["id"],
                        "quantity": "4.000",
                        "batch_code": "BATCH-CONSIGN-001",
                        "manufacturer_name": "Synthetic Manufacturer",
                        "country_of_origin": "TZ",
                    }
                ],
            },
        )
        assert receipt.status_code == 201
        stock = client.get(f"/api/consignment-agreements/{agreement['id']}/stock")
        assert stock.status_code == 200
        assert stock.json["ownership"] == "supplier"
        assert stock.json["totals"]["supplier_owned_on_hand"] == "4.000"
        assert stock.json["batches"][0]["batch_code"] == "BATCH-CONSIGN-001"

        closed = client.post(f"/api/consignment-agreements/{agreement['id']}/close")
        assert closed.status_code == 200
        next_order = client.post(
            "/api/purchase-orders",
            json={
                "supplier_id": supplier_id,
                "order_number": "PO-CONSIGN-CLOSED-001",
                "currency": "TZS",
                "lines": [
                    {
                        "product_id": product_id,
                        "ordered_quantity": "1.000",
                        "unit_cost": "10.00",
                    }
                ],
            },
        )
        assert next_order.status_code == 201
        rejected_receipt = client.post(
            f"/api/purchase-orders/{next_order.json['item']['id']}/receipts",
            json={
                "delivery_note_reference": "DN-CONSIGN-CLOSED-001",
                "consignment_agreement_id": agreement["id"],
                "lines": [
                    {
                        "purchase_order_line_id": next_order.json["item"]["lines"][0]["id"],
                        "quantity": "1.000",
                        "batch_code": "BATCH-CONSIGN-CLOSED-001",
                        "manufacturer_name": "Synthetic Manufacturer",
                        "country_of_origin": "TZ",
                    }
                ],
            },
        )
        assert rejected_receipt.status_code == 400
        assert "active consignment agreements" in rejected_receipt.json["error"]
        with app.app_context():
            batch = db.session.query(StockBatch).filter_by(batch_code="BATCH-CONSIGN-001").one()
            assert batch.consignment_agreement_id is not None
            assert (
                db.session.query(StockBatch)
                .filter_by(batch_code="BATCH-CONSIGN-CLOSED-001")
                .count()
                == 0
            )
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_consignment_settlement_snapshots_completed_sales_and_approves_without_payment():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        agreement_response = client.post(
            f"/api/suppliers/{supplier_id}/consignment-agreements",
            json={
                "agreement_reference": "CONSIGN-SETTLE-001",
                "effective_from": (date.today() - timedelta(days=1)).isoformat(),
                "currency": "TZS",
            },
        )
        assert agreement_response.status_code == 201
        agreement = agreement_response.json["item"]
        order_response = _order(client, supplier_id, product_id, quantity="4.000")
        assert order_response.status_code == 201
        order = order_response.json["item"]
        receipt = client.post(
            f"/api/purchase-orders/{order['id']}/receipts",
            json={
                "delivery_note_reference": "DN-SETTLE-001",
                "consignment_agreement_id": agreement["id"],
                "lines": [
                    {
                        "purchase_order_line_id": order["lines"][0]["id"],
                        "quantity": "4.000",
                        "batch_code": "BATCH-SETTLE-001",
                        "manufacturer_name": "Synthetic Manufacturer",
                        "country_of_origin": "TZ",
                    }
                ],
            },
        )
        assert receipt.status_code == 201

        with app.app_context():
            company = db.session.query(Company).filter_by(id=UUID(company_id)).one()
            actor = db.session.query(User).filter_by(email="po-admin@example.test").one()
            product = db.session.query(Product).filter_by(id=UUID(product_id)).one()
            batch = db.session.query(StockBatch).filter_by(batch_code="BATCH-SETTLE-001").one()
            customer = Customer(
                company_id=company.id,
                name="Synthetic settlement customer",
                created_by_user_id=actor.id,
            )
            db.session.add(customer)
            db.session.flush()
            completed_sale = Sale(
                company_id=company.id,
                sale_number="SALE-CONSIGN-COMPLETE",
                customer_id=customer.id,
                salesperson_user_id=actor.id,
                created_by_user_id=actor.id,
                status="completed",
                sale_date=date.today() - timedelta(days=1),
                currency="TZS",
                subtotal="40.00",
                total_amount="40.00",
            )
            void_sale = Sale(
                company_id=company.id,
                sale_number="SALE-CONSIGN-VOID",
                customer_id=customer.id,
                salesperson_user_id=actor.id,
                created_by_user_id=actor.id,
                status="void",
                sale_date=date.today(),
                currency="TZS",
                subtotal="20.00",
                total_amount="20.00",
            )
            db.session.add_all([completed_sale, void_sale])
            db.session.flush()
            db.session.add_all(
                [
                    StockMovement(
                        company_id=company.id,
                        product_id=product.id,
                        batch_id=batch.id,
                        actor_user_id=actor.id,
                        movement_type="sold",
                        quantity="2.000",
                        reason="Synthetic completed consignment sale",
                        reference=completed_sale.sale_number,
                    ),
                    StockMovement(
                        company_id=company.id,
                        product_id=product.id,
                        batch_id=batch.id,
                        actor_user_id=actor.id,
                        movement_type="sold",
                        quantity="1.000",
                        reason="Synthetic sale subsequently voided",
                        reference=void_sale.sale_number,
                    ),
                    StockMovement(
                        company_id=company.id,
                        product_id=product.id,
                        batch_id=batch.id,
                        actor_user_id=actor.id,
                        movement_type="returned",
                        quantity="1.000",
                        reason="Synthetic void reversal",
                        reference=void_sale.sale_number,
                    ),
                ]
            )
            db.session.commit()

        prior_period = (date.today() - timedelta(days=1)).isoformat()
        created = client.post(
            f"/api/consignment-agreements/{agreement['id']}/settlements",
            json={"period_start": prior_period, "period_end": prior_period},
        )
        assert created.status_code == 201
        prior_statement = created.json["item"]
        assert prior_statement["status"] == "draft"
        assert prior_statement["currency"] == "TZS"
        assert prior_statement["total_amount"] == "20.00"
        assert prior_statement["lines"][0]["sold_quantity"] == "2.000"
        assert prior_statement["lines"][0]["net_sold_quantity"] == "2.000"
        assert prior_statement["lines"][0]["voided_quantity"] == "0.000"

        # A later void must become a negative adjustment in the later period,
        # without rewriting the already-created prior-period snapshot.
        with app.app_context():
            actor = db.session.query(User).filter_by(email="po-admin@example.test").one()
            product = db.session.query(Product).filter_by(id=UUID(product_id)).one()
            batch = db.session.query(StockBatch).filter_by(batch_code="BATCH-SETTLE-001").one()
            sale = db.session.query(Sale).filter_by(sale_number="SALE-CONSIGN-COMPLETE").one()
            sale.status = "void"
            db.session.add(
                StockMovement(
                    company_id=UUID(company_id),
                    product_id=product.id,
                    batch_id=batch.id,
                    actor_user_id=actor.id,
                    movement_type="returned",
                    quantity="2.000",
                    reason="Synthetic late void reversal",
                    reference=sale.sale_number,
                )
            )
            db.session.commit()

        period = date.today().isoformat()
        adjustment = client.post(
            f"/api/consignment-agreements/{agreement['id']}/settlements",
            json={"period_start": period, "period_end": period},
        )
        assert adjustment.status_code == 201
        statement = adjustment.json["item"]
        assert statement["status"] == "draft"
        assert statement["total_amount"] == "-20.00"
        assert statement["lines"][0]["sold_quantity"] == "1.000"
        assert statement["lines"][0]["voided_quantity"] == "3.000"
        assert statement["lines"][0]["net_sold_quantity"] == "-2.000"
        assert statement["lines"][0]["line_total"] == "-20.00"

        duplicate_period = client.post(
            f"/api/consignment-agreements/{agreement['id']}/settlements",
            json={"period_start": period, "period_end": period},
        )
        assert duplicate_period.status_code == 400
        assert "overlaps an existing statement" in duplicate_period.json["error"]

        approved = client.post(f"/api/consignment-settlements/{statement['id']}/approve")
        assert approved.status_code == 200
        assert approved.json["item"]["status"] == "approved"
        assert approved.json["item"]["total_amount"] == "-20.00"
        assert approved.json["item"]["approved_by_user_id"] is not None

        stock_report = client.get(f"/api/consignment-agreements/{agreement['id']}/stock")
        assert stock_report.status_code == 200
        assert stock_report.json["settlement_status"] == "review_required"
        assert stock_report.json["settlement_statement_count"] == 2
        assert stock_report.json["approved_statement_total"] == "-20.00"
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_invoice_payment_allocations_reduce_balance_and_block_overpayment():
    from app.models import SupplierPayment, SupplierPaymentAllocation

    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        order_response = _order(client, supplier_id, product_id, quantity="2.000")
        order = order_response.json["item"]
        line_id = order["lines"][0]["id"]
        receipt = _receipt(
            client,
            order["id"],
            line_id,
            "DN-PAY-INV-001",
            "2.000",
            "BATCH-PAY-INV-001",
        )
        assert receipt.status_code == 201
        invoice_response = _supplier_invoice(client, order["id"], line_id, "INV-PAY-001", "2.000")
        assert invoice_response.status_code == 201
        invoice_id = invoice_response.json["item"]["id"]

        first = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "PAY-INV-001",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "12.00",
                "allocations": [{"invoice_id": invoice_id, "amount": "12.00"}],
            },
        )
        assert first.status_code == 201, first.json
        balance = client.get(f"/api/supplier-invoices/{invoice_id}/balance")
        assert balance.status_code == 200
        assert balance.json["allocated_payments"] == "12.00"
        assert balance.json["outstanding_amount"] == "8.00"
        assert balance.json["payment_status"] == "partially_paid"

        over = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "PAY-INV-002",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "8.01",
                "allocations": [{"invoice_id": invoice_id, "amount": "8.01"}],
            },
        )
        assert over.status_code == 400
        assert "outstanding balance" in over.json["error"]
        with app.app_context():
            assert db.session.query(SupplierPayment).count() == 1
            assert db.session.query(SupplierPaymentAllocation).count() == 1
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_supplier_invoice_payment_balance_is_net_of_credit_notes():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        order = _order(client, supplier_id, product_id, quantity="2.000").json["item"]
        line_id = order["lines"][0]["id"]
        _receipt(
            client,
            order["id"],
            line_id,
            "DN-PAY-CREDIT-001",
            "2.000",
            "BATCH-PAY-CREDIT-001",
        )
        invoice = _supplier_invoice(
            client, order["id"], line_id, "INV-PAY-CREDIT-001", "2.000"
        ).json["item"]
        credit = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-PAY-CREDIT-001",
            "pricing_adjustment",
            invoice["lines"][0]["id"],
            "0",
            "5.00",
        )
        assert credit.status_code == 201
        payment = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "PAY-CREDIT-NET-001",
                "payment_date": date.today().isoformat(),
                "payment_method": "mobile_money",
                "currency": "TZS",
                "amount": "15.00",
                "allocations": [{"invoice_id": invoice["id"], "amount": "15.00"}],
            },
        )
        assert payment.status_code == 201, payment.json
        balance = client.get(f"/api/supplier-invoices/{invoice['id']}/balance")
        assert balance.status_code == 200
        assert balance.json["credit_notes_total"] == "5.00"
        assert balance.json["outstanding_amount"] == "0.00"
        assert balance.json["payment_status"] == "paid"
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_credit_note_after_payment_flags_supplier_invoice_overpaid():
    app, (company_id, supplier_id, product_id) = _app()
    try:
        client = app.test_client()
        _login(client, company_id)
        order = _order(client, supplier_id, product_id, quantity="2.000").json["item"]
        line_id = order["lines"][0]["id"]
        _receipt(
            client,
            order["id"],
            line_id,
            "DN-PAY-AFTER-CREDIT",
            "2.000",
            "BATCH-PAY-AFTER-CREDIT",
        )
        invoice = _supplier_invoice(
            client, order["id"], line_id, "INV-PAY-AFTER-CREDIT", "2.000"
        ).json["item"]
        payment = client.post(
            f"/api/suppliers/{supplier_id}/payments",
            json={
                "payment_reference": "PAY-BEFORE-CREDIT",
                "payment_date": date.today().isoformat(),
                "payment_method": "bank_transfer",
                "currency": "TZS",
                "amount": "20.00",
                "allocations": [{"invoice_id": invoice["id"], "amount": "20.00"}],
            },
        )
        assert payment.status_code == 201, payment.json
        credit = _supplier_credit_note(
            client,
            invoice["id"],
            "CN-AFTER-PAYMENT",
            "pricing_adjustment",
            invoice["lines"][0]["id"],
            "0",
            "5.00",
        )
        assert credit.status_code == 201
        balance = client.get(f"/api/supplier-invoices/{invoice['id']}/balance")
        assert balance.status_code == 200
        assert balance.json["payment_status"] == "overpaid"
        assert balance.json["overpayment_amount"] == "5.00"
        assert balance.json["outstanding_amount"] == "0.00"
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()
