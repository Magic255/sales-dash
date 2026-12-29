# Vercel production deployment

This is the active hosting guide for SALES DASH. The Render guide is retained for historical reference only.

## Current deployment

- Vercel project: `pipeline_pro`
- Vercel team: `magics2`
- Framework: Flask
- Production branch: `main`
- Production aliases: `https://pipelinepro-kappa.vercel.app` and `https://pipelinepro-magics2.vercel.app`
- Database: Neon PostgreSQL, region `aws-ap-southeast-1`
- Node runtime setting: `26.x`
- Health endpoint: `/api/health`

## Required environment variables

Configure values in Vercel's protected environment settings. Never copy secret values into Git, documentation, tickets, build logs, or chat.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `production` in production. |
| `APP_DATABASE_URL` | Dedicated restricted `sales_dash_runtime` PostgreSQL URL only. |
| `SECRET_KEY` | Unique high-entropy Flask session secret. |
| `RATELIMIT_STORAGE_URI` | Shared Redis-compatible `redis://` or `rediss://` URL. |
| `MFA_ENCRYPTION_KEY` | Valid Fernet key for authenticator secrets. |
| `PUBLIC_BASE_URL` | Exact public HTTPS origin for email links. |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USE_TLS` | SMTP transport configuration. |
| `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_DEFAULT_SENDER` | SMTP account and sender; use a provider app password. |
| `VERCEL_ACCESS_TOKEN` | Optional read-only Vercel API token for embedded deployment monitoring. |
| `VERCEL_PROJECT_ID`, `VERCEL_TEAM_ID` | Project/team scope for embedded deployment monitoring. |

`ADMIN_DATABASE_URL` belongs only in a protected GitHub Actions production environment or short-lived operator task. Never add it to the web runtime. The app deliberately does not fall back to a generic `DATABASE_URL`.

## Database role design

The web runtime must use `sales_dash_runtime`:

- Non-superuser, no `BYPASSRLS`, and no tenant-table ownership.
- No direct table privileges and no schema creation privileges.
- SET-only membership in the NOLOGIN `sales_dash_app` role, with inheritance disabled.
- The app uses `SET LOCAL ROLE sales_dash_app` and transaction-local tenant context for tenant access.

The database-owner role is reserved for migrations and controlled provisioning. It must never be used as `APP_DATABASE_URL`.

## Preview isolation

Every preview branch must use its matching Neon preview branch through a branch-specific Vercel `APP_DATABASE_URL`. Never let previews write to the production database. Verify the preview runtime role, migration revision, RLS flags, and health endpoint before testing.

## Platform Owner dashboard

The owner dashboard shows modules, GitHub development activity, system health, and aggregate customer-account metadata without exposing tenant business records. Embedded Vercel deployment panels require a read-only `VERCEL_ACCESS_TOKEN` and project/team IDs. If these are absent, the panel must report that Vercel is not configured; direct links to the repository and Vercel deployments remain available. Never expose the token to browser JavaScript.

## Release verification

1. Merge only after GitHub quality, security, CodeQL, and dependency-audit checks pass.
2. Apply reviewed migrations through the protected operator path; do not run migrations from web workers.
3. Confirm the production runtime role and all RLS enabled/forced flags.
4. Deploy the reviewed `main` commit and confirm Vercel reports READY and production aliases point to it.
5. Verify `GET /api/health` returns HTTP 200 and inspect runtime logs for the new deployment.
6. Run synthetic two-company tenant-isolation tests and verify Platform Owner accounts have no company memberships or private business-record access.
7. Complete SMTP, MFA, backup/restore, and incident-response checks before accepting real customer data.
