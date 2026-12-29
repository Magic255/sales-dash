# SALES DASH

A secure, multi-company sales management and business intelligence platform.

## Product direction

SALES DASH helps organizations manage sales activity across one or more companies from a single user account. Each company has its own isolated data, team, settings, and reporting.

## Core capabilities

- Multi-company workspaces and company switching
- Global user accounts with company memberships and controlled operator provisioning
- Role-based access: Admin, Manager, Salesperson, Viewer
- Sales entry and management
- Customers and products
- Dashboard, reports, and CSV exports
- Responsive web interface
- Progressive Web App installation and a carefully scoped offline app shell

## Security and architecture principles

- PostgreSQL is the production relational database, with SQLAlchemy and Alembic migrations.
- Company data isolation is enforced in PostgreSQL with row-level security, not frontend filtering.
- The Platform Owner is a separate global operator role, not a customer-company membership; oversight is limited to safe operational metadata and never grants tenant business-record access.
- The web app uses a separate, restricted database login; database-admin credentials are reserved for migrations and controlled provisioning.
- Browser authentication uses signed, HTTP-only, SameSite session cookies, CSRF protection, and server-side membership checks.
- Passwords are hashed with Argon2id.
- Login attempts are rate-limited both per source IP and per normalized account identifier (the account key is HMAC-hashed before storage); production requires shared Redis-backed rate-limit storage.
- Sessions carry an account auth-version checked against the database on each authenticated request; incrementing it revokes all existing sessions for that account.
- Security audit events record successful sign-in, password changes, company selection, sign-out, email verification, password reset, company invitation, team membership changes, company settings, and MFA activity. They exclude passwords, tokens, raw email addresses, IP addresses, and session identifiers.
- Audit records are append-only for the restricted runtime role, protected by PostgreSQL row-level security, and visible only to an administrator in the active company.
- Keep secrets out of source control; use environment variables locally and a managed secret store in production.
- The service worker caches only the public app shell. It does not cache authentication or private API responses.

## Delivery approach

Work in small milestones. Each milestone must have a clear scope, tests, and review before the next begins.

1. **Foundation:** repository structure, configuration, development setup, and quality checks.
2. **Data layer:** PostgreSQL, SQLAlchemy models, and Alembic migrations.
3. **Multi-company core:** companies, memberships, tenant context, and isolation.
4. **Authentication and permissions:** secure login, company switching, role-based access, and optional authenticator MFA.
5. **Sales domain:** customers, products, sales, line items, and business rules.
6. **Dashboard and workflows:** frontend integration, reporting, exports, and responsive UX.
7. **Offline/PWA:** safe offline app shell; private data remains online-only.
8. **Release readiness:** security review, tests, deployment documentation, and backups.

## Working rules

- Do not skip milestones or implement future milestones early.
- Do not store real customer data, database files, credentials, tokens, or secrets in Git.
- Every database migration must be reviewable and have a documented recovery plan.
- Verify changes with tests before considering a milestone complete.
- Prefer explicit, auditable changes over large rewrites.

## Current implementation status

Implemented and merged:
- Multi-company accounts, memberships, company switching, controlled operator account/company provisioning, and PostgreSQL row-level security.
- Secure session authentication, CSRF protection, Argon2id password hashing, login throttling, account session revocation, one-time email verification, one-time password reset, and optional authenticator-app MFA with single-use recovery codes.
- Admin, Manager, Salesperson, and Viewer permission checks; admins can invite existing verified accounts or invite new people through a single-use email link that lets the recipient set their own password; admins can also review members, change non-admin roles, and suspend or restore company access.
- Administrator-only company display-name settings and team-member management, protected by PostgreSQL row-level security and append-only audit events.
- Append-only, company-scoped security audit logs.
- Tenant-scoped customer and product workflows with edit/archive/restore controls, sales workflows, dashboard summaries, sales reports, CSV exports, and draft sale editing.
- PWA installation support and a public offline app shell. Sign-in and private company data require an internet connection.
- Separate Platform Owner provisioning and operational dashboard for modules, development progress, service health, deployments, and aggregate customer-account metadata.

Production posture (2026-12-29):
- SALES DASH is deployed on Vercel with Neon PostgreSQL; the production health endpoint returned HTTP 200 after the restricted runtime-login repair.
- All 19 application tables have row-level security enabled and forced. The web runtime uses a dedicated non-owner login with no BYPASSRLS and no direct tenant-table privileges.

Still required before public launch:
- Complete an end-to-end production SMTP delivery test and verify the Platform Owner mailbox before private password setup.
- Enable MFA for the Platform Owner and securely retain recovery codes.
- Configure a read-only Vercel API token for embedded deployment monitoring; direct GitHub and Vercel links remain available.
- Complete production-like company settings, team-member, role, and two-company isolation smoke tests with synthetic data.
- Confirm production backup retention and complete a restore rehearsal; document incident response and credential rotation.
- Review CI, dependency audit, CodeQL, and operational monitoring findings before accepting real customer data.

Public self-registration is intentionally disabled. New accounts can be created only through a valid company invitation or controlled operator provisioning. Do not use real customer data or describe the project as production-ready until the remaining release blockers have been completed and verified.

## Documentation

- [Local development setup](docs/LOCAL_SETUP.md)
- [Production deployment checklist](docs/PRODUCTION_DEPLOYMENT.md)
- [Vercel deployment guide](docs/VERCEL_DEPLOYMENT.md)\n- [Legacy Render deployment guide](docs/RENDER_DEPLOYMENT.md)
- [Database backup and restore runbook](docs/DATABASE_BACKUP_RESTORE.md)
- [Security monitoring](docs/SECURITY_MONITORING.md)
- [Email delivery configuration](docs/EMAIL_CONFIGURATION.md)
- [Controlled account provisioning](docs/ACCOUNT_PROVISIONING.md)
- [Controlled company invitations](docs/COMPANY_INVITATIONS.md)
- [Company settings](docs/COMPANY_SETTINGS.md)
- [Team management](docs/TEAM_MANAGEMENT.md)
- [Multi-factor authentication](docs/MFA.md)
