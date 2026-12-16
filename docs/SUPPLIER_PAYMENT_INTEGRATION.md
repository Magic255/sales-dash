# Supplier payment integration foundation

## Scope of this milestone

This milestone prepares SALES DASH for supplier payouts across the supplier
directory, not only consignment agreements. The provider adapter contract
supports both `bank_transfer` and `mobile_money` channels. The included
`simulation` adapter is an offline development tool: it creates a synthetic
transaction reference and returns `simulated_success`. It does not contact a
financial institution, send funds, mark an invoice or settlement paid, or
change any supplier balance.

## Development mode

Use synthetic supplier and beneficiary data only. A destination reference
passed to the adapter must be masked or otherwise non-sensitive (for example,
a wallet suffix or internal beneficiary ID). Do not send full bank-account
numbers, wallet PINs, OTPs, API keys, or credentials to the simulator or logs.

The provider interface is deliberately narrow: a request carries company and
supplier IDs, channel, provider name, masked destination reference, amount,
currency, and an idempotency key. Results distinguish simulation from live
settlement and include a provider transaction reference. Callers must not
interpret `simulated_success` as proof of payment.

## All-supplier workflow to implement around this adapter

1. Maintain supplier beneficiary profiles per company, with bank or wallet
   channel, provider/bank name, beneficiary display name, masked destination,
   verification state, and active/inactive status.
2. Require independent verification of beneficiary changes. A supplier
   submitter must not approve their own beneficiary.
3. Create a payout instruction against a matched supplier invoice or approved
   consignment settlement. Keep the payable source and currency explicit.
4. Use maker-checker approval: the preparer cannot approve their own payout;
   enforce company-specific approval limits and require MFA for live release.
5. Submit only approved instructions through a provider adapter. Persist
   idempotency keys and provider transaction IDs to prevent duplicate sends.
6. Treat provider webhooks as untrusted until signature, timestamp, replay,
   company and transaction correlation checks pass.
7. Reconcile provider states (pending, succeeded, failed, reversed) separately
   from the approval state. Only a verified provider success may settle the
   payable. Failed/reversed transfers must remain visible and retry safely.
8. Record every beneficiary, approval, submission, webhook and reconciliation
   action in the immutable company audit trail.

## Live-mode gate

Live adapters are intentionally unavailable. Before enabling one, the project
must complete provider due diligence and contracting, confirm the provider's
current Bank of Tanzania authorisation/regulated-partner arrangement, verify
payout coverage and fees, obtain sandbox credentials, design encrypted secret
storage, verify signed webhooks, test idempotency and reversals, and complete
security and operational review. Provider fees and transaction charges are
not required for this offline development milestone.

## Current implementation boundary

The adapter contract and offline simulator are implemented and unit tests are
provided. Supplier beneficiary persistence, payout approval records, transaction
persistence, API endpoints, and UI are subsequent implementation work; this
foundation alone does not initiate or record a real transfer.


## Implemented supplier-wide sandbox API

All routes below are company-scoped and require the existing `manage_suppliers`
permission. They apply to approved suppliers generally, not only consignment
suppliers.

- `POST /api/suppliers/{supplier_id}/beneficiaries`: create a bank-transfer or
  mobile-money beneficiary using a masked destination reference. The new
  beneficiary starts as `pending_verification`. No full account number, wallet
  PIN, OTP, or provider secret is accepted or stored.
- `GET /api/suppliers/{supplier_id}/beneficiaries`: list that supplier's
  beneficiary profiles.
- `POST /api/supplier-beneficiaries/{beneficiary_id}/verify`: independently
  verify a pending beneficiary. The creator cannot verify their own entry.
- `POST /api/suppliers/{supplier_id}/payouts`: prepare a payout instruction
  against a verified beneficiary and explicit invoice/statement allocations.
  The allocation total must equal the payout amount. Pending instructions reserve
  those payable balances to prevent a second payout or manual payment consuming
  the same amount. It does not send money.
- `GET /api/suppliers/{supplier_id}/payouts`: list payout instructions.
- `POST /api/supplier-payouts/{payout_id}/approve-and-simulate`: a different
  company member must approve the instruction. The offline simulator returns a
  synthetic `SIM-...` transaction reference and sets `simulated=true`.
  Because no funds move, this releases the reservation without reducing the
  actual payable balance.
- `POST /api/supplier-payouts/{payout_id}/cancel`: cancel a pending instruction
  and release its reserved payable balance.

A simulated payout is never a settled supplier invoice or consignment
statement, and does not change a payable balance. It is deliberately not
available as a live-transfer endpoint. The read-only `GET /api/suppliers/{supplier_id}/obligations` endpoint
summarizes matched supplier invoices net of recorded credit notes and completed
supplier payment allocations, plus approved consignment statements net of
legacy and unified payment allocations. Simulated payout instructions do not
reduce either balance. Linking a live payout provider transaction directly to
these payable allocations remains a later integration requirement.


## Recording completed supplier payments

The application now supports a separate, manual record of payments that have
already been made. This is an accounting record; it does not initiate a transfer
and it must not be used to record a simulated payout as a completed payment.

- `POST /api/suppliers/{supplier_id}/payments`: records a completed payment
  with payment reference, date, method, currency, amount, and explicit
  allocations. Each allocation targets exactly one matched supplier invoice or
  approved positive consignment settlement statement.
- `GET /api/suppliers/{supplier_id}/payments`: lists recorded payments and
  their allocations.
- `GET /api/supplier-invoices/{invoice_id}/balance`: returns invoice total,
  credit notes, allocated payments, outstanding balance, and payment status.
- `GET /api/suppliers/{supplier_id}/obligations`: now reports invoice and
  consignment outstanding balances after recorded payments.

The sum of allocations must equal the payment amount. Partial payments are
supported by recording a smaller payment against the remaining balance.
Overpayments, unmatched invoices, draft statements, cross-supplier sources,
and currency mismatches are rejected. Negative approved consignment statements
are credit adjustments carried forward against later positive statements in
the same agreement and currency. Any unused credit is reported separately;
negative statements are never recorded as cash payments. Payment records are
immutable; corrections should be handled through a separately reviewed
reversal/refund workflow rather than editing history. If a later invoice credit
note or consignment credit adjustment reduces a payable below amounts already
allocated, the balance view flags the source as overpaid for separate review.

The existing consignment payment endpoint remains supported. Both its payment
allocations and the new unified supplier payment allocations are included in
consignment statement balances and overpayment checks. Avoid entering the same
bank transaction through both endpoints.

Payout simulations remain entirely separate from this ledger. A
`simulated_success` payout is not proof of transfer and is never counted as a
supplier payment or used to reduce an invoice or statement balance.


Pending payout reservations are reported separately from actual outstanding
balances as `reserved_for_payout` and `available_to_pay`. Manual payment
recording and payout preparation both check the available balance after actual
payments and active reservations. Cancellation and successful offline
simulation release the reservation. The payment ledger still changes only when
a completed payment is manually recorded; a simulator result is never treated
as a payment.


## Purchasing workspace screens

The Purchasing workspace now exposes the supplier-wide beneficiary and payout
workflow alongside the completed-payment ledger. Staff can add a masked bank
or mobile-money destination, request independent verification, prepare payout
instructions against available invoice or consignment balances, and review or
cancel pending instructions. A different company member can approve an
instruction in the offline simulator. The interface and API reject unmasked
destination numbers; use only a display reference such as "Account ending
1234". No full account number, wallet PIN, OTP, or provider credential is
collected. Payout instructions are internal reservations only and are not
sent to a bank or mobile-money network. The simulator remains non-financial
and does not settle supplier balances.
