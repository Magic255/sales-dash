# Production deployment checklist

SALES DASH is currently hosted on **Vercel** with **Neon PostgreSQL**. The production application is deployed and its database-aware `/api/health` endpoint returned HTTP 200 after the restricted runtime-login repair. This is evidence that the service is running, not public-launch approval. See [VERCEL_DEPLOYMENT.md](VERCEL_DEPLOYMENT.md) for the active hosting setup.

## Release blockers

Do not enable public registration or accept real customer data until all applicable items below have an owner, evidence, and a tested recovery path.

- [ ] Complete an end-to-end production SMTP delivery test. Configured mail secrets alone do not prove delivery.
- [ ] Complete the Platform Owner mailbox verification and private password setup.
- [ ] Enable MFA for the Platform Owner and securely retain recovery codes.
- [ ] Configure a read-only Vercel API token if embedded deployment monitoring is required; direct dashboard links remain available.
- [ ] Complete company settings, team-member, role, and two-company isolation smoke tests with synthetic accounts.
- [ ] Confirm production backup retention and complete an isolated restore rehearsal.
- [ ] Configure monitoring for application errors, database availability, Redis availability, and backup failures.
- [ ] Review dependency audit, CodeQL, and all security findings before launch.
- [ ] Document incident response, credential rotation, and session revocation.

## Database and identity boundary

- `APP_DATABASE_URL` must use the dedicated `sales_dash_runtime` login, not the database-owner role.
- The runtime login must be a non-superuser, have no `BYPASSRLS`, own no tenant tables, and have no direct tenant-table privileges. It uses SET-only membership in `sales_dash_app` with inheritance disabled.
- `sales_dash_app` is a NOLOGIN permission group. Tenant access is enforced by PostgreSQL RLS and transaction-local user/company context.
- `ADMIN_DATABASE_URL` is reserved for protected migrations and operator provisioning; never add it to the web runtime.
- All application tables must keep RLS enabled and forced. The current production audit found 19 of 19 application tables in this state.
- Platform Owner grants are separate from company memberships. Owner oversight must remain metadata-only and must not read tenant sales, customers, inventory, finance, supplier, or other private business records.

## Controlled release sequence

1. Review and merge only a tested commit on `main`; record its exact SHA.
2. Apply pending Alembic migrations through a protected operator task using `ADMIN_DATABASE_URL`. Do not run migrations from web workers.
3. Verify the production runtime role, role membership, direct grants, table ownership, and RLS enabled/forced flags.
4. Configure Vercel Production variables: restricted `APP_DATABASE_URL`, `SECRET_KEY`, Redis-backed `RATELIMIT_STORAGE_URI`, valid `MFA_ENCRYPTION_KEY`, and required mail settings.
5. Deploy the reviewed `main` commit to Vercel and confirm deployment state READY.
6. Verify `/api/health`, HTTPS, secure cookies, security headers, and API `Cache-Control: no-store` behavior.
7. Run synthetic two-company tests and verify cross-company reads and writes are denied.
8. Verify sign-in, email verification, password reset, MFA, company switching, role restrictions, audit logs, reports, CSV export, and PWA behavior.
9. Confirm a backup and complete an isolated restore rehearsal before accepting production data.

## Preview isolation

Each preview branch must use its own Neon preview branch and branch-specific `APP_DATABASE_URL`. Never let preview deployments write to production. Verify the preview runtime login, migration revision, and RLS flags before testing.

## Rollback

- Keep the previous production deployment available until the new release passes smoke tests.
- Prefer rolling back the application deployment without downgrading the database.
- Review any data-transforming migration and recovery plan before a downgrade.
- Record the incident, affected commit, migration revision, recovery action, and follow-up work.

## Release evidence

Retain the commit SHA, CI links, dependency audit and CodeQL results, migration review, smoke-test results, backup/restore evidence, and approval record. A green CI pipeline alone is not a production-readiness sign-off.
