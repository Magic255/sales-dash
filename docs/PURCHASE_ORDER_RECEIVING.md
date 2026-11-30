# Purchase orders and supplier receipts

This API is available to company Admins and Managers with inventory-management permission. All IDs are company-scoped and validated on the server.

## Create a purchase order

`POST /api/purchase-orders`

A purchase order can only be created for a currently approved supplier whose licence and review dates are current. Products must be active, inventory-tracked, use the requested currency, and fall within the supplier's authorised categories.

```json
{
  "supplier_id": "00000000-0000-4000-8000-000000000001",
  "order_number": "PO-2026-001",
  "currency": "TZS",
  "notes": "Synthetic example",
  "lines": [
    {
      "product_id": "00000000-0000-4000-8000-000000000002",
      "ordered_quantity": "12.000",
      "unit_cost": "1500.00"
    }
  ]
}
```

Order numbers are unique within a company. A product may appear only once per order.

## List purchase orders

`GET /api/purchase-orders`

Each line reports ordered, received and remaining quantities. The order status is `issued`, `partially_received`, `received` or `cancelled`.

## Record a delivery or partial receipt

`POST /api/purchase-orders/{purchase_order_id}/receipts`

A receipt must reference an existing line on that order. Received quantities cannot exceed the remaining ordered quantity. A delivery-note reference is mandatory and unique per supplier/company. The supplier must still be approved at the time of receipt.

```json
{
  "delivery_note_reference": "DN-2026-001",
  "supplier_invoice_reference": "INV-2026-001",
  "lines": [
    {
      "purchase_order_line_id": "00000000-0000-4000-8000-000000000003",
      "quantity": "5.000",
      "batch_code": "LOT-001",
      "serial_reference": "SERIAL-001",
      "certificate_reference": "CERT-001",
      "manufacturer_name": "Example Manufacturer",
      "country_of_origin": "TZ",
      "expiry_date": "2027-12-31"
    }
  ]
}
```

- `serial_reference` is optional, but when supplied the line quantity must be exactly one. Serial references are normalized to uppercase and unique within the company.
- `certificate_reference` is optional. Repeated references are flagged for additional scrutiny; approval then requires an official-registry or direct-issuer confirmation method.
- Supplier category and country-of-origin authorisation are rechecked at receipt time.
- The receipt, stock batch, stock movement and cumulative received quantity are committed in one database transaction. Duplicate/over-receipt failures roll the transaction back.
- Received stock is always `pending_verification` and quarantined. A purchase order receipt is not a compliance approval and does not make stock saleable.

## Recall propagation

The existing stock-batch compliance endpoint accepts a recall scope:
- `batch`: only the selected batch (default).
- `certificate`: every company batch carrying the same certificate reference.
- `supplier`: every company batch from the same supplier.
- `product`: every company batch for the same product.

A propagated recall records an audit event per affected batch and moves each batch to `recalled`, which keeps it unavailable for sale. This implementation does not yet generate a customer-level impact report; that remains a separate traceability task.

## Operational requirements

- Configure a real, reachable ClamAV service and the dedicated supplier-document encryption key before enabling supplier evidence upload outside tests.
- Configure the database with the supplied Alembic migrations. The purchase-order tables have forced tenant RLS and same-company foreign keys.
- Use synthetic records for tests and demonstrations. No production provisioning or deployment is part of this change.


## Supplier invoice matching

A supplier invoice can be recorded against an existing purchase order at
`POST /api/purchase-orders/{purchase_order_id}/supplier-invoices`. Each invoice
line must reference a line on that order. SALES DASH calculates line totals,
subtotal and total on the server; optional client-supplied subtotal/total values
are accepted only when they exactly match the calculated values.

The matching result is one of:

- `matched`: invoiced quantities are already recorded as received and invoice
  unit prices equal the purchase-order unit costs.
- `pending_receipt`: the invoice includes quantities not yet recorded as
  received. The invoice is retained for reconciliation but is not a payment
  approval.
- `disputed`: at least one invoice unit price differs from the agreed
  purchase-order unit cost. The invoice is retained for review.

Cumulative invoice quantities cannot exceed the ordered quantity, including
quantities on earlier invoices. Invoice references are unique per company and
supplier. Invoice records and lines are immutable to the application runtime
and protected by company row-level security. Recording an invoice creates an
audit event.

This is an initial matching control, not a complete accounts-payable or
settlement workflow. It does not initiate payment, approve supplier payment,
record credit notes, or replace review of tax treatment and supporting
documents. Credit-note handling, consignment settlement and exception
resolution remain follow-up work.


## Supplier credit notes

Credit notes are recorded against an existing supplier invoice at
`POST /api/supplier-invoices/{invoice_id}/credit-notes` and listed at the matching
`GET` endpoint. A credit note reason is one of `return`, `shortage`,
`pricing_adjustment` or `other`. Each line references an original invoice line,
records a credited quantity (zero is allowed for a monetary price adjustment),
and records a positive credit amount.

The API enforces cumulative caps across all credit notes for that invoice:
credited quantities cannot exceed each original invoiced quantity, line credits
cannot exceed each original invoice line amount, tax credits cannot exceed the
original invoice tax, and total credits cannot exceed the original invoice total.
Currency is inherited from the invoice and totals are calculated by the server.
Credit note references are unique per company and supplier. Notes are immutable
to the application runtime, protected by company row-level security and audited.

These records support supplier reconciliation; they do not issue refunds,
automatically adjust inventory, settle consignment balances or authorize payment.
A return still requires the appropriate stock-return and compliance workflow.


## Supplier consignment agreements and stock ownership

Create an agreement at
`POST /api/suppliers/{supplier_id}/consignment-agreements` with an
`agreement_reference`, `effective_from` date, and three-letter `currency`.
Optional fields are `effective_until`, `payment_terms` and `notes`.
References are unique per supplier and company. Agreements require an approved
supplier, are company-scoped, and are audited. List agreements with the matching
`GET` endpoint.

To attribute a delivery to supplier-owned inventory, include
`consignment_agreement_id` in the purchase-order receipt request. The agreement
must belong to the purchase-order supplier, be active and be effective on the
receipt date; its currency must match the purchase order. The receipt and
batch-level ownership attribution commit in the same transaction. Receipts
without this field continue to be treated as ordinary retailer-owned stock.

Retrieve the agreement's batch ownership report at
`GET /api/consignment-agreements/{agreement_id}/stock`. It derives received,
sold, write-off and remaining supplier-owned quantities from the stock movement
ledger and returns `settlement_status: not_settled`. Closing an agreement at
`POST /api/consignment-agreements/{agreement_id}/close` prevents future receipts
against it but preserves ownership attribution and historical reporting for
stock already received.

This milestone records ownership and sales quantities only. It does not
automatically settle supplier balances, calculate commissions, make payments,
or change FIFO sales allocation. Consigned stock remains subject to the same
compliance quarantine, expiry and stock availability controls as other stock.


## Consignment settlement statements

Create a period statement with
`POST /api/consignment-agreements/{agreement_id}/settlements`:

```json
{
  "period_start": "2026-11-01",
  "period_end": "2026-11-30"
}
```

Periods are inclusive, must fall within the agreement dates, cannot end in the
future, and cannot overlap another statement for the same agreement. The
statement is a snapshot: it records gross sale movements, void reversals,
net sold quantity, the purchase-order receipt unit cost, and the amount due
in the agreement currency. A sold consigned batch without a traceable receipt
cost blocks statement creation rather than silently valuing it at zero.
Conflicting receipt costs for a batch also block settlement.

Sales are attributed by the sale date. A void reversal is attributed by the
date the stock was actually returned to its original batch. Therefore a void
recorded after an earlier statement produces a negative adjustment in the
later period instead of rewriting the earlier approved statement. The amount
is calculated as net quantity multiplied by the agreed purchase-order unit
cost, rounded to two decimal places. A negative total is valid where reversals
exceed new consigned sales in a period.

Review statements with
`GET /api/consignment-agreements/{agreement_id}/settlements` or retrieve one
with `GET /api/consignment-settlements/{statement_id}`. Approve a draft using
`POST /api/consignment-settlements/{statement_id}/approve`. Creation and
approval are audited. Approved statements are immutable snapshots; settlement
lines are insert-only at the database permission layer.

The agreement stock report reflects settlement progress as `not_started`,
`review_required`, or `approved_not_paid`, and reports the count and approved
statement total. Approval is not payment. This workflow does not create a
payable, post a general-ledger entry, transfer funds, or mark a supplier as
paid. Reconcile and authorize payment through the retailer's separate finance
controls.


## Consignment supplier payments and reconciliation

Record a payment already made at
`POST /api/consignment-agreements/{agreement_id}/payments`. The payment
reference is unique for the supplier within the company. A payment has a date,
method, currency inherited from the agreement, positive amount, optional
evidence reference and notes, and one or more statement allocations.

```json
{
  "payment_reference": "BANK-TRANSFER-2026-001",
  "payment_date": "2026-11-30",
  "payment_method": "bank_transfer",
  "amount": "15000.00",
  "evidence_reference": "bank advice ref / secure document reference",
  "allocations": [
    {"statement_id": "00000000-0000-4000-8000-000000000001", "amount": "10000.00"},
    {"statement_id": "00000000-0000-4000-8000-000000000002", "amount": "5000.00"}
  ]
}
```

Every allocation must target an approved, positive-value statement for the same
agreement and currency. The payment amount must equal the sum of allocations.
The API locks the agreement and statement rows while checking balances, and
rejects over-allocation. Partial payments and one payment allocated across
several statements are supported. Retrieve the agreement's payment history
with `GET /api/consignment-agreements/{agreement_id}/payments`, and retrieve
a statement's reconciliation with
`GET /api/consignment-settlements/{statement_id}/balance`.

Negative approved statements are credit adjustments, not cash-payable
documents. They are reported as credit balances and are not accepted as
payment allocations; applying credits to later positive statements is a
separate reconciliation action. A zero or negative statement therefore has
no cash payment status. Payment records and allocations are immutable to the
application runtime and protected by forced tenant row-level security and
same-company foreign keys.

This endpoint records evidence of a payment that has already occurred. It
does not authorize a payment, connect to a bank or mobile-money provider,
initiate a transfer, or verify external settlement with a financial
institution. Evidence references are metadata only; no attachment is uploaded
or stored by this endpoint.
