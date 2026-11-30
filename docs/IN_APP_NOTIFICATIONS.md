# In-app notifications

SALES DASH stores company-scoped notifications for discount approval requests,
decisions, and inventory batch expiry events.

## Stock expiry digest

- The expiry-digest worker is implemented and can be run manually in a controlled development/test environment. Automatic scheduling is intentionally deferred while the in-app feature is built and validated.
- It evaluates each received stock batch against that company's configurable
  `expiry_warning_days` window (default 30 days).
- A batch creates an alert only when its lifecycle state newly changes to
  **expiring soon** or **expired**. A transition from expiring soon to expired
  is a new alert; unchanged states do not repeat every morning.
- The job groups all new batch changes for a company into **one digest per
  active Admin and Manager**. Salespersons and Viewers do not receive these
  digests.
- The digest includes product SKU, batch code, expiry date, and remaining
  physical on-hand quantity. Reserved units remain part of physical on-hand.
- Depleted batches, batches without an expiry date, and discontinued products
  do not create alerts. A later restock or reactivation can create a new
  transition if the batch is still inside the warning window.
- Inventory page reads remain read-only. The job does not change stock,
  reservations, sale availability, or write-off status. Expired stock remains
  excluded from sale availability by the inventory rules.
- Live inventory counts remain refresh-driven. This is an in-app digest only;
  it does not send email, SMS, browser push, or mobile push, and it does not
  wake a closed app.
- There is no first-open fallback in this slice. The scheduled run is the
  source of expiry digests.

## Worker security and provisioning

When the worker is run, it connects using the dedicated `sales_dash_expiry_worker` role,
not the web runtime login or database-owner login. Migration 0025 creates the
role as **NOLOGIN**, grants only the columns needed to inspect expiry status,
and adds worker-specific row-level security policies. The worker can enumerate
company IDs for dispatch, then set a transaction-local company context before
reading that tenant's products, batches, movements, or Admin/Manager membership
IDs. It cannot read sales, customers, users, or notification contents; it cannot
modify inventory, company settings, or memberships. It can only maintain its
batch-state rows and insert company-scoped digest notifications.

After applying migrations through 0025, run the operator command from a trusted
environment with `ADMIN_DATABASE_URL` set:

```bash
flask --app backend/run.py provision-expiry-worker
```

Choose a unique password of at least 32 characters. Provide the dedicated role's PostgreSQL connection URL through the local or test environment variable `EXPIRY_WORKER_DATABASE_URL`. Do not use
`ADMIN_DATABASE_URL`, the database-owner URL, or `APP_DATABASE_URL` for this
job. The worker verifies at startup that it is connected as
`sales_dash_expiry_worker` and that the role is neither superuser nor
BYPASSRLS.

Automatic daily scheduling and production activation are out of scope for this build phase. No hosting provider or production environment is configured by this change.

## Notification privacy

The notification table uses forced PostgreSQL Row-Level Security. Reads and
updates are limited to the current company and the current authenticated user.
The worker has a separate insert-only policy scoped to the transaction's
company ID. Normal application inserts are limited to the active company, and
users can mark only their own notifications as read.

The company/recipient/deduplication key uniqueness constraint prevents duplicate
digests for the same recipient and day. A per-company PostgreSQL advisory lock
serializes overlapping worker runs. Batch-state updates and digest inserts
commit in the same transaction, so a failed run can be safely retried.

## Existing approval notifications

- When a discount approval request is created, every active Admin in that
  company receives an in-app notification.
- When an Admin approves or rejects a request, the requester receives an
  in-app decision notification.
- Notifications are visible from the Notifications tab in the company
  workspace. The unread count is scoped to the signed-in user and selected
  company.
