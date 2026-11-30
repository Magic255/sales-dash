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
